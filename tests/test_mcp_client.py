"""Layer 8: the MCP thin client (spec §9, §4.6)."""
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from n3mc_mcp import cli, config, paths, server, tools
from n3mc_mcp.instructions import INSTRUCTIONS
from n3mc_mcp.tooldefs import TOOLS

import conftest
from conftest import REPO


def run_tool(name, args=None, client_name=None):
    return asyncio.run(server.call_tool(name, args, client_name))[0].text


def data(text):
    return json.JSONDecoder().raw_decode(text)[0]


@pytest.fixture(autouse=True)
def fresh_config(monkeypatch):
    monkeypatch.setattr(server, "_config", None)


class TestThinNames:
    def test_scripts_and_version(self):
        text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
        for name in ("n3mc-workingmemory", "n3mc-mcp-lite", "n3memorycore-mcp-lite"):
            assert f'{name} = "n3mc_mcp.__main__:run"' in text
        assert 'version = "2.3.0"' in text and '"mcp>=1.0.0,<2.0.0"' in text
        assert server.build_server().name == "n3mc-workingmemory"


class TestThinTools:
    def test_definitions_and_instructions(self):
        assert asyncio.run(server.list_tools()) is TOOLS and len(TOOLS) == 7
        built = server.build_server()
        options = built.create_initialization_options()
        assert options.instructions == INSTRUCTIONS and options.server_version == "2.3.0"
        assert options.capabilities.tools.listChanged is False

    def test_matches_the_spec(self):
        spec = (REPO / "N3MemoryCore_v2.3.0_MCP_Spec_EN.md").read_text(encoding="utf-8").replace("\r\n", "\n")
        assert "`````text\n" + INSTRUCTIONS + "`````" in spec
        for tool in TOOLS:
            assert f'name="{tool.name}"' in spec

    @pytest.mark.parametrize("accepts", [True, False])
    def test_validation_is_off(self, monkeypatch, accepts):
        seen = []

        def call_tool(self, **kwargs):
            if kwargs and not accepts:
                raise TypeError("unexpected keyword")
            seen.append(kwargs)
            return lambda handler: handler

        monkeypatch.setattr(server.Server, "call_tool", call_tool)
        server.build_server()
        assert seen == ([{"validate_input": False}] if accepts else [{}])


class TestForwarding:
    @pytest.fixture
    def sent(self, monkeypatch):
        calls = []
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: True)
        monkeypatch.setattr(cli, "_post", lambda port, path, body, timeout=30: (
            calls.append((path, body)) or (200, {"text": "答え\n\n---\n_r_"})))
        return calls

    @pytest.mark.parametrize("tool", [t.name for t in TOOLS])
    def test_as_is(self, sent, tool):
        assert run_tool(tool, {"k": 1}) == "答え\n\n---\n_r_"
        assert sent[0][0] == f"/tools/{tool}?nudge=1" and sent[0][1]["k"] == 1

    def test_session_and_agent(self, sent, monkeypatch):
        run_tool("save_memory", {"content": "c"}, "desk-client")
        run_tool("search_memory", {"query": "q"})
        run_tool("search_memory", {"query": "q", "session_id": "mine"})
        run_tool("list_memories", {})
        assert sent[0][1]["session_id"] == sent[1][1]["session_id"] == server.PROCESS_SESSION
        assert sent[0][1]["agent_name"] == "desk-client" and sent[2][1]["session_id"] == "mine"
        assert "session_id" not in sent[3][1]
        monkeypatch.setenv("N3MC_AGENT_NAME", "  env-agent ")
        monkeypatch.setenv("N3MC_SESSION_ID", "env-session")
        run_tool("save_memory", {"content": "c", "agent_name": "  "}, "desk-client")
        assert sent[-1][1]["agent_name"] == "env-agent" and sent[-1][1]["session_id"] == "env-session"
        monkeypatch.delenv("N3MC_AGENT_NAME")
        run_tool("save_memory", {"content": "c", "agent_name": "  "}, " ")
        assert "agent_name" not in sent[-1][1]

    def test_unknown_and_exception(self, sent, monkeypatch):
        assert run_tool("nope") == "Error: unknown tool 'nope'" + tools._NUDGE_GENERIC and not sent

        def boom(*a):
            raise RuntimeError("inside")

        monkeypatch.setattr(cli, "forward_tool", boom)
        result = asyncio.run(server.call_tool("list_memories", {}))
        assert result[0].text == "Error: inside" + tools._NUDGE_GENERIC and not hasattr(result[0], "isError")

    def test_importance_reaches_the_server(self, served):
        text = run_tool("save_memory", {"content": "x", "importance": "nan"})
        assert data(text)["reason"] == "importance must be numeric (got nan)"


