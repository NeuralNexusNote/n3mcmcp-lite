"""CLI `n3mc-lite`, the hook steps, and management of the resident server (spec §3.15, §12, §13)."""
import os as _os
import sys as _sys

if __name__ == "__main__":
    # Safe import path. Started as `python -m <package>.<module>`, Python has put the current folder
    # first on sys.path, so a file there named like a module imported below would run inside this
    # program. Drop that entry, unless this package itself lives in the current folder (a source
    # checkout run in place). Nothing else may be imported before this block.
    try:
        _cwd = _os.path.normcase(_os.path.abspath(_os.getcwd()))
        _pkg_parent = _os.path.normcase(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
        if _sys.path and _os.path.normcase(_os.path.abspath(_sys.path[0])) == _cwd and _pkg_parent != _cwd:
            del _sys.path[0]
    except Exception:  # noqa: BLE001
        pass

import sys

for _stream_name in ("stdin", "stdout", "stderr"):
    _stream = getattr(sys, _stream_name, None)
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8")
        except Exception:
            pass

import argparse
import hashlib
import json
import os
import pathlib
import re
import shlex
import shutil
import socket
import subprocess
import sysconfig
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime

from n3mc_mcp import __version__, config, context, paths, processor, tools

PKG_DIR = os.path.normcase(os.path.abspath(os.path.dirname(__file__)))
VERSIONED_FILES = ("app.py", "tools.py", "tooldefs.py", "instructions.py", "context.py", "database.py",
                   "processor.py", "config.py", "paths.py", "cli.py")
STARTING_REASON = "the memory server is still starting (the first start downloads the embedding model, ~1.1 GB)"
OLD_SERVER_REASON = "an old N3MC Lite memory server could not be stopped"
SERVER_LOG_LIMIT = 1024 * 1024
START_COOLDOWN = 300
START_WAIT = 60
AUDIT_ROTATE_BYTES = 50 * 1024 * 1024
AUDIT_TAIL_BYTES = 2 * 1024 * 1024
TRANSCRIPT_TAIL_BYTES = 5 * 1024 * 1024
STOP_EARLY_SECONDS = 5
STOP_LATE_SECONDS = 60
SYSTEM_PROMPT_PREFIXES = ("<task-notification>", "<agent-message from=", "<system-reminder>")

_popen = subprocess.Popen  # tests replace this: no test may start a real server by accident
_SERVER_REASON = STARTING_REASON
_FOREIGN_SERVER_ROOT = None
_NOTICE_FILE_LOCK = threading.Lock()


def _err(message: str) -> None:
    print(f"[n3mc-lite] {message}", file=sys.stderr)


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


# ── notices.json ─────────────────────────────────────────────────────────────

def _read_notices() -> dict:
    try:
        data = json.loads(config.read_bytes(paths.notices_path()).decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_notices(data: dict) -> None:
    try:
        paths.ensure_data_dir()
        config.replace_file(paths.notices_path(), json.dumps(data, ensure_ascii=False).encode("utf-8", "replace"))
    except OSError as exc:
        _err(f"could not write notices.json: {exc}")


def _notify(key: str, message: str) -> None:
    _err(message)
    with _NOTICE_FILE_LOCK:
        data = _read_notices()
        entry = data.get(key)
        if isinstance(entry, dict) and entry.get("message") == message:
            return
        paths.audit_append({"ts": paths.utc_now_iso(), "hook": "notice", "key": key, "message": message})
        data[key] = {"message": message, "last_shown": None}
        _write_notices(data)


def _clear_notice(*keys: str) -> None:
    with _NOTICE_FILE_LOCK:
        data = _read_notices()
        found = [key for key in keys if key in data]
        if found:
            for key in found:
                del data[key]
            _write_notices(data)


def take_due_notices() -> list:
    """Messages not shown in the last day; marks them as shown."""
    with _NOTICE_FILE_LOCK:
        data = _read_notices()
        now = time.time()
        due = []
        for entry in data.values():
            if not isinstance(entry, dict) or not isinstance(entry.get("message"), str):
                continue
            last = entry.get("last_shown")
            if isinstance(last, bool) or not isinstance(last, (int, float)) or now - last >= 86400:
                entry["last_shown"] = now
                due.append(entry["message"])
        if due:
            _write_notices(data)
    return due


# ── HTTP ─────────────────────────────────────────────────────────────────────

def _request(method: str, port: int, path: str, body=None, timeout: float = 5):
    """(status, parsed body). Never goes through a proxy."""
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method,
        headers={"Content-Type": "application/json", "Host": f"127.0.0.1:{port}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    try:
        parsed = json.loads(raw or b"{}")
    except ValueError:
        parsed = {}
    return status, parsed


def _get(port: int, path: str, timeout: float = 5):
    return _request("GET", port, path, timeout=timeout)


def _post(port: int, path: str, body: dict, timeout: float = 30):
    return _request("POST", port, path, body=body, timeout=timeout)


def _port_open(port: int) -> bool:
    # A closed port takes about 2 s to refuse on Windows; a listening one answers at once.
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def _health(port: int):
    """The /health answer, {} for another program, None for no server."""
    if not _port_open(port):
        return None
    try:
        status, data = _get(port, "/health", 5)
    except Exception:  # noqa: BLE001
        return None
    return data if status == 200 and isinstance(data, dict) else {}


def _wait_port_free(port: int, seconds: float = 15) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        if not _port_open(port):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.3)


# ── server identity ──────────────────────────────────────────────────────────

def code_version(config_raw: bytes = None) -> str:
    digest = hashlib.sha256()
    for name in VERSIONED_FILES:
        try:
            with open(os.path.join(PKG_DIR, name), "rb") as f:
                digest.update(f.read())
        except OSError:
            pass
    if config_raw is not None:
        try:
            normalized = json.dumps(config.parse_config_bytes(config_raw), sort_keys=True).encode("utf-8")
        except ValueError:
            normalized = config_raw
        digest.update(normalized)
    return digest.hexdigest()[:16]


def _health_decision(health, expected_version: str) -> str:
    if health is None:
        return "none"
    root = health.get("root")
    if not root:
        return "legacy"
    if not paths.same_path(str(root), paths.data_dir()):
        return "foreign"
    return "ok" if health.get("code_version") == expected_version else "stale"


def _listening_pid(port: int):
    try:
        import psutil

        for connection in psutil.net_connections(kind="tcp"):
            if connection.status == psutil.CONN_LISTEN and connection.laddr and connection.laddr.port == port:
                return connection.pid
    except Exception:  # noqa: BLE001
        pass
    return None


def _listen_ports(pid: int) -> list:
    try:
        import psutil

        process = psutil.Process(pid)
        getter = getattr(process, "net_connections", None) or process.connections
        return [c.laddr.port for c in getter(kind="tcp") if c.status == psutil.CONN_LISTEN]
    except Exception:  # noqa: BLE001
        return []


def _is_own_server_process(pid) -> bool:
    """True only for a resident server of this data folder, as far as psutil can tell."""
    try:
        import psutil

        process = psutil.Process(int(pid))
        command = process.cmdline()
        if "n3mc_mcp.cli" not in command or "--run-server" not in command:
            return False
        env = process.environ()
        folder = env.get("N3MC_DATA_DIR")
        if not folder:
            home = (env.get("USERPROFILE") if os.name == "nt" else env.get("HOME")) or os.path.expanduser("~")
            folder = os.path.join(home, paths.DEFAULT_DIR_NAME)
        return paths.same_path(folder, paths.data_dir())
    except Exception:  # noqa: BLE001
        return False


def _terminate(pid: int) -> None:
    try:
        import psutil

        process = psutil.Process(pid)
        process.terminate()
        try:
            process.wait(5)
        except psutil.TimeoutExpired:
            process.kill()
    except Exception as exc:  # noqa: BLE001
        _err(f"could not end process {pid}: {exc}")


def _request_shutdown(port: int) -> int:
    status, _ = _post(port, "/shutdown", {"root": paths.data_dir()}, 5)
    return status


def _stop_stale_server(cfg: dict, health: dict, port: int = None) -> bool:
    port = port or cfg["server_port"]
    try:
        status = _request_shutdown(port)
    except Exception as exc:  # noqa: BLE001
        _err(f"shutdown request failed: {exc}")
        return False
    if status == 200:
        return _wait_port_free(port)
    if status in (404, 405):  # a server that does not know /shutdown
        pid = health.get("pid") or _listening_pid(port)
        if pid and _is_own_server_process(pid):
            _terminate(pid)
            return _wait_port_free(port)
    return False


def _foreign(cfg: dict, root: str) -> bool:
    global _SERVER_REASON, _FOREIGN_SERVER_ROOT
    _FOREIGN_SERVER_ROOT = root
    port = cfg["server_port"]
    _SERVER_REASON = f"another N3MC folder's server is using port {port}"
    _notify("port_conflict", (f"Another N3MC server ({root}) is using port {port}. Give N3MC Lite its own "
                              f"server_port in {paths.config_path()}."))
    return False


def _without_server(reason: str) -> bool:
    global _SERVER_REASON
    _SERVER_REASON = reason
    return False


def _failed_reason() -> str:
    return f"the memory server could not start; see {paths.server_log_path()}"


def _on_server_ok(cfg: dict, health: dict) -> bool:
    _remove(paths.start_failed_path())
    _clear_notice("stale_server", "port_conflict", "server_start_failed")
    theirs = health.get("redis")
    own = config.redis_display(cfg["redis_url"])
    if theirs and theirs != own:
        _notify("redis_url_mismatch", (
            f"The N3MC Lite server uses Redis at {theirs}, but this process is set to {own}. Put redis_url into "
            f"{paths.config_path()} instead of setting N3MC_REDIS_URL per application, then restart the server "
            "(it restarts after config.json changes)."))
    elif theirs:
        _clear_notice("redis_url_mismatch")
    return True


def ensure_server(cfg: dict, max_wait: float = START_WAIT) -> bool:
    """Make sure a healthy server of this folder is running; False when there is none to use."""
    global _FOREIGN_SERVER_ROOT
    _FOREIGN_SERVER_ROOT = None
    port = cfg["server_port"]
    expected = code_version(cfg.get("_raw"))
    health = _health(port)
    decision = _health_decision(health, expected)
    if decision == "ok":
        return _on_server_ok(cfg, health)
    if decision == "foreign":
        return _foreign(cfg, health["root"])
    if decision == "legacy":
        pid = health.get("pid") or _listening_pid(port)
        if not pid or not _is_own_server_process(pid):
            return _foreign(cfg, "(unknown: the server did not report its folder)")
        decision = "stale"
    if decision == "stale":
        if _stop_stale_server(cfg, health):
            return _start_server(cfg, max_wait)
        health = _health(port)  # another process may have replaced it
        decision = _health_decision(health, expected)
        if decision == "ok":
            return _on_server_ok(cfg, health)
        if decision == "none":
            return _start_server(cfg, max_wait)
        _notify("stale_server", (f"Cannot stop the old N3MC Lite server. Another program may be using "
                                 f"server_port {port}. Check server_port in config.json and restart manually."))
        return _without_server(OLD_SERVER_REASON)
    return _handle_pid_file(cfg, max_wait)


def _read_pid_file():
    """(exists, pid or None, modification time)."""
    try:
        mtime = os.path.getmtime(paths.pid_path())
    except OSError:
        return False, None, 0.0
    try:
        with open(paths.pid_path(), encoding="utf-8") as f:
            return True, int(f.read().strip()), mtime
    except (OSError, ValueError):
        return True, None, mtime


def remove_pid_file_if_own(pid: int = None) -> None:
    _, found, _ = _read_pid_file()  # read and closed before removing (Windows)
    if found == (os.getpid() if pid is None else pid):
        _remove(paths.pid_path())


def _write_own_pid() -> None:
    try:
        paths.ensure_data_dir()
        try:
            with open(paths.pid_path(), "x", encoding="utf-8") as f:
                f.write(str(os.getpid()))
        except FileExistsError:
            with open(paths.pid_path(), "w", encoding="utf-8") as f:
                f.write(str(os.getpid()))
    except OSError:
        pass


def _handle_pid_file(cfg: dict, max_wait: float) -> bool:
    exists, pid, mtime = _read_pid_file()
    if not exists:
        return _start_server(cfg, max_wait)
    fresh = time.time() - mtime < START_WAIT
    if pid is None:
        if fresh:
            return _wait_for_start(cfg, max_wait)
    else:
        try:
            import psutil  # noqa: F401
        except ImportError:
            if fresh:
                return _wait_for_start(cfg, max_wait)
        else:
            if _is_own_server_process(pid):
                if _handle_other_port(cfg, pid):
                    return _start_server(cfg, max_wait)
                return _wait_for_start(cfg, max_wait)
    _remove(paths.pid_path())
    return _start_server(cfg, max_wait)


def _handle_other_port(cfg: dict, pid: int) -> bool:
    """server_port was changed while the server was running: stop it on its old port."""
    for port in _listen_ports(pid):
        if port == cfg["server_port"]:
            continue
        health = _health(port)
        if health and health.get("root") and paths.same_path(health["root"], paths.data_dir()):
            try:
                _request_shutdown(port)
            except Exception as exc:  # noqa: BLE001
                _err(f"shutdown request failed: {exc}")
                continue
            _wait_port_free(port)
            remove_pid_file_if_own(pid)
            return True
    return False


def _wait_for_start(cfg: dict, max_wait: float) -> bool:
    deadline = time.monotonic() + min(START_WAIT, max_wait)
    expected = code_version(cfg.get("_raw"))
    while time.monotonic() < deadline:
        health = _health(cfg["server_port"])
        decision = _health_decision(health, expected)
        if decision == "ok":
            return _on_server_ok(cfg, health)
        if decision == "foreign":
            return _foreign(cfg, health["root"])
        if _start_failed_recently():
            return _without_server(_failed_reason())
        time.sleep(0.5)
    return _without_server(STARTING_REASON)


def _start_failed_recently() -> bool:
    try:
        return time.time() - os.path.getmtime(paths.start_failed_path()) < START_COOLDOWN
    except OSError:
        return False


def _record_start_failure(detail: str) -> None:
    _notify("server_start_failed", (f"The N3MC Lite memory server could not start ({detail}). See "
                                    f"{paths.server_log_path()} for the reason."))
    try:
        paths.ensure_data_dir()
        with open(paths.start_failed_path(), "w", encoding="utf-8") as f:
            f.write(str(time.time()))
    except OSError:
        pass


def _server_cwd() -> str:
    """The data folder, so that the long-lived server does not hold a user's folder open."""
    package_parent = os.path.dirname(PKG_DIR)
    if os.path.normcase(os.path.abspath(os.getcwd())) == package_parent:
        return package_parent
    return paths.data_dir()


def _pid_file_is_stale() -> bool:
    """True when the PID file does not belong to a server of this folder that is still alive."""
    exists, pid, mtime = _read_pid_file()
    fresh = time.time() - mtime < START_WAIT
    if not exists or pid is None:
        return not fresh
    try:
        import psutil  # noqa: F401
    except ImportError:
        return not fresh
    return not _is_own_server_process(pid)


def _start_server(cfg: dict, max_wait: float = START_WAIT) -> bool:
    if _start_failed_recently():
        return _without_server(_failed_reason())
    paths.ensure_data_dir()
    for first_try in (True, False):
        try:
            with open(paths.pid_path(), "x", encoding="utf-8"):
                break
        except FileExistsError:
            if first_try and _pid_file_is_stale():
                _remove(paths.pid_path())
                continue
            return _wait_for_start(cfg, max_wait)  # another process is starting the server

    command = [*paths.python_cmd(), "-m", "n3mc_mcp.cli", "--run-server"]
    environment = dict(os.environ, N3MC_DATA_DIR=paths.data_dir())
    detach = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
              if os.name == "nt" else {"start_new_session": True})
    try:
        log = paths.server_log_path()
        mode = "wb" if os.path.exists(log) and os.path.getsize(log) > SERVER_LOG_LIMIT else "ab"
        with open(log, mode) as stderr:
            process = _popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr,
                cwd=_server_cwd(), env=environment, **detach)
    except Exception as exc:  # noqa: BLE001
        _remove(paths.pid_path())
        _err(f"could not start the memory server: {exc}")
        return _without_server(_failed_reason())
    try:
        with open(paths.pid_path(), "w", encoding="utf-8") as f:
            f.write(str(process.pid))
    except OSError:
        pass

    deadline = time.monotonic() + min(START_WAIT, max_wait)
    expected = code_version(cfg.get("_raw"))
    while time.monotonic() < deadline:
        health = _health(cfg["server_port"])
        if _health_decision(health, expected) == "ok":
            return _on_server_ok(cfg, health)
        if process.poll() is not None:
            _record_start_failure(f"exit code {process.returncode}")
            remove_pid_file_if_own(process.pid)
            return _without_server(_failed_reason())
        time.sleep(0.5)
    return _without_server(STARTING_REASON)


