"""Layer 7: CLI commands and server management (spec §9, §13)."""
import io
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from n3mc_mcp import cli, config, paths

import conftest


def health(cfg, **changes):
    return {"status": "ok", "root": paths.data_dir(), "code_version": cli.code_version(cfg["_raw"]), "pid": 999,
            "redis": config.redis_display(cfg["redis_url"]), **changes}


class Fake:
    """Replaces the pieces of ensure_server that touch the outside world."""

    def __init__(self, monkeypatch, answers, own=False, shutdown_status=200):
        self.answers = list(answers)
        self.shutdowns, self.started, self.killed = [], [], []
        monkeypatch.setattr(cli, "_health", lambda port: self.answers.pop(0) if len(self.answers) > 1
                            else self.answers[0])
        monkeypatch.setattr(cli, "_is_own_server_process", lambda pid: own)
        monkeypatch.setattr(cli, "_request_shutdown", lambda port: self.shutdowns.append(port) or shutdown_status)
        monkeypatch.setattr(cli, "_wait_port_free", lambda port, seconds=15: shutdown_status == 200)
        monkeypatch.setattr(cli, "_start_server", lambda cfg, wait: self.started.append(True) or True)
        monkeypatch.setattr(cli, "_terminate", self.killed.append)
        monkeypatch.setattr(cli, "_listening_pid", lambda port: 999)
        monkeypatch.setattr(cli, "_listen_ports", lambda pid: [])


class TestServerDecision:
    def test_ok(self, cfg, monkeypatch):
        fake = Fake(monkeypatch, [health(cfg)])
        assert cli.ensure_server(cfg) and not fake.shutdowns and not fake.started

    def test_stale_is_replaced(self, cfg, monkeypatch):
        fake = Fake(monkeypatch, [health(cfg, code_version="0" * 16)])
        assert cli.ensure_server(cfg) and fake.shutdowns == [cfg["server_port"]] and fake.started

    def test_foreign_is_left_alone(self, cfg, monkeypatch):
        fake = Fake(monkeypatch, [health(cfg, root="C:/another")])
        assert not cli.ensure_server(cfg)
        assert not fake.shutdowns and not fake.started and "port_conflict" in cli._read_notices()

    def test_no_root_unconfirmed(self, cfg, monkeypatch):
        fake = Fake(monkeypatch, [{"status": "ok"}], own=False)
        assert not cli.ensure_server(cfg) and not fake.shutdowns and not fake.killed
        assert "(unknown: the server did not report its folder)" in cli._read_notices()["port_conflict"]["message"]

    def test_unknown_shutdown_endpoint_terminates_only_confirmed(self, cfg, monkeypatch):
        fake = Fake(monkeypatch, [{"status": "ok", "pid": 999}], own=True, shutdown_status=404)
        monkeypatch.setattr(cli, "_wait_port_free", lambda port, seconds=15: True)
        assert cli.ensure_server(cfg) and fake.shutdowns and fake.killed == [999]

    def test_dead_pid_file_does_not_wait(self, cfg, monkeypatch):
        fake = Fake(monkeypatch, [None], own=False)
        with open(paths.pid_path(), "w") as f:
            f.write("999999")
        started = time.monotonic()
        assert cli.ensure_server(cfg) and fake.started and not fake.killed
        assert time.monotonic() - started < 5 and not os.path.exists(paths.pid_path())


class Process:
    def __init__(self, returncode=None, pid=4321):
        self.returncode, self.pid = returncode, pid

    def poll(self):
        return self.returncode


