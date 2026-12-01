"""Layer 5: hook flow, role prefixes, direct save (spec §9 Layer 5). Stand-in embeddings."""
import io
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

import pytest

from n3mc_mcp import cli, context, lite_hook, lite_stop_hook, paths
from n3mc_mcp import database as D
from n3mc_mcp import processor as P

HEAD = "# Recalled Memory Context\nSource: N3MC Lite (7-day working memory)"


def _audit():
    try:
        return [json.loads(line) for line in open(paths.audit_path(), encoding="utf-8")]
    except OSError:
        return []


def _submit(prompt, session="sess-1", transcript=None, **extra):
    payload = {"session_id": session, "prompt": prompt, "cwd": os.getcwd(), "hook_event_name": "UserPromptSubmit"}
    if transcript:
        payload["transcript_path"] = str(transcript)
    payload.update(extra)
    return cli.hook_submit(json.dumps(payload))


def _stop(message, session="sess-1"):
    cli.save_claude_turn(json.dumps({"session_id": session, "last_assistant_message": message}))


def _records(rconn):
    out = []
    for k in rconn.scan_iter("mem:*"):
        if k.startswith(b"mem:sha:"):
            continue
        h = rconn.hgetall(k)
        out.append({kk.decode(): vv for kk, vv in h.items() if kk != b"embedding"})
    return out


class _StdIO:
    def __init__(self, text):
        self.buffer = io.BytesIO(text.encode("utf-8"))


class TestAuditFirst:
    @pytest.mark.parametrize("entry,name", [(lite_hook, "UserPromptSubmit"), (lite_stop_hook, "Stop")])
    def test_first_and_always(self, monkeypatch, entry, name):
        order = []
        real = lite_hook.audit_first
        monkeypatch.setattr(entry, "audit_first", lambda h, raw: (order.append("audit"), real(h, raw)))
        monkeypatch.setattr(entry, "run_step", lambda *a, **k: order.append("step"))
        monkeypatch.setattr(sys, "stdin", _StdIO("not json " + "x" * 5000))
        assert entry.main() == 0
        assert order[0] == "audit"
        rec = _audit()[-1]
        assert rec["hook"] == name and len(rec["raw"]) == 4096 and rec["payload"]["raw"].startswith("not json")

    def test_audit_failure_does_not_stop(self, monkeypatch):
        monkeypatch.setattr(paths, "audit_path", lambda: os.path.join(paths.data_dir(), "no", "such", "x"))
        monkeypatch.setattr(paths, "ensure_data_dir", lambda: (_ for _ in ()).throw(OSError("nope")))
        steps = []
        monkeypatch.setattr(lite_hook, "run_step", lambda *a, **k: steps.append(a))
        monkeypatch.setattr(sys, "stdin", _StdIO('{"prompt": "x"}'))
        assert lite_hook.main() == 0 and steps


class TestTurnIdHandoff:
    def test_handoff(self, server, rconn):
        _submit("first question")
        turn = open(paths.turn_id_path("sess-1"), encoding="utf-8").read()
        _stop("first answer")
        recs = {r["content"].decode(): r for r in _records(rconn)}
        assert recs["[user] first question"]["turn_id"].decode() == turn
        assert recs["[claude] first answer"]["turn_id"].decode() == turn
        assert open(paths.turn_id_path("sess-1"), encoding="utf-8").read() == turn

    def test_file_name_sanitized(self):
        p = paths.turn_id_path("a/b:c" + "x" * 100)
        assert os.path.basename(p) == "turn_id_" + ("a_b_c" + "x" * 100)[:64] + ".txt"
        assert os.path.basename(paths.turn_id_path("")) == "turn_id.txt"

    def test_no_file_new_uuid(self, server, rconn):
        _stop("orphan answer", session="other")
        assert os.path.exists(paths.turn_id_path("other"))

    def test_image_only(self, server, rconn):
        before = None
        out = _submit([{"type": "image", "source": {}}])
        assert out == context.empty_block()
        assert os.path.exists(paths.turn_id_path("sess-1"))
        assert not _records(rconn)


