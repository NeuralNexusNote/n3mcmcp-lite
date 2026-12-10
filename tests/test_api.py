"""Layer 6: resident server endpoints and process management (spec §9)."""
import inspect
import json
import os
import threading
import time

import pytest
from fastapi.testclient import TestClient

from n3mc_mcp import cli, config, lite_hook, lite_stop_hook, paths, processor, tools
from n3mc_mcp.app import create_app
from n3mc_mcp.database import Database

import conftest


def client_for(cfg, db=None, **kwargs):
    kwargs.setdefault("shutdown", lambda: None)
    app = create_app(cfg, db or Database(cfg), preload=False, **kwargs)
    return TestClient(app, headers={"Host": f"127.0.0.1:{cfg['server_port']}"})


class TestHealth:
    def test_identity(self, cfg):
        body = client_for(cfg).get("/health").json()
        assert body["status"] == "ok" and body["root"] == paths.data_dir() and body["pid"] == os.getpid()
        assert len(body["code_version"]) == 16 and int(body["code_version"], 16) >= 0

    def test_code_version_follows_config(self, cfg):
        raw = cfg["_raw"]
        data = json.loads(raw)
        reordered = json.dumps(dict(reversed(list(data.items()))), indent=8).encode()
        assert cli.code_version(raw) == cli.code_version(reordered)
        data["min_score"] = 0.5
        assert cli.code_version(raw) != cli.code_version(json.dumps(data).encode())
        assert cli.code_version(None) != cli.code_version(b"{broken")


ENDPOINTS = [("get", "/health"), ("post", "/shutdown"), ("post", "/buffer"), ("post", "/search"),
             ("post", "/repair"), ("post", "/tools/list_memories")]


class TestHostHeader:
    @pytest.mark.parametrize("method,path", ENDPOINTS)
    def test_forbidden(self, cfg, method, path):
        client = client_for(cfg)
        port = cfg["server_port"]
        assert getattr(client, method)(path, headers={"Host": "evil.example"}).status_code == 403
        for origin in ("http://evil.example", "null"):
            headers = {"Host": f"127.0.0.1:{port}", "Origin": origin}
            assert getattr(client, method)(path, headers=headers).status_code == 403

    def test_local_names(self, cfg):
        client = client_for(cfg)
        for host in (f"127.0.0.1:{cfg['server_port']}", f"localhost:{cfg['server_port']}"):
            assert client.get("/health", headers={"Host": host}).status_code == 200

    def test_clients_send_no_origin(self):
        assert "Origin" not in inspect.getsource(cli._request)


class TestPlainDef:
    def test_plain_functions(self, cfg):
        app = create_app(cfg, Database(cfg), preload=False)
        found = {r.path: r.endpoint for r in app.routes if hasattr(r, "endpoint")}
        for path in ("/buffer", "/search", "/repair", "/tools/{name}"):
            assert not inspect.iscoroutinefunction(found[path])


