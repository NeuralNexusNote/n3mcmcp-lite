"""Text handling, ranking and embeddings (spec §3.2, §3.6, §3.7, §3.9, §3.13).

Imports nothing heavy at module level: the MCP thin client imports this.
"""
import contextlib
import contextvars
import hashlib
import math
import os
import re
import sys
import threading
import time
import unicodedata
from datetime import datetime

# ── encoding safety ──────────────────────────────────────────────────────────

_LONE_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def sanitize_surrogates(text):
    if isinstance(text, str):
        return _LONE_SURROGATE_RE.sub("", text)
    if isinstance(text, list):
        return [sanitize_surrogates(x) for x in text]
    if isinstance(text, dict):
        return {k: sanitize_surrogates(v) for k, v in text.items()}
    return text


_BLANK_LOOKING = frozenset("ᅟᅠㅤﾠ⠀")
_INVISIBLE_CATEGORIES = frozenset(("Cc", "Cf", "Zs", "Zl", "Zp"))


def has_visible_text(text: str) -> bool:
    for ch in text:
        if ch.isspace() or ch in _BLANK_LOOKING:
            continue
        code = ord(ch)
        if 0xFE00 <= code <= 0xFE0F or 0xE0100 <= code <= 0xE01EF:
            continue
        if unicodedata.category(ch) in _INVISIBLE_CATEGORIES:
            continue
        return True
    return False


_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?(?:```|\Z)")
CODE_OMITTED = "[code omitted]"


def purify(text: str) -> str:
    return _CODE_BLOCK_RE.sub(CODE_OMITTED, text)


# ── tokenizing ───────────────────────────────────────────────────────────────

def normalize_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def sha1_hex(text: str) -> str:
    """SHA-1 of the NFKC form: the exact-duplicate guard."""
    return hashlib.sha1(normalize_text(text).encode("utf-8", "replace")).hexdigest()


_CJK_RANGES = [
    (0x0E00, 0x0E7F),    # Thai
    (0x0E80, 0x0EFF),    # Lao
    (0x1000, 0x109F),    # Myanmar
    (0x1780, 0x17FF),    # Khmer
    (0x3000, 0x9FFF),    # CJK punct + Hiragana + Katakana + CJK Unified
    (0xAC00, 0xD7AF),    # Hangul Syllables (Korean)
    (0xF900, 0xFAFF),    # CJK Compatibility Ideographs
    (0x20000, 0x2A6DF),  # CJK Unified Ideographs Ext B
]


def _is_cjk(ch: str) -> bool:
    code = ord(ch)
    return any(low <= code <= high for low, high in _CJK_RANGES)


# The same ranges as _is_cjk, as one character class: a run is found in one regex step
# instead of one range check per character.
_CJK_RUN_RE = re.compile("[" + "".join(f"{re.escape(chr(low))}-{re.escape(chr(high))}"
                                       for low, high in _CJK_RANGES) + "]+")


def _bigrams(run: str) -> str:
    if len(run) == 1:
        return f" {run} "
    return " " + " ".join(run[i:i + 2] for i in range(len(run) - 1)) + " "


def cjk_bigram_expand(text: str) -> str:
    """Runs of CJK characters become overlapping bigrams; other text is kept."""
    return _CJK_RUN_RE.sub(lambda m: _bigrams(m.group()), text)


def fold_diacritics(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")


_CTRL_RE = re.compile(r'[\x00-\x1f\x7f]')
_PUNCT_STRIP_RE = re.compile(
    r'[,.<>{}\[\]"\':;!@#$%^&*()\-+=~|\\/?`'
    r'「」『』【】（）〈〉《》〔〕［］｛｝・、。，．！？；：―─…“”‘’]'
)


def strip_fts_punctuation(text: str) -> str:
    return _PUNCT_STRIP_RE.sub(' ', text)


def prepare_query(text: str) -> str:
    text = normalize_text(text)              # NFKC
    text = _CTRL_RE.sub(' ', text)
    text = strip_fts_punctuation(text)
    tokens = cjk_bigram_expand(text).split()
    # Tokens with no letter or digit (e.g. a lone '_') are not indexed by
    # RediSearch and leave an empty '@content_fts:()' → syntax error.
    return ' '.join(t for t in tokens if any(ch.isalnum() for ch in t))