class TestThinNoServer:
    @pytest.mark.parametrize("reason", [cli.STARTING_REASON, "the memory server could not start; see log",
                                        "another N3MC folder's server is using port 1"])
    def test_direct_save_and_errors(self, rconn, monkeypatch, reason):
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: False)
        monkeypatch.setattr(cli, "_SERVER_REASON", reason)
        text = run_tool("save_memory", {"content": f"offline {reason}"})
        reply = data(text)
        assert reply["saved"] and reply["warning"] == "embedding_unavailable" and reason in reply["detail"]
        assert text.endswith(tools._NUDGE_AFTER_SAVE)
        assert not rconn.hexists("mem:" + reply["id"], "embedding")
        for name in ("search_memory", "list_memories", "recall_thread"):
            assert run_tool(name, {"query": "q"}) == (
                f"Error: memory backend unreachable. The N3MC Lite memory server is not available ({reason}). "
                "It is started automatically; retry in a minute." + tools._NUDGE_GENERIC)
        assert data(run_tool("repair_memory"))["status"] == "error"
        assert "Nothing was deleted" in data(run_tool("delete_memory", {"id": "x"}))["reason"]

    def test_redis_down_too(self, data_dir, monkeypatch):
        conftest.write_config(data_dir, redis_url="redis://127.0.0.1:1/0")
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: False)
        text = run_tool("save_memory", {"content": "x"})
        assert data(text)["status"] == "error" and "docker start redis-stack" in data(text)["reason"]
        assert text.endswith(tools._NUDGE_GENERIC)

    @pytest.mark.parametrize("name,argv", [("delete_memory", ["--delete", "x"]),
                                           ("delete_memories_by_session", ["--delete-session", "x"])])
    def test_delete_states(self, monkeypatch, capsys, name, argv):
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: True)

        def reply_with(effect):
            def post(*a, **k):
                if isinstance(effect, Exception):
                    raise effect
                return 200, {"text": effect}

            monkeypatch.setattr(cli, "_post", post)
            tool_text = data(run_tool(name, {"id": "x", "session_id": "x"}))
            cli.main(argv)
            return tool_text, data(capsys.readouterr().out)

        for text in reply_with(ConnectionRefusedError("no")):
            assert text["status"] == "error" and "Nothing was deleted" in text["reason"]
        for text in reply_with('{"status": "deleted"}'):
            assert text == {"status": "deleted"}
        for text in reply_with(TimeoutError("timed out")):
            assert text["status"] == "unknown" and "may have completed" in text["reason"]


class TestRedisDisplayAndCodeVersion:
    def test_display(self, cfg):
        assert config.redis_display("redis://user:secret@host:6380/2") == "host:6380/2"
        bad = "redis://u:secret@host:abc/0"
        assert config.redis_display(bad) == "<unparseable redis_url>"
        cfg["redis_url"] = bad
        cli._on_server_ok(cfg, {"redis": "h:1/0"})
        from fastapi.testclient import TestClient

        from n3mc_mcp.app import create_app
        from n3mc_mcp.database import Database

        client = TestClient(create_app(cfg, Database(cfg), preload=False))
        shown = client.get("/health", headers={"Host": f"127.0.0.1:{cfg['server_port']}"}).text
        for text in (shown, Path(paths.notices_path()).read_text(), Path(paths.audit_log_path()).read_text()):
            assert "secret" not in text

    def test_server_matches_client_after_fill(self, data_dir):
        server_cfg = config.load_config()  # completes the file
        client_cfg = config.load_config()
        version = cli.code_version(server_cfg["_raw"])
        assert cli.code_version(client_cfg["_raw"]) == version
        stored = json.loads((data_dir / "config.json").read_text())
        stored["min_score"] = 0.4
        (data_dir / "config.json").write_text(json.dumps(stored), encoding="utf-8")
        changed = config.load_config()
        answer = {"root": paths.data_dir(), "code_version": version}
        assert cli._health_decision(answer, cli.code_version(changed["_raw"])) == "stale"
        answer["code_version"] = cli.code_version(changed["_raw"])
        assert cli._health_decision(answer, cli.code_version(config.load_config()["_raw"])) == "ok"

    @pytest.mark.parametrize("answer,shutdown,free,code,expected", [
        ("own", 200, True, 0, "Stopped the N3MC Lite server (pid 5)."),
        (None, 200, True, 0, "No N3MC Lite server of this data folder is running."),
        ("other", 200, True, 0, "No N3MC Lite server of this data folder is running."),
        ("own", 200, False, 1, "Could not stop the N3MC Lite server (pid 5)"),
        ("own", None, False, 1, "Could not stop the N3MC Lite server (pid 5)"),
        ("own", None, True, 0, "Stopped the N3MC Lite server (pid 5).")])
    def test_stop_server(self, monkeypatch, capsys, answer, shutdown, free, code, expected):
        roots = {"own": paths.data_dir(), "other": "C:/other"}
        monkeypatch.setattr(cli, "_health", lambda port: {"root": roots[answer], "pid": 5} if answer else None)

        def request(port):
            assert answer == "own", "never stop another folder's server"
            if shutdown is None:
                raise OSError("failed")
            return shutdown

        monkeypatch.setattr(cli, "_request_shutdown", request)
        monkeypatch.setattr(cli, "_wait_port_free", lambda port, seconds=15: free)
        assert cli.main(["--stop-server"]) == code
        captured = capsys.readouterr()
        assert expected in captured.out + captured.err


