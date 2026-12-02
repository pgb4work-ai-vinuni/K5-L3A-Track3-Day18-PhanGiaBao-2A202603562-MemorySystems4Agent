from __future__ import annotations

import unicodedata
from dataclasses import replace
from pathlib import Path

import pytest

import benchmark
from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import CompactMemoryManager, UserProfileStore, estimate_tokens, extract_profile_updates

pytestmark = pytest.mark.cp5


def norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def make_config(tmp_path: Path):
    """Config cô lập cho từng test: state nằm trong tmp_path, ngưỡng compact nhỏ để nén xảy ra sớm."""

    config = load_config(tmp_path)
    return replace(config, state_dir=tmp_path / "state", compact_threshold_tokens=120, compact_keep_messages=2, live_mode=False)


def long_text(index: int) -> str:
    return ("Ghi chú vận hành pipeline dữ liệu và log hệ thống trong ca trực đêm. " * 8) + f"#{index}"


# ---------------------------------------------------------------------------
# Bốn test cốt lõi
# ---------------------------------------------------------------------------

def test_user_markdown_read_write_edit(tmp_path: Path) -> None:
    """User.md: tạo, đọc lại từ instance mới, sửa đúng một lần, không thấy chuỗi -> False, không lẫn user."""

    config = make_config(tmp_path)
    store = UserProfileStore(config.state_dir / "profiles")
    assert store.read_text("minh") == ""
    assert store.file_size("minh") == 0

    path = store.write_text("minh", "# Hồ sơ\n- Nơi ở: Vinh\n- Nơi làm: Vinh\n")
    store.write_text("thao", "- Nơi ở: Hạ Long\n")
    assert path == store.path_for("minh") and path.name == "User.md" and path.exists()
    assert store.path_for("minh") != store.path_for("thao")

    assert store.edit_text("minh", "Vinh", "Buôn Ma Thuột") is True
    reopened = UserProfileStore(config.state_dir / "profiles")
    assert reopened.read_text("minh") == "# Hồ sơ\n- Nơi ở: Buôn Ma Thuột\n- Nơi làm: Vinh\n"
    assert reopened.edit_text("minh", "Đà Lạt", "x") is False
    assert reopened.read_text("thao") == "- Nơi ở: Hạ Long\n"
    assert reopened.file_size("minh") == len(reopened.read_text("minh").encode("utf-8"))

    # Agent ghi fact có cấu trúc vào User.md; correction thay giá trị, không giữ bản cũ trong file.
    agent = AdvancedAgent(config, force_offline=True)
    agent.reply("quan", "t1", "Mình tên là Quân. Mình sống ở Hải Phòng.")
    agent.reply("quan", "t1", "Mình không còn ở Hải Phòng, giờ mình chuyển sang sống ở Cần Thơ.")
    profile = agent.profile_store.read_text("quan")
    assert "Quân" in profile and "Cần Thơ" in profile and "Hải Phòng" not in profile


def test_compact_trigger(tmp_path: Path) -> None:
    """Thread dài phải compact: giữ đúng recent, summary có nội dung, counter riêng từng thread, fact cũ còn."""

    config = make_config(tmp_path)
    manager = CompactMemoryManager(config.compact_threshold_tokens, config.compact_keep_messages)
    manager.append("long", "user", "Mình tên là Hoàng Yến.")
    for index in range(8):
        manager.append("long", "user", long_text(index))
    manager.append("short", "user", "Xin chào")

    ctx = manager.context("long")
    assert manager.compaction_count("long") >= 2
    assert ctx["compactions"] == manager.compaction_count("long")
    assert ctx["messages"] == [{"role": "user", "content": long_text(i)} for i in (6, 7)]
    assert "hoàng yến" in norm(ctx["summary"])  # kế thừa qua nhiều lần nén
    raw_old = sum(estimate_tokens(t) for t in ["Mình tên là Hoàng Yến."] + [long_text(i) for i in range(6)])
    assert 0 < estimate_tokens(ctx["summary"]) < raw_old  # summary ngắn hơn phần lịch sử đã thay
    assert manager.compaction_count("short") == 0
    assert manager.context("short")["messages"] == [{"role": "user", "content": "Xin chào"}]

    # Qua agent: compaction được đếm theo thread của agent.
    agent = AdvancedAgent(config, force_offline=True)
    for index in range(6):
        agent.reply("yen", "ops", long_text(index))
    assert agent.compaction_count("ops") > 0
    assert agent.compaction_count("never-used") == 0


