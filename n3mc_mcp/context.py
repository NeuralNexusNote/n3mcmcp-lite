"""The search result text, the `# Recalled Memory Context` block, and its size limit (spec §3.14, §3.17, §12.7)."""
import re
from datetime import datetime, timezone

from .processor import purify

TITLE = "# Recalled Memory Context"
SOURCE_LINE = "Source: N3MC Lite (7-day working memory)"
NO_MEMORIES = "_No memories found._"
VERSION_LINE = ("_If several versions of the same content appear, the one with the newest `saved` time is "
                "the current one._")
WEAK_HEADING = "#### Possibly related (weak matches — may be unrelated)"
NO_EVIDENCE_NOTE = ("_(No stored record answers this question; the rows below are only related. Do not take a "
                    "date, number or decision from them as the answer.)_")
CUT_LINE = "_(cut here to keep this block within the context limit.)_"
HIT_SEP = "\n\n---\n\n"
NOTICE_PREFIX = "> ⚠️ N3MC notice: "
EXCERPT_GAP = "[…]"
_CHUNK_LABEL = re.compile(r"^\[(?:user|claude)(?: \d+/\d+)?\] ")


def omitted_line(n: int) -> str:
    return f"_({n} lower-ranked match(es) omitted to keep this block within the context limit.)_"


def context_size(text: str) -> int:
    """UTF-16 code units, plus one more for every line feed (§3.17)."""
    units = sum(2 if ord(c) > 0xFFFF else 1 for c in text)
    return units + text.count("\n")


def fits(text: str, max_chars) -> bool:
    return max_chars is None or context_size(text) + 2 <= max_chars


def fmt_saved(ts) -> str:
    """The stored UTC time in the server's local time, with its offset: 2026-11-13 10:34 (UTC+0900)."""
    try:
        s = str(ts)
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        local = dt.astimezone()
        return local.strftime("%Y-%m-%d %H:%M") + " (UTC" + local.strftime("%z") + ")"
    except Exception:  # noqa: BLE001
        return str(ts)


def excerpt_note(row: dict) -> str:
    n = len(purify(row.get("content", "")))
    how = (f"recall_thread / --recall-thread {row['turn_id']}" if row.get("turn_id")
           else "the CLI --search with the same keywords (not limited)")
    return (f"_(Excerpt of this {n:,}-character document: the part(s) that matched this search, best first. "
            f"The rest is left out to keep this block within the context limit. Full text: {how}.)_")


def _excerpt_texts(row: dict) -> list:
    """The matched chunks of a parent row (best first), without the role label the save put on each
    chunk: the label is not part of the saved text."""
    out = []
    for t in row.get("_evidence") or row.get("_rerank_texts") or []:
        t = _CHUNK_LABEL.sub("", purify(t), count=1).strip()
        if t and t not in out:
            out.append(t)
    return out


def render_hit(row: dict, excerpt: bool = False) -> str:
    tag = f"[doc×{row.get('chunk_count', 0)}] " if row.get("_doc") else ""
    turn = f" turn={row['turn_id']}" if row.get("turn_id") else ""
    head = f"### {tag}[{row['id']}]{turn} score={float(row.get('score', 0.0)):.3f} saved={fmt_saved(row.get('timestamp'))}"
    if excerpt and row.get("_doc"):
        parts = _excerpt_texts(row)
        if parts:
            body = "\n".join(f"{EXCERPT_GAP} {p} {EXCERPT_GAP}" for p in parts)
            return head + "\n" + excerpt_note(row) + "\n" + body
    return head + "\n" + purify(row.get("content", ""))


def _shorter(full: list, rows: list) -> list:
    """Each hit as an excerpt where that is shorter than its full text (§3.17 step 2)."""
    out = []
    for text, row in zip(full, rows):
        ex = render_hit(row, excerpt=True)
        out.append(ex if context_size(ex) < context_size(text) else text)
    return out


def notice_lines(notices) -> list:
    return [NOTICE_PREFIX + n for n in notices or []]


def _assemble(head, notices, normal, omitted, weak, tail, no_evidence=False):
    parts = list(notice_lines(notices))
    if normal:
        parts.append(VERSION_LINE)
        parts.append(HIT_SEP.join(normal))
        if omitted:
            parts.append(omitted_line(omitted))
    else:
        parts.append(NO_MEMORIES)
        if no_evidence:
            parts.append(NO_EVIDENCE_NOTE)
    if weak:
        parts.append(WEAK_HEADING + "\n\n" + HIT_SEP.join(weak))
    return head + "\n\n".join(parts) + tail


def render_search(normal_rows, weak_rows, notices=(), head="", tail="", max_chars=None) -> str:
    """The search text of §3.14 (with head and tail), shrunk to max_chars as §3.17 says."""
    normal = [render_hit(r) for r in normal_rows]
    weak = [render_hit(r) for r in weak_rows]
    ne = not normal_rows and any(r.get("_no_evidence") for r in weak_rows)
    out = _assemble(head, notices, normal, 0, weak, tail, ne)
    if fits(out, max_chars):
        return out
    kept = list(normal)
    omitted = 0
    while len(kept) > 3:
        kept.pop()
        omitted += 1
        out = _assemble(head, notices, kept, omitted, weak, tail, ne)
        if fits(out, max_chars):
            return out
    # step 2: long parent documents as excerpts of their matched chunks, with every row back
    normal = _shorter(normal, normal_rows)
    weak = _shorter(weak, weak_rows)
    kept = list(normal)
    omitted = 0
    out = _assemble(head, notices, kept, omitted, weak, tail, ne)
    if fits(out, max_chars):
        return out
    while len(kept) > 3:
        kept.pop()
        omitted += 1
        out = _assemble(head, notices, kept, omitted, weak, tail, ne)
        if fits(out, max_chars):
            return out
    body = _assemble(head, notices, kept, omitted, weak, "", ne).rstrip()
    suffix = "\n\n" + CUT_LINE + tail
    lo, hi = 0, len(body)
    best = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        if fits(body[:mid].rstrip() + suffix, max_chars):
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return body[:best].rstrip() + suffix


def hook_head(query: str, max_query_chars: int = 2000) -> str:
    q = (query or "")[:max_query_chars].replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return f"{TITLE}\n{SOURCE_LINE}\nSearch query: {q}\n\n"


def empty_block() -> str:
    return f"{TITLE}\n{SOURCE_LINE}\n\n{NO_MEMORIES}"


def degraded_block(reason: str, notices=()) -> str:
    """The fallback output of §12.7 (not limited)."""
    parts = [f"{TITLE}\n{SOURCE_LINE}"]
    parts.extend(notice_lines(notices))
    parts.append(f"_(memory search unavailable: {reason})_")
    return "\n\n".join(parts)
