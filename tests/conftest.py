"""Shared fixtures (spec §9): an isolated data folder and home, the test Redis only, fake embeddings."""
import array
import hashlib
import json
import math
import os
import socket
import subprocess
import uuid
from pathlib import Path

import pytest

from n3mc_mcp import cli, config, processor

REPO = Path(__file__).resolve().parent.parent
REDIS_TEST_URL = os.environ.get("N3MC_REDIS_TEST_URL", "")
MARKER = "__n3mc_test_db__"

# Read before any fixture replaces HOME.
REAL_HF_HOME = os.environ.get("HF_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "huggingface")


def live_redis_urls(home: str = None) -> set:
    """The URLs that hold the user's memories: the suite never flushes them."""
    urls = set()
    if os.environ.get("N3MC_REDIS_URL"):
        urls.add(os.environ["N3MC_REDIS_URL"])
    path = os.path.join(home or os.path.expanduser("~"), ".n3mc-workingmemory", "config.json")
    try:
        with open(path, encoding="utf-8-sig") as f:
            urls.add(json.load(f).get("redis_url", "redis://localhost:6379/0"))
    except (OSError, ValueError, AttributeError):
        pass
    return urls


LIVE_URLS = live_redis_urls()


def _endpoint(url: str) -> str:
    return config.redis_display(url).replace("localhost", "127.0.0.1")


def test_url_problem(url: str, live: set):
    if not url:
        return "N3MC_REDIS_TEST_URL is not set"
    if any(_endpoint(url) == _endpoint(other) for other in live):
        return "N3MC_REDIS_TEST_URL is the same Redis as the live redis_url"
    return None


def flush_test_db(client) -> None:
    """Flush only an empty DB or one that carries the test marker."""
    if client.dbsize() and not client.exists(MARKER):
        pytest.skip("N3MC_REDIS_TEST_URL points at a Redis that holds data and is not marked as a test DB")
    client.flushdb()
    client.set(MARKER, 1)


def fake_vector(text: str, dim: int = 768) -> bytes:
    """A deterministic bag of tokens: equal texts give cos 1, unrelated texts about 0."""
    values = [0.0] * dim
    body = processor.strip_role_prefix(text)
    for token in processor.prepare_query(body).lower().split() or [body]:
        digest = hashlib.sha256(token.encode("utf-8", "replace")).digest()
        values[int.from_bytes(digest[:4], "big") % dim] += 1.0
    norm = math.sqrt(sum(v * v for v in values)) or 1.0
    return array.array("f", [v / norm for v in values]).tobytes()


def fake_embed_many(texts, kind, model_name):
    return [fake_vector(t) for t in texts]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


TEST_PORT = free_port()
REAL = {"get": cli._get, "post": cli._post, "shutdown": cli._request_shutdown, "popen": subprocess.Popen,
        "embed_many": processor.embed_many}


def write_config(folder, **values) -> None:
    data = {"owner_id": str(uuid.uuid4()), "local_id": str(uuid.uuid4()),
            "redis_url": REDIS_TEST_URL or "redis://127.0.0.1:1/0", "server_port": TEST_PORT}
    data.update(values)
    Path(folder).mkdir(parents=True, exist_ok=True)
    (Path(folder) / "config.json").write_text(json.dumps(data), encoding="utf-8")


def _refuse(*_args, **_kwargs):
    raise ConnectionRefusedError("faked: no server in this test")


def _no_popen(*_args, **_kwargs):
    raise OSError("faked: this test does not start a server")


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("N3MC_DATA_DIR", str(data))
    for name in ("N3MC_REDIS_URL", "N3MC_SESSION_ID", "N3MC_AGENT_NAME", "N3MC_AUDIT_TS", "CLAUDE_PROJECT_DIR"):
        monkeypatch.delenv(name, raising=False)
    write_config(data)
    monkeypatch.setattr(cli, "_get", _refuse)
    monkeypatch.setattr(cli, "_post", _refuse)
    monkeypatch.setattr(cli, "_request_shutdown", _refuse)
    monkeypatch.setattr(cli, "_popen", _no_popen)
    monkeypatch.setattr(cli, "_SERVER_REASON", cli.STARTING_REASON)
    # The real model is never loaded here (the slow tests put embed_many back).
    monkeypatch.setattr(processor, "load_in_background", lambda name: None)
    monkeypatch.setattr(processor, "_model_error", None)
    return data


@pytest.fixture
def data_dir(isolate):
    return isolate


@pytest.fixture
def fake_embeddings(monkeypatch):
    monkeypatch.setattr(processor, "embed_many", fake_embed_many)


@pytest.fixture
def cfg(isolate):
    return config.load_config()


@pytest.fixture
def redis_client():
    problem = test_url_problem(REDIS_TEST_URL, LIVE_URLS)
    if problem:
        pytest.skip(problem)
    from n3mc_mcp.database import create_client

    client = create_client(REDIS_TEST_URL)
    try:
        client.ping()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"the test Redis is not reachable: {exc}")
    flush_test_db(client)
    yield client
    flush_test_db(client)
    client.close()


@pytest.fixture
def rconn(redis_client, fake_embeddings):
    return redis_client


@pytest.fixture
def db(cfg, rconn):
    from n3mc_mcp.database import Database

    database = Database(cfg, default_session="test-session")
    assert database.ensure_connected() == "ok"
    yield database
    database.client.close()


@pytest.fixture
def runner(cfg, db):
    from n3mc_mcp.tools import ToolRunner

    return ToolRunner(cfg, db)


@pytest.fixture
def api(cfg, db):
    from fastapi.testclient import TestClient

    from n3mc_mcp.app import create_app

    app = create_app(cfg, db, shutdown=lambda: None, preload=False)
    with TestClient(app, headers={"Host": f"127.0.0.1:{cfg['server_port']}"},
                    base_url=f"http://127.0.0.1:{cfg['server_port']}") as client:
        yield client


@pytest.fixture
def served(api, cfg, monkeypatch):
    """The CLI and the hooks talk to the TestClient as if it were the resident server."""
    calls = []

    def post(port, path, body, timeout=30):
        calls.append((path, body))
        response = api.post(path, json=body)
        return response.status_code, response.json()

    monkeypatch.setattr(cli, "_post", post)
    monkeypatch.setattr(cli, "ensure_server", lambda cfg, max_wait=60: True)
    return calls