class TestServerProcessEdgeCases:
    def test_server_on_another_port(self, cfg, monkeypatch):
        sent, started = [], []
        with open(paths.pid_path(), "w") as f:
            f.write("4242")
        monkeypatch.setattr(cli, "_is_own_server_process", lambda pid: pid == 4242)
        monkeypatch.setattr(cli, "_listen_ports", lambda pid: [5001, 5002])
        monkeypatch.setattr(cli, "_health", lambda port: {5001: {"root": "C:/other"},
                                                          5002: {"root": paths.data_dir()}}.get(port))
        monkeypatch.setattr(cli, "_request_shutdown", lambda port: sent.append(port) or 200)
        monkeypatch.setattr(cli, "_wait_port_free", lambda port, seconds=15: True)
        monkeypatch.setattr(cli, "_start_server", lambda cfg, wait: started.append(True) or True)
        assert cli.ensure_server(cfg) and sent == [5002] and started and not os.path.exists(paths.pid_path())

    @pytest.mark.parametrize("error", [SystemExit(1), RuntimeError("bind failed")])
    def test_failed_start_is_recorded(self, cfg, monkeypatch, error):
        def fail():
            raise error

        monkeypatch.setattr(cli, "_run_server", fail)
        with pytest.raises(type(error)):
            cli.run_server()
        assert os.path.exists(paths.start_failed_path()) and "server_start_failed" in cli._read_notices()
        monkeypatch.setattr(cli, "_popen", lambda *a, **k: pytest.fail("must not start again"))
        assert not cli.ensure_server(cfg, max_wait=0) and "could not start" in cli._SERVER_REASON

    def test_normal_end_records_nothing(self, monkeypatch):
        monkeypatch.setattr(cli, "_run_server", lambda: None)
        cli.run_server()
        assert not os.path.exists(paths.start_failed_path())

    def test_no_model_wait(self, monkeypatch):
        monkeypatch.setattr(processor, "_model", None)
        monkeypatch.setattr(processor, "MODEL_WAIT_SECONDS", 0.5)
        with processor._model_lock:
            started = time.monotonic()
            with processor.no_model_wait():
                assert processor.get_model("m") is None
            assert time.monotonic() - started < 0.2
            assert processor.get_model("m") is None and time.monotonic() - started >= 0.5

    def test_hook_requests_do_not_wait(self, api, db, monkeypatch):
        monkeypatch.setattr(processor, "embed_many", conftest.REAL["embed_many"])
        monkeypatch.setattr(processor, "_model", None)
        with processor._model_lock:
            started = time.monotonic()
            saved = api.post("/buffer", json={"content": "quick", "role": "user", "turn_id": "t",
                                             "no_model_wait": True}).json()
            api.post("/search", json={"query": "quick", "no_model_wait": True})
            assert time.monotonic() - started < 3
        assert saved["saved"] and not db.client.hexists("mem:" + saved["id"], "embedding")

    def test_only_hooks_send_the_flag(self, cfg, monkeypatch, capsys):
        bodies = []
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: True)
        monkeypatch.setattr(cli, "_post", lambda port, path, body, timeout=30: (
            bodies.append((path, body)) or (200, {"text": "block", "status": "saved"})))
        cli.main(["--search", "removed word"])
        assert "no_model_wait" not in bodies[-1][1] and bodies[-1][1]["query"] == "removed word"
        cli._hook_save(cfg, True, "x", "user", "s", "t")
        assert bodies[-1][1]["no_model_wait"] is True

    def test_later_save_clears_save_failed(self, cfg, monkeypatch):
        cli._notify("save_failed", "boom")
        monkeypatch.setattr(cli, "_post", lambda *a, **k: (200, {"status": "duplicate"}))
        cli._hook_save(cfg, True, "x", "user", "s", "t")
        assert "save_failed" not in cli._read_notices()

    def test_one_repair_at_a_time(self, cfg, db, monkeypatch):
        gate, release = threading.Event(), threading.Event()

        def slow_repair():
            gate.set()
            release.wait(5)
            return {"status": "ok"}

        monkeypatch.setattr(db, "repair", slow_repair)
        with client_for(cfg, db) as client:
            thread = threading.Thread(target=lambda: client.post("/repair", json={}))
            thread.start()
            assert gate.wait(5)
            assert client.post("/repair", json={}).json()["message"] == "repair already running"
            release.set()
            thread.join()

    def test_stop_entry_shares_the_timeout(self, monkeypatch):
        import io
        import subprocess
        import sys

        timeouts = []

        def run(command, **kwargs):
            timeouts.append(kwargs["timeout"])
            time.sleep(0.3)

        monkeypatch.setattr(subprocess, "run", run)
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"{}")))
        lite_stop_hook.main()
        assert timeouts[0] <= lite_hook.CHILD_TIMEOUT and timeouts[1] < timeouts[0] - 0.2


