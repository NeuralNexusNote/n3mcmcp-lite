"""The tool handlers, reminders, search text and notices (spec §4.3, §5 (2)–(4)).

The handlers run inside the resident server. The thin client and the CLI also
use the "server not available" answers here, so this module must not import
redis or database at module level.
"""
import json
import os
import sys

from . import context, processor
from . import config

_NUDGE_AFTER_SEARCH = (
    "\n\n---\n_Reminder: before closing this turn, call `save_memory` "
    "to persist the user's intent (paraphrased) and any substantive "
    "output you generate. If a persistent N3MC memory (`n3mc-pro`, "
    "`n3mc-pg` or `n3mc-longtermmemory`) is also connected, route "
    "long-lived artifacts there; this server is for "
    "transient task scratch (7-day TTL). Do not skip the save just "
    "because no memory hit was returned above._"
)
_NUDGE_AFTER_SAVE = (
    "\n\n---\n_Reminder: if this turn produced multiple distinct facts or a "
    "long verbatim artifact, make sure each was saved — one "
    "`save_memory` call per fact, or one full-text call for verbatim "
    "long content (>400 chars). Exact duplicates are auto-rejected, so "
    "err on the side of saving._"
)
_NUDGE_GENERIC = (
    "\n\n---\n_Reminder: before closing this turn, call `save_memory` "
    "to persist the user's intent (paraphrased) and any substantive "
    "output you produced. Lite entries expire 7 days after save, so "
    "saving more is safer than saving less._"
)

SERVER_UNAVAILABLE = "The N3MC Lite memory server is not available"
UNREACHABLE_PREFIX = "Error: memory backend unreachable. "
_TEXT_TOOLS = ("search_memory", "list_memories", "recall_thread")


def _json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)


def unknown_tool_text(name: str) -> str:
    return f"Error: unknown tool '{name}'"


def _reminder(name: str, text: str) -> str:
    """Which reminder follows a result: errors always get the generic one."""
    if text.startswith("Error:") or '"status": "error"' in text[:60]:
        return _NUDGE_GENERIC
    if name == "search_memory":
        return _NUDGE_AFTER_SEARCH
    if name == "save_memory":
        return _NUDGE_AFTER_SAVE
    return _NUDGE_GENERIC


def server_notices(cfg: dict, model_message: str = None) -> list:
    from . import cli

    notices = config.take_notices(cfg) + cli.take_due_notices()
    if model_message:
        notices.append(model_message)
    return notices


def search_text(cfg, db, query, limit=None, session_id=None, since=None, until=None,
                head="", tail="", max_chars=None) -> str:
    normal, weak, message = db.search(query, limit=limit, session_id=session_id, since=since, until=until)
    return context.render_search(server_notices(cfg, message), normal, weak,
                                 head=head, tail=tail, max_chars=max_chars)


def _integer(args: dict, name: str, default):
    value = args.get(name)
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be an integer (got {value})") from None