def drop_lone_cjk_tokens(q: str) -> str:
    # BM25 query only: drop single-character CJK tokens (particles such as
    # は / の / を left over by bigram expansion) when other tokens remain.
    tokens = q.split()
    kept = [t for t in tokens if not (len(t) == 1 and _is_cjk(t))] or tokens
    # Hiragana-only tokens (して / ます / どう) too, when
    # another token remains.
    content = [t for t in kept if not all(
        0x3040 <= ord(c) <= 0x309F or c == 'ー' for c in t)]
    return ' '.join(content or kept)


def fts_text(body: str) -> str:
    """The text that is indexed: the body without [code omitted]."""
    return body.replace(CODE_OMITTED, " ")


def content_ngram(text: str) -> str:
    prepared = prepare_query(text)
    folded = [f for t in prepared.split()
              if not _is_cjk(t[0]) for f in (fold_diacritics(t),) if f and f != t]
    return " ".join([prepared, *folded]) if folded else prepared


# ── chunking ─────────────────────────────────────────────────────────────────

_MIN_CHUNK_CHARS = 20
_SOFT_BREAKS = (
    "\n\n",                      # paragraph break  (highest priority)
    "\n",                        # line break
    ". ", "! ", "? ",            # ASCII sentence ends
    "。", "！", "？", "…",      # CJK / universal sentence ends
    " ", "\t",                   # word boundary    (lowest priority)
)


def chunk_text(text: str, threshold: int, overlap: int) -> list:
    """Sliding windows that cover every character and always move forward."""
    if len(text) <= threshold:
        return [text]
    threshold = max(1, threshold)
    overlap = max(0, overlap)
    spans = []
    start = 0
    length = len(text)
    while start < length:
        end = start + threshold
        if end >= length:
            spans.append((start, length))
            break
        low = max(start + 1, end - overlap)
        cut = None
        for mark in _SOFT_BREAKS:
            found = text.rfind(mark, low, end)
            if found != -1:
                cut = found + len(mark)
                break
        if cut is not None and cut > start:
            spans.append((start, cut))
            start = cut
        else:
            spans.append((start, end))
            start = max(start + 1, end - overlap)
    if len(spans) > 1 and spans[-1][1] - spans[-1][0] < _MIN_CHUNK_CHARS:
        last = spans.pop()
        spans[-1] = (spans[-1][0], last[1])
    return [text[a:b] for a, b in spans]


# ── ranking ──────────────────────────────────────────────────────────────────

def cos_sim_from_distance(distance: float) -> float:
    return max(0.0, min(1.0, 1.0 - float(distance)))


def time_decay(timestamp_epoch, half_life_days: float, now: float = None) -> float:
    try:
        saved = float(timestamp_epoch)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(saved) or saved <= 0:
        return 1.0
    days = max(0.0, ((time.time() if now is None else now) - saved) / 86400.0)
    return 2.0 ** (-days / half_life_days)


def keyword_relevance(bm25: float, max_bm25: float, threshold: float) -> float:
    value = abs(bm25 or 0.0)
    if value == 0.0 or value < threshold:
        return 0.0
    return value / max(1.0, abs(max_bm25))


def b_local(importance) -> float:
    try:
        value = float(importance)
    except (TypeError, ValueError):
        return 1.0
    if math.isnan(value):
        return 1.0
    return max(0.5, min(2.0, value))


def base_score(cos_sim: float, keyword: float) -> float:
    return cos_sim * 0.7 + keyword * 0.3


def final_score(cos_sim, keyword, decay, local, session) -> float:
    return base_score(cos_sim, keyword) * decay * local * session


def _tokens(text: str) -> set:
    return set(prepare_query(text).lower().split())


def lexical_query(query: str):
    """(query tokens, query phrase) for lexical_bonus_from: made once per search."""
    return _tokens(query), normalize_text(query).strip().lower()


