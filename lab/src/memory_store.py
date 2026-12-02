from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from vi_text import find_known_locations, normalize_text, split_sentences

# Schema gợi ý (CHO SẴN): các field mà câu hỏi recall trong `lab/raw-data/` cần tới.
# Không bắt buộc lưu đúng dạng key-value này (lưu câu khẳng định nguyên văn rồi truy xuất
# theo từ khoá cũng được); tách fact thành field có cấu trúc là hướng bonus "Entity extraction".
PROFILE_FIELDS = {
    "name": "Tên",
    "location": "Nơi ở hiện tại",
    "profession": "Nghề nghiệp hiện tại",
    "response_style": "Style trả lời mong muốn",
    "interests": "Mối quan tâm kỹ thuật",
    "favorite_drink": "Đồ uống yêu thích",
    "favorite_food": "Món ăn yêu thích",
    "pet": "Thú cưng",
}

# Field bổ sung của bài làm: sở thích ngoài kỹ thuật (chạy bộ, nghe nhạc...), tách riêng
# để không ghi đè "Mối quan tâm kỹ thuật".
EXTRA_FIELDS = {"hobbies": "Sở thích ngoài kỹ thuật"}
ALL_FIELDS = {**PROFILE_FIELDS, **EXTRA_FIELDS}

PROFILE_FILENAME = "User.md"


# ---------------------------------------------------------------------------
# Token estimator (dùng chung cho mọi agent / compact / benchmark)
# ---------------------------------------------------------------------------

def estimate_tokens(text: str) -> int:
    """Ước lượng token ổn định, không phụ thuộc thư viện tokenizer.

    - Chuẩn hoá NFC + gộp khoảng trắng để cùng một nội dung (NFC/NFD, thừa space) cho cùng số.
    - Chuỗi rỗng / chỉ có khoảng trắng -> 0.
    - Còn lại: ceil(số ký tự / 4), tối thiểu 1.
    """

    if not text:
        return 0
    cleaned = normalize_text(text)
    if not cleaned:
        return 0
    return max(1, math.ceil(len(cleaned) / 4))


# ---------------------------------------------------------------------------
# Persistent profile: một User.md cho mỗi user
# ---------------------------------------------------------------------------

_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
_FACT_LINE = re.compile(r"^- \*\*.*?\*\* \(`(\w+)`\): (.*)$")


def _slugify_user_id(user_id: str) -> str:
    """Biến user id thành tên thư mục an toàn.

    - Chỉ giữ chữ/số/`_`/`-` (kể cả chữ có dấu); mọi ký tự khác (`/`, `\\`, `:`, `.`) -> `_`.
    - Viết thường để tránh hai user khác hoa/thường đụng nhau trên ổ đĩa không phân biệt hoa/thường.
    - Nếu id bị biến đổi, thêm hậu tố hash của id gốc để hai id hợp lệ khác nhau không dùng chung file.
    """

    if not isinstance(user_id, str):
        raise ValueError("user_id phải là chuỗi")
    raw = unicodedata.normalize("NFC", user_id).strip()
    if not raw:
        raise ValueError("user_id rỗng")
    slug = re.sub(r"[^\w-]+", "_", raw).strip("._-")[:64].casefold()
    if not slug or slug != raw or slug.upper() in _WINDOWS_RESERVED:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]
        slug = f"{slug or 'user'}-{digest}"
    return slug


