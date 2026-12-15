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


def strip_group_other(path: str) -> None:
    """POSIX: take the group and other bits off ``path`` (an earlier version may have made it 0664 / 0775).
    A failing chmod is ignored."""
    if os.name == "nt":
        return
    try:
        mode = os.stat(path).st_mode & 0o777
        if mode & 0o077:
            os.chmod(path, mode & 0o700)
    except OSError:
        pass


def ensure_data_dir() -> str:
    """The data folder, created 0700 and kept 0700: it holds audit.log (spec 7)."""
    folder = data_dir()
    os.makedirs(folder, mode=0o700, exist_ok=True)
    strip_group_other(folder)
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
        log = audit_log_path()
        with _AUDIT_LOCK:
            # only the user can read audit.log: created 0600; a log an earlier version made loses group/other bits
            fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8", errors="replace") as f:
                f.write(line)
        strip_group_other(log)
        strip_group_other(log + ".1")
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