def lexical_content(content: str):
    """(content tokens, NFKC lower-cased content) for lexical_bonus_from."""
    return _tokens(content), normalize_text(content).lower()


def lexical_bonus_from(query_tokens: set, phrase: str, content_tokens: set, lowered: str,
                       weight: float, phrase_weight: float) -> float:
    if not query_tokens:
        return 0.0
    coverage = len(query_tokens & content_tokens) / len(query_tokens)
    phrase_bonus = phrase_weight if phrase and phrase in lowered else 0.0
    length_factor = len(lowered) / 50 if len(lowered) < 50 else 1.0
    return (coverage * weight + phrase_bonus) * length_factor


def lexical_bonus(query: str, content: str, weight: float, phrase_weight: float) -> float:
    query_tokens, phrase = lexical_query(query)
    if not query_tokens:
        return 0.0
    content_tokens, lowered = lexical_content(content)
    return lexical_bonus_from(query_tokens, phrase, content_tokens, lowered, weight, phrase_weight)


_ROLE_PREFIX_RE = re.compile(r"^\[(?:user|claude)(?: \d+/\d+)?\] ")
_CJK_TERM_RE = re.compile(r"([぀-ヿ㐀-鿿豈-﫿가-힯]+)")


def strip_role_prefix(text: str) -> str:
    return _ROLE_PREFIX_RE.sub("", text, count=1)


def related_terms(text: str) -> set:
    body = strip_role_prefix(text).replace(CODE_OMITTED, " ").casefold()
    terms = set()
    for word in re.findall(r"\w+", body):
        for index, part in enumerate(_CJK_TERM_RE.split(word)):
            if not part:
                continue
            if index % 2:  # a CJK run
                if len(part) == 1:
                    terms.add(part)
                else:
                    terms.update(part[i:i + 2] for i in range(len(part) - 1))
            elif len(part) >= 2:
                terms.add(part)
    return {t for t in terms if not all(0x3040 <= ord(c) <= 0x309F or c == "ー" for c in t)}


# ── grounding check (spec §3.14 step 5b) ─────────────────────────────────────
#
# A short fact question ("猫の誕生日は？", "What is the IP address of the staging server?")
# names what it asks about. A record that is only about the same topic does not contain
# those words; such a row is shown under the weak matches instead of as an answer.

GROUNDING_MAX_CHARS = 40
GROUNDING_MAX_WORDS = 14
GROUNDING_COS_MARGIN = 0.05

_JA_INTERROGATIVE = re.compile(r"何|なに|なん|誰|だれ|いつ|どこ|いくら|いくつ|どう|どんな|どれ|どの|どちら")
_JA_TOPIC = re.compile(r"(?<=[一-鿿々〆ヶァ-ヺーA-Za-z0-9])(?:とは|って|は)")
_JA_COUNTER = re.compile(r"何\s?([一-鿿々ァ-ヺーA-Za-z]+)")
_JA_RUN = re.compile(r"[一-鿿々〆ヶ]+|[ァ-ヺー]{2,}|[A-Za-z0-9][A-Za-z0-9._+#=/-]*|[가-힯]+")

_JA_SKIP = frozenset(("何", "誰", "方", "事", "物", "時", "人"))

_EN_STOP = frozenset((
    "a", "an", "the", "of", "on", "in", "for", "at", "to", "from", "by", "with", "about", "is", "are", "was",
    "were", "be", "do", "does", "did", "we", "our", "us", "i", "my", "you", "your", "it", "its", "this", "that",
    "these", "those", "and", "or",
))
_EN_NOT_NOUN = frozenset((
    "do", "does", "did", "you", "we", "i", "should", "can", "could", "would", "will", "shall", "if", "about",
    "happens", "happened", "else",
))
_EN_HEAD = re.compile(
    r"^(?:what|which)\s+(?:(?:is|are|was|were)\s+)?(?P<np>.+?)"
    r"(?:\s+(?:do|does|did|is|are|was|were|has|have|can|should|will|would)\s+.*)?$"
    r"|^how\s+(?:many|much)\s+(?P<np2>.+?)(?:\s+(?:do|does|did|is|are|was|were|has|have|can|will)\s+.*)?$",
    re.IGNORECASE)