def test_cross_session_recall(tmp_path: Path) -> None:
    """Advanced nhớ qua instance + thread mới; Baseline nhớ trong thread nhưng quên ở thread mới."""

    config = make_config(tmp_path)
    teach = "Mình tên là Bảo Trân. Mình đang sống ở Quy Nhơn và làm data engineer. Món ăn yêu thích là bún chả cá."

    baseline = BaselineAgent(config, force_offline=True)
    baseline.reply("tran", "old", teach)
    same = norm(baseline.reply("tran", "old", "Mình tên gì và làm nghề gì?")["response"])
    fresh = norm(baseline.reply("tran", "new", "Mình tên gì và làm nghề gì?")["response"])
    assert "bảo trân" in same and "data engineer" in same
    assert "bảo trân" not in fresh and "data engineer" not in fresh
    assert baseline.memory_file_size("tran") == 0 and not list(config.state_dir.rglob("User.md"))

    AdvancedAgent(config, force_offline=True).reply("tran", "old", teach)
    restarted = AdvancedAgent(config, force_offline=True)  # instance mới, không chung RAM
    answer = norm(restarted.reply("tran", "brand-new", "Nhắc lại giúp mình tên, nơi ở, nghề và món ăn yêu thích.")["response"])
    for fact in ("bảo trân", "quy nhơn", "data engineer", "bún chả cá"):
        assert fact in answer


def test_compact_reduces_prompt_load_on_long_thread(tmp_path: Path) -> None:
    """Thread dài: Advanced (profile + summary + recent) xử lý ít prompt hơn Baseline (toàn bộ lịch sử)."""

    config = make_config(tmp_path)
    baseline = BaselineAgent(config, force_offline=True)
    advanced = AdvancedAgent(config, force_offline=True)
    per_turn_advanced = []
    for index in range(30):
        baseline.reply("reader", "long", long_text(index))
        per_turn_advanced.append(advanced.reply("reader", "long", long_text(index))["prompt_tokens"])

    assert advanced.compaction_count("long") > 0
    assert 0 < advanced.prompt_token_usage("long") < baseline.prompt_token_usage("long") / 2
    assert sum(per_turn_advanced) == advanced.prompt_token_usage("long")
    # prompt mỗi lượt của Advanced bị chặn (không tăng tuyến tính như Baseline)
    assert max(per_turn_advanced[10:]) <= max(per_turn_advanced[:10]) * 1.5
    # token hội thoại không đếm lịch sử lặp lại nên hai agent gần nhau
    assert abs(advanced.token_usage("long") - baseline.token_usage("long")) <= 30 * 10


# ---------------------------------------------------------------------------
# Ca bổ sung ngoài dataset
# ---------------------------------------------------------------------------

