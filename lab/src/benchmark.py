from __future__ import annotations

import json
import tempfile
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import estimate_tokens


@dataclass
class BenchmarkRow:
    agent_name: str
    agent_tokens_only: int
    prompt_tokens_processed: int
    recall_score: float
    response_quality: float
    memory_growth_bytes: int
    compactions: int


COLUMNS = (
    "Agent",
    "Agent tokens only",
    "Prompt tokens processed",
    "Cross-session recall",
    "Response quality",
    "Memory growth (bytes)",
    "Compactions",
)

# Cụm cho biết agent thừa nhận không biết (dùng trong heuristic quality).
UNKNOWN_MARKERS = ("chưa được biết", "chưa có đủ thông tin", "không biết", "không nhớ")
CONCISE_TOKEN_LIMIT = 80


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def load_conversations(path: Path) -> list[dict[str, Any]]:
    """Đọc dataset JSON (list conversation có `id`, `user_id`, `turns`, `recall_questions`)."""

    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, list):
        raise ValueError(f"{path} phải chứa một list conversation")
    return data


def _hit_ratio(answer: str, expected: list[str]) -> float:
    if not expected:
        return 0.0
    normalized = _norm(answer)
    return sum(1 for item in expected if _norm(item) in normalized) / len(expected)


def recall_points(answer: str, expected: list[str]) -> float:
    """NFC + casefold rồi so khớp chuỗi: đủ tất cả = 1, một phần = 0.5, không có / expected rỗng = 0."""

    ratio = _hit_ratio(answer, expected)
    if ratio == 1.0:
        return 1.0
    return 0.5 if ratio > 0 else 0.0


def heuristic_quality(answer: str, expected: list[str]) -> float:
    """Quality offline trong [0, 5] (heuristic, KHÔNG phải đánh giá ngữ nghĩa của LLM):

    - 3 điểm x tỉ lệ fact kỳ vọng xuất hiện (mịn hơn recall 0/0.5/1);
    - +1 nếu câu trả lời không chứa cụm "chưa biết / không biết" (không né câu hỏi);
    - +1 nếu câu trả lời khác rỗng và ngắn gọn (<= 80 token ước lượng), đúng style người dùng yêu cầu.
    Câu trả lời rỗng = 0.
    """

    if not (answer or "").strip():
        return 0.0
    score = 3.0 * _hit_ratio(answer, expected)
    normalized = _norm(answer)
    if not any(marker in normalized for marker in UNKNOWN_MARKERS):
        score += 1.0
    if estimate_tokens(answer) <= CONCISE_TOKEN_LIMIT:
        score += 1.0
    return round(max(0.0, min(5.0, score)), 2)


def run_agent_benchmark(
    agent_name: str,
    agent,
    conversations: list[dict[str, Any]],
    config,
    details: list[dict[str, Any]] | None = None,
) -> BenchmarkRow:
    """Chạy một agent qua toàn bộ suite theo giao thức thống nhất.

    1. Mỗi conversation: nạp `turns` vào một training thread riêng.
    2. Ngay sau đó hỏi từng câu recall, mỗi câu một thread mới chưa có message.
       Chỉ chuỗi câu hỏi được gửi cho agent; `expected_contains` chỉ dùng để chấm.
    3. Token / prompt / compaction cộng trên TẤT CẢ thread đã dùng (training + recall).
    4. Memory growth = tổng kích thước hồ sơ của mọi user trong suite (sau - trước).
    `config` không bị sửa: state sạch do caller cấp (xem `main`).
    """

    users = list(dict.fromkeys(str(c.get("user_id", "user")) for c in conversations))
    size_before = {u: agent.memory_file_size(u) for u in users}
    threads: list[str] = []
    recall_scores: list[float] = []
    quality_scores: list[float] = []

    for index, conversation in enumerate(conversations):
        conv_id = str(conversation.get("id", f"conv-{index:02d}"))
        user_id = str(conversation.get("user_id", "user"))
        train_thread = f"{agent_name}:{conv_id}:train"
        threads.append(train_thread)
        for turn in conversation.get("turns", []):
            agent.reply(user_id, train_thread, turn)

        for q_index, item in enumerate(conversation.get("recall_questions", [])):
            recall_thread = f"{agent_name}:{conv_id}:recall-{q_index}"
            threads.append(recall_thread)
            question = item["question"]
            answer = agent.reply(user_id, recall_thread, question)["response"]
            expected = list(item.get("expected_contains", []))
            recall = recall_points(answer, expected)
            quality = heuristic_quality(answer, expected)
            recall_scores.append(recall)
            quality_scores.append(quality)
            if details is not None:
                details.append(
                    {"agent": agent_name, "conversation": conv_id, "question": question,
                     "answer": answer, "recall": recall, "quality": quality}
                )

    growth = sum(agent.memory_file_size(u) - size_before[u] for u in users)
    return BenchmarkRow(
        agent_name=agent_name,
        agent_tokens_only=sum(agent.token_usage(t) for t in threads),
        prompt_tokens_processed=sum(agent.prompt_token_usage(t) for t in threads),
        recall_score=round(sum(recall_scores) / len(recall_scores), 3) if recall_scores else 0.0,
        response_quality=round(sum(quality_scores) / len(quality_scores), 2) if quality_scores else 0.0,
        memory_growth_bytes=growth,
        compactions=sum(agent.compaction_count(t) for t in threads),
    )