class TestBufferEndpoint:
    @pytest.mark.parametrize("role", ["user", "claude"])
    def test_prefix(self, api, db, role):
        reply = api.post("/buffer", json={"content": "from hook", "role": role, "turn_id": "t"}).json()
        assert reply["status"] == "saved"
        assert db.client.hget("mem:" + reply["id"], "content") == f"[{role}] from hook".encode()

    def test_redis_down(self, cfg):
        cfg["redis_url"] = "redis://127.0.0.1:1/0"
        response = client_for(cfg).post("/buffer", json={"content": "x", "role": "user"})
        assert response.status_code == 503 and "docker start redis-stack" in response.json()["reason"]


class TestSearchEndpoint:
    def test_block_and_limit(self, api):
        for index in range(15):
            api.post("/buffer", json={"content": f"limit row {index} " + "pad " * 80, "role": "user",
                                      "turn_id": str(index)})
        full = api.post("/search", json={"query": "limit row"}).json()["text"]
        assert full.startswith("# Recalled Memory Context\n") and len(full) > 3000
        cut = api.post("/search", json={"query": "limit row", "max_chars": 3000}).json()["text"]
        assert len(cut) < 3000 and "omitted" in cut

    def test_errors(self, api, cfg):
        response = api.post("/search", json={"query": "x", "since": "yesterday"})
        assert response.status_code == 400 and response.json()["detail"].startswith("Error: since must be")
        cfg["redis_url"] = "redis://127.0.0.1:1/0"
        down = client_for(cfg).post("/search", json={"query": "x"})
        assert down.status_code == 503 and "Redis Stack is not reachable" in down.json()["detail"]


class TestToolsEndpoint:
    @pytest.mark.parametrize("name,args", [
        ("search_memory", {"query": "tool"}), ("save_memory", {"content": "tool endpoint"}),
        ("list_memories", {}), ("delete_memory", {"id": "none"}),
        ("delete_memories_by_session", {"session_id": "none"}), ("repair_memory", {}),
        ("recall_thread", {"turn_id": "none"})])
    def test_nudge(self, api, name, args):
        api.post("/tools/search_memory", json={"query": "first"})  # the one-time notices go with this one
        bare = api.post(f"/tools/{name}?nudge=0", json=args).json()["text"]
        assert "_Reminder:" not in bare
        nudged = api.post(f"/tools/{name}", json=args).json()["text"]
        assert "_Reminder:" in nudged
        if name != "save_memory":
            assert nudged.startswith(bare)

    def test_unknown_and_non_object(self, api):
        assert api.post("/tools/nope?nudge=0", json={}).json()["text"] == "Error: unknown tool 'nope'"
        assert api.post("/tools/nope", json={}).json()["text"].endswith(tools._NUDGE_GENERIC)
        assert api.post("/tools/list_memories?nudge=0", json=[1]).json()["text"] == "_No memories stored._"
        assert api.post("/tools/list_memories?nudge=0", content=b"junk").status_code == 200

    def test_search_is_limited(self, api, cfg):
        cfg["context_max_chars"] = 2000
        api.post("/tools/save_memory", json={"content": "huge " * 2000})
        assert len(api.post("/tools/search_memory", json={"query": "huge"}).json()["text"]) <= 2000


class TestShutdown:
    def test_root(self, cfg):
        stopped = []
        client = client_for(cfg, shutdown=lambda: stopped.append(True))
        assert client.post("/shutdown", json={"root": "C:/elsewhere"}).status_code == 403 and not stopped
        assert client.post("/shutdown", json={"root": paths.data_dir()}).json() == {"status": "ok"} and stopped


class TestConcurrency:
    def test_parallel_saves_and_searches(self, api, db):
        failures = []

        def work(index):
            try:
                text = "shared text" if index % 2 else f"own text {index}"
                assert api.post("/buffer", json={"content": text, "role": "user", "turn_id": "t"}).status_code == 200
                assert api.post("/search", json={"query": "text"}).status_code == 200
            except Exception as exc:  # noqa: BLE001
                failures.append(exc)

        threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert not failures
        assert len([k for k in db.client.keys("mem:0*")]) == 5