class TestStopReadsTurnIdFirst:
    def test_order(self, cfg, monkeypatch):
        cli._write_turn_id("s9", "turn-before")
        saved = []

        def ensure(cfg, max_wait=60):
            cli._write_turn_id("s9", "turn-after")
            return False

        monkeypatch.setattr(cli, "ensure_server", ensure)
        monkeypatch.setattr(cli, "_hook_save", lambda cfg, ok, content, role, s, t, **k: saved.append(t))
        _stop("answer", session="s9")
        assert saved == ["turn-before"]


class TestTranscriptRecovery:
    def _write(self, tmp_path, lines):
        p = tmp_path / "t.jsonl"
        p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
        return p

    def _u(self, text, **kw):
        d = {"type": "user", "message": {"role": "user", "content": text}}
        d.update(kw)
        return d

    def _a(self, *parts, **kw):
        # Claude Code writes the time of every transcript line; a reply recovered without one is not saved
        d = {"type": "assistant", "message": {"role": "assistant", "content": list(parts)},
             "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
        d.update(kw)
        return d

    def test_last_text_block(self, tmp_path):
        p = self._write(tmp_path, [self._u("q1"),
                                   self._a({"type": "thinking", "thinking": "hm"}, {"type": "text", "text": "part 1"},
                                           {"type": "tool_use", "name": "x"}, {"type": "text", "text": "final part"}),
                                   self._u([{"type": "tool_result", "content": "r"}]),
                                   self._u("meta", isMeta=True),
                                   self._a({"type": "text", "text": "side"}, isSidechain=True),
                                   self._u("<command-name>/x</command-name>"),
                                   self._u("new prompt")])
        assert cli._last_assistant_from_transcript(str(p), "new prompt") == "final part"

    def test_interrupted_reply_found(self, tmp_path):
        p = self._write(tmp_path, [self._u("q"), self._a({"type": "text", "text": "partial"}),
                                   self._u([{"type": "text", "text": "[Request interrupted by user]"}]),
                                   self._u("now")])
        assert cli._last_assistant_from_transcript(str(p), "now") == "partial"

    def test_older_prompt_stops(self, tmp_path):
        p = self._write(tmp_path, [self._a({"type": "text", "text": "old"}), self._u("same"), self._u("same")])
        assert cli._last_assistant_from_transcript(str(p), "same") is None

    def test_saved_with_previous_turn(self, server, rconn, tmp_path):
        _submit("q1")
        turn1 = open(paths.turn_id_path("sess-1"), encoding="utf-8").read()
        p = self._write(tmp_path, [self._u("q1"), self._a({"type": "text", "text": "a1"}), self._u("q2")])
        _submit("q2", transcript=p)
        recs = {r["content"].decode(): r for r in _records(rconn)}
        assert recs["[claude] a1"]["turn_id"].decode() == turn1

    def test_stop_already_saved(self, server, rconn, tmp_path):
        _submit("q1")
        _stop("a1")
        p = self._write(tmp_path, [self._u("q1"), self._a({"type": "text", "text": "a1"}), self._u("q2")])
        _submit("q2", transcript=p)
        assert sum(1 for r in _records(rconn) if r["content"] == b"[claude] a1") == 1

    def test_unreadable(self, server, rconn, tmp_path):
        out = _submit("still works", transcript=tmp_path / "missing.jsonl")
        assert out.startswith(HEAD)
        assert any(r.get("stage") == "transcript_unreadable" for r in _audit())
        assert any(r["content"] == b"[user] still works" for r in _records(rconn))


class TestSystemPrefixes:
    @pytest.mark.parametrize("p", ["<task-notification>x", "<agent-message from=a>x", "<system-reminder>x"])
    def test_skipped(self, cfg, p, monkeypatch):
        cli._write_turn_id("sess-1", "keep-me")
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no")))
        out = _submit(p)
        assert out == HEAD + "\n\n_No memories found._"
        assert open(paths.turn_id_path("sess-1"), encoding="utf-8").read() == "keep-me"
        assert _audit()[-1]["stage"] == "skipped"

    def test_div_not_skipped(self, cfg, monkeypatch):
        called = []
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: called.append(1) or False)
        monkeypatch.setattr(cli, "_hook_save", lambda *a, **k: None)
        _submit("<div>hello</div>")
        assert called