_JA_HEAD_SPLIT = re.compile(r"[のなをが]")
_EN_PRONOUN = frozenset(("we", "you", "they", "i", "he", "she", "it"))
_EN_AUX = frozenset(("is", "are", "was", "were", "do", "does", "did", "will", "would", "can", "could", "should",
                     "has", "have", "had", "shall", "may", "might", "must"))
_EN_WH = re.compile(r"^(?P<wh>who|whom|where|when|how\s+long|how\s+often|how\s+old)\s+(?P<rest>.+)$",
                    re.IGNORECASE)
_EN_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+#=/-]*")


def _ja_terms(text: str) -> list:
    body = text.rstrip("？?!！。. ")
    question = text.rstrip().endswith(("？", "?", "か"))
    counters = [m.group(1) for m in _JA_COUNTER.finditer(body)] if question else []
    topic = _JA_TOPIC.search(body)
    if topic and (_JA_INTERROGATIVE.search(body, topic.end()) or text.rstrip().endswith(("？", "?"))):
        phrase = body[: topic.start()]
    elif text.rstrip().endswith(("？", "?")) and body.endswith("は") and len(body) > 1:
        # "…のおやつは？": the topic marker follows hiragana, which _JA_TOPIC does not look behind.
        phrase = body[:-1]
    else:
        # A bare noun phrase ("森下さんの電話番号") is left alone: in a hook it is as often a
        # request ("README の修正") as a question.
        phrase = ""
    terms = [t for t in _JA_RUN.findall(_JA_COUNTER.sub(" ", phrase)) if t not in _JA_SKIP]
    tail = re.search(r"[ぁ-ゖ]+$", phrase)
    if tail:
        # A head noun written in hiragana ("好きなおやつ" → "おやつ") is asked about too.
        head = _JA_HEAD_SPLIT.split(tail.group(0))[-1]
        if len(head) >= 2:
            terms.append(head)
    if not terms and not counters:
        return []
    return terms + [c for c in counters if c not in _JA_SKIP]


def _en_wh_terms(rest: str) -> list:
    """Words of "who approved X", "when is X", "how long are X kept", "when will we do X"."""
    words = _EN_WORD.findall(rest)
    if not words:
        return []
    if words[0].lower() in _EN_AUX:
        aux = words[0].lower()
        words = words[1:]
        if words and words[0].lower() in _EN_PRONOUN:
            words = words[2:]  # "when will we upgrade numpy": the subject and its verb are not asked about
        elif aux in ("do", "does", "did") and len(words) >= 2:
            words = words[:-1]  # "how long does the pipeline take": the verb may be worded otherwise
        elif aux in ("is", "are", "was", "were") and len(words) >= 3 and re.search(r"(?:ed|en)$", words[-1]):
            words = words[:-1]  # "where are the backups stored": the participle may be worded otherwise
    return [w for w in words if w.lower() not in _EN_STOP and w.lower() not in _EN_PRONOUN]


def _en_terms(text: str) -> list:
    body = re.sub(r"[?!.]+$", "", text.strip())
    wh = _EN_WH.match(body)
    if wh:
        return _en_wh_terms(wh.group("rest"))
    match = _EN_HEAD.match(body)
    if not match:
        return []
    phrase = match.group("np") or match.group("np2") or ""
    words = _EN_WORD.findall(phrase)
    if not words or words[0].lower() in _EN_NOT_NOUN:
        return []  # "What do you think …", "What should we …": not a question about a stored fact
    return [w for w in words if w.lower() not in _EN_STOP]


def asked_terms(query: str) -> list:
    """The words a short fact question asks about, or [] when it is not one (spec §3.14 step 5b)."""
    text = normalize_text(query or "").strip()
    if not text or "\n" in text or "。" in text.rstrip("。"):
        return []
    if any(_is_cjk(ch) for ch in text):
        return _ja_terms(text) if len(text) <= GROUNDING_MAX_CHARS else []
    if len(text.split()) > GROUNDING_MAX_WORDS or re.search(r"[.!?]\s+\S", text):
        return []  # long or several sentences: a request, not a short fact question
    return _en_terms(text)


