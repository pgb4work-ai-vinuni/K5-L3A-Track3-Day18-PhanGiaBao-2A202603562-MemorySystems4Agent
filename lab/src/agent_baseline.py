from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from config import LabConfig, load_config
from memory_store import SYSTEM_PROMPT, answer_from_facts, estimate_tokens, extract_profile_updates, merge_style
from model_provider import build_chat_model


@dataclass
class SessionState:
    messages: list[dict[str, str]] = field(default_factory=list)
    token_usage: int = 0
    prompt_tokens_processed: int = 0
    # Fact trích từ lời user *trong thread này* (chỉ nằm trên RAM, mất khi sang thread mới).
    facts: dict[str, str] = field(default_factory=dict)


class BaselineAgent:
    """Agent A — chỉ có within-session memory.

    - Mỗi `thread_id` có `SessionState` riêng: toàn bộ lịch sử message được giữ nguyên văn.
    - Không có `User.md`, không compact: mỗi lượt phải xử lý lại toàn bộ lịch sử của thread.
    - Thread mới (kể cả cùng user) bắt đầu trống, nên fact cũ bị quên.
    """

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.sessions: dict[str, SessionState] = {}

        # (Tuỳ chọn, bonus) bật live mode khi config cho phép, ví dụ:
        # if not force_offline and self.config.live_mode:
        #     self.langchain_agent = self._maybe_build_langchain_agent()
        self.langchain_agent = None

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Trả về `{"response": str, "mode", "prompt_tokens", "thread_id"}`.

        Phần bắt buộc chạy offline xác định; `user_id` không được dùng để mang lịch sử sang thread khác.
        """

        return self._reply_offline(thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        session = self.sessions.get(thread_id)
        return session.token_usage if session else 0

    def prompt_token_usage(self, thread_id: str) -> int:
        session = self.sessions.get(thread_id)
        return session.prompt_tokens_processed if session else 0

    def compaction_count(self, thread_id: str) -> int:
        # Baseline has no compact memory.
        return 0

    def memory_file_size(self, user_id: str) -> int:
        # Baseline has no persistent memory file, so memory growth is always 0.
        return 0

    def _reply_offline(self, thread_id: str, message: str) -> dict[str, Any]:
        """1. append user → 2. đo prompt = system + toàn bộ lịch sử thread (gồm message hiện tại, đúng một lần)
        → 3. trả lời từ fact của chính thread → 4. append assistant → 5. cộng token user + assistant.
        """

        session = self.sessions.setdefault(thread_id, SessionState())
        session.messages.append({"role": "user", "content": message})
        for key, value in extract_profile_updates(message).items():
            session.facts[key] = merge_style(session.facts.get(key), value) if key == "response_style" else value

        prompt_tokens = estimate_tokens(SYSTEM_PROMPT) + sum(estimate_tokens(m["content"]) for m in session.messages)
        session.prompt_tokens_processed += prompt_tokens

        response = answer_from_facts(message, session.facts)
        session.messages.append({"role": "assistant", "content": response})
        session.token_usage += estimate_tokens(message) + estimate_tokens(response)
        return {"response": response, "mode": "offline", "prompt_tokens": prompt_tokens, "thread_id": thread_id}

    def _maybe_build_langchain_agent(self):
        """TUỲ CHỌN (bonus live mode) — bỏ qua được nếu chỉ làm offline.

        Optionally wire `create_agent` + `InMemorySaver` here.

        Use `build_chat_model(self.config.model)` so the baseline can run with any supported provider.
        """

        raise NotImplementedError