class TestRolePrefix:
    def test_short(self, server, rconn):
        _submit("short message")
        rec = [r for r in _records(rconn) if r["content"] == b"[user] short message"][0]
        assert rec["agent_name"] == b"claude-code" and rec["session_id"] == b"sess-1"

    def test_long(self, db, rconn, cfg):
        body = "x" * 1000
        r = db.save_memory(body, role="claude", turn_id="t", agent_name="claude-code")
        assert rconn.hget("doc:" + r["parent_id"], "content").decode() == "[claude] " + body
        n = r["chunks"]
        assert rconn.hget("mem:" + r["ids"][0], "content").decode().startswith(f"[claude 1/{n}] ")

    def test_one_chunk(self, db, rconn):
        body = "y" * 399 + " " + "z" * 10   # cut at the space; the 10-character tail joins the chunk
        r = db.save_memory(body, role="claude", turn_id="t")
        assert r["chunks"] == 1
        assert rconn.hget("mem:" + r["ids"][0], "content").decode() == "[claude] " + body

    def test_length_ignores_prefix(self, db):
        assert "id" in db.save_memory("z" * 400, role="user", turn_id="t")

    def test_code_before_prefix(self, db, rconn):
        r = db.save_memory("```\ncode\n```", role="user", turn_id="t")
        assert rconn.hget("mem:" + r["id"], "content") == b"[user] [code omitted]"

    def test_guard_per_turn(self, db):
        assert db.save_memory("ok")["saved"]
        assert db.save_memory("ok", role="user", turn_id="t1")["saved"]
        assert db.save_memory("ok", role="user", turn_id="t2")["saved"]
        assert db.save_memory("ok", role="user", turn_id="t2")["status"] == "duplicate"

    def test_skip_code_blocks(self, server, cfg, rconn, isolate):
        p = isolate["data"] / "config.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        d["skip_code_blocks"] = True
        p.write_text(json.dumps(d), encoding="utf-8")
        server.app_obj.state.cfg["skip_code_blocks"] = True
        r = cli._hook_save(cfg, True, "x\n```\ny\n```", "user", "s", "t")
        assert r["status"] == "skipped_code"


class TestDirectSave:
    @pytest.mark.parametrize("why", ["none", "foreign", "starting"])
    def test_direct(self, cfg, rconn, monkeypatch, why):
        monkeypatch.setattr(cli, "ensure_server", lambda cfg, max_wait=60: False)
        _submit("direct message")
        rec = [r for r in _records(rconn) if r["content"] == b"[user] direct message"][0]
        assert rec["agent_name"] == b"claude-code"
        key = [k for k in rconn.scan_iter("mem:*") if not k.startswith(b"mem:sha:")
               and rconn.hget(k, "content") == b"[user] direct message"][0]
        assert not rconn.hexists(key, "embedding") and rconn.ttl(key) > 0

    def test_no_model_import(self):
        code = ("import sys, json, os\nfrom n3mc_mcp import cli\n"
                "cfg = cli.load_config()\n"
                "try:\n    cli.direct_save(cfg, 'x', role='user', turn_id='t')\nexcept Exception:\n    pass\n"
                "print('sentence_transformers' in sys.modules, 'torch' in sys.modules)")
        cp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                            env=dict(os.environ))
        assert cp.stdout.strip() == "False False", cp.stderr

    def test_repair_adds_vector(self, cfg, db, rconn, monkeypatch):
        r = cli.direct_save(cfg, "repair later", role="user", turn_id="t")
        assert not rconn.hexists("mem:" + r["id"], "embedding")
        db.repair()
        assert rconn.hexists("mem:" + r["id"], "embedding")