def test_correction_noise_and_question_do_not_overwrite_profile(tmp_path: Path) -> None:
    """Tên/địa danh/nghề khác dataset: correction thắng; câu hỏi, công tác, câu đùa không ghi đè."""

    agent = AdvancedAgent(make_config(tmp_path), force_offline=True)
    agent.reply("ha", "learn", "Mình tên là Thu Hà. Mình sống ở Hải Phòng và làm giáo viên.")
    agent.reply("ha", "learn", "Mình chuyển từ giáo viên sang data analyst rồi.")
    agent.reply("ha", "learn", "Tuần sau mình đi công tác ở Singapore.")
    agent.reply("ha", "learn", "Mình có còn sống ở Hải Phòng không?")
    agent.reply("ha", "learn", "Designer chỉ là câu đùa của team thôi.")
    answer = norm(agent.reply("ha", "fresh", "Hiện tại mình ở đâu và làm nghề gì?")["response"])
    assert "hải phòng" in answer and "data analyst" in answer
    assert "singapore" not in answer and "giáo viên" not in answer and "designer" not in answer

    agent.reply("ha", "learn2", "Mình không còn ở Hải Phòng nữa, giờ mình sống ở Đà Lạt.")
    answer = norm(AdvancedAgent(make_config(tmp_path), True).reply("ha", "fresh2", "Mình đang ở đâu?")["response"])
    assert "đà lạt" in answer and "hải phòng" not in answer


def test_profile_path_and_user_isolation(tmp_path: Path) -> None:
    """ID nguy hiểm không thoát root; ID gần giống nhau không dùng chung file; hồ sơ không lẫn user."""

    store = UserProfileStore(tmp_path / "profiles")
    for bad in ("../../etc/passwd", "..\\..\\x", "/abs/path", "C:\\Windows", "CON"):
        assert store.path_for(bad).resolve().is_relative_to((tmp_path / "profiles").resolve())
    paths = {store.path_for(u) for u in ("a/b", "a_b", "A_B", "a.b")}
    assert len(paths) == 4

    agent = AdvancedAgent(make_config(tmp_path), force_offline=True)
    agent.reply("u1", "same-thread", "Mình tên là Lan. Mình ở Huế.")
    agent.reply("u2", "same-thread", "Mình tên là Tuấn. Mình ở Vinh.")
    answer = norm(agent.reply("u1", "check", "Mình tên gì và ở đâu?")["response"])
    assert "lan" in answer and "huế" in answer and "tuấn" not in answer and "vinh" not in answer


def test_extraction_unit_cases() -> None:
    assert extract_profile_updates("Bạn có biết mình ở Đà Nẵng không?") == {}
    assert extract_profile_updates("Nhắc lại giúp mình tên và nơi ở.") == {}
    assert extract_profile_updates("Mình viết reflection cho sinh viên.").get("profession") is None
    assert extract_profile_updates("Bạn mình sống ở Hà Nội.").get("location") is None
    facts = extract_profile_updates("Mình nuôi một con mèo tên Mướp. Đồ uống yêu thích là trà đào.")
    assert facts["pet"] == "mèo tên Mướp" and facts["favorite_drink"] == "trà đào"


def test_benchmark_is_repeatable_with_clean_state(tmp_path: Path) -> None:
    """Hai lần chạy suite (mỗi lần state tạm mới) cho cùng bảng; agent không nhận expected_contains."""

    conversations = [
        {"id": "c1", "user_id": "khanh", "turns": ["Mình tên là Khánh.", "Mình sống ở Nha Trang."],
         "recall_questions": [{"question": "Mình tên gì và ở đâu?", "expected_contains": ["Khánh", "Nha Trang"]}]},
        {"id": "c2", "user_id": "khanh", "turns": ["Mình không còn ở Nha Trang, giờ mình sống ở Huế."],
         "recall_questions": [{"question": "Mình đang ở đâu?", "expected_contains": ["Huế"]}]},
    ]
    rows = []
    for run in range(2):
        config = replace(make_config(tmp_path), state_dir=tmp_path / f"run{run}")
        rows.append(benchmark.run_agent_benchmark("Advanced", AdvancedAgent(config, True), conversations, config))
    assert rows[0] == rows[1]
    assert rows[0].recall_score == 1.0 and rows[0].memory_growth_bytes > 0
    baseline_config = replace(make_config(tmp_path), state_dir=tmp_path / "base")
    base_row = benchmark.run_agent_benchmark("Baseline", BaselineAgent(baseline_config, True), conversations, baseline_config)
    assert base_row.recall_score == 0.0 and base_row.memory_growth_bytes == 0