# ── the resident server process ──────────────────────────────────────────────

def _run_server() -> None:
    _write_own_pid()
    cfg = config.load_config()
    version = code_version(cfg.get("_raw"))
    if cfg["bind_host"] != "127.0.0.1":
        _err(f"warning: bind_host is {cfg['bind_host']!r}; the server has no authentication, so the "
             "memories are exposed to the network")

    import uvicorn

    from n3mc_mcp.app import create_app
    from n3mc_mcp.database import Database

    db = Database(cfg, default_session=os.environ.get("N3MC_SESSION_ID") or None)
    db.ensure_connected()
    processor.import_backend()
    app = create_app(cfg, db, code_version=version)
    _write_own_pid()
    try:
        uvicorn.run(app, host=cfg["bind_host"], port=cfg["server_port"], log_level="error")
    finally:
        remove_pid_file_if_own()


def run_server() -> None:
    try:
        _run_server()
    except SystemExit as exc:
        if exc.code not in (0, None):
            _record_start_failure(f"exit code {exc.code}")
        raise
    except Exception as exc:
        _record_start_failure(f"{type(exc).__name__}: {exc}")
        raise


# ── tool calls through the server ────────────────────────────────────────────

def _refused(exc: Exception) -> bool:
    return isinstance(exc, ConnectionRefusedError) or isinstance(getattr(exc, "reason", None), ConnectionRefusedError)