def format_rows(rows: list[BenchmarkRow]) -> str:
    """Bảng markdown với đủ 6 chỉ số."""

    header = "| " + " | ".join(COLUMNS) + " |"
    divider = "|---|" + "---:|" * (len(COLUMNS) - 1)
    lines = [header, divider]
    for row in rows:
        lines.append(
            f"| {row.agent_name} | {row.agent_tokens_only} | {row.prompt_tokens_processed} | "
            f"{row.recall_score:.3f} | {row.response_quality:.2f} | {row.memory_growth_bytes} | {row.compactions} |"
        )
    return "\n".join(lines)


def _suite_stats(conversations: list[dict[str, Any]]) -> str:
    turns = sum(len(c.get("turns", [])) for c in conversations)
    questions = sum(len(c.get("recall_questions", [])) for c in conversations)
    return f"{len(conversations)} conversation / {turns} lượt / {questions} câu recall"


def run_suite(title: str, path: Path, config) -> tuple[list[BenchmarkRow], list[dict[str, Any]]]:
    """Một suite = một TemporaryDirectory mới; hai agent mới, cùng input, cùng thứ tự."""

    conversations = load_conversations(path)
    details: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="day18-bench-") as tmp:
        suite_config = replace(config, state_dir=Path(tmp))
        rows = [
            run_agent_benchmark("Baseline", BaselineAgent(suite_config, force_offline=True), conversations, suite_config, details),
            run_agent_benchmark("Advanced", AdvancedAgent(suite_config, force_offline=True), conversations, suite_config, details),
        ]
    print(f"## {title} — {_suite_stats(conversations)}")
    print(f"Nguồn: {path.relative_to(config.base_dir).as_posix()}")
    print()
    print(format_rows(rows))
    print()
    return rows, details


def main() -> None:
    """Chạy Standard và Long-Context Stress, in hai bảng so sánh Baseline / Advanced."""

    config = load_config(Path(__file__).resolve().parents[2])
    data_dir = config.base_dir / "lab/raw-data"
    print("# Day18 Track3 — Memory benchmark (offline, xác định)")
    print(
        f"Compact: threshold={config.compact_threshold_tokens} tokens, keep={config.compact_keep_messages} messages. "
        "Token = ceil(ký tự/4) sau chuẩn hoá NFC (cùng estimator cho mọi cột)."
    )
    print()
    all_details: list[dict[str, Any]] = []
    for title, filename in (("Standard", "conversations.json"), ("Long-Context Stress", "advanced_long_context.json")):
        _, details = run_suite(title, data_dir / filename, config)
        all_details.extend((title, d) for d in details)

    print("## Chi tiết từng câu recall (recall / quality)")
    for title, d in all_details:
        answer = d["answer"].replace("\n", " ; ")
        print(f"- [{title}] {d['agent']} · {d['conversation']} · {d['recall']:.1f} / {d['quality']:.2f} · Q: {d['question']}")
        print(f"    A: {answer}")
    print()
    print("Ghi chú phép đo:")
    print("- Agent tokens only: tổng token user + assistant của mọi lượt (training + recall), không cộng lịch sử lặp lại.")
    print("- Prompt tokens processed: tổng context thực sự dùng mỗi lượt (system + User.md + summary + recent/lịch sử).")
    print("- Cross-session recall: NFC + casefold, đủ chuỗi = 1, một phần = 0.5, không có = 0; mỗi câu một thread mới.")
    print("- Response quality (0-5): 3 x tỉ lệ fact khớp + 1 nếu không né ('chưa biết') + 1 nếu <= 80 token.")
    print("- Memory growth: tổng kích thước User.md của mọi user trong suite (sau - trước); Baseline = 0.")
    print("- Compactions: tổng số lần compact trên mọi thread của suite, gồm cả thread recall.")


if __name__ == "__main__":
    main()