class TestRedisDown:
    def test_server_503(self, cfg, monkeypatch):
        monkeypatch.setattr(cli, "_post", lambda port, path, body, timeout=30: (503, {"status": "error"}))
        assert cli._hook_save(cfg, True, "lost?", "user", "s", "t") is None
        n = json.load(open(paths.notices_path(), encoding="utf-8"))
        assert "docker start redis-stack" in n["redis_unreachable"]["message"]

    def test_no_server_no_redis(self, cfg, monkeypatch):
        monkeypatch.setattr(cli, "ensure_server", lambda cfg, max_wait=60: False)
        cfg2 = dict(cfg)
        monkeypatch.setattr(cli, "load_config", lambda: dict(cfg2, redis_url="redis://127.0.0.1:1/0"))
        out = _submit("kept in audit")
        assert out.startswith(HEAD)
        assert any(r.get("hook") == "notice" and r.get("key") == "redis_unreachable" for r in _audit())
        n = json.load(open(paths.notices_path(), encoding="utf-8"))
        assert "redis_unreachable" in n

    def test_shown_then_cleared(self, cfg, rconn, monkeypatch):
        cli._notify("redis_unreachable", "Redis was down")
        monkeypatch.setattr(cli, "ensure_server", lambda cfg, max_wait=60: False)
        out = _submit("after recovery")
        assert "> ⚠️ N3MC notice: Redis was down" in out
        assert "redis_unreachable" not in json.load(open(paths.notices_path(), encoding="utf-8"))


class TestHookSearchOutput:
    def test_block(self, server, db):
        db.save_memory("hook output words")
        out = _submit("hook output words")
        assert out.startswith(HEAD + "\nSearch query: hook output words\n\n")
        assert "### [" in out and "score=" in out and "saved=" in out

    def test_empty(self, server):
        out = _submit("nothing stored yet")
        assert "_No memories found._" in out

    def test_no_server(self, cfg, monkeypatch, rconn):
        monkeypatch.setattr(cli, "ensure_server", lambda cfg, max_wait=60: False)
        out = _submit("anything")
        assert out.startswith(HEAD + "\n\n") and "_(memory search unavailable: " in out

    def test_due_notice_after_heading(self, cfg, monkeypatch, rconn):
        cli._notify("stale_server", "old server stuck")
        monkeypatch.setattr(cli, "ensure_server", lambda cfg, max_wait=60: False)
        out = _submit("anything")
        assert out.startswith(HEAD + "\n\n> ⚠️ N3MC notice: old server stuck")


class TestHookSearchException:
    def test_bad_last_shown(self, cfg):
        paths.ensure_data_dir()
        json.dump({"k": {"message": "m", "last_shown": "garbage"}}, open(paths.notices_path(), "w"))
        assert cli.take_due_notices() == ["m"]
        assert isinstance(json.load(open(paths.notices_path()))["k"]["last_shown"], float)

    def test_exception_still_saves(self, server, rconn, monkeypatch):
        monkeypatch.setattr(cli, "_hook_search", lambda *a: (_ for _ in ()).throw(KeyError("x")))
        out = _submit("save me anyway")
        assert out == HEAD + "\n\n_(memory search unavailable: KeyError)_"
        assert any(r["content"] == b"[user] save me anyway" for r in _records(rconn))