# The kind of value a question asks for. A row that has no value of that kind does not answer it.
_NUMERAL = r"(?:[0-9]|[一二三四五六七八九十百千万億]|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|thirty|forty|fifty|hundred|thousand|million|dozen|several|single|both)\b)"
_TIME_UNIT = r"(?:秒|分|時間|日|週|か月|ヶ月|カ月|ケ月|月|年|泊|sec|second|minute|min|hour|hr|day|week|month|year|night)"
_KIND_PATTERNS = {
    "amount": re.compile(_NUMERAL),
    "duration": re.compile(_NUMERAL + r"[\s,.]*" + _TIME_UNIT + r"|forever|永久|無期限|ずっと"),
    "frequency": re.compile(r"毎|ごと|おき|回|\b(?:every|daily|weekly|monthly|yearly|annually|hourly|nightly|once|twice|per|times)\b"
                            r"|" + _NUMERAL + r"[\s,.]*" + _TIME_UNIT),
    "time": re.compile(r"[0-9]\s*(?:時|日|月|年|:|am\b|pm\b|st\b|nd\b|rd\b|th\b)|曜|今日|明日|昨日|明後日|今週|来週|先週|今月|来月|先月|今年|来年|去年|昨年|毎|朝|昼|夜|午前|午後|春|夏|秋|冬|"
                       r"\b(?:today|tomorrow|yesterday|tonight|next|last|monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
                       r"january|february|march|april|may|june|july|august|september|october|november|december|"
                       r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|morning|afternoon|evening|night|noon|midnight|weekend|weekly|daily|monthly|q[1-4])\b"),
}
# "名前" / "name" is answered by a naming phrase ("コロという柴犬", "a dog called Koro").
_NAMING = re.compile(r"という|って名|と呼|名前|名は|名を|\b(?:named|called|name|names)\b")


def asked_kind(query: str):
    """"amount", "duration", "frequency", "time" or None: what kind of value the question asks for."""
    text = normalize_text(query or "").strip().lower()
    if re.search(r"いつまで|何日間|何年間|何か月|何ヶ月|どのくらいの期間|^how\s+long\b", text):
        return "duration"
    if re.search(r"頻度|何回|^how\s+often\b", text):
        return "frequency"
    if re.search(r"いくつ|いくら|^how\s+(?:many|much|old)\b", text):
        return "amount"
    if re.search(r"いつ|何時|何日|何月|何年|^when\b", text):
        return "time"
    return None


def _term_in(term: str, lowered: str) -> bool:
    term = term.lower()
    if term in ("名前", "name", "called", "named"):
        return _NAMING.search(lowered) is not None
    if not term.isascii():
        return term in lowered
    # ASCII words match at a word start ("node" finds "nodes", "ip" does not find "ship");
    # "launching", "approved" and "owns" match by their stem ("launch", "approv", "own").
    stems = [term]
    for suffix in ("ing", "ed", "es", "s"):
        if term.endswith(suffix) and len(term) - len(suffix) >= 3:
            stems.append(term[: -len(suffix)])
            break
    return any(re.search(r"(?<![a-z0-9])" + re.escape(s), lowered) for s in stems)


def _cjk_share(text: str) -> float:
    letters = [ch for ch in text if ch.isalpha()]
    return sum(_is_cjk(ch) for ch in letters) / len(letters) if letters else 0.0


def is_grounded(terms: list, content: str, query: str = "") -> bool:
    """Every asked word appears in the record (NFKC, case-insensitive), and the record holds a
    value of the kind the question asks for (a number for "how many", a time for "when", …).

    Words cannot be compared across languages: an English question against a record
    written mostly in CJK, or a CJK word against a record with no CJK at all, is not
    checked (such a row stays).
    """
    lowered = normalize_text(strip_role_prefix(content)).lower()
    if query and not any(_is_cjk(ch) for ch in query) and _cjk_share(lowered) >= 0.3:
        return True
    has_cjk = any(_is_cjk(ch) for ch in lowered)
    if not all(_term_in(t, lowered) for t in terms if has_cjk or not any(_is_cjk(ch) for ch in t)):
        return False
    kind = asked_kind(query) if query else None
    return kind is None or _KIND_PATTERNS[kind].search(lowered) is not None


