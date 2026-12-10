"""config.json: defaults, validation, exclusive creation (spec §6, §7).

Also the pieces about redis_url that both the server and the light clients
need (no redis import here).
"""
import json
import math
import os
import sys
import tempfile
import threading
import time
import uuid
from urllib.parse import urlsplit

from . import paths

ID_KEYS = ("owner_id", "local_id")

DEFAULTS = {
    "redis_url": "redis://localhost:6379/0",
    "ttl_seconds": 604800,
    "half_life_days": 3,
    "bm25_min_threshold": 0.1,
    "search_result_limit": 20,
    "min_score": 0.2,
    "vector_min_cos": 0.83,
    "relative_min_score_ratio": 0.6,
    "min_results": 3,
    "weak_related_bonus": 0.025,
    "version_order_enabled": True,
    "version_sim_threshold": 0.98,
    "version_min_chars": 100,
    "search_query_max_chars": 2000,
    "chunk_threshold": 400,
    "chunk_overlap": 100,
    "lexical_rerank_enabled": True,
    "grounding_check_enabled": True,
    "rerank_weight": 0.3,
    "rerank_phrase_weight": 0.2,
    "b_session_match": 1.0,
    "b_session_mismatch": 0.6,
    "skip_code_blocks": False,
    "embedding_model": "intfloat/multilingual-e5-base",
    "embedding_dim": 768,
    "server_port": 18524,
    "bind_host": "127.0.0.1",
    "context_max_chars": 9500,
}

# key -> (integers only, minimum, maximum, minimum is exclusive)
_RANGES = {
    "ttl_seconds": (True, 1, None, False),
    "search_result_limit": (True, 1, None, False),
    "search_query_max_chars": (True, 1, None, False),
    "embedding_dim": (True, 1, None, False),
    "chunk_threshold": (True, 50, None, False),
    "chunk_overlap": (True, 0, None, False),
    "version_min_chars": (True, 0, None, False),
    "min_results": (True, 0, None, False),
    "half_life_days": (False, 0, None, True),
    "bm25_min_threshold": (False, 0, None, False),
    "rerank_weight": (False, 0, None, False),
    "rerank_phrase_weight": (False, 0, None, False),
    "min_score": (False, 0, 1, False),
    "vector_min_cos": (False, 0, 1, False),
    "relative_min_score_ratio": (False, 0, 1, False),
    "version_sim_threshold": (False, 0, 1, False),
    "b_session_match": (False, 0, 1, False),
    "b_session_mismatch": (False, 0, 1, False),
    "weak_related_bonus": (False, 0, 1, False),
    "server_port": (True, 1, 65535, False),
    "context_max_chars": (True, 2000, 10000, False),
}

_NOTICE_LOCK = threading.Lock()


def config_value_ok(key, value, chunk_threshold=None) -> bool:
    if key not in DEFAULTS:
        return True
    default = DEFAULTS[key]
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, str):
        return isinstance(value, str)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    integer, low, high, exclusive = _RANGES[key]
    if integer and not isinstance(value, int):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    if value < low or (exclusive and value == low):
        return False
    if high is not None and value > high:
        return False
    if key == "chunk_overlap" and chunk_threshold is not None and value >= chunk_threshold:
        return False
    return True


# ── notices of this process ──────────────────────────────────────────────────

def add_notice(cfg: dict, message: str) -> None:
    with _NOTICE_LOCK:
        notices = cfg.setdefault("_notices", [])
        if message in notices:
            return
        notices.append(message)
    print(f"[n3mc-lite] {message}", file=sys.stderr)


def take_notices(cfg: dict) -> list:
    """Notices not shown yet; each is shown once per process."""
    with _NOTICE_LOCK:
        shown = cfg.setdefault("_shown_notices", set())
        fresh = [m for m in cfg.get("_notices", []) if m not in shown]
        shown.update(fresh)
    return fresh


# ── file access ──────────────────────────────────────────────────────────────