def forward_tool(cfg: dict, name: str, args: dict, nudge: bool) -> str:
    """Run a tool on the resident server, or answer as spec §4.6 says without it."""
    sent = False
    if ensure_server(cfg):
        try:
            status, data = _post(cfg["server_port"], f"/tools/{name}?nudge={int(nudge)}", args, 300)
        except Exception as exc:  # noqa: BLE001
            sent, reason = not _refused(exc), f"{type(exc).__name__}: {exc}"
        else:
            if 200 <= status < 300 and isinstance(data, dict) and isinstance(data.get("text"), str):
                return data["text"]
            sent, reason = True, f"HTTP {status}"
    else:
        reason = _SERVER_REASON
    return tools.unavailable_result(cfg, name, args, reason, sent, nudge)


def _degraded_block(reason: str) -> str:
    lines = [context.TITLE, context.SOURCE, ""]
    lines.extend(context.NOTICE_PREFIX + message for message in take_due_notices())
    lines.append(f"_(memory search unavailable: {reason})_")
    return "\n".join(lines) + "\n"


def _redis_unreachable(cfg: dict) -> None:
    _notify("redis_unreachable", (f"N3MC Lite could not reach Redis, so a message was kept only in "
                                  f"{paths.audit_log_path()}. " + config.backend_hint(cfg["redis_url"])))


