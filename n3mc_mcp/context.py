"""The search text, the `# Recalled Memory Context` block and the size limit (spec §3.14, §3.17, §12.7)."""
from datetime import datetime

from . import processor

TITLE = "# Recalled Memory Context"
SOURCE = "Source: N3MC Lite (7-day working memory)"
NOTICE_PREFIX = "> ⚠️ N3MC notice: "
VERSION_LINE = "_If several versions of the same content appear, the one with the newest `saved` time is the current one._"
WEAK_HEADING = "#### Possibly related (weak matches — may be unrelated)"
EMPTY = "_No memories found._"
CUT_LINE = "_(cut here to keep this block within the context limit.)_"
SEPARATOR = "\n\n---\n\n"
EMPTY_BLOCK = f"{TITLE}\n{SOURCE}\n\n{EMPTY}\n"


def context_size(text: str) -> int:
    """UTF-16 code units, with every newline counted twice."""
    return len(text.encode("utf-16-le", "replace")) // 2 + text.count("\n")


def fits(text: str, max_chars: int) -> bool:
    return context_size(text) + 2 <= max_chars


def head_for(query: str) -> str:
    shown = query.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    return f"{TITLE}\n{SOURCE}\nSearch query: {shown}\n\n"


def fmt_saved(row: dict) -> str:
    try:
        local = datetime.fromtimestamp(float(row["timestamp_epoch"])).astimezone()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return "unknown"
    return f"{local:%Y-%m-%d %H:%M} (UTC{local:%z})"


def header(row: dict) -> str:
    tag = f"[doc×{row.get('chunk_count', 0)}] " if row.get("_doc") else ""
    turn = f" turn={row['turn_id']}" if row.get("turn_id") else ""
    return f"### {tag}[{row['id']}]{turn} score={row.get('score', 0.0):.3f} saved={fmt_saved(row)}"


def render_row(row: dict) -> str:
    return f"{header(row)}\n{processor.purify(row['content'])}"


def render_excerpt(row: dict) -> str:
    how = (f"recall_thread / --recall-thread {row['turn_id']}" if row.get("turn_id")
           else "the CLI --search with the same keywords (not limited)")
    lines = [header(row), (
        f"_(Excerpt of this {len(row['content']):,}-character document: the part(s) that matched this "
        "search, best first. The rest is left out to keep this block within the context limit. "
        f"Full text: {how}.)_"
    )]
    seen = []
    for chunk in row.get("_hit_texts", []):
        text = processor.purify(processor.strip_role_prefix(chunk))
        if text not in seen:
            seen.append(text)
            lines.append(f"[…] {text} […]")
    return "\n".join(lines)


def _body(notices, normal_texts, weak_texts, omitted: int) -> str:
    parts = [NOTICE_PREFIX + message for message in notices]
    if normal_texts:
        parts.append(VERSION_LINE)
        parts.append(SEPARATOR.join(normal_texts))
        if omitted:
            parts.append(f"_({omitted} lower-ranked match(es) omitted to keep this block within the context limit.)_")
    else:
        parts.append(EMPTY)
    if weak_texts:
        parts.append(WEAK_HEADING)
        parts.append(SEPARATOR.join(weak_texts))
    return "\n\n".join(parts)


def render_search(notices: list, normal: list, weak: list, head: str = "", tail: str = "",
                  max_chars: int = None) -> str:
    normal_texts = [render_row(r) for r in normal]
    weak_texts = [render_row(r) for r in weak]

    def build(texts, weaks, omitted):
        return head + _body(notices, texts, weaks, omitted) + tail

    output = build(normal_texts, weak_texts, 0)
    if max_chars is None or fits(output, max_chars):
        return output

    def trim(texts, weaks):
        """Drop the lowest-ranked normal rows while more than three remain."""
        kept = list(texts)
        out = build(kept, weaks, 0)
        while not fits(out, max_chars) and len(kept) > 3:
            kept.pop()
            out = build(kept, weaks, len(texts) - len(kept))
        return kept, out

    _, output = trim(normal_texts, weak_texts)
    if fits(output, max_chars):
        return output

    def shorten(rows, texts):
        out = []
        for row, text in zip(rows, texts):
            if row.get("_doc") and row.get("_hit_texts"):
                excerpt = render_excerpt(row)
                if context_size(excerpt) < context_size(text):
                    text = excerpt
            out.append(text)
        return out

    normal_texts, weak_texts = shorten(normal, normal_texts), shorten(weak, weak_texts)
    output = build(normal_texts, weak_texts, 0)
    if fits(output, max_chars):
        return output
    _, output = trim(normal_texts, weak_texts)
    if fits(output, max_chars):
        return output

    text = (output[: len(output) - len(tail)] if tail else output).rstrip()
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if fits(text[:middle] + "\n\n" + CUT_LINE + tail, max_chars):
            low = middle
        else:
            high = middle - 1
    return text[:low] + "\n\n" + CUT_LINE + tail