class ToolRunner:
    def __init__(self, cfg: dict, db):
        self.cfg = cfg
        self.db = db

    def call(self, name: str, args, nudge: bool = True) -> str:
        from .database import CONNECTION_ERRORS

        args = args if isinstance(args, dict) else {}
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return unknown_tool_text(name) + (_NUDGE_GENERIC if nudge else "")
        try:
            status = self.db.ensure_connected()
            if status != "ok":
                text = self._backend_error(name, self.db.hint(status))
            elif name == "search_memory":
                return self._tool_search_memory(args, nudge)
            else:
                text = handler(args)
        except CONNECTION_ERRORS:
            self.db.mark_disconnected()
            text = self._backend_error(name, self.db.hint())
        except Exception as exc:  # noqa: BLE001
            print(f"[n3mc-lite] {name} failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            text = f"Error: {exc}"
        return text + (_reminder(name, text) if nudge else "")

    @staticmethod
    def _backend_error(name: str, hint: str) -> str:
        if name in _TEXT_TOOLS:
            return UNREACHABLE_PREFIX + hint
        if name == "save_memory":
            return _json({"status": "error", "saved": False, "reason": hint})
        if name == "repair_memory":
            return _json({"status": "error", "message": hint})
        return _json({"status": "error", "reason": hint})

    def _tool_search_memory(self, args: dict, nudge: bool = True) -> str:
        def failed(text):
            return text + (_NUDGE_GENERIC if nudge else "")

        query = args.get("query")
        if query is not None and not isinstance(query, str):
            return failed(f"Error: query must be a string (got {type(query).__name__})")
        session = args.get("session_id")
        if session is not None and not isinstance(session, str):
            return failed(f"Error: session_id must be a string (got {type(session).__name__})")
        try:
            since, until = processor.parse_time_bounds(args.get("since"), args.get("until"))
        except ValueError as exc:
            return failed(str(exc))
        try:
            limit = _integer(args, "limit", None)
        except ValueError as exc:
            return failed(f"Error: {exc}")
        return search_text(self.cfg, self.db, query or "", limit=limit, session_id=session,
                           since=since, until=until, tail=_NUDGE_AFTER_SEARCH if nudge else "",
                           max_chars=self.cfg["context_max_chars"])

    def _tool_save_memory(self, args: dict) -> str:
        result = self.db.save_memory(
            args.get("content"), agent_name=args.get("agent_name"), owner_id=args.get("owner_id"),
            importance=args.get("importance"), session_id=args.get("session_id"), turn_id=args.get("turn_id"))
        return _json(with_config_warning(self.cfg, result))

    def _tool_list_memories(self, args: dict) -> str:
        limit = _integer(args, "limit", 20)
        limit = 20 if limit == 0 else max(1, limit)
        rows = self.db.list_memories(limit)
        if not rows:
            return "_No memories stored._"
        blocks = []
        for row in rows:
            body = processor.purify(row["content"])
            if row.get("_doc") and len(body) > 200:
                body = body[:200] + "…"
            tag = f"{row['tag']} " if row["tag"] else ""
            blocks.append(f"**{tag}[{row['id']}]** {row['timestamp'][:19]}\n{body}")
        return context.SEPARATOR.join(blocks)

    def _tool_recall_thread(self, args: dict) -> str:
        turn_id = args.get("turn_id")
        if not isinstance(turn_id, str) or not turn_id:
            return _json({"status": "error", "reason": "turn_id required"})
        session = args.get("session_id")
        session = session if isinstance(session, str) and session.strip() else None
        before = max(0, min(20, _integer(args, "before", 2)))
        after = max(0, min(20, _integer(args, "after", 2)))
        status, rows = self.db.recall_thread(turn_id, before, after, session)
        if status == "not_found":
            return _json({"status": "not_found", "turn_id": turn_id})
        if status == "ambiguous":
            return _json({
                "status": "ambiguous", "turn_id": turn_id, "session_ids": rows,
                "reason": "this turn_id is in several sessions; call recall_thread again with one of "
                          "session_ids as session_id",
            })
        blocks = []
        for row in rows:
            mark = "▶ " if row["target"] else "  "
            tag = f"{row['tag']} " if row["tag"] else ""
            blocks.append(f"{mark}**{tag}[{row['id']}]** {row['timestamp'][:19]}\n{processor.purify(row['content'])}")
        return context.SEPARATOR.join(blocks)

    def _tool_delete_memory(self, args: dict) -> str:
        memory_id = args.get("id")
        if not isinstance(memory_id, str) or not memory_id.strip():
            return _json({"status": "error", "reason": "id required"})
        return _json(self.db.delete_memory(processor.sanitize_surrogates(memory_id.strip())))

    def _tool_delete_memories_by_session(self, args: dict) -> str:
        session = args.get("session_id")
        if not isinstance(session, str) or not session.strip():
            return _json({"status": "error", "reason": "session_id required"})
        return _json(self.db.delete_by_session(processor.sanitize_surrogates(session)))

    def _tool_repair_memory(self, args: dict) -> str:
        return _json(self.db.repair())


def with_config_warning(cfg: dict, result: dict) -> dict:
    """While config.json is unreadable, say that saved entries use a temporary owner."""
    if not cfg.get("_unreadable") or not result.get("saved"):
        return result
    detail = ("config.json could not be read, so this entry was saved under a temporary owner_id and will "
              f"not be visible after the server restarts. Fix {cfg.get('_path')} and restart the MCP client.")
    if result.get("warning"):
        result["warning"] = f"{result['warning']}; config_unreadable"
        result["detail"] = f"{result['detail']} {detail}"
    else:
        result["warning"], result["detail"] = "config_unreadable", detail
    return result


# ── without the resident server ──────────────────────────────────────────────

class BackendUnreachable(Exception):
    """Redis cannot be used from this process; the message is the recovery hint."""


def direct_save(cfg: dict, content, **fields) -> dict:
    """Save from this process, without vectors (spec §3.16)."""
    from .database import CONNECTION_ERRORS, Database

    db = Database(cfg, default_session=os.environ.get("N3MC_SESSION_ID") or None)
    try:
        status = db.ensure_connected(ephemeral=False)
        if status != "ok":
            raise BackendUnreachable(db.hint(status))
        return db.save_memory(content, embed=False, **fields)
    except CONNECTION_ERRORS:
        raise BackendUnreachable(db.hint()) from None
    finally:
        if db.client is not None:
            db.client.close()


def unavailable_result(cfg: dict, name: str, args: dict, reason: str, sent: bool, nudge: bool) -> str:
    """The answer to a tool call when the resident server cannot be used (spec §4.6)."""
    reminder = _NUDGE_GENERIC
    if name == "save_memory":
        text, saved = _direct_tool_save(cfg, args, reason)
        if saved:
            reminder = _NUDGE_AFTER_SAVE
    elif name in _TEXT_TOOLS:
        text = (f"{UNREACHABLE_PREFIX}{SERVER_UNAVAILABLE} ({reason}). It is started automatically; "
                "retry in a minute.")
    elif name == "repair_memory":
        text = _json({"status": "error", "message": f"{SERVER_UNAVAILABLE} ({reason}). Retry in a minute."})
    elif sent:
        text = _json({"status": "unknown", "reason": (
            f"The request reached the N3MC Lite memory server but no answer came back ({reason}). The delete "
            "may have completed; check with list_memories or search_memory before deleting again.")})
    else:
        text = _json({"status": "error",
                      "reason": f"{SERVER_UNAVAILABLE} ({reason}). Nothing was deleted; retry in a minute."})
    return text + (reminder if nudge else "")


def _direct_tool_save(cfg: dict, args: dict, reason: str):
    try:
        from .database import validate_save_args

        _, problem = validate_save_args(cfg, args.get("owner_id"), args.get("importance"))
        if problem:
            return _json(problem), False
        result = direct_save(
            cfg, args.get("content"), agent_name=args.get("agent_name"), owner_id=args.get("owner_id"),
            importance=args.get("importance"), session_id=args.get("session_id"), turn_id=args.get("turn_id"))
    except BackendUnreachable as exc:
        return _json({"status": "error", "saved": False, "reason": str(exc)}), False
    except Exception as exc:  # noqa: BLE001
        return f"Error: {exc}", False
    if result.get("saved"):
        result["warning"] = "embedding_unavailable"
        result["detail"] = (
            f"{SERVER_UNAVAILABLE.replace('is not', 'was not')} ({reason}), so this entry was saved without a "
            "vector. It is found by keywords now and gets its vector from repair_memory once the server runs.")
        result = with_config_warning(cfg, result)
    return _json(result), result.get("status") != "error"