def _search_block(cfg: dict, ready: bool, body: dict) -> str:
    if not ready:
        return _degraded_block(_SERVER_REASON)
    try:
        status, data = _post(cfg["server_port"], "/search", body, 30)
        if status == 200:
            return data["text"] + "\n"
        if status == 503:
            _redis_unreachable(cfg)
            return _degraded_block(data.get("detail", "Redis is not reachable"))
        return _degraded_block(f"HTTPError: {status} {data.get('detail', '')}".rstrip())
    except Exception as exc:  # noqa: BLE001
        return _degraded_block(f"{type(exc).__name__}: {exc}")


# ── hooks ────────────────────────────────────────────────────────────────────

def _read_stdin() -> str:
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return ""
        buffer = getattr(sys.stdin, "buffer", None)
        if buffer is not None:
            return buffer.read().decode("utf-8", "surrogateescape")
        return sys.stdin.read()
    except (OSError, ValueError):
        return ""


def _parse_payload(raw: str):
    try:
        data = json.loads(raw.lstrip("﻿"))
    except ValueError:
        return None
    return processor.sanitize_surrogates(data) if isinstance(data, dict) else None


def _is_part_list(value) -> bool:
    return (isinstance(value, list) and bool(value)
            and all(isinstance(p, dict) and isinstance(p.get("type"), str) for p in value))


def _extract_text(prompt) -> str:
    parts = prompt
    if isinstance(prompt, str):
        try:
            parts = json.loads(prompt)
        except (ValueError, RecursionError):
            return prompt
        if not _is_part_list(parts):
            return prompt
    if not isinstance(parts, list):
        return ""
    return "\n".join(str(p.get("text", "")) for p in parts if isinstance(p, dict) and p.get("type") == "text")


def _epoch(value):
    """Epoch seconds of an ISO time that carries a UTC offset, else None."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return moment.timestamp() if moment.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _write_turn_id(session_id, turn_id: str) -> None:
    try:
        paths.ensure_data_dir()
        with open(paths.turn_id_path(session_id), "w", encoding="utf-8") as f:
            f.write(turn_id)
    except OSError as exc:
        _err(f"could not write the turn_id file: {exc}")


def _turn_id_for(session_id) -> str:
    """The turn_id of the current exchange, creating the file when there is none."""
    try:
        with open(paths.turn_id_path(session_id), encoding="utf-8") as f:
            value = f.read().strip()
        if value:
            return value
    except OSError:
        pass
    value = str(uuid.uuid4())
    _write_turn_id(session_id, value)
    return value


def _hook_save(cfg: dict, ready: bool, content: str, role: str, session_id: str, turn_id: str,
               written_at=None) -> None:
    fields = {"role": role, "agent_name": "claude-code", "session_id": session_id, "turn_id": turn_id}
    if written_at is not None:
        fields["written_at"] = written_at
    done = ("saved", "duplicate", "expired")
    if ready:
        try:
            status, data = _post(cfg["server_port"], "/buffer",
                                 dict(fields, content=content, no_model_wait=True), 30)
        except Exception as exc:  # noqa: BLE001
            _err(f"/buffer failed: {exc}")
        else:
            if status == 200 and isinstance(data, dict) and data.get("status"):
                if data["status"] in done:
                    _clear_notice("redis_unreachable", "save_failed")
                elif data["status"] == "error":
                    _err(f"not saved: {data.get('reason')}")
                return
            if status == 503:
                _redis_unreachable(cfg)
                return
    try:
        result = tools.direct_save(cfg, content, **fields)
    except tools.BackendUnreachable:
        _redis_unreachable(cfg)
    except Exception as exc:  # noqa: BLE001
        _notify("save_failed", (f"A record could not be saved ({type(exc).__name__}: {exc}). Current memories "
                                "may be lost."))
    else:
        if result.get("status") in done:
            _clear_notice("redis_unreachable", "save_failed")
        elif result.get("status") == "error":
            _err(f"not saved: {result.get('reason')}")


def _tail_lines(path: str, limit: int) -> list:
    """The last `limit` bytes of a file split at LF only; a cut first line is dropped."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        start = max(0, size - limit)
        if start:
            f.seek(start - 1)
            data = f.read()
            data = data[1:] if data[:1] == b"\n" else data[data.find(b"\n") + 1:] if b"\n" in data[1:] else b""
        else:
            f.seek(0)
            data = f.read()
    return [line[:-1] if line.endswith(b"\r") else line for line in data.split(b"\n")]


def _text_parts(content) -> list:
    if isinstance(content, str):
        return [content] if content else []
    if not isinstance(content, list):
        return []
    return [p["text"] for p in content
            if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str) and p["text"]]