class TestServerStart:
    def test_popen_arguments(self, cfg, monkeypatch):
        calls = []
        monkeypatch.setattr(cli, "_popen", lambda command, **kw: calls.append((command, kw)) or Process())
        assert not cli._start_server(cfg, 0)
        command, kwargs = calls[0]
        assert command[-3:] == ["-m", "n3mc_mcp.cli", "--run-server"]
        assert kwargs["stdin"] == kwargs["stdout"] == subprocess.DEVNULL
        assert kwargs["stderr"].name == paths.server_log_path()
        if os.name == "nt":
            assert kwargs["creationflags"] == subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        else:
            assert kwargs["start_new_session"]
        assert kwargs["env"]["N3MC_DATA_DIR"] == paths.data_dir()
        assert open(paths.pid_path()).read() == "4321"

    def test_early_exit(self, cfg, monkeypatch):
        spawned = []
        monkeypatch.setattr(cli, "_popen", lambda *a, **k: spawned.append(1) or Process(returncode=3))
        started = time.monotonic()
        assert not cli._start_server(cfg, 60) and time.monotonic() - started < 5
        assert "exit code 3" in cli._read_notices()["server_start_failed"]["message"]
        assert os.path.exists(paths.start_failed_path()) and not os.path.exists(paths.pid_path())
        assert not cli._start_server(cfg, 60) and len(spawned) == 1
        cli._on_server_ok(cfg, health(cfg))
        assert not os.path.exists(paths.start_failed_path()) and "server_start_failed" not in cli._read_notices()

    def test_old_log_is_emptied(self, cfg, monkeypatch):
        with open(paths.server_log_path(), "wb") as f:
            f.write(b"x" * (cli.SERVER_LOG_LIMIT + 1))
        monkeypatch.setattr(cli, "_popen", lambda *a, **k: Process())
        cli._start_server(cfg, 0)
        assert os.path.getsize(paths.server_log_path()) == 0

    def test_still_starting_is_not_replaced(self, cfg, monkeypatch):
        with open(paths.pid_path(), "w") as f:
            f.write("999")
        monkeypatch.setattr(cli, "_is_own_server_process", lambda pid: True)
        monkeypatch.setattr(cli, "_listen_ports", lambda pid: [])
        monkeypatch.setattr(cli, "_popen", lambda *a, **k: pytest.fail("no second server"))
        assert not cli.ensure_server(cfg, max_wait=1) and cli._SERVER_REASON == cli.STARTING_REASON
        assert open(paths.pid_path()).read() == "999"

    def test_empty_pid_file_means_starting(self, cfg, monkeypatch):
        open(paths.pid_path(), "w").close()
        monkeypatch.setattr(cli, "_popen", lambda *a, **k: pytest.fail("no second server"))
        assert not cli.ensure_server(cfg, max_wait=0) and os.path.exists(paths.pid_path())


    def test_leftover_pid_file_does_not_block_the_replacement(self, cfg, monkeypatch):
        """A stale server was stopped but its PID file stayed behind."""
        with open(paths.pid_path(), "w") as f:
            f.write("999999")
        spawned = []
        monkeypatch.setattr(cli, "_popen", lambda *a, **k: spawned.append(1) or Process())
        monkeypatch.setattr(cli, "_is_own_server_process", lambda pid: False)
        assert not cli._start_server(cfg, 0) and spawned == [1]
        assert open(paths.pid_path()).read() == "4321"


class TestServerCwd:
    def test_data_folder(self, cfg, monkeypatch, tmp_path):
        calls = []
        monkeypatch.setattr(cli, "_popen", lambda command, **kw: calls.append(kw["cwd"]) or Process())
        monkeypatch.chdir(tmp_path)
        cli._start_server(cfg, 0)
        os.remove(paths.pid_path())
        monkeypatch.chdir(conftest.REPO)
        cli._start_server(cfg, 0)
        assert paths.same_path(calls[0], paths.data_dir()) and paths.same_path(calls[1], str(conftest.REPO))


class TestStaleServerUnstoppable:
    def run(self, cfg, monkeypatch, second):
        fake = Fake(monkeypatch, [health(cfg, code_version="old"), second], shutdown_status=403)
        return cli.ensure_server(cfg), fake

    def test_now_ok(self, cfg, monkeypatch):
        assert self.run(cfg, monkeypatch, health(cfg))[0]

    def test_gone(self, cfg, monkeypatch):
        ready, fake = self.run(cfg, monkeypatch, None)
        assert ready and fake.started

    def test_still_old(self, cfg, monkeypatch, capsys):
        ready, fake = self.run(cfg, monkeypatch, health(cfg, code_version="old"))
        assert not ready and not fake.started and cli._SERVER_REASON == cli.OLD_SERVER_REASON
        assert "stale_server" in cli._read_notices()
        block = cli._search_block(cfg, False, {"query": "q"})
        assert "an old N3MC Lite memory server could not be stopped" in block