class TestHookExitStatus:
    @pytest.mark.parametrize("entry", [lite_hook, lite_stop_hook])
    def test_exit_zero(self, entry, monkeypatch):
        monkeypatch.setattr(entry, "run_step", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
        monkeypatch.setattr(sys, "stdin", _StdIO("{}"))
        assert entry.main() == 0

    def test_real_process_exit_zero(self, tmp_path):
        env = dict(os.environ)
        env["N3MC_DATA_DIR"] = str(tmp_path / "d")
        os.makedirs(env["N3MC_DATA_DIR"])
        with open(os.path.join(env["N3MC_DATA_DIR"], "config.json"), "w") as f:
            json.dump({"redis_url": "redis://127.0.0.1:1/0", "server_port": 1}, f)
        env.pop("CLAUDE_PROJECT_DIR", None)
        work = tmp_path / "w"
        work.mkdir()
        payload = json.dumps({"last_assistant_message": "", "cwd": str(work)}).encode()
        cp = subprocess.run([sys.executable, "-m", "n3mc_mcp.lite_stop_hook"], input=payload, cwd=work,
                            capture_output=True, env=env, timeout=120)
        assert (work / ".claude" / "rules" / "n3mc-lite-behavior.md").exists()
        assert cp.returncode == 0


class TestTranscriptUnicodeLineBreaks:
    """JSONL lines end at LF only: U+2028 / U+2029 / U+0085 inside a reply do not cut it."""

    SEPS = (" ", " ", "\u0085")

    def _write(self, tmp_path, objs, newline="\n", prefix=b""):
        p = tmp_path / "t.jsonl"
        body = newline.join(json.dumps(o, ensure_ascii=False) for o in objs) + newline
        p.write_bytes(prefix + body.encode("utf-8"))
        return p

    def _u(self, text):
        return {"type": "user", "message": {"role": "user", "content": text}}

    def _a(self, text):
        return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
                "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}

    @pytest.mark.parametrize("sep", SEPS)
    def test_raw_separator_kept(self, tmp_path, sep):
        p = self._write(tmp_path, [self._u("q1"), self._a(f"A{sep}B"), self._u("q2")])
        assert sep.encode("utf-8") in p.read_bytes()
        assert cli._last_assistant_from_transcript(str(p), "q2") == f"A{sep}B"

    def test_crlf_lines(self, tmp_path):
        p = self._write(tmp_path, [self._u("q1"), self._a("crlf reply"), self._u("q2")], newline="\r\n")
        assert cli._last_assistant_from_transcript(str(p), "q2") == "crlf reply"

    def test_escaped_lf_still_works(self, tmp_path):
        p = self._write(tmp_path, [self._u("q1"), self._a("line 1\nline 2"), self._u("q2")])
        assert cli._last_assistant_from_transcript(str(p), "q2") == "line 1\nline 2"

    def test_cut_first_line_and_broken_lines_skipped(self, tmp_path, monkeypatch):
        p = self._write(tmp_path, [self._u("q1"), self._a("tail reply"), self._u("q2")],
                        prefix=b'{"type": "assistant", "message": {"content": "cut' + b"\n" + b"not json\n")
        monkeypatch.setattr(cli, "TRANSCRIPT_TAIL_BYTES", p.stat().st_size - 10)
        assert cli._last_assistant_from_transcript(str(p), "q2") == "tail reply"

    @pytest.mark.parametrize("sep", SEPS)
    def test_saved_once_with_previous_turn(self, server, rconn, tmp_path, sep):
        _submit("q1")
        turn1 = open(paths.turn_id_path("sess-1"), encoding="utf-8").read()
        reply = f"first part{sep}second part"
        p = self._write(tmp_path, [self._u("q1"), self._a(reply), self._u("q2")])
        _submit("q2", transcript=p)
        recs = [r for r in _records(rconn) if r["content"] == ("[claude] " + reply).encode("utf-8")]
        assert len(recs) == 1 and recs[0]["turn_id"].decode() == turn1


class TestTtlFromAudit:
    """A hook save expires ttl_seconds after the audit.log line of the hook call that carried its text
    (§3.3, §12.2): the hook entry passes that time in N3MC_AUDIT_TS, the CLI sends it as written_at."""

    def test_remaining_ttl(self):
        from n3mc_mcp.database import remaining_ttl
        assert remaining_ttl(604800, None) == 604800
        assert remaining_ttl(604800, 1000.0, now=1100.0) == 604700
        assert remaining_ttl(604800, 1000.0, now=1000.0 + 604800) == 0
        assert remaining_ttl(604800, 2000.0, now=1000.0) == 604800          # a time in the future
        for bad in (True, "1000", float("nan"), float("inf")):
            assert remaining_ttl(604800, bad, now=1100.0) == 604800

    def test_audit_first_sets_env(self, monkeypatch):
        monkeypatch.setattr(lite_hook, "run_step", lambda *a, **k: None)
        monkeypatch.setattr(sys, "stdin", _StdIO('{"prompt": "x"}'))
        lite_hook.main()
        rec = _audit()[-1]
        assert os.environ[paths.AUDIT_TS_ENV] == rec["ts"]
        assert cli._audit_epoch() is not None

    def test_audit_epoch_unreadable(self, monkeypatch):
        assert cli._audit_epoch() is None
        for bad in ("garbage", "2026-12-01T00:00:00"):                   # no offset: not used
            monkeypatch.setenv(paths.AUDIT_TS_ENV, bad)
            assert cli._audit_epoch() is None

    def test_save_ttl_counts_from_audit(self, db, rconn):
        import time as _t
        r = db.save_memory("written an hour ago", role="user", turn_id="t-a", written_at=_t.time() - 3600)
        assert r["status"] == "saved" and 604800 - 3600 - 5 <= r["ttl_seconds"] <= 604800 - 3600
        assert 0 < rconn.ttl("mem:" + r["id"]) <= 604800 - 3600
        guard = [k for k in rconn.scan_iter("mem:sha:*")][0]
        assert 0 < rconn.ttl(guard) <= 604800 - 3600
        long = db.save_memory("long text written an hour ago. " * 30, role="claude", turn_id="t-a",
                              written_at=_t.time() - 3600)
        assert all(0 < rconn.ttl(k) <= 604800 - 3600 for k in
                   ["doc:" + long["parent_id"]] + ["mem:" + c for c in long["ids"]])

    def test_expired_not_saved(self, db, rconn):
        import time as _t
        r = db.save_memory("written eight days ago", role="user", turn_id="t-b", written_at=_t.time() - 8 * 86400)
        assert r == {"status": "expired", "saved": False}
        assert not list(rconn.scan_iter("mem:*")) and not list(rconn.scan_iter("doc*"))

    def test_mcp_save_unchanged(self, db, rconn):
        r = db.save_memory("an MCP save")
        assert r["ttl_seconds"] == 604800

    def test_hook_passes_audit_time(self, server, rconn, monkeypatch):
        import time as _t
        from datetime import datetime, timezone
        hour_ago = datetime.fromtimestamp(_t.time() - 3600, timezone.utc).isoformat()
        monkeypatch.setenv(paths.AUDIT_TS_ENV, hour_ago)
        _submit("question from an hour ago")
        _stop("answer from an hour ago")
        recs = {r["content"].decode(): r for r in _records(rconn)}
        for c in ("[user] question from an hour ago", "[claude] answer from an hour ago"):
            key = "mem:" + recs[c]["id"].decode()
            assert 0 < rconn.ttl(key) <= 604800 - 3600, c

    def test_direct_save_passes_audit_time(self, cfg, rconn, monkeypatch):
        import time as _t
        from datetime import datetime, timezone
        monkeypatch.setattr(cli, "ensure_server", lambda cfg, max_wait=60: False)
        monkeypatch.setenv(paths.AUDIT_TS_ENV, datetime.fromtimestamp(_t.time() - 7200, timezone.utc).isoformat())
        _stop("direct answer two hours ago", session="s-direct")
        rec = [r for r in _records(rconn) if r["content"] == b"[claude] direct answer two hours ago"][0]
        assert 0 < rconn.ttl("mem:" + rec["id"].decode()) <= 604800 - 7200

    def test_recovered_reply_uses_stop_line(self, server, rconn, tmp_path, monkeypatch):
        import time as _t
        from datetime import datetime, timezone
        # The Stop hook of the previous exchange wrote its audit line 5 hours ago, but its save was lost.
        five = datetime.fromtimestamp(_t.time() - 5 * 3600, timezone.utc).isoformat()
        paths.append_audit({"ts": five, "hook": "Stop", "raw": "",
                            "payload": {"session_id": "sess-r", "last_assistant_message": "lost reply text"}})
        paths.append_audit({"ts": five, "hook": "Stop", "raw": "",
                            "payload": {"session_id": "other", "last_assistant_message": "lost reply text"}})
        t = tmp_path / "t.jsonl"
        t.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "q"}}) + "\n"
                     + json.dumps({"type": "assistant", "message": {"role": "assistant",
                                   "content": [{"type": "text", "text": "lost reply text"}]}}) + "\n",
                     encoding="utf-8")
        monkeypatch.setenv(paths.AUDIT_TS_ENV, datetime.now(timezone.utc).isoformat())
        _submit("next question", session="sess-r", transcript=t)
        recs = {r["content"].decode(): r for r in _records(rconn)}
        rec = recs["[claude] lost reply text"]
        assert 0 < rconn.ttl("mem:" + rec["id"].decode()) <= 604800 - 5 * 3600
        assert rconn.ttl("mem:" + recs["[user] next question"]["id"].decode()) > 604800 - 60

    def test_stop_line_not_found(self):
        assert cli._stop_audit_epoch("s", "nothing like this") is None
        assert cli._stop_audit_epoch("s", "") is None