@dataclass
class UserProfileStore:
    """Persistent storage for `User.md`: `<root_dir>/<user_slug>/User.md`."""

    root_dir: Path

    def __post_init__(self) -> None:
        self.root_dir = Path(self.root_dir)

    def path_for(self, user_id: str) -> Path:
        path = self.root_dir / _slugify_user_id(user_id) / PROFILE_FILENAME
        root = self.root_dir.resolve()
        if not path.resolve().is_relative_to(root):  # phòng thủ thêm, slug đã không có separator
            raise ValueError(f"user_id không an toàn: {user_id!r}")
        return path

    def read_text(self, user_id: str) -> str:
        path = self.path_for(user_id)
        if not path.exists():
            return ""
        with open(path, encoding="utf-8", newline="") as handle:
            return handle.read()

    def write_text(self, user_id: str, content: str) -> Path:
        path = self.path_for(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        # newline="" để Windows không đổi \n thành \r\n (file_size phải khớp số byte UTF-8).
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        return path

    def edit_text(self, user_id: str, search_text: str, replacement: str) -> bool:
        if not search_text:
            return False
        content = self.read_text(user_id)
        if search_text not in content:
            return False
        updated = content.replace(search_text, replacement, 1)
        if updated == content:
            return False
        self.write_text(user_id, updated)
        return True

    def file_size(self, user_id: str) -> int:
        path = self.path_for(user_id)
        return path.stat().st_size if path.exists() else 0

    # ---- helper có cấu trúc (dùng ở CP3) ---------------------------------

    def facts(self, user_id: str) -> dict[str, str]:
        """Đọc các dòng fact `- **Nhãn** (`key`): value` trong User.md."""

        result: dict[str, str] = {}
        for line in self.read_text(user_id).splitlines():
            match = _FACT_LINE.match(line.strip())
            if match:
                result[match.group(1)] = match.group(2).strip()
        return result

    def upsert_facts(self, user_id: str, updates: dict[str, str]) -> bool:
        """Ghi đè fact theo key (correction thay giá trị cũ). Trả True nếu file thay đổi."""

        clean = {k: normalize_text(v) for k, v in updates.items() if isinstance(v, str) and normalize_text(v)}
        if not clean:
            return False
        current = self.facts(user_id)
        merged = {**current, **clean}
        if merged == current and self.path_for(user_id).exists():
            return False
        self.write_text(user_id, render_profile(user_id, merged))
        return True


def render_profile(user_id: str, facts: dict[str, str]) -> str:
    """Render hồ sơ markdown; thứ tự field cố định để file ổn định giữa các lần chạy."""

    ordered = [k for k in ALL_FIELDS if k in facts] + sorted(k for k in facts if k not in ALL_FIELDS)
    lines = [f"# User.md — {normalize_text(user_id)}", ""]
    for key in ordered:
        label = ALL_FIELDS.get(key, key)
        lines.append(f"- **{label}** (`{key}`): {facts[key]}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Trích fact ổn định từ lời người dùng
# ---------------------------------------------------------------------------

_QUESTION_WORDS = re.compile(
    r"(?<!\w)(là gì|tên gì|ở đâu|làm gì|nghề gì|con gì|như thế nào|thế nào|bao nhiêu|phải không|hay không|có không)(?!\w)"
)
# Cụm yêu cầu rõ ràng ở bất kỳ vị trí nào: "Sang thread mới rồi, nhắc lại giúp mình ..."
_REQUEST_ANYWHERE = re.compile(r"(?<!\w)(nhắc lại giúp|nhắc giúp|nhắc lại cho (?:mình|tôi)|cho (?:mình|tôi) biết)(?!\w)")
_REQUEST_START = re.compile(r"^(nhắc lại giúp|nhắc lại cho|nhắc lại xem|bạn có biết|bạn có nhớ|cho mình hỏi|bạn thử nhớ lại)")
_CLAUSE_SPLIT = re.compile(r"[,;:]|\s+(?:nhưng|chứ|mà|song)\s+", re.IGNORECASE)
_TRAILING_FILLERS = re.compile(r"(\s+(nhé|nha|nhá|nữa|ạ|đó|thôi|luôn))+$", re.IGNORECASE)


_RECALL_VERB = re.compile(r"^(?:hãy\s+)?(?:nhắc lại|nhắc|tóm tắt|kể lại)\s+(.*)$")
_FIELD_NOUN = re.compile(r"^(tên|style|kiểu|nơi|nghề|đồ uống|món|sở thích|mối quan tâm|thú cưng)")


def _is_recall_request(lowered: str) -> bool:
    """"Nhắc lại style trả lời mình thích", "Tóm tắt ngắn về mình: ..." là yêu cầu, không phải fact.

    Yêu cầu = động từ nhắc/tóm tắt + ("giúp mình"/"cho mình"/"về mình") hoặc danh từ field trong
    3 từ đầu. "Nhắc lại lần cuối cho chắc: tên X" (người dùng tự khẳng định) không bị coi là yêu cầu.
    """

    match = _RECALL_VERB.match(lowered)
    if not match:
        return False
    rest = match.group(1)
    if re.search(r"giúp mình|cho mình|về mình|giúp tôi|cho tôi|về tôi", rest):
        return True
    words = rest.split()
    return any(_FIELD_NOUN.match(" ".join(words[i:])) for i in range(min(3, len(words))))


def is_question(sentence: str) -> bool:
    text = normalize_text(sentence)
    if not text:
        return False
    lowered = text.casefold()
    return (
        text.endswith("?")
        or bool(_QUESTION_WORDS.search(lowered))
        or bool(_REQUEST_START.match(lowered))
        or bool(_REQUEST_ANYWHERE.search(lowered))
        or _is_recall_request(lowered)
    )


def _clauses(sentence: str) -> list[str]:
    return [c.strip() for c in _CLAUSE_SPLIT.split(sentence) if c and c.strip()]


def _clean_value(value: str) -> str:
    value = normalize_text(value).strip(" .,;:!?\"'")
    value = _TRAILING_FILLERS.sub("", value).strip(" .,;:!?\"'")
    return value


# --- tên -------------------------------------------------------------------
_NAME_CUE = re.compile(
    r"(?<!\w)(?:mình tên(?: là)?|tôi tên(?: là)?|em tên(?: là)?|tên (?:mình|tôi|em|của mình|của tôi)(?: là)?|gọi mình là)\s+",
    re.IGNORECASE,
)
_BARE_NAME_CUE = re.compile(r"^tên(?: là)?\s+", re.IGNORECASE)


def _capitalized_run(text: str, limit: int = 4) -> str:
    parts: list[str] = []
    for token in text.split():
        core = token.rstrip(".,;:!?)…\"'")
        if not core or not (core[0].isupper() or core[0].isdigit()):
            break
        parts.append(core)
        if core != token or len(parts) >= limit:
            break
    return " ".join(parts)


def _extract_name(sentence: str) -> str | None:
    found = None
    for match in _NAME_CUE.finditer(sentence):
        name = _capitalized_run(sentence[match.end():])
        if name:
            found = name
    if found:
        return found
    for clause in _clauses(sentence):  # "tên X" chỉ chấp nhận ở đầu mệnh đề (tránh "corgi tên Bơ")
        match = _BARE_NAME_CUE.match(clause)
        if match:
            name = _capitalized_run(clause[match.end():])
            if name:
                found = name
    return found


# --- nơi ở -----------------------------------------------------------------
_LOC_POSITIVE_BEFORE = re.compile(
    r"(?:(?<!\w)ở|sống ở|sống tại|(?<!\w)tại|(?<!\w)sang|chuyển về|chuyển đến|chuyển tới|"
    r"nơi ở(?: hiện tại)?(?: của mình)?(?: vẫn)? là)\s*$",
    re.IGNORECASE,
)
_LOC_NEGATIVE_CLAUSE = (
    "không còn", "không sống", "không ở", "không phải", "lúc đầu", "trước đó", "trước đây", "đã từng",
    "nếu", "đùa", "đi họp", "ra họp", "bay ra", "để họp", "công tác", "du lịch", "đi chơi", "ví dụ",
    "bạn mình", "đồng nghiệp", "gia đình", "bố mình", "mẹ mình", "chỉ là",
)
_LOC_FALLBACK_CUE = re.compile(
    r"(?<!\w)(?:sống ở|sống tại|đang ở|hiện ở|chuyển (?:sang|đến|tới|về) sống(?: ở)?)\s+", re.IGNORECASE
)


def _location_is_current(clause: str, start: int, end: int) -> bool:
    before = clause[:start].casefold()
    after = clause[end:].casefold()
    if before.rstrip().endswith("từ"):
        return False
    if not _LOC_POSITIVE_BEFORE.search(before):
        return False
    return not any(marker in before or marker in after for marker in _LOC_NEGATIVE_CLAUSE)


def _extract_location(sentence: str) -> str | None:
    current = None
    for clause in _clauses(sentence):
        known = find_known_locations(clause)
        normalized = normalize_text(clause)
        if known:
            for name, pos in known:
                if _location_is_current(normalized, pos, pos + len(name)):
                    current = name
            continue
        for match in _LOC_FALLBACK_CUE.finditer(normalized):  # địa danh ngoài danh sách: chữ viết hoa
            place = _capitalized_run(normalized[match.end():], limit=3)
            if place and _location_is_current(normalized, match.end(), match.end() + len(place)):
                current = place
    return current


# --- nghề nghiệp -----------------------------------------------------------
_EN_ROLE = re.compile(
    r"(?<!\w)((?:[A-Za-z0-9][A-Za-z0-9+#./-]*\s){0,2}"
    r"(?:engineer|developer|manager|scientist|analyst|designer|researcher|architect|consultant|tester))(?!\w)",
    re.IGNORECASE,
)
_VI_ROLE = re.compile(
    r"(?<!\w)(kỹ sư(?: phần mềm| dữ liệu| AI)?|lập trình viên|giáo viên|giảng viên|bác sĩ|y tá|kế toán|luật sư|"
    r"nhà thiết kế|nhà nghiên cứu|sinh viên)(?!\w)",
    re.IGNORECASE,
)
_ROLE_NEGATIVE_CLAUSE = (
    "không còn", "không phải", "không làm", "đùa", "đừng", "thông tin cũ", "nghề cũ", "trước đây", "đã từng",
    "nếu", "hay là", "giả sử", "đồng nghiệp", "bạn mình", "sếp", "thay vì", "ví dụ",
)


_ROLE_LEADING_STOP = {"sang", "la", "lam", "cho", "va", "voi", "tu", "o", "thanh", "roi", "nay", "con", "nghe", "van", "dang", "a"}
_ROLE_CUE = re.compile(r"(?<!\w)(là|làm|nghề|nghề nghiệp|sang|thành|vị trí|job)$")


def _extract_profession(sentence: str) -> str | None:
    current = None
    for clause in _clauses(sentence):
        lowered = clause.casefold()
        clause_negative = any(marker in lowered for marker in _ROLE_NEGATIVE_CLAUSE)
        for pattern in (_EN_ROLE, _VI_ROLE):
            for match in pattern.finditer(clause):
                tokens = match.group(1).split()
                skipped = []
                while len(tokens) > 1 and tokens[0].casefold() in _ROLE_LEADING_STOP:
                    skipped.append(tokens.pop(0))
                before = (clause[: match.start()] + " ".join(skipped)).casefold().rstrip()
                if clause_negative or before.endswith("từ"):
                    continue
                if not _ROLE_CUE.search(before):  # "viết cho sinh viên" không phải nghề của user
                    continue
                current = _clean_value(" ".join(tokens))
    return current


# --- sở thích / món / đồ uống / thú cưng / style ------------------------------
_DRINK = re.compile(
    r"đồ uống (?:yêu thích|ưa thích|ruột|quen thuộc)(?: của (?:mình|tôi))?(?: vẫn)?(?: là|:)\s*(.+?)(?=[.;!?]|$)"
    r"|(?:mình|tôi) (?:thích|hay) uống (?:nhất )?(.+?)(?=[.,;!?]|$)",
    re.IGNORECASE,
)
_FOOD = re.compile(
    r"món(?: ăn)? (?:yêu thích|ưa thích|ruột|khoái khẩu|tủ)(?: của (?:mình|tôi))?(?: vẫn)?(?: là|:)\s*(.+?)(?=[.;!?]|$)",
    re.IGNORECASE,
)
_PET = re.compile(
    r"(?<!không )(?<!muốn )(?<!định )(?<!\w)nuôi\s+(?:một\s+|1\s+|hai\s+|2\s+)?(?:bé\s+|con\s+|chú\s+|em\s+)?(.+?)"
    r"(?=[.,;!?]|\s+(?:và|nhưng|để|vì)\s|$)",
    re.IGNORECASE,
)
_LIKE = re.compile(
    r"(?<!\w)(?:mình|tôi)\s+(?:(?:vẫn|cũng|còn|rất|đang|hay|khá|luôn)\s+)*"
    r"(?:thích|quan tâm(?: nhiều)?(?: đến| tới)?|đam mê)\s+(.+?)(?=[.;!?]|$)",
    re.IGNORECASE,
)
_LIKE_CUT = re.compile(r"\s*,?\s*(?:và\s+)?(?:cách|kiểu|style)\b.*$|\s+(?:vì|để|nhưng|hơn là)\s.*$", re.IGNORECASE)
_TECH_CI = re.compile(
    r"(?<!\w)(python|mlops|llm|rag|agent|code|coding|data|backend|frontend|devops|cloud|machine learning|"
    r"deep learning|java|javascript|typescript|rust|golang|sql|kubernetes|docker|benchmark|memory)(?!\w)",
    re.IGNORECASE,
)
_TECH_CS = re.compile(r"(?<!\w)(AI|ML|NLP|API)(?!\w)")

_UNSTABLE_LIKE_START = re.compile(r"^(là|không|chưa|cách|câu trả lời|các câu trả lời|kiểu|style|nhất|hơn)(?!\w)", re.IGNORECASE)
_DEMONSTRATIVE_END = re.compile(r"(?<!\w)(này|đó|kia|thế này|như vậy)$", re.IGNORECASE)


def _is_stable_preference(sentence: str, value: str) -> bool:
    """Lọc sở thích tạm thời / theo ngữ cảnh: "thích tin này", "quan tâm nhất tới...", câu giả định."""

    if _UNSTABLE_LIKE_START.match(value) or _DEMONSTRATIVE_END.search(value):
        return False
    if sentence.casefold().startswith("nếu") or len(value.split()) > 12:
        return False
    return True


_STYLE_TOPIC = re.compile(r"trả lời|giải thích|style|văn phong", re.IGNORECASE)
_STYLE_INTENT = re.compile(r"muốn|hãy|thích|ưu tiên|giữ|nên|cần", re.IGNORECASE)


def _extract_style(sentence: str) -> str | None:
    lowered = sentence.casefold()
    if not (_STYLE_TOPIC.search(lowered) and _STYLE_INTENT.search(lowered)):
        return None
    traits: list[str] = []
    if re.search(r"ngắn|gọn|lan man|súc tích", lowered):
        traits.append("ngắn gọn")
    bullets = re.search(r"(\d+)\s*bullet", lowered)
    if bullets:
        traits.append(f"{bullets.group(1)} bullet")
    elif re.search(r"bullet|gạch đầu dòng", lowered):
        traits.append("dạng bullet")
    if "ví dụ" in lowered:
        if "thực chiến" in lowered:
            traits.append("có ví dụ thực chiến")
        elif "thực tế" in lowered:
            traits.append("có ví dụ thực tế")
        else:
            traits.append("có ví dụ minh họa")
    if re.search(r"rõ ý|rõ ràng", lowered):
        traits.append("rõ ý")
    if "cấu trúc" in lowered:
        traits.append("có cấu trúc")
    if re.search(r"trade-off|đánh đổi", lowered):
        traits.append("nhấn trade-off")
    return ", ".join(traits) or None


def merge_style(old: str | None, new: str | None) -> str:
    """Gộp hai mô tả style (giữ trait cũ, thêm trait mới; số bullet mới thay số cũ)."""

    traits: list[str] = []
    for chunk in (old or "", new or ""):
        for trait in (t.strip() for t in chunk.split(",")):
            if not trait:
                continue
            for slot in ("bullet", "ví dụ"):
                if slot in trait:
                    traits = [t for t in traits if slot not in t]
            if trait not in traits:
                traits.append(trait)
    return ", ".join(traits)


def extract_profile_updates(message: str) -> dict[str, str]:
    """Trích fact ổn định (field theo `ALL_FIELDS`) từ một tin nhắn của user.

    1. Tách câu; bỏ câu hỏi / yêu cầu nhắc lại.
    2. Mỗi câu khẳng định được xét theo từng mệnh đề: dấu hiệu đính chính ("không còn", "từ X sang Y")
       và nhiễu ("chỉ là câu đùa", "nơi đi họp", "nếu") khiến giá trị trong mệnh đề đó bị bỏ qua.
    3. Câu sau ghi đè câu trước trong cùng tin nhắn; style được gộp trait.
    """

    facts: dict[str, str] = {}
    for sentence in split_sentences(message or ""):
        if is_question(sentence):
            continue
        name = _extract_name(sentence)
        if name:
            facts["name"] = name
        location = _extract_location(sentence)
        if location:
            facts["location"] = location
        profession = _extract_profession(sentence)
        if profession:
            facts["profession"] = profession

        drink = _DRINK.search(sentence)
        if drink:
            value = _clean_value(drink.group(1) or drink.group(2) or "")
            if value:
                facts["favorite_drink"] = value
        food = _FOOD.search(sentence)
        if food and _clean_value(food.group(1)):
            facts["favorite_food"] = _clean_value(food.group(1))
        pet = _PET.search(sentence)
        if pet and _clean_value(pet.group(1)):
            facts["pet"] = _clean_value(pet.group(1))

        like = _LIKE.search(sentence)
        if like:
            value = _clean_value(_LIKE_CUT.sub("", like.group(1)))
            if value and _is_stable_preference(sentence, value):
                key = "interests" if (_TECH_CI.search(value) or _TECH_CS.search(value)) else "hobbies"
                facts[key] = value

        style = _extract_style(sentence)
        if style:
            facts["response_style"] = merge_style(facts.get("response_style"), style)
    return facts


# ---------------------------------------------------------------------------
# Compact memory
# ---------------------------------------------------------------------------

SUMMARY_HEADER = "[Tóm tắt hội thoại trước]"
_GIST_WORDS = 12


def _gist(text: str, words: int = _GIST_WORDS) -> str:
    tokens = normalize_text(text).split()
    head = " ".join(tokens[:words])
    return head + ("…" if len(tokens) > words else "")


def _parse_summary(summary: str) -> tuple[dict[str, str], list[str], int]:
    facts: dict[str, str] = {}
    gists: list[str] = []
    compacted = 0
    for line in (summary or "").splitlines():
        line = line.strip()
        if line.startswith("Fact:"):
            for item in line[len("Fact:"):].split(" | "):
                key, sep, value = item.partition("=")
                if sep and key.strip() and value.strip():
                    facts[key.strip()] = value.strip()
        elif line.startswith("Đã nén:"):
            match = re.search(r"\d+", line)
            compacted = int(match.group()) if match else 0
        elif line.startswith("- "):
            gists.append(line[2:])
    return facts, gists, compacted


def summarize_messages(messages: list[dict[str, str]], max_items: int = 6) -> str:
    """Tóm tắt heuristic, có thể tóm tắt chồng lên summary cũ.

    - Message `role == "summary"` là summary trước đó: fact, gist và bộ đếm của nó được kế thừa.
    - Fact ổn định lấy bằng `extract_profile_updates` từ message user (message sau ghi đè message trước,
      nên correction được giữ đúng); message assistant không sinh fact để tránh lặp lại fact cũ.
    - Mỗi message còn lại thành một dòng gist ~12 từ; chỉ giữ `max_items` gist mới nhất, bỏ gist trùng.
    """

    facts: dict[str, str] = {}
    gists: list[str] = []
    compacted = 0
    for message in messages:
        role = message.get("role", "")
        content = message.get("content", "") or ""
        if role == "summary":
            old_facts, old_gists, old_count = _parse_summary(content)
            facts.update(old_facts)
            gists.extend(old_gists)
            compacted += old_count
            continue
        compacted += 1
        if role == "user":
            for key, value in extract_profile_updates(content).items():
                facts[key] = merge_style(facts.get(key), value) if key == "response_style" else value
        gist = f"{role}: {_gist(content)}"
        if gist in gists:
            gists.remove(gist)
        gists.append(gist)

    gists = gists[-max_items:] if max_items > 0 else []
    lines = [SUMMARY_HEADER, f"Đã nén: {compacted} message"]
    if facts:
        ordered = [k for k in ALL_FIELDS if k in facts] + sorted(k for k in facts if k not in ALL_FIELDS)
        lines.append("Fact: " + " | ".join(f"{k}={facts[k]}" for k in ordered))
    if gists:
        lines.append("Ý chính gần nhất:")
        lines.extend(f"- {g}" for g in gists)
    return "\n".join(lines)


@dataclass
class CompactMemoryManager:
    """Compact memory cho thread dài.

    - Mỗi thread có state riêng: `messages` (recent, nguyên văn), `summary`, `compactions`.
    - Sau mỗi `append`, nếu token(summary + messages) > `threshold_tokens` và còn message cũ hơn
      `keep_messages` thì gộp toàn bộ phần cũ vào summary (kế thừa summary trước) và tăng counter.
    - `threshold_tokens` là điều kiện kích hoạt, không phải trần cứng.
    """

    threshold_tokens: int
    keep_messages: int
    state: dict[str, dict[str, object]] = field(default_factory=dict)

    def _thread(self, thread_id: str) -> dict[str, object]:
        if thread_id not in self.state:
            self.state[thread_id] = {"messages": [], "summary": "", "compactions": 0}
        return self.state[thread_id]

    def append(self, thread_id: str, role: str, content: str) -> None:
        thread = self._thread(thread_id)
        messages: list[dict[str, str]] = thread["messages"]  # type: ignore[assignment]
        messages.append({"role": role, "content": content})
        if self.context_tokens(thread_id) > self.threshold_tokens:
            self._compact(thread)

    def _compact(self, thread: dict[str, object]) -> None:
        messages: list[dict[str, str]] = thread["messages"]  # type: ignore[assignment]
        keep = max(0, self.keep_messages)
        if len(messages) <= keep:
            return  # không có phần cũ để nén
        older = messages[: len(messages) - keep]
        recent = messages[len(messages) - keep:]
        previous = str(thread["summary"] or "")
        source = ([{"role": "summary", "content": previous}] if previous else []) + older
        thread["summary"] = summarize_messages(source)
        thread["messages"] = recent
        thread["compactions"] = int(thread["compactions"]) + 1  # type: ignore[arg-type]

    def context(self, thread_id: str) -> dict[str, object]:
        thread = self.state.get(thread_id)
        if thread is None:
            return {"messages": [], "summary": "", "compactions": 0}
        return {
            "messages": [dict(m) for m in thread["messages"]],  # type: ignore[union-attr]
            "summary": str(thread["summary"]),
            "compactions": int(thread["compactions"]),  # type: ignore[arg-type]
        }

    def context_tokens(self, thread_id: str) -> int:
        """Token của summary + recent messages hiện có trong thread (cùng estimator)."""

        thread = self.state.get(thread_id)
        if thread is None:
            return 0
        total = estimate_tokens(str(thread["summary"] or ""))
        for message in thread["messages"]:  # type: ignore[union-attr]
            total += estimate_tokens(message["content"])
        return total

    def compaction_count(self, thread_id: str) -> int:
        thread = self.state.get(thread_id)
        return int(thread["compactions"]) if thread else 0  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Bộ trả lời offline dùng chung (Baseline lấy fact từ RAM của thread, Advanced lấy từ User.md)
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = (
    "Bạn là trợ lý cá nhân. Trả lời ngắn gọn bằng tiếng Việt, chỉ dùng fact hiện hành của người dùng; "
    "nếu chưa biết thì nói chưa biết."
)

# field -> các cụm từ trong câu hỏi cho biết người dùng đang hỏi field đó
_FIELD_QUERY_CUES: dict[str, tuple[str, ...]] = {
    "name": ("tên",),
    "location": ("ở đâu", "nơi ở", "sống", "còn ở", "đang ở", "ở huế", "ở nơi"),
    "profession": ("nghề", "làm gì", "công việc", "làm việc gì"),
    "response_style": ("style", "kiểu trả lời", "trả lời như thế nào", "cách trả lời", "trả lời"),
    "interests": ("quan tâm", "thích gì", "sở thích kỹ thuật"),
    "favorite_drink": ("đồ uống", "uống gì"),
    "favorite_food": ("món ăn", "món gì", "món yêu thích"),
    "pet": ("nuôi", "thú cưng", "con gì"),
}
_OVERVIEW_CUES = ("là ai", "tóm tắt", "mô tả", "giới thiệu về mình")
_OVERVIEW_FIELDS = ("name", "profession", "location", "interests")


def requested_fields(message: str) -> list[str]:
    """Các field mà câu hỏi/yêu cầu nhắc lại đang hỏi tới (theo thứ tự của `ALL_FIELDS`)."""

    question_text = " ".join(s for s in split_sentences(message or "") if is_question(s)).casefold()
    if not question_text:
        return []
    wanted = {f for f, cues in _FIELD_QUERY_CUES.items() if any(c in question_text for c in cues)}
    if any(c in question_text for c in _OVERVIEW_CUES):
        wanted.update(_OVERVIEW_FIELDS)
    return [f for f in ALL_FIELDS if f in wanted]


def answer_from_facts(message: str, facts: dict[str, str]) -> str:
    """Sinh câu trả lời xác định từ fact hiện có.

    - Câu hỏi về field cụ thể: mỗi field một bullet "Nhãn: giá trị" hoặc "chưa biết". Chỉ dùng giá trị
      hiện hành (correction đã ghi đè), không liệt kê giá trị cũ.
    - Câu hỏi không xác định field: trả lời chưa đủ thông tin.
    - Câu khẳng định: xác nhận ngắn.
    """

    fields = requested_fields(message)
    if fields:
        lines = []
        for key in fields:
            label = ALL_FIELDS[key]
            value = facts.get(key)
            lines.append(f"- {label}: {value}" if value else f"- {label}: mình chưa được biết")
        return "\n".join(lines)
    if any(is_question(s) for s in split_sentences(message or "")):
        return "Mình chưa có đủ thông tin để trả lời câu này."
    return "Mình đã ghi nhận."