def _last_assistant_entry(path: str, prompt: str):
    """(previous reply, epoch of its transcript line or None), or None when there is none."""
    newest = True
    for raw in reversed(_tail_lines(path, TRANSCRIPT_TAIL_BYTES)):
        try:
            line = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            continue
        if not isinstance(line, dict) or line.get("isSidechain") is True:
            continue
        kind = line.get("type")
        if kind not in ("user", "assistant"):
            continue
        message = line.get("message")
        parts = _text_parts(message.get("content") if isinstance(message, dict) else None)
        if kind == "user":
            text = "\n".join(parts)
            if (line.get("isMeta") is True or not parts or text.startswith(
                    ("[Request interrupted by user", "<command-", "<local-command-") + SYSTEM_PROMPT_PREFIXES)):
                continue
            if newest and processor.sanitize_surrogates(text).strip() == prompt.strip():
                newest = False
                continue
            return None
        newest = False
        if parts:
            return processor.sanitize_surrogates(parts[-1]), _epoch(line.get("timestamp"))
    return None


def _stop_audit_epoch(session_id: str, text: str, t: float = None):
    """When the Stop hook logged this reply, or None when that line cannot be identified.

    Only one Stop line of the session can belong to the reply: the first one at or after
    ``t - STOP_EARLY_SECONDS`` (with the transcript time ``t``), or the newest one (without it).
    It is used only when its text is exactly the reply's and, with ``t``, it was logged no later
    than ``t + STOP_LATE_SECONDS``; another turn's Stop line never decides the time.
    """
    try:
        lines = _tail_lines(paths.audit_log_path(), AUDIT_TAIL_BYTES)
    except OSError:
        return None
    stops = []
    for raw in lines:
        if b'"Stop"' not in raw:
            continue
        try:
            record = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            continue
        payload = record.get("payload") if isinstance(record, dict) else None
        if record.get("hook") != "Stop" or not isinstance(payload, dict):
            continue
        if (payload.get("session_id") or "") != session_id:
            continue
        stamp = _epoch(record.get("ts"))
        if stamp is None:
            continue
        reply = payload.get("last_assistant_message")
        stops.append((stamp, processor.sanitize_surrogates(reply).strip() if isinstance(reply, str) else None))
    if t is None:
        chosen = max(stops, key=lambda s: s[0], default=None)
    else:
        later = [s for s in stops if s[0] >= t - STOP_EARLY_SECONDS]
        chosen = min(later, key=lambda s: s[0], default=None)
        if chosen is not None and chosen[0] > t + STOP_LATE_SECONDS:
            return None
    if chosen is None or chosen[1] != text.strip():
        return None
    return chosen[0]


def _save_previous_reply(cfg: dict, ready: bool, transcript, prompt: str, session_id: str) -> None:
    try:
        if not transcript:
            raise ValueError("no transcript_path")
        entry = _last_assistant_entry(os.path.expanduser(str(transcript)), prompt)
    except Exception as exc:  # noqa: BLE001
        paths.audit_append({"ts": paths.utc_now_iso(), "hook": "UserPromptSubmit",
                            "stage": "transcript_unreadable", "reason": f"{type(exc).__name__}: {exc}"[:200]})
        return
    if entry is None or not entry[0].strip():
        return
    reply, stamp = entry
    turn_id = _turn_id_for(session_id)
    if stamp is not None:
        logged = _stop_audit_epoch(session_id, reply, t=stamp)
        written_at = stamp if logged is None else logged
    else:
        written_at = _stop_audit_epoch(session_id, reply)
    if written_at is None:
        paths.audit_append({"ts": paths.utc_now_iso(), "hook": "UserPromptSubmit", "stage": "skipped",
                            "reason": "previous_reply_time_unknown"})
        return
    _hook_save(cfg, ready, reply, "claude", session_id, turn_id, written_at)