# ── time bounds ──────────────────────────────────────────────────────────────

_ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?(Z|[+-]\d{2}(?::?\d{2})?)?)?$"
)


def _parse_bound(value: str, end_of_day: bool) -> float:
    match = _ISO_RE.match(value.strip())
    if not match:
        raise ValueError(value)
    year, month, day, hour, minute, second, fraction, offset = match.groups()
    text = f"{year}-{month}-{day}"
    if hour is None:
        text += "T23:59:59.999999" if end_of_day else "T00:00:00"
    else:
        text += f"T{hour}:{minute}:{second or '00'}"
        if fraction:
            text += "." + fraction[:6].ljust(6, "0")
        if offset:
            if offset == "Z":
                offset = "+00:00"
            digits = offset[1:].replace(":", "").ljust(4, "0")
            text += f"{offset[0]}{digits[:2]}:{digits[2:]}"
    return datetime.fromisoformat(text).timestamp()


def parse_time_bounds(since, until):
    """(since_epoch, until_epoch). Raises ValueError with the text to show."""
    bounds = []
    for name, value, end_of_day in (("since", since, False), ("until", until, True)):
        if value is None or value == "":
            bounds.append(None)
            continue
        try:
            if not isinstance(value, str):
                raise ValueError(value)
            bounds.append(_parse_bound(value, end_of_day))
        except (ValueError, OverflowError, OSError):
            raise ValueError(
                f"Error: {name} must be an ISO 8601 date or datetime, e.g. 2026-11-13 or "
                f"2026-11-13T09:00:00+09:00 (got '{value}')"
            ) from None
    if bounds[0] is not None and bounds[1] is not None and bounds[0] > bounds[1]:
        raise ValueError("Error: since is later than until")
    return bounds[0], bounds[1]


# ── embeddings ───────────────────────────────────────────────────────────────

MODEL_WAIT_SECONDS = 20
MODEL_RETRY_SECONDS = 60

_model = None
_model_name = None
_model_lock = threading.Lock()
_model_error = None
_model_failed_at = 0.0
_loader_thread = None
_loader_guard = threading.Lock()
_no_wait = contextvars.ContextVar("n3mc_no_model_wait", default=False)


@contextlib.contextmanager
def no_model_wait(active: bool = True):
    """Inside this block the model is never waited for (hook requests)."""
    token = _no_wait.set(bool(active))
    try:
        yield
    finally:
        _no_wait.reset(token)


def import_backend() -> bool:
    """Import sentence_transformers, keeping anything it prints off stdout."""
    saved = None
    try:
        sys.stdout.flush()
        saved = os.dup(1)
        os.dup2(2, 1)
    except (OSError, ValueError, AttributeError):
        saved = None
    try:
        import sentence_transformers  # noqa: F401

        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[n3mc-lite] sentence_transformers could not be imported: {exc}", file=sys.stderr)
        return False
    finally:
        if saved is not None:
            try:
                sys.stdout.flush()
            except (OSError, ValueError):
                pass
            os.dup2(saved, 1)
            os.close(saved)


def _construct(name: str):
    from huggingface_hub import constants
    from sentence_transformers import SentenceTransformer

    previous = constants.HF_HUB_OFFLINE
    try:
        constants.HF_HUB_OFFLINE = True
        return SentenceTransformer(name, local_files_only=True)
    except Exception:  # noqa: BLE001 - not cached yet: download below
        pass
    finally:
        constants.HF_HUB_OFFLINE = previous
    return SentenceTransformer(name)


def _load_locked(name: str):
    """Build the model; the caller holds _model_lock."""
    global _model, _model_name, _model_error, _model_failed_at
    if _model is not None and _model_name == name:
        return _model
    if _model_error is not None and time.monotonic() - _model_failed_at < MODEL_RETRY_SECONDS:
        return None
    try:
        _model = _construct(name)
        _model_name = name
        _model_error = None
    except Exception as exc:  # noqa: BLE001
        _model_error = f"{type(exc).__name__}: {exc}"
        _model_failed_at = time.monotonic()
        print(f"[n3mc-lite] the embedding model could not be loaded: {_model_error}", file=sys.stderr)
        return None
    return _model


