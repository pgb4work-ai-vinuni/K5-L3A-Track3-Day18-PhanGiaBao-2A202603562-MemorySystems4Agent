from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from config import LabConfig, load_config
from memory_store import (
    SYSTEM_PROMPT,
    CompactMemoryManager,
    UserProfileStore,
    answer_from_facts,
    estimate_tokens,
    extract_profile_updates,
    merge_style,
)
from model_provider import build_chat_model


@dataclass
class AgentContext:
    user_id: str
    memory_path: str


class AdvancedAgent:
    """Agent B — ba lớp memory.

    1. Within-session: recent messages nguyên văn của thread (trong `CompactMemoryManager`).
    2. Persistent: `User.md` riêng từng user dưới `state_dir/profiles/`, đọc lại được sau khi tạo instance mới.
    3. Compact: phần lịch sử cũ của thread dài được nén vào summary khi vượt ngưỡng token.

    Thread được khoá theo cặp (user_id, thread_id) bên trong, nên hai user trùng tên thread không dùng
    chung lịch sử; các counter công khai vẫn tra theo `thread_id` như interface.
    """

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.profile_store = UserProfileStore(self.config.state_dir / "profiles")
        self.compact_memory = CompactMemoryManager(
            threshold_tokens=self.config.compact_threshold_tokens,
            keep_messages=self.config.compact_keep_messages,
        )
        self.thread_tokens: dict[str, int] = {}
        self.thread_prompt_tokens: dict[str, int] = {}
        # thread_id công khai -> các khoá nội bộ (user, thread) đã dùng thread_id đó
        self._thread_keys: dict[str, list[str]] = {}

        # (Tuỳ chọn, bonus) bật live mode khi config cho phép, ví dụ:
        # if not force_offline and self.config.live_mode:
        #     self.langchain_agent = self._maybe_build_langchain_agent()
        self.langchain_agent = None

    # ------------------------------------------------------------------ API

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Trả về `{"response": str, "mode", "prompt_tokens", "thread_id", "profile_updates"}`.

        Phần bắt buộc luôn chạy đường offline xác định (live mode là bonus, chưa bật).
        """

        return self._reply_offline(user_id, thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        return self.thread_tokens.get(thread_id, 0)

    def prompt_token_usage(self, thread_id: str) -> int:
        return self.thread_prompt_tokens.get(thread_id, 0)

    def memory_file_size(self, user_id: str) -> int:
        return self.profile_store.file_size(user_id)

    def compaction_count(self, thread_id: str) -> int:
        return sum(self.compact_memory.compaction_count(k) for k in self._thread_keys.get(thread_id, []))

    def context_for(self, user_id: str, thread_id: str) -> AgentContext:
        return AgentContext(user_id=user_id, memory_path=str(self.profile_store.path_for(user_id)))

    # ------------------------------------------------------------- offline

    def _key(self, user_id: str, thread_id: str) -> str:
        key = f"{user_id}\x1f{thread_id}"
        keys = self._thread_keys.setdefault(thread_id, [])
        if key not in keys:
            keys.append(key)
        return key

    def _update_profile(self, user_id: str, message: str) -> dict[str, str]:
        """Trích fact từ message và ghi vào User.md (correction ghi đè, style được gộp trait)."""

        updates = extract_profile_updates(message)
        if not updates:
            return {}
        current = self.profile_store.facts(user_id)
        if "response_style" in updates:
            updates["response_style"] = merge_style(current.get("response_style"), updates["response_style"])
        self.profile_store.upsert_facts(user_id, updates)
        return updates

    def _reply_offline(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """extraction → ghi User.md → append user → đo prompt → sinh response → append assistant → cộng counter."""

        key = self._key(user_id, thread_id)
        updates = self._update_profile(user_id, message)
        self.compact_memory.append(key, "user", message)

        prompt_tokens = self._estimate_prompt_context_tokens(user_id, thread_id)
        self.thread_prompt_tokens[thread_id] = self.thread_prompt_tokens.get(thread_id, 0) + prompt_tokens

        response = self._offline_response(user_id, thread_id, message)
        self.compact_memory.append(key, "assistant", response)
        self.thread_tokens[thread_id] = (
            self.thread_tokens.get(thread_id, 0) + estimate_tokens(message) + estimate_tokens(response)
        )
        return {
            "response": response,
            "mode": "offline",
            "prompt_tokens": prompt_tokens,
            "thread_id": thread_id,
            "profile_updates": updates,
        }

    def _estimate_prompt_context_tokens(self, user_id: str, thread_id: str) -> int:
        """Context của một lượt = system + User.md + summary + recent messages.

        Message hiện tại đã nằm trong recent (được append trước khi đo), nên không cộng riêng lần nữa.
        """

        ctx = self.compact_memory.context(self._key(user_id, thread_id))
        total = estimate_tokens(SYSTEM_PROMPT)
        total += estimate_tokens(self.profile_store.read_text(user_id))
        total += estimate_tokens(str(ctx["summary"]))
        total += sum(estimate_tokens(m["content"]) for m in ctx["messages"])  # type: ignore[union-attr]
        return total

    def _offline_response(self, user_id: str, thread_id: str, message: str) -> str:
        """Trả lời từ fact hiện hành trong User.md (đã cập nhật ở lượt này).

        Không đọc đáp án benchmark; chỉ dùng hồ sơ của đúng `user_id`, nên không lẫn người dùng.
        """

        return answer_from_facts(message, self.profile_store.facts(user_id))

    def _maybe_build_langchain_agent(self):
        """TUỲ CHỌN (bonus live mode) — bỏ qua được nếu chỉ làm offline.

        Wire a live agent with tools and compact middleware.

        High-level design:
        - `build_chat_model(self.config.model)` for the selected provider
        - `InMemorySaver` for short-term thread state
        - tool to read `User.md`
        - tool to write/edit `User.md`
        - dynamic prompt that injects profile memory
        - summarization middleware for long threads
        """

        raise NotImplementedError