def _emit(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


def hook_submit() -> None:
    raw = _read_stdin()
    payload = _parse_payload(raw)
    if payload is None:
        prompt, session_id, transcript = processor.sanitize_surrogates(raw), "", None
    else:
        prompt = payload.get("prompt", payload.get("message", ""))
        session_id = str(payload.get("session_id") or "")
        transcript = payload.get("transcript_path")
    text = processor.sanitize_surrogates(_extract_text(prompt))
    if text.startswith(SYSTEM_PROMPT_PREFIXES):
        paths.audit_append({"ts": paths.utc_now_iso(), "hook": "UserPromptSubmit", "stage": "skipped",
                            "reason": "system_prompt"})
        _emit(context.EMPTY_BLOCK)
        return

    cfg = config.load_config()
    try:
        ready = ensure_server(cfg, max_wait=0)
    except Exception as exc:  # noqa: BLE001
        _err(f"could not check the memory server: {exc}")
        ready = False
    if ready:
        try:
            _post(cfg["server_port"], "/repair", {}, 10)
        except Exception as exc:  # noqa: BLE001
            _err(f"repair failed: {exc}")
    try:
        _save_previous_reply(cfg, ready, transcript, text, session_id)
    except Exception as exc:  # noqa: BLE001
        _err(f"could not save the previous reply: {exc}")

    turn_id = str(uuid.uuid4())
    _write_turn_id(session_id, turn_id)

    try:
        if text.strip():
            block = _search_block(cfg, ready, {
                "query": text, "session_id": session_id, "max_chars": cfg["context_max_chars"],
                "no_model_wait": True})
        else:
            block = context.EMPTY_BLOCK
        _emit(block)
    except Exception as exc:  # noqa: BLE001
        _emit(f"{context.TITLE}\n{context.SOURCE}\n\n_(memory search unavailable: {type(exc).__name__})_\n")

    if text.strip():
        _hook_save(cfg, ready, text, "user", session_id, turn_id, _epoch(os.environ.get("N3MC_AUDIT_TS")))


def save_claude_turn() -> None:
    payload = _parse_payload(_read_stdin()) or {}
    session_id = str(payload.get("session_id") or "")
    turn_id = _turn_id_for(session_id)  # before anything slow: the next prompt rewrites it
    reply = payload.get("last_assistant_message")
    if not isinstance(reply, str) or not reply.strip():
        return
    cfg = config.load_config()
    try:
        ready = ensure_server(cfg, max_wait=0)
    except Exception as exc:  # noqa: BLE001
        _err(f"could not check the memory server: {exc}")
        ready = False
    _hook_save(cfg, ready, reply, "claude", session_id, turn_id, _epoch(os.environ.get("N3MC_AUDIT_TS")))


# ── --stop: rules file and housekeeping ──────────────────────────────────────

_RULES_MD_TEMPLATE = r"""<!-- n3mc-lite-behavior v2 -->
# N3MemoryCore Lite Behavioral Guidelines

These guidelines apply to every Claude Code session in this project. They are
loaded automatically from `.claude/rules/` at session start. N3MC Lite is a
working memory: every record is deleted 7 days after it was saved.

## Fully Automatic Saving
All conversations are saved by hooks (UserPromptSubmit + Stop). Do NOT call
`--buffer` for them. Every non-empty user message and Claude response is
saved (fenced code blocks as `[code omitted]`); there is no length filter and
no skip-pattern filter. Of each Claude turn only the last message is saved:
earlier messages, tool calls and their output (command output, file contents)
are not, so read the file or run the command again when you need them. Make
NO acknowledgement when a save succeeds — silence is correct. Run `{cli} --buffer "<text>"` only when the user asks
you to remember something specific.

## Recalled Memory Context
Every turn, the UserPromptSubmit hook adds a `# Recalled Memory Context` block
to your context. Each hit starts with `### ` and shows its `saved=` time and,
when it has one, `turn=<turn_id>`; a `[doc×N]` hit is a long text shown in
full. When several versions of the same content appear, the one with the
newest `saved` time is the current one. If the block contains a
`> ⚠️ N3MC notice:` line, tell the user what it says.

## Weak Matches
Records under `#### Possibly related (weak matches — may be unrelated)` did
not pass the relevance floors and are often unrelated. Use one only when it
is actually relevant to the question; if it is not, ignore it and do not
mention it.

## Active RAG
When prior context would help, run a search proactively. **Always invoke via
`{cli} --search "<keywords>"`** (optional `--since 2026-11-13`,
`--until 2026-11-14`). To read the conversation around a hit, run
`{cli} --recall-thread <turn_id>`. `{cli} --list` shows the newest records.
These commands are auto-allowed via `permissions.allow`.

## Cut Context
The block is kept within a size limit. If it says that lower-ranked matches
were omitted, or ends with `_(cut here to keep this block within the context
limit.)_`, and the missing part is needed, run `{cli} --search` with the same
keywords: a manual search is not limited.

## Deleting
Delete only when the user explicitly asks: `{cli} --delete <id>` or
`{cli} --delete-session <session_id>`. Both are irreversible and are not
auto-allowed; confirm the id or session_id with the user first. They
remove the memory from Redis only: the raw text stays in `audit.log` in
the data folder (no TTL); tell the user so when they ask to forget
something.

## Seven-Day Lifetime
When the user expects something to be kept permanently ("remember this
forever", 「ずっと覚えておいて」), the hooks save it as usual; add ONE short
sentence in the user's language: Lite memories are deleted 7 days after they
were saved; for permanent storage use the Pro build or keep an external copy.

## Recall Acknowledgment
When recalled memory actually shapes your reply (you are recalling something
saved earlier), open the reply with a short acknowledgment in the user's
language — e.g. "Pulling this from earlier memory in this session." or
「前回の回答がメモリに保存されています。」 If no relevant memory was found,
or it did not influence your answer, do NOT announce anything.

## Save Failures
If a `> ⚠️ N3MC notice:` line says that Redis could not be reached or that a
record could not be saved, tell the user prominently and relay the command it
gives (for example `docker start redis-stack`): until then, new messages are
kept only in `audit.log`.
"""
_KNOWN_RULES_MD_HASHES = {"06240b36824257a4"}  # v1
_CLI_FORM_PATTERNS = (r'(?:"[^"\n]*"|[^\s`]+) -m n3mc_mcp\.cli', r"uvx --from n3memorycore-mcp-lite==\S+ n3mc-lite")


def _ensure_rules_md(project: str, uvx: bool) -> None:
    command = (f"uvx --from n3memorycore-mcp-lite=={__version__} n3mc-lite" if uvx
               else f"{shell_path(sys.executable)} -m n3mc_mcp.cli")
    content = _RULES_MD_TEMPLATE.replace("{cli}", command)
    path = os.path.abspath(os.path.join(project, ".claude", "rules", "n3mc-lite-behavior.md"))
    key = "rules_md_edited:" + hashlib.sha256(path.encode("utf-8", "replace")).hexdigest()[:12]

    def write():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        config.replace_file(path, content.encode("utf-8"))

    if not os.path.exists(path):
        write()
        return
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        existing = f.read().replace("\r\n", "\n")
    if existing == content:
        _clear_notice(key)
        return
    stripped = existing
    for pattern in _CLI_FORM_PATTERNS:
        stripped = re.sub(pattern, "{cli}", stripped)
    if (stripped == _RULES_MD_TEMPLATE
            or hashlib.sha256(stripped.encode("utf-8")).hexdigest()[:16] in _KNOWN_RULES_MD_HASHES):
        shutil.copy2(path, f"{path}.bak-n3mc-lite-{datetime.now():%Y%m%d%H%M%S}")
        write()
        _clear_notice(key)
        return
    _notify(key, f"The rules file {path} has been edited by hand, so it was not updated. Merge the new "
                 "template manually if needed.")


def _project_dir(payload: dict) -> str:
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if project and os.path.isdir(project):
        return project
    cwd = payload.get("cwd")
    return cwd if isinstance(cwd, str) and os.path.isdir(cwd) else os.getcwd()


def stop(uvx: bool = False) -> None:
    payload = _parse_payload(_read_stdin()) or {}
    try:
        project = _project_dir(payload)
        if not paths.same_path(project, os.path.expanduser("~")):
            _ensure_rules_md(project, uvx)
    except Exception as exc:  # noqa: BLE001
        _err(f"rules file: {exc}")
    try:
        folder = paths.data_dir()
        limit = time.time() - 30 * 86400
        for name in os.listdir(folder) if os.path.isdir(folder) else []:
            if name.startswith("turn_id") and name.endswith(".txt"):
                path = os.path.join(folder, name)
                if os.path.getmtime(path) < limit:
                    _remove(path)
    except Exception as exc:  # noqa: BLE001
        _err(f"turn_id cleanup: {exc}")
    try:
        log = paths.audit_log_path()
        if os.path.exists(log) and os.path.getsize(log) > AUDIT_ROTATE_BYTES:
            os.replace(log, log + ".1")
    except Exception as exc:  # noqa: BLE001
        _err(f"audit.log rotation: {exc}")


# ── --init ───────────────────────────────────────────────────────────────────

OURS = {  # event -> (entry-point name, module name)
    "UserPromptSubmit": ("n3mc-lite-hook", "n3mc_mcp.lite_hook"),
    "Stop":             ("n3mc-lite-stop-hook", "n3mc_mcp.lite_stop_hook"),
}
PLUGIN_KEY = "n3mc-workingmemory@neuralnexusnote"


def _tokens(command: str) -> list:
    command = command.replace("\\", "/")      # posix shlex reads "\" as an escape
    try:
        return shlex.split(command, posix=True)
    except ValueError:
        return command.split()


def is_own_hook(command: str, event: str) -> bool:
    if not isinstance(command, str):                   # null or another type: not ours, keep it
        return False
    exe_name, module = OURS[event]
    toks = _tokens(command)
    if not toks:
        return False
    first = os.path.basename(toks[0]).lower()          # (a) our entry point, any folder
    if first.endswith(".exe"):
        first = first[:-4]
    if first == exe_name:
        return True
    for i, t in enumerate(toks[:-1]):                  # (b) python -m n3mc_mcp.lite_hook
        if t == "-m" and toks[i + 1] == module:
            return True
    script = module.split(".")[-1] + ".py"             # (c) a script in this package's folder
    for t in toks[1:]:
        if os.path.basename(t).lower() == script:
            d = os.path.normcase(os.path.abspath(os.path.dirname(os.path.expanduser(t))))
            if d == PKG_DIR:
                return True
    return False


# Characters that make bash (Git Bash on Windows) split or reinterpret an unquoted word. "~" counts only at
# the start of a path (the only place bash expands it); 8.3 short names (PROGRA~1) contain it mid-word.
SHELL_SPECIAL = frozenset(" \t'\"&|;<>()$`\\!#*?[]{}")


def _needs_quotes(s: str) -> bool:
    return s.startswith("~") or any(c in SHELL_SPECIAL for c in s)


def shell_path(p) -> str:
    s = pathlib.Path(p).as_posix()                     # forward slashes: bash reads "\" as an escape
    if _needs_quotes(s) and os.name == "nt":           # a command that starts with a quote
        short = _short_path(p)                         #       does not run as a hook on Windows:
        if short and not _needs_quotes(pathlib.Path(short).as_posix()):
            s = pathlib.Path(short).as_posix()         #       use the 8.3 short name when it needs no quotes
    if not _needs_quotes(s):
        return s
    for ch in ("\\", '"', "$", "`"):                   # still special inside double quotes
        s = s.replace(ch, "\\" + ch)
    return f'"{s}"'                                    # an unquoted ' or & is a bash syntax error


def _short_path(p) -> str:
    """Windows 8.3 short path of an existing file, or "" (8.3 names may be disabled on the volume)."""
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(p), buf, len(buf))
    return buf.value if 0 < n < len(buf) else ""