DAY = 86400
WEEK = 604800


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def _transcript(tmp_path, reply, reply_ts=None, question="q"):
    a = {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": reply}]}}
    if reply_ts is not None:
        a["timestamp"] = _iso(reply_ts)
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": question}}) + "\n"
                 + json.dumps(a) + "\n", encoding="utf-8")
    return t


def _stop_line(session, text, epoch):
    paths.append_audit({"ts": _iso(epoch), "hook": "Stop", "raw": "",
                        "payload": {"session_id": session, "last_assistant_message": text}})


def _filler(nbytes):
    line = {"ts": _iso(time.time()), "hook": "UserPromptSubmit", "raw": "x" * 4000, "payload": {}}
    n = nbytes // 4100 + 2
    for _ in range(n):
        paths.append_audit(line)


class TestPrevReplyTime:
    """A reply recovered from the transcript keeps the life it had: never a new 7 days."""

    def _run(self, monkeypatch, tmp_path, transcript, session="s-prev"):
        monkeypatch.setenv(paths.AUDIT_TS_ENV, _iso(time.time()))
        _submit("the new question", session=session, transcript=transcript)

    def _check_user_saved(self, rconn):
        recs = {r["content"].decode(): r for r in _records(rconn)}
        assert rconn.ttl("mem:" + recs["[user] the new question"]["id"].decode()) > WEEK - 60
        return recs

    def test_stop_line_in_range(self, server, rconn, tmp_path, monkeypatch):
        old = time.time() - 8 * DAY
        _stop_line("s-prev", "eight day old reply", old)
        self._run(monkeypatch, tmp_path, _transcript(tmp_path, "eight day old reply", old - 2))
        recs = self._check_user_saved(rconn)
        assert "[claude] eight day old reply" not in recs

    def test_stop_line_out_of_range(self, server, rconn, tmp_path, monkeypatch):
        old = time.time() - 8 * DAY
        _stop_line("s-prev", "eight day old reply", old)
        _filler(cli.AUDIT_SCAN_BYTES + 1)
        assert cli._stop_audit_epoch("s-prev", "eight day old reply") is None
        self._run(monkeypatch, tmp_path, _transcript(tmp_path, "eight day old reply", old - 2))
        recs = self._check_user_saved(rconn)
        assert "[claude] eight day old reply" not in recs

    def test_stop_line_rotated(self, server, rconn, tmp_path, monkeypatch):
        old = time.time() - 8 * DAY
        _stop_line("s-prev", "eight day old reply", old)
        a = str(paths.audit_path())
        os.replace(a, a + ".1")
        self._run(monkeypatch, tmp_path, _transcript(tmp_path, "eight day old reply", old - 2))
        recs = self._check_user_saved(rconn)
        assert "[claude] eight day old reply" not in recs

    def test_same_text_other_turn(self, server, rconn, tmp_path, monkeypatch):
        # An old turn's Stop line has the same text; this reply is 5 hours old and its own Stop line is lost.
        _stop_line("s-prev", "same short reply", time.time() - 8 * DAY)
        five = time.time() - 5 * 3600
        self._run(monkeypatch, tmp_path, _transcript(tmp_path, "same short reply", five))
        recs = self._check_user_saved(rconn)
        ttl = rconn.ttl("mem:" + recs["[claude] same short reply"]["id"].decode())
        assert WEEK - 5 * 3600 - 120 < ttl <= WEEK - 5 * 3600

    def test_own_stop_line_preferred(self, server, rconn, tmp_path, monkeypatch):
        five = time.time() - 5 * 3600
        _stop_line("s-prev", "five hour old reply", five + 3)
        self._run(monkeypatch, tmp_path, _transcript(tmp_path, "five hour old reply", five))
        recs = self._check_user_saved(rconn)
        ttl = rconn.ttl("mem:" + recs["[claude] five hour old reply"]["id"].decode())
        assert WEEK - 5 * 3600 - 120 < ttl <= WEEK - 5 * 3600 + 3

    def test_time_unknown_not_saved(self, server, rconn, tmp_path, monkeypatch):
        self._run(monkeypatch, tmp_path, _transcript(tmp_path, "reply without any time"))
        recs = self._check_user_saved(rconn)
        assert "[claude] reply without any time" not in recs
        audit = [json.loads(x) for x in open(paths.audit_path(), encoding="utf-8")]
        assert any(r.get("reason") == "previous_reply_time_unknown" for r in audit)

    def test_entry_time(self, tmp_path):
        t = _transcript(tmp_path, "r", 1_700_000_000.5)
        assert cli._last_assistant_entry(str(t), "next") == ("r", 1_700_000_000.5)
        assert cli._last_assistant_entry(str(_transcript(tmp_path, "r")), "next") == ("r", None)
        assert cli._last_assistant_from_transcript(str(t), "next") == "r"

    def test_stop_match_rules(self):
        now = time.time()
        _stop_line("s", "text", now - 100)
        _stop_line("s", "text", now - 50)
        _stop_line("s", "text", now - 10)
        assert abs(cli._stop_audit_epoch("s", "text") - (now - 10)) < 0.01
        assert abs(cli._stop_audit_epoch("s", "text", not_before=now - 60) - (now - 50)) < 0.01
        assert cli._stop_audit_epoch("s", "text", not_before=now) is None