def _retry_permission(func):
    """Windows: another process or a virus scanner may hold the file for a moment."""
    deadline = time.monotonic() + 1.0
    while True:
        try:
            return func()
        except PermissionError:
            if os.name != "nt" or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def read_bytes(path: str) -> bytes:
    def read():
        with open(path, "rb") as f:
            return f.read()

    return _retry_permission(read)


def parse_config_bytes(raw: bytes) -> dict:
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("the top level is not a JSON object")
    return data


def _dump(data: dict) -> bytes:
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _temp_file(folder: str, data: bytes) -> str:
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=folder)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return tmp


def create_exclusive(path: str, data: bytes) -> bool:
    """Create path with data unless it exists. False = another process won."""
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    tmp = _temp_file(folder, data)
    try:
        try:
            os.link(tmp, path)
            return True
        except FileExistsError:
            return False
        except OSError:
            try:
                with open(path, "xb") as f:
                    f.write(data)
                return True
            except FileExistsError:
                return False
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def replace_file(path: str, data: bytes) -> None:
    tmp = _temp_file(os.path.dirname(path), data)
    try:
        _retry_permission(lambda: os.replace(tmp, path))
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _migrate_legacy(path: str) -> None:
    if os.environ.get("N3MC_DATA_DIR") or os.path.exists(path):
        return
    try:
        legacy = paths.legacy_config_path()
        if not os.path.isfile(legacy):
            return
        if create_exclusive(path, read_bytes(legacy)):
            print(f"[n3mc-lite] config.json was copied from {legacy} to {path}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"[n3mc-lite] could not migrate the old config.json: {exc}", file=sys.stderr)


def _read_after_race(path: str):
    """The file another process is creating: wait until it parses (at most 2 s)."""
    deadline = time.monotonic() + 2.0
    while True:
        try:
            raw = read_bytes(path)
            return raw, parse_config_bytes(raw)
        except (OSError, ValueError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def _lock_config(path: str):
    lock = path + ".lock"
    deadline = time.monotonic() + 10.0
    while True:
        try:
            with open(lock, "x"):
                return lock
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(lock) > 10:
                    os.remove(lock)
                    continue
            except OSError:
                pass
        except OSError:
            if os.name != "nt":
                return None
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.05)


def _check(data: dict):
    """The usable values of a parsed file, and the keys that were rejected."""
    values = dict(DEFAULTS)
    bad = []
    for key, value in data.items():
        if key in DEFAULTS and key != "chunk_overlap":
            if config_value_ok(key, value):
                values[key] = value
            else:
                bad.append(key)
    threshold = values["chunk_threshold"]
    overlap = DEFAULTS["chunk_overlap"]
    if "chunk_overlap" in data:
        if config_value_ok("chunk_overlap", data["chunk_overlap"], threshold):
            overlap = data["chunk_overlap"]
        else:
            bad.append("chunk_overlap")
    if overlap >= threshold:
        overlap = threshold // 4
    values["chunk_overlap"] = overlap
    return values, bad


def _fill_missing(path: str, raw: bytes, data: dict, bad: list):
    """Write the missing fields back. Returns the (bytes, dict) now in the file."""
    need_ids = any(not data.get(k) for k in ID_KEYS)
    need_defaults = any(k not in data for k in DEFAULTS)
    if not need_ids and (not need_defaults or bad):
        # A file with a mistyped value is left as the user wrote it.
        return raw, data

    lock = _lock_config(path) if need_ids else None
    try:
        if need_ids:
            raw = read_bytes(path)
            data = parse_config_bytes(raw)
        merged = dict(data)
        for key in ID_KEYS:
            if not merged.get(key):
                merged[key] = str(uuid.uuid4())
        values, bad = _check(merged)
        if not bad:
            for key in DEFAULTS:
                if key not in merged:
                    merged[key] = values[key]
        if merged == data:
            return raw, data
        new_raw = _dump(merged)
        try:
            replace_file(path, new_raw)
        except OSError as exc:
            print(f"[n3mc-lite] could not update {path}: {exc}", file=sys.stderr)
            return raw, merged
        return new_raw, merged
    finally:
        if lock:
            try:
                os.remove(lock)
            except OSError:
                pass


def load_config() -> dict:
    """Read (or create) config.json. Never overwrites a file it cannot read."""
    path = paths.config_path()
    _migrate_legacy(path)
    raw = None
    data = None
    problem = None
    try:
        if not os.path.exists(path):
            fresh = {key: str(uuid.uuid4()) for key in ID_KEYS}
            fresh.update(DEFAULTS)
            new_raw = _dump(fresh)
            if create_exclusive(path, new_raw):
                raw, data = new_raw, fresh
            else:
                raw, data = _read_after_race(path)
        else:
            raw = read_bytes(path)
            data = parse_config_bytes(raw)
    except (OSError, ValueError) as exc:
        problem = exc

    notices = []
    if data is None:
        cfg = dict(DEFAULTS)
        cfg.update({key: str(uuid.uuid4()) for key in ID_KEYS})
        cfg["_unreadable"] = True
        notices.append(
            f"config_unreadable: {path} could not be read ({problem}), so the default settings and a "
            "temporary owner_id are used. The file was not changed; fix it."
        )
    else:
        values, bad = _check(data)
        try:
            raw, data = _fill_missing(path, raw, data, bad)
            values, bad = _check(data)
        except (OSError, ValueError) as exc:
            print(f"[n3mc-lite] could not complete {path}: {exc}", file=sys.stderr)
        cfg = dict(data)
        cfg.update(values)
        for key in ID_KEYS:
            if not isinstance(cfg.get(key), str) or not cfg.get(key):
                cfg[key] = str(uuid.uuid4())
        cfg["_unreadable"] = False
        for key in bad:
            notices.append(
                f"config_type: \"{key}\" in {path} has the wrong type or is out of range "
                f"({data.get(key)!r}), so it was ignored and the default is used."
            )

    env_url = os.environ.get("N3MC_REDIS_URL")
    if env_url:
        cfg["redis_url"] = env_url
    cfg["_path"] = path
    cfg["_raw"] = raw
    cfg["_notices"] = []
    cfg["_shown_notices"] = set()
    for message in notices:
        add_notice(cfg, message)
    return cfg


# ── redis_url helpers ────────────────────────────────────────────────────────

def _url_parts(url: str):
    parts = urlsplit(url)
    if parts.scheme == "unix":
        return parts.path, None, parts
    host = parts.hostname or "localhost"
    port = parts.port or 6379  # raises ValueError for a non-numeric port
    return host, port, parts


def hostport(url: str) -> str:
    try:
        host, port, _ = _url_parts(url)
        return host if port is None else f"{host}:{port}"
    except (ValueError, TypeError, AttributeError):
        return "<unparseable redis_url>"


def redis_db(url: str) -> int:
    try:
        parts = urlsplit(url)
        for pair in parts.query.split("&"):
            if pair.startswith("db="):
                return int(pair[3:])
        if parts.scheme != "unix" and parts.path.strip("/"):
            return int(parts.path.strip("/"))
    except (ValueError, TypeError, AttributeError):
        pass
    return 0


def redis_display(url: str) -> str:
    """host:port/db without user or password; never echoes an unparseable input."""
    shown = hostport(url)
    if shown == "<unparseable redis_url>":
        return shown
    return f"{shown}/{redis_db(url)}"


def backend_hint(redis_url: str) -> str:
    return (
        f"Redis Stack is not reachable at {hostport(redis_url)}. If Docker itself is not running, start "
        "Docker (Docker Desktop) first. Then run: docker start redis-stack (first time: docker run -d "
        "--name redis-stack -p 127.0.0.1:6379:6379 redis/redis-stack-server:latest). The memory server "
        "reconnects automatically — no restart needed; just retry."
    )
