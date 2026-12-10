"""The data folder (~/.n3mc-workingmemory) and its files (spec §7).

Every path is a function that reads N3MC_DATA_DIR when it is called, so no
module keeps a stale copy. This module must stay light: the hook entries and
the MCP thin client import it.
"""
import json
import os
import re
import threading
from datetime import datetime, timezone

DEFAULT_DIR_NAME = ".n3mc-workingmemory"
_AUDIT_LOCK = threading.Lock()


def default_data_dir() -> str:
    return os.path.join(os.path.expanduser("~"), DEFAULT_DIR_NAME)


def data_dir() -> str:
    override = os.environ.get("N3MC_DATA_DIR")
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.abspath(default_data_dir())


def ensure_data_dir() -> str:
    folder = data_dir()
    os.makedirs(folder, exist_ok=True)
    return folder


def same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _file(name: str) -> str:
    return os.path.join(data_dir(), name)


def config_path() -> str:
    return _file("config.json")


def pid_path() -> str:
    return _file("n3mc-lite.pid")


def server_log_path() -> str:
    return _file("server.log")


def start_failed_path() -> str:
    return _file("server_start_failed")


def notices_path() -> str:
    return _file("notices.json")


def audit_log_path() -> str:
    return _file("audit.log")


def turn_id_path(session_id) -> str:
    if not session_id:
        return _file("turn_id.txt")
    safe = re.sub(r"[^a-zA-Z0-9_-]", "_", str(session_id))[:64]
    return _file(f"turn_id_{safe}.txt")


def legacy_config_path() -> str:
    """The platformdirs location used by 1.6.x and earlier (migrated once)."""
    from platformdirs import user_data_dir

    return os.path.join(user_data_dir("n3mc-workingmemory"), "config.json")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def audit_append(record: dict) -> None:
    """Append one JSON line to audit.log. Never raises: a hook must not stop."""
    try:
        ensure_data_dir()
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with _AUDIT_LOCK, open(audit_log_path(), "a", encoding="utf-8", errors="replace") as f:
            f.write(line)
    except Exception as exc:  # noqa: BLE001
        import sys

        print(f"[n3mc-lite] could not write audit.log: {exc}", file=sys.stderr)


def python_cmd():
    """The command that starts a child Python: [sys.executable], plus -P on Python 3.11 and later so
    that the child does not put the current folder on sys.path (see the safe-path block at the top of
    the entry modules). -P is left out when this package itself lives in the current folder (a source
    checkout run in place), because the child could then not find the package."""
    import sys
    cmd = [sys.executable]
    try:
        cwd = os.path.normcase(os.path.abspath(os.getcwd()))
        pkg_parent = os.path.normcase(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if sys.version_info >= (3, 11) and pkg_parent != cwd:
            cmd.append("-P")
    except Exception:  # noqa: BLE001
        pass
    return cmd