def load_in_background(name: str) -> None:
    global _loader_thread

    def load():
        with _model_lock:
            _load_locked(name)

    with _loader_guard:
        if _model is not None or (_loader_thread is not None and _loader_thread.is_alive()):
            return
        if _model_error is not None and time.monotonic() - _model_failed_at < MODEL_RETRY_SECONDS:
            return
        _loader_thread = threading.Thread(target=load, name="n3mc-model", daemon=True)
        _loader_thread.start()


def get_model(name: str):
    """The loaded model, or None (still loading, or it failed)."""
    if _model is not None and _model_name == name:
        return _model
    if _no_wait.get():
        load_in_background(name)
        return None
    if not _model_lock.acquire(timeout=MODEL_WAIT_SECONDS):
        return None
    try:
        return _load_locked(name)
    finally:
        _model_lock.release()


def model_status():
    """The last load error, or None."""
    return _model_error


def model_notice(name: str) -> str:
    """Why vectors are not available right now."""
    if _model_error is not None:
        return (
            f"The embedding model ({name}) could not be loaded ({_model_error}), so search is "
            "keyword-only (BM25) and new entries are saved without vectors. The first start downloads "
            "the model (~1.1 GB) from Hugging Face: check the network or proxy, or pre-download it. "
            "The server retries automatically."
        )
    return (
        f"The embedding model ({name}) is still loading (the first start downloads ~1.1 GB), so this "
        "search used keywords only and new entries are saved without vectors. Retry in a minute."
    )


def embed_many(texts: list, kind: str, model_name: str):
    """FLOAT32 little-endian bytes for each text, or None when the model is not ready."""
    model = get_model(model_name)
    if model is None:
        return None
    vectors = model.encode(
        [f"{kind}: {normalize_text(t)}" for t in texts],
        normalize_embeddings=True,
        show_progress_bar=False,
    )
    return [vector.astype("<f4").tobytes() for vector in vectors]


def embed(text: str, kind: str, model_name: str):
    vectors = embed_many([text], kind, model_name)
    return None if vectors is None else vectors[0]


# ── answered exchanges (spec §3.14 step 4b) ─────────────────────────────────
# A reply is cut into parts at runs of 。!！?？, at line breaks and at an ASCII "." followed by white space
# ("1.5" stays whole); a part ends with a question when its last character, after trailing white space,
# closing brackets and quotes, is ? or ？ ("!?" and "?!" count as questions).
_ROLE_PREFIX_RE = re.compile(r"^\[[^\]]*\]\s*")
_PART_SPLIT_RE = re.compile(r"(?<=[。!！?？])(?![。!！?？)）」』】〕\]}\"'”’》〉])|\n|(?<=\.)\s")
_PART_TRAIL = " \t\r\n　)）」』】〕]}\"'”’》〉"


def strip_role(content: str) -> str:
    return _ROLE_PREFIX_RE.sub("", content or "", count=1).strip()


def _ends_with_question(part: str) -> bool:
    s = part.rstrip(_PART_TRAIL)
    if not s:
        return False
    if s[-1] in "?？":
        return True
    return s[-1] in "!！" and len(s) >= 2 and s[-2] in "?？"


def is_question_row(content: str) -> bool:
    """A user message that ends with a question."""
    return (content or "").startswith("[user") and _ends_with_question(strip_role(content))


def reply_tier(reply) -> int:
    """1: a reply whose end is not a question. 2: it ends with a question, but an earlier part does not.
    3: no reply, or every part of it ends with a question (a pure counter-question)."""
    parts = [p.strip() for p in _PART_SPLIT_RE.split(reply or "") if p and p.strip()]
    if not parts:
        return 3
    if not _ends_with_question(parts[-1]):
        return 1
    return 3 if all(_ends_with_question(p) for p in parts) else 2