class TestFixedDeadline:
    """The end of a hook save is fixed by written_at; the embedding time does not lengthen it."""

    def _slow(self, monkeypatch, seconds):
        def embed(text, kind="passage", no_wait=False):
            time.sleep(seconds)
            return None

        def embed_many(texts, kind="passage", no_wait=False):
            time.sleep(seconds)
            return None
        monkeypatch.setattr(P, "embed", embed)
        monkeypatch.setattr(P, "embed_many", embed_many)

    @pytest.mark.parametrize("body", ["short deadline body", "long deadline sentence. " * 40])
    def test_expired_during_embedding(self, db, rconn, monkeypatch, body):
        db.cfg["ttl_seconds"] = 3
        self._slow(monkeypatch, 1.6)
        r = db.save_memory(body, written_at=time.time() - 2)
        assert r == {"status": "expired", "saved": False}
        assert not [k for k in rconn.scan_iter("*") if k.startswith((b"mem:", b"doc:", b"docsha:"))]

    @pytest.mark.parametrize("body", ["short fixed body", "long fixed sentence. " * 40])
    def test_all_keys_end_together(self, db, rconn, monkeypatch, body):
        self._slow(monkeypatch, 1.2)
        written = time.time() - 100
        r = db.save_memory(body, written_at=written)
        assert r["saved"]
        end = int(written * 1000) + WEEK * 1000
        keys = [k for k in rconn.scan_iter("*") if k.startswith((b"mem:", b"doc:", b"docsha:"))]
        assert len(keys) == (2 if "id" in r else 2 + r["chunks"])
        assert {rconn.pexpiretime(k) for k in keys} == {end}
        db.search("fixed", session_id=None)
        assert {rconn.pexpiretime(k) for k in keys} == {end}
        assert WEEK - 103 <= r["ttl_seconds"] <= WEEK - 100

    def test_without_written_at_counts_from_write(self, db, rconn):
        r = db.save_memory("a save from MCP")
        assert r["ttl_seconds"] == WEEK
        assert rconn.ttl("mem:" + r["id"]) > WEEK - 5

    def test_duplicate_and_expired_differ(self, db):
        assert db.save_memory("twice saved", written_at=time.time() - 10)["status"] == "saved"
        assert db.save_memory("twice saved", written_at=time.time() - 10)["status"] == "duplicate"
        assert db.save_memory("too old", written_at=time.time() - 8 * DAY)["status"] == "expired"

    def test_expire_at_ms(self):
        assert D.expire_at_ms(WEEK, None) is None
        assert D.expire_at_ms(WEEK, 1000.0, now=1100.0) == 1000 * 1000 + WEEK * 1000
        assert D.expire_at_ms(WEEK, 2000.0, now=1000.0) is None
        for bad in (True, "1000", float("nan"), float("inf")):
            assert D.expire_at_ms(WEEK, bad, now=1100.0) is None