class TestNoProxy:
    def test_direct(self, monkeypatch):
        hits = []

        def serve(name):
            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    hits.append(name)
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"status": "ok"}')

                def log_message(self, *a):
                    pass

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            return server

        target, proxy = serve("server"), serve("proxy")
        try:
            for name in ("HTTP_PROXY", "http_proxy"):
                monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.server_address[1]}")
            for name in ("NO_PROXY", "no_proxy"):
                monkeypatch.delenv(name, raising=False)
            assert conftest.REAL["get"](target.server_address[1], "/health") == (200, {"status": "ok"})
            assert hits == ["server"]
        finally:
            target.shutdown()
            proxy.shutdown()


class TestCommands:
    @pytest.fixture
    def sent(self, monkeypatch):
        calls = []
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: True)
        monkeypatch.setattr(cli, "_post", lambda port, path, body, timeout=30: (
            calls.append((path, body)) or (200, {"text": "ANSWER"})))
        return calls

    def test_search(self, sent, capsys):
        assert cli.main(["--search", "kw", "--since", "2026-11-01", "--until", "2026-11-02", "--limit", "3"]) == 0
        assert sent == [("/search", {"query": "kw", "since": "2026-11-01", "until": "2026-11-02", "limit": 3})]
        assert capsys.readouterr().out == "ANSWER\n"

    @pytest.mark.parametrize("argv,path,body", [
        (["--buffer", "note"], "save_memory", {"content": "note", "agent_name": "claude-code"}),
        (["--buffer", "n", "--agent-name", "a", "--session-id", "s", "--turn-id", "t", "--importance", "2"],
         "save_memory", {"content": "n", "agent_name": "a", "session_id": "s", "turn_id": "t", "importance": "2"}),
        (["--list", "--limit", "5"], "list_memories", {"limit": 5}),
        (["--recall-thread", "T", "--before", "1", "--after", "0", "--session-id", "s"], "recall_thread",
         {"turn_id": "T", "before": 1, "after": 0, "session_id": "s"}),
        (["--delete", "ID"], "delete_memory", {"id": "ID"}),
        (["--delete-session", "S"], "delete_memories_by_session", {"session_id": "S"}),
        (["--repair"], "repair_memory", {})])
    def test_tools(self, sent, capsys, argv, path, body):
        assert cli.main(argv) == 0
        assert sent == [(f"/tools/{path}?nudge=0", body)] and capsys.readouterr().out == "ANSWER\n"

    def test_buffer_stdin(self, sent, monkeypatch):
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO("標準入力".encode()), encoding="utf-8"))
        cli.main(["--buffer", "-"])
        assert sent[0][1]["content"] == "標準入力"

    @pytest.mark.parametrize("flag,value", [("--since", "yesterday"), ("--until", "9999-12-31"),
                                            ("--since", "2026-13-01"), ("--since", "1969-12-31")])
    def test_bad_time(self, sent, capsys, flag, value):
        if value in ("9999-12-31", "1969-12-31") and os.name != "nt":
            pytest.skip("convertible on this platform")
        assert cli.main(["--search", "x", flag, value]) == 2
        captured = capsys.readouterr()
        assert captured.err.startswith(f"Error: {flag[2:]} must be an ISO 8601") and captured.err.count("\n") == 1
        assert captured.out == "" and not sent

    def test_without_server(self, monkeypatch, capsys, rconn):
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: False)
        cli.main(["--list"])
        out = capsys.readouterr().out
        assert out.startswith("Error: memory backend unreachable. The N3MC Lite memory server is not available")
        assert "_Reminder" not in out
        cli.main(["--buffer", "offline note"])
        reply = json.loads(capsys.readouterr().out)
        assert reply["saved"] and reply["warning"] == "embedding_unavailable" and "without a vector" in reply["detail"]
        cli.main(["--search", "offline"])
        assert "_(memory search unavailable:" in capsys.readouterr().out

    def test_one_command_only(self):
        with pytest.raises(SystemExit) as exit_info:
            cli.main(["--list", "--repair"])
        assert exit_info.value.code == 2