def resolve_cmd(script_name: str) -> str:
    folders = [sysconfig.get_path("scripts")]
    try:
        folders.append(sysconfig.get_path("scripts", sysconfig.get_preferred_scheme("user")))
    except (KeyError, ValueError):
        pass
    for folder in folders:
        for name in (script_name + ".exe", script_name):
            cand = pathlib.Path(folder) / name
            if cand.is_file():
                return shell_path(cand)
    exe = shutil.which(script_name)
    if exe:
        return shell_path(exe)
    module = {"n3mc-lite-hook": "n3mc_mcp.lite_hook",
              "n3mc-lite-stop-hook": "n3mc_mcp.lite_stop_hook"}[script_name]
    return f"{shell_path(sys.executable)} -m {module}"


def permission_rules() -> list:
    commands = ("--search *", "--buffer *", "--list*", "--recall-thread *", "--repair*", "--stop*")
    python = f"{shell_path(sys.executable)} -m n3mc_mcp.cli"
    return [f"Bash({form} {command})" for form in (python, "n3mc-lite") for command in commands]


def _merge_hooks(hooks: dict) -> None:
    for event, (entry_point, _) in OURS.items():
        wanted = {"type": "command", "command": resolve_cmd(entry_point), "timeout": 60}
        groups = hooks.get(event, [])
        own = []
        for group in groups:
            for hook in (group.get("hooks") or []) if isinstance(group, dict) else []:
                command = hook.get("command") if isinstance(hook, dict) else None
                if is_own_hook(command, event):
                    own.append(hook)
                elif isinstance(command, str) and "n3mc" in command:
                    print(f"Another N3MC hook is registered for {event} and was left in place: {command}")
        quoted = re.match(r'"((?:\\.|[^"\\])*)"', wanted["command"])
        if quoted:
            path = re.sub(r"\\(.)", r"\1", quoted.group(1))
            print(f"The hook command for {event} starts with a quote because {path} contains a space "
                  "or another character the shell treats specially; if the hook does not run, install Python into "
                  "a folder without such characters.")
        if own == [wanted]:
            continue
        merged = []
        for group in groups:
            if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                kept = [h for h in group["hooks"]
                        if not (isinstance(h, dict) and is_own_hook(h.get("command"), event))]
                if len(kept) != len(group["hooks"]):
                    if not kept:
                        continue
                    group = dict(group, hooks=kept)
            merged.append(group)
        merged.append({"hooks": [wanted]})
        hooks[event] = merged


def _report_mcp_registrations() -> None:
    def found(servers) -> bool:
        return isinstance(servers, dict) and "n3mc-workingmemory" in servers

    def report(where):
        print(f"An MCP registration of n3mc-workingmemory was found in Claude Code ({where}). It is kept: Claude "
              "Code can use the MCP tools and the hooks together.")

    for path in (os.path.join(os.path.expanduser("~"), ".claude.json"), os.path.abspath(".mcp.json")):
        try:
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
            if found(data.get("mcpServers")):
                report(path)
            for project, entry in (data.get("projects") or {}).items():
                if isinstance(entry, dict) and found(entry.get("mcpServers")):
                    report(f"{path}, project {project}")
        except (OSError, ValueError, AttributeError):
            continue