class TestThinStart:
    def test_background_and_every_call(self, monkeypatch):
        calls, release = [], threading.Event()

        def ensure(cfg, max_wait=60):
            calls.append(threading.current_thread().name)
            release.wait(5)
            return False

        monkeypatch.setattr(cli, "ensure_server", ensure)
        started = time.monotonic()
        server._start_in_background()
        assert time.monotonic() - started < 1
        while not calls and time.monotonic() - started < 5:  # the background thread is inside ensure_server
            time.sleep(0.01)
        release.set()
        run_tool("list_memories")
        run_tool("list_memories")
        assert len(calls) == 3 and calls[0] == "n3mc-ensure-server"

    def test_never_shuts_down(self):
        source = Path(server.__file__).read_text(encoding="utf-8")
        assert "/shutdown" not in source and "_request_shutdown" not in source and "stop_server" not in source


def mcp_lines(env, *messages):
    process = subprocess.Popen([sys.executable, "-m", "n3mc_mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, cwd=str(REPO), env=env)
    try:
        replies = []
        for message in messages:
            process.stdin.write((json.dumps(message) + "\n").encode())
            process.stdin.flush()
            if "id" in message:
                replies.append(json.loads(process.stdout.readline()))
        rest, _ = process.communicate(timeout=30)
        return replies, rest
    finally:
        if process.poll() is None:
            process.kill()


class TestThinNoModel:
    def environment(self, data_dir):
        (data_dir / "server_start_failed").write_text("x", encoding="utf-8")  # do not start a server
        return dict(os.environ)

    def test_no_heavy_imports(self, data_dir):
        code = ("import sys, asyncio; from n3mc_mcp import server; server.build_server();"
                "asyncio.run(server.call_tool('nope', {}));"
                "print([m for m in ('torch', 'sentence_transformers', 'redis') if m in sys.modules])")
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, cwd=str(REPO), timeout=60)
        assert done.stdout.decode().strip() == "[]"

    def test_empty_stdin(self, data_dir):
        done = subprocess.run([sys.executable, "-m", "n3mc_mcp"], input=b"", capture_output=True, cwd=str(REPO),
                              env=self.environment(data_dir), timeout=60)
        assert done.stdout == b""

    def test_initialize_and_list(self, data_dir):
        replies, rest = mcp_lines(
            self.environment(data_dir),
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        first, second = replies
        assert first["result"]["serverInfo"] == {"name": "n3mc-workingmemory", "version": "2.3.0"}
        assert first["result"]["protocolVersion"] == "2025-06-18" and first["result"]["instructions"] == INSTRUCTIONS
        assert len(second["result"]["tools"]) == 7 and rest == b""


@pytest.mark.slow
class TestThinSubprocess:
    def test_round_trip(self, data_dir, rconn, monkeypatch):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        model = Path(conftest.REAL_HF_HOME) / "hub" / "models--intfloat--multilingual-e5-base"
        if not model.exists():
            pytest.skip("the model is not in the Hugging Face cache")
        port = conftest.free_port()
        conftest.write_config(data_dir, server_port=port)
        env = dict(os.environ, HF_HOME=conftest.REAL_HF_HOME)

        async def talk():
            parameters = StdioServerParameters(command=sys.executable, args=["-m", "n3mc_mcp"], env=env,
                                               cwd=str(REPO))
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as session:
                    started = time.monotonic()
                    await session.initialize()
                    initialize_seconds = time.monotonic() - started
                    listed = await session.list_tools()
                    saved = None
                    for _ in range(30):
                        saved = (await session.call_tool("save_memory", {"content": "subprocess round trip"})
                                 ).content[0].text
                        if "memory server was not available" not in saved:
                            break
                        await asyncio.sleep(2)
                    found = (await session.call_tool("search_memory", {"query": "round trip"})).content[0].text
                    return initialize_seconds, len(listed.tools), saved, found

        monkeypatch.setattr(cli, "_get", conftest.REAL["get"])
        monkeypatch.setattr(cli, "_post", conftest.REAL["post"])
        monkeypatch.setattr(cli, "_request_shutdown", conftest.REAL["shutdown"])
        monkeypatch.setattr(cli, "_popen", conftest.REAL["popen"])
        try:
            seconds, count, saved, found = asyncio.run(talk())
            assert count == 7 and data(saved)["saved"] and "subprocess round trip" in found
            assert seconds < 2.5
            if cli._health(port) is None:  # the client's job object ended it too
                assert cli.ensure_server(config.load_config())
            assert cli._health(port)["root"] == paths.data_dir()
        finally:
            assert cli.main(["--stop-server"]) == 0