class TestServerPidAndIdentity:
    def test_write_own_pid(self):
        cli._write_own_pid()
        assert open(paths.pid_path()).read() == str(os.getpid())
        with open(paths.pid_path(), "w") as f:
            f.write("1")
        cli._write_own_pid()
        assert open(paths.pid_path()).read() == str(os.getpid())
        cli.remove_pid_file_if_own(123)
        assert os.path.exists(paths.pid_path())
        cli.remove_pid_file_if_own()
        assert not os.path.exists(paths.pid_path())

    def test_run_server_order(self, monkeypatch):
        import uvicorn

        from n3mc_mcp import app as app_module
        from n3mc_mcp import database, processor

        events = []
        monkeypatch.setattr(cli, "_write_own_pid", lambda: events.append("pid"))
        monkeypatch.setattr(cli, "code_version", lambda raw: events.append("version") or "v1")
        monkeypatch.setattr(database.Database, "ensure_connected", lambda self: events.append("redis"))
        monkeypatch.setattr(processor, "import_backend", lambda: events.append("import"))
        monkeypatch.setattr(app_module, "create_app",
                            lambda cfg, db, code_version=None: events.append(code_version) or "app")
        monkeypatch.setattr(uvicorn, "run", lambda app, **kw: events.append(("listen", kw["port"], kw["log_level"])))
        cli._run_server()
        assert events == ["pid", "version", "redis", "import", "v1", "pid", ("listen", conftest.TEST_PORT, "error")]

    def test_mismatch_is_cleared(self, cfg):
        cli._on_server_ok(cfg, health(cfg, redis="10.0.0.9:6379/0"))
        assert "redis_url_mismatch" in cli._read_notices()
        cli._on_server_ok(cfg, health(cfg))
        assert "redis_url_mismatch" not in cli._read_notices()


class TestForeignPort:
    def test_behaviour(self, cfg, rconn, monkeypatch, capsys):
        monkeypatch.setattr(cli, "_health", lambda port: health(cfg, root="C:/another"))
        cli.main(["--search", "x"])
        out = capsys.readouterr().out
        assert f"another N3MC folder's server is using port {cfg['server_port']}" in out
        cli.main(["--list"])
        assert "another N3MC folder's server" in capsys.readouterr().out
        cli.main(["--delete", "id"])
        assert json.loads(capsys.readouterr().out)["status"] == "error"
        cli._hook_save(cfg, cli.ensure_server(cfg), "direct", "user", "s", "t")
        assert len(rconn.keys("mem:0*")) == 1


class TestStop:
    def run(self, monkeypatch, cwd):
        payload = json.dumps({"cwd": str(cwd)}).encode()
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(payload), encoding="utf-8"))
        cli.main(["--stop"])

    def rules(self, folder):
        return folder / ".claude" / "rules" / "n3mc-lite-behavior.md"

    def test_housekeeping(self, monkeypatch, tmp_path, capsys):
        old, new = paths.turn_id_path("old"), paths.turn_id_path("new")
        for path in (old, new):
            open(path, "w").close()
        past = time.time() - 31 * 86400
        os.utime(old, (past, past))
        with open(paths.audit_log_path(), "w") as f:
            f.write("x" * 100)
        monkeypatch.setattr(cli, "AUDIT_ROTATE_BYTES", 50)
        monkeypatch.setattr(cli, "_request_shutdown", lambda port: pytest.fail("--stop must not stop the server"))
        project = tmp_path / "project"
        project.mkdir()
        self.run(monkeypatch, project)
        assert capsys.readouterr().out == ""
        assert self.rules(project).exists() and not os.path.exists(old) and os.path.exists(new)
        assert os.path.exists(paths.audit_log_path() + ".1") and not os.path.exists(paths.audit_log_path())

    def test_home_is_skipped(self, monkeypatch, tmp_path):
        home = tmp_path / "home"
        self.run(monkeypatch, home)
        assert not self.rules(home).exists()
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(home))
        self.run(monkeypatch, tmp_path)
        assert not self.rules(home).exists() and not self.rules(tmp_path).exists()

    def test_project_dir_wins(self, monkeypatch, tmp_path):
        root, sub = tmp_path / "root", tmp_path / "root" / "sub"
        sub.mkdir(parents=True)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
        self.run(monkeypatch, sub)
        assert self.rules(root).exists() and not self.rules(sub).exists()