def init() -> int:
    config.load_config()
    settings_path = os.path.join(os.path.expanduser("~"), ".claude", "settings.json")
    existed = os.path.exists(settings_path)
    try:
        settings = {}
        if existed:
            with open(settings_path, encoding="utf-8-sig") as f:
                settings = json.load(f)
        if not isinstance(settings, dict):
            raise ValueError("the top level is not a JSON object")
        hooks = settings.get("hooks", {})
        permissions = settings.get("permissions", {})
        if not isinstance(hooks, dict) or any(not isinstance(hooks.get(e, []), list) for e in OURS):
            raise ValueError('"hooks" has an unexpected type')
        if not isinstance(permissions, dict) or not isinstance(permissions.get("allow", []), list):
            raise ValueError('"permissions" or "permissions.allow" has an unexpected type')
    except (OSError, ValueError) as exc:
        print(f"Nothing was changed: {settings_path} could not be used ({exc}).")
        return 1

    before = json.dumps(settings, sort_keys=True)
    plugins = settings.get("enabledPlugins")
    if isinstance(plugins, dict) and plugins.get(PLUGIN_KEY) is True:
        print("The n3mc-workingmemory plugin is enabled: Claude Code also uses the MCP entry of the PyPI package "
              f"(n3memorycore-mcp-lite=={__version__}). The hooks and the MCP tools work together when both run the "
              "same code.")
    hooks = dict(hooks)
    _merge_hooks(hooks)
    allow = list(permissions.get("allow", []))
    allow.extend(rule for rule in permission_rules() if rule not in allow)
    settings["hooks"] = hooks
    settings["permissions"] = dict(permissions, allow=allow)
    if json.dumps(settings, sort_keys=True) != before:
        os.makedirs(os.path.dirname(settings_path), exist_ok=True)
        if existed:
            shutil.copy2(settings_path, f"{settings_path}.bak-n3mc-lite-{datetime.now():%Y%m%d%H%M%S}")
        config.replace_file(settings_path, (json.dumps(settings, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    _report_mcp_registrations()
    print(f"N3MC Lite hooks registered in {settings_path}. Saving starts with the next Claude Code session.")
    return 0


# ── --stop-server ────────────────────────────────────────────────────────────

def stop_server() -> int:
    cfg = config.load_config()
    port = cfg["server_port"]
    health = _health(port)
    if not health or not health.get("root") or not paths.same_path(health["root"], paths.data_dir()):
        print("No N3MC Lite server of this data folder is running.")
        return 0
    pid = health.get("pid")
    reason = "the port is still in use"
    try:
        status = _request_shutdown(port)
        if status != 200:
            reason = f"HTTP {status}"
    except Exception as exc:  # noqa: BLE001
        reason = f"{type(exc).__name__}: {exc}"
    if _wait_port_free(port):
        print(f"Stopped the N3MC Lite server (pid {pid}).")
        return 0
    print(f"Could not stop the N3MC Lite server (pid {pid}): {reason}. End the process whose command line "
          "contains n3mc_mcp.cli and --run-server.", file=sys.stderr)
    return 1


# ── command line ─────────────────────────────────────────────────────────────

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="n3mc-lite", description="N3MemoryCore Lite: the 7-day working memory.")
    group = parser.add_mutually_exclusive_group(required=True)
    for flag, metavar, text in (
            ("--search", "KEYWORDS", "search the memories"),
            ("--buffer", "TEXT", "save a memory ('-' reads stdin)"),
            ("--recall-thread", "TURN_ID", "show the conversation around a turn"),
            ("--delete", "ID", "delete one memory"),
            ("--delete-session", "SESSION_ID", "delete every memory of a session")):
        group.add_argument(flag, metavar=metavar, help=text)
    for flag, text in (
            ("--list", "list the newest memories"), ("--repair", "ensure the index and add missing vectors"),
            ("--init", "register the Claude Code hooks"), ("--stop", "end-of-turn housekeeping"),
            ("--stop-server", "stop the resident server"), ("--run-server", "run the resident server"),
            ("--hook-submit", "UserPromptSubmit step"), ("--save-claude-turn", "Stop step")):
        group.add_argument(flag, action="store_true", help=text)
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--agent-name")
    parser.add_argument("--session-id")
    parser.add_argument("--turn-id")
    parser.add_argument("--importance")
    parser.add_argument("--before", type=int)
    parser.add_argument("--after", type=int)
    parser.add_argument("--uvx", action="store_true", help="this installation runs through uvx")
    return parser


def _given(**values) -> dict:
    return {key: value for key, value in values.items() if value is not None}


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    for name, value in vars(args).items():
        if isinstance(value, str):
            setattr(args, name, processor.sanitize_surrogates(value))

    if args.run_server:
        run_server()
        return 0
    if args.hook_submit or args.save_claude_turn or args.stop:
        # A hook never fails: the text is already in audit.log.
        try:
            if args.hook_submit:
                hook_submit()
            elif args.save_claude_turn:
                save_claude_turn()
            else:
                stop(args.uvx)
        except Exception as exc:  # noqa: BLE001
            _err(f"{type(exc).__name__}: {exc}")
        return 0
    if args.init:
        return init()
    if args.stop_server:
        return stop_server()

    if args.search is not None:
        try:
            processor.parse_time_bounds(args.since, args.until)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        cfg = config.load_config()
        body = _given(query=args.search, since=args.since, until=args.until, limit=args.limit,
                      session_id=os.environ.get("N3MC_SESSION_ID") or None)
        _emit(_search_block(cfg, ensure_server(cfg), body))
        return 0

    cfg = config.load_config()
    if args.buffer is not None:
        content = processor.sanitize_surrogates(_read_stdin()) if args.buffer == "-" else args.buffer
        name, body = "save_memory", dict(
            _given(session_id=args.session_id, turn_id=args.turn_id, importance=args.importance),
            content=content, agent_name=args.agent_name or "claude-code")
    elif args.list:
        name, body = "list_memories", _given(limit=args.limit)
    elif args.recall_thread is not None:
        name, body = "recall_thread", _given(turn_id=args.recall_thread, before=args.before, after=args.after,
                                             session_id=args.session_id)
    elif args.delete is not None:
        name, body = "delete_memory", {"id": args.delete}
    elif args.delete_session is not None:
        name, body = "delete_memories_by_session", {"session_id": args.delete_session}
    else:
        name, body = "repair_memory", {}
    _emit(forward_tool(cfg, name, body, nudge=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
