"""Layer 5: hook flow, role prefixes, direct save (spec §9, §12)."""
import io
import json
import subprocess
import sys
import time
from datetime import datetime, timezone

import pytest

from n3mc_mcp import cli, context, lite_hook, lite_stop_hook, paths, processor
from n3mc_mcp.database import Database, expire_at_ms, remaining_ttl

import conftest

EMPTY_BLOCK = "# Recalled Memory Context\nSource: N3MC Lite (7-day working memory)\n\n_No memories found._\n"


class Stdin:
    def __init__(self, text):
        self.buffer = io.BytesIO(text.encode("utf-8", "surrogatepass"))

    def isatty(self):
        return False


def feed(monkeypatch, payload):
    monkeypatch.setattr(sys, "stdin", Stdin(payload if isinstance(payload, str) else json.dumps(payload)))


def submit(monkeypatch, capsys, prompt, session="sess", transcript=None, **extra):
    feed(monkeypatch, {"session_id": session, "prompt": prompt, "transcript_path": transcript, **extra})
    cli.hook_submit()
    return capsys.readouterr().out


def stop_turn(monkeypatch, reply, session="sess"):
    feed(monkeypatch, {"session_id": session, "last_assistant_message": reply})
    cli.save_claude_turn()


def audit():
    try:
        with open(paths.audit_log_path(), encoding="utf-8") as f:
            return [json.loads(line) for line in f]
    except OSError:
        return []


def records(client):
    rows = [{k.decode(): v for k, v in client.hgetall(key).items()}
            for key in client.keys("mem:*") if not key.startswith(b"mem:sha:")]
    return sorted(rows, key=lambda r: float(r["timestamp_epoch"]))


def contents(client):
    return [r["content"].decode() for r in records(client)]


def turn_file(session="sess"):
    with open(paths.turn_id_path(session), encoding="utf-8") as f:
        return f.read()


def transcript(tmp_path, *lines, newline="\n"):
    path = tmp_path / "transcript.jsonl"
    text = newline.join(l if isinstance(l, str) else json.dumps(l, ensure_ascii=False) for l in lines)
    path.write_bytes((text + newline).encode("utf-8"))
    return str(path)


def iso(offset=0):
    return datetime.fromtimestamp(time.time() + offset, timezone.utc).isoformat()


def user(text, **extra):
    return {"type": "user", "message": {"content": text}, **extra}


def assistant(*parts, **extra):
    extra.setdefault("timestamp", iso())
    return {"type": "assistant", "message": {"content": [
        p if isinstance(p, dict) else {"type": "text", "text": p} for p in parts]}, **extra}


class TestAuditFirst:
    @pytest.mark.parametrize("entry,name", [(lite_hook, "UserPromptSubmit"), (lite_stop_hook, "Stop")])
    def test_record_before_anything(self, monkeypatch, entry, name):
        seen = []

        def run(command, **kwargs):
            seen.append((audit(), command, kwargs))

        monkeypatch.setattr(subprocess, "run", run)
        feed(monkeypatch, {"prompt": "x" * 5000, "session_id": "s"})
        entry.main()
        record = seen[0][0][0]
        assert record["hook"] == name and len(record["raw"]) == 4096 and len(record["payload"]["prompt"]) == 5000
        assert seen[0][2]["env"]["N3MC_AUDIT_TS"] == record["ts"]
        assert [c[c.index("n3mc_mcp.cli") + 1] for _, c, _ in seen] == (
            ["--hook-submit"] if name == "UserPromptSubmit" else ["--save-claude-turn", "--stop"])

    def test_not_json_and_uvx(self, monkeypatch):
        seen = []
        monkeypatch.setattr(subprocess, "run", lambda command, **k: seen.append(command))
        monkeypatch.setattr(sys, "argv", ["n3mc-lite-hook", "--uvx"])
        feed(monkeypatch, "just text")
        lite_hook.main()
        assert audit()[0]["payload"] == {"raw": "just text"} and seen[0][-1] == "--uvx"

    def test_unwritable_audit_does_not_stop(self, monkeypatch):
        seen = []
        monkeypatch.setattr(subprocess, "run", lambda command, **k: seen.append(command))
        monkeypatch.setattr(paths, "audit_log_path", lambda: "\0")
        feed(monkeypatch, {"prompt": "p"})
        lite_hook.main()
        assert seen


class TestTurnIdHandoff:
    def test_handoff(self, served, rconn, monkeypatch, capsys):
        submit(monkeypatch, capsys, "question one", session="a/b c" + "x" * 80)
        path = paths.turn_id_path("a/b c" + "x" * 80)
        assert path.endswith("turn_id_a_b_c" + "x" * 59 + ".txt")
        turn = open(path).read()
        stop_turn(monkeypatch, "answer one", session="a/b c" + "x" * 80)
        rows = records(rconn)
        assert [r["content"] for r in rows] == [b"[user] question one", b"[claude] answer one"]
        assert {r["turn_id"].decode() for r in rows} == {turn} and open(path).read() == turn
        assert {r["agent_name"] for r in rows} == {b"claude-code"}

    def test_stop_without_file_writes_it(self, served, rconn, monkeypatch):
        stop_turn(monkeypatch, "first reply")
        assert records(rconn)[0]["turn_id"].decode() == turn_file()
        stop_turn(monkeypatch, "first reply")
        assert len(records(rconn)) == 1

    def test_image_only(self, served, rconn, monkeypatch, capsys):
        parts = json.dumps([{"type": "image", "source": {}}])
        assert submit(monkeypatch, capsys, parts) == EMPTY_BLOCK
        assert turn_file() and records(rconn) == []

    def test_prompt_forms(self):
        assert cli._extract_text("[1, 2, 3]") == "[1, 2, 3]"
        parts = [{"type": "text", "text": "a"}, {"type": "image"}, {"type": "text", "text": "b"}]
        assert cli._extract_text(json.dumps(parts)) == "a\nb" and cli._extract_text(parts) == "a\nb"
        assert cli._extract_text("[]") == "[]" and cli._extract_text(None) == ""


class TestStopReadsTurnIdFirst:
    def test_order(self, monkeypatch):
        cli._write_turn_id("sess", "before")
        saved = []

        def ensure(cfg, max_wait=60):
            cli._write_turn_id("sess", "after")
            return False

        monkeypatch.setattr(cli, "ensure_server", ensure)
        monkeypatch.setattr(cli, "_hook_save", lambda *a: saved.append(a))
        stop_turn(monkeypatch, "reply")
        assert saved[0][5] == "before" and turn_file() == "after"


class TestTranscriptRecovery:
    def test_previous_reply(self, served, rconn, monkeypatch, capsys, tmp_path):
        cli._write_turn_id("sess", "previous-turn")
        path = transcript(
            tmp_path, user("old question"), assistant("first block", "the last block"),
            assistant({"type": "thinking", "thinking": "t"}), assistant({"type": "tool_use", "name": "x"}),
            user([{"type": "tool_result"}]), user("meta", isMeta=True), user("[Request interrupted by user]"),
            user("<command-name>/x</command-name>"), assistant("side", isSidechain=True), user("new question"))
        submit(monkeypatch, capsys, "new question", transcript=path)
        rows = records(rconn)
        assert contents(rconn) == ["[claude] the last block", "[user] new question"]
        assert rows[0]["turn_id"] == b"previous-turn" and rows[1]["turn_id"] != b"previous-turn"

    def test_already_saved_by_stop(self, served, rconn, monkeypatch, capsys, tmp_path):
        submit(monkeypatch, capsys, "q1")
        stop_turn(monkeypatch, "a1")
        submit(monkeypatch, capsys, "q2", transcript=transcript(tmp_path, user("q1"), assistant("a1")))
        assert contents(rconn).count("[claude] a1") == 1

    def test_same_question_earlier_ends_the_walk(self, tmp_path):
        path = transcript(tmp_path, assistant("older"), user("same"), user("same"))
        assert cli._last_assistant_entry(path, "same") is None

    @pytest.mark.parametrize("path", [None, "missing.jsonl"])
    def test_unreadable(self, served, rconn, monkeypatch, capsys, path):
        out = submit(monkeypatch, capsys, "still saved", transcript=path)
        assert out.startswith("# Recalled Memory Context") and contents(rconn) == ["[user] still saved"]
        assert any(r.get("stage") == "transcript_unreadable" for r in audit())


class TestTranscriptUnicodeLineBreaks:
    @pytest.mark.parametrize("newline", ["\n", "\r\n"])
    def test_kept_whole(self, tmp_path, newline):
        reply = "a b c\x85d\ne"
        path = transcript(tmp_path, "not json", assistant(reply), newline=newline)
        assert cli._last_assistant_entry(path, "p")[0] == reply

    def test_cut_first_line(self, tmp_path, monkeypatch):
        path = transcript(tmp_path, assistant("early " * 50), "{broken", assistant("late"))
        monkeypatch.setattr(cli, "TRANSCRIPT_TAIL_BYTES", 250)
        assert cli._last_assistant_entry(path, "p")[0] == "late"

    def test_saved_once(self, served, rconn, monkeypatch, capsys, tmp_path):
        cli._write_turn_id("sess", "prev")
        path = transcript(tmp_path, assistant("x y"))
        submit(monkeypatch, capsys, "n", transcript=path)
        assert contents(rconn).count("[claude] x y") == 1 and records(rconn)[0]["turn_id"] == b"prev"


class TestSystemPrefixes:
    @pytest.mark.parametrize("prompt", ["<task-notification>done", "<agent-message from=x>", "<system-reminder>r"])
    def test_skipped(self, monkeypatch, capsys, prompt):
        cli._write_turn_id("sess", "keep")
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: pytest.fail("no server for system input"))
        assert submit(monkeypatch, capsys, prompt) == EMPTY_BLOCK
        assert turn_file() == "keep" and audit()[0]["stage"] == "skipped"

    def test_html_is_not_skipped(self, served, rconn, monkeypatch, capsys):
        submit(monkeypatch, capsys, "<div>hello</div>")
        assert contents(rconn) == ["[user] <div>hello</div>"]


class TestRolePrefix:
    def test_short_and_long(self, db):
        db.save_memory("hi", role="user", turn_id="t", session_id="S", agent_name="claude-code")
        long = db.save_memory("y" * 1000, role="claude", turn_id="t")
        assert db.client.hget("doc:" + long["parent_id"], "content").startswith(b"[claude] yyy")
        chunk = db.client.hget("mem:" + long["ids"][0], "content").decode()
        assert chunk.startswith(f"[claude 1/{long['chunks']}] y")

    def test_one_chunk_document(self, db):
        body = "a" * 399 + " " + "b" * 10
        saved = db.save_memory(body, role="claude", turn_id="t")
        assert saved["chunks"] == 1
        assert db.client.hget("mem:" + saved["ids"][0], "content").decode() == "[claude] " + body

    def test_length_ignores_the_prefix(self, db):
        assert "id" in db.save_memory("z" * 400, role="user", turn_id="t")

    def test_code_before_prefix(self, db):
        saved = db.save_memory("```c```", role="user", turn_id="t")
        assert db.client.hget("mem:" + saved["id"], "content") == b"[user] [code omitted]"

    def test_guards_are_per_exchange(self, db):
        assert db.save_memory("ok")["saved"]
        assert db.save_memory("ok", role="user", turn_id="t1")["saved"]
        assert db.save_memory("ok", role="user", turn_id="t2")["saved"]
        assert db.save_memory("ok", role="user", turn_id="t2")["status"] == "duplicate"
        digest = processor.sha1_hex("[user] ok")
        assert db.client.exists(f"mem:sha:t1:{digest}")
        db.save_memory("d" * 900, role="user", turn_id="t1")
        assert db.client.exists("docsha:t1:" + processor.sha1_hex("[user] " + "d" * 900))

    def test_skip_code_blocks(self, db):
        db.cfg["skip_code_blocks"] = True
        assert db.save_memory("```x```", role="user", turn_id="t")["status"] == "skipped_code"


class TestDirectSave:
    @pytest.mark.parametrize("reason", ["still starting", "foreign"])
    def test_without_server(self, cfg, rconn, monkeypatch, capsys, reason):
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: False)
        sys.modules.pop("sentence_transformers", None)
        out = submit(monkeypatch, capsys, "saved directly")
        assert "_(memory search unavailable:" in out and "sentence_transformers" not in sys.modules
        row = records(rconn)[0]
        assert row["content"] == b"[user] saved directly" and "embedding" not in row
        assert rconn.ttl("mem:" + row["id"].decode()) > 0
        db = Database(cfg)
        db.ensure_connected()
        assert db.repair()["reembedded"] == 1

    def test_buffer_failure_falls_back(self, cfg, rconn, monkeypatch, capsys):
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: True)
        stop_turn(monkeypatch, "fell back")  # _post refuses the connection
        assert contents(rconn) == ["[claude] fell back"]


class TestRedisDown:
    def down(self, data_dir):
        conftest.write_config(data_dir, redis_url="redis://127.0.0.1:1/0")

    def test_direct(self, data_dir, monkeypatch, capsys):
        self.down(data_dir)
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: False)
        out = submit(monkeypatch, capsys, "kept in the log")
        assert out.startswith("# Recalled Memory Context")
        notices = json.loads(open(paths.notices_path(), encoding="utf-8").read())
        assert "docker start redis-stack" in notices["redis_unreachable"]["message"]
        assert "docker start redis-stack" in cli._degraded_block("x")

    def test_503_and_cleared_on_success(self, monkeypatch, capsys):
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: True)
        monkeypatch.setattr(cli, "_post", lambda *a, **k: (503, {"detail": "down"}))
        out = submit(monkeypatch, capsys, "q")
        assert "_(memory search unavailable: down)_" in out and "> ⚠️ N3MC notice: N3MC Lite could not reach" in out
        monkeypatch.setattr(cli, "_post", lambda *a, **k: (200, {"status": "saved", "text": "t"}))
        stop_turn(monkeypatch, "r")
        assert "redis_unreachable" not in cli._read_notices()


def epoch_ttl(client, key):
    return client.ttl(key)


class TestTtlFromAudit:
    @pytest.mark.parametrize("written_at,expected", [
        (None, 604800), (True, 604800), ("1", 604800), (float("nan"), 604800), (float("inf"), 604800)])
    def test_invalid(self, written_at, expected):
        assert remaining_ttl(written_at, 604800) == expected

    def test_past_and_future(self):
        assert remaining_ttl(1000.0, 604800, now=1100.0) == 604700
        assert remaining_ttl(2000.0, 604800, now=1100.0) == 604800

    def test_naive_time_is_not_used(self):
        assert cli._epoch("2026-11-13T10:00:00") is None and cli._epoch("2026-11-13T10:00:00Z")

    @pytest.mark.parametrize("body", ["one hour old", "one hour old document. " * 40])
    def test_all_keys_shorter(self, db, body):
        saved = db.save_memory(body, role="user", turn_id="t", written_at=time.time() - 3600)
        assert 601100 < saved["ttl_seconds"] <= 601200
        assert all(601000 < db.client.ttl(k) <= 601200 for k in db.client.keys("*") if k != b"__n3mc_test_db__")

    def test_expired(self, db):
        assert db.save_memory("eight days", written_at=time.time() - 8 * 86400) == {"status": "expired",
                                                                                   "saved": False}
        assert db.client.keys("mem:*") == []

    @pytest.mark.parametrize("through_server", [True, False])
    def test_hooks_count_from_audit(self, request, rconn, monkeypatch, capsys, through_server):
        if through_server:
            request.getfixturevalue("served")
        else:
            monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: False)
        monkeypatch.setenv("N3MC_AUDIT_TS", iso(-7200))
        submit(monkeypatch, capsys, "audited question")
        stop_turn(monkeypatch, "audited reply")
        keys = [k for k in rconn.keys("mem:*")]
        assert keys and all(597000 < rconn.ttl(k) <= 597600 for k in keys)

    def test_recovered_reply_uses_its_stop_line(self, served, rconn, monkeypatch, capsys, tmp_path):
        for session, hours in (("sess", 5), ("other", 100)):
            paths.audit_append({"ts": iso(-hours * 3600), "hook": "Stop",
                                "payload": {"session_id": session, "last_assistant_message": "recovered"}})
        path = transcript(tmp_path, assistant("recovered", timestamp=iso(-5 * 3600 - 1)))
        submit(monkeypatch, capsys, "n", transcript=path)
        row = [r for r in records(rconn) if r["content"] == b"[claude] recovered"][0]
        assert 586700 < rconn.ttl("mem:" + row["id"].decode()) <= 586800


class TestPrevReplyTime:
    def reply_line(self, offset, text="reply"):
        paths.audit_append({"ts": iso(offset), "hook": "Stop",
                            "payload": {"session_id": "sess", "last_assistant_message": text}})

    @pytest.mark.parametrize("where", ["tail", "outside", "rotated"])
    def test_expired_reply_not_saved(self, served, rconn, monkeypatch, capsys, tmp_path, where):
        self.reply_line(-8 * 86400)
        if where == "outside":
            monkeypatch.setattr(cli, "AUDIT_TAIL_BYTES", 10)
        if where == "rotated":
            import os

            os.replace(paths.audit_log_path(), paths.audit_log_path() + ".1")
        path = transcript(tmp_path, assistant("reply", timestamp=iso(-8 * 86400)))
        submit(monkeypatch, capsys, "now", transcript=path)
        assert contents(rconn) == ["[user] now"]

    def test_older_line_of_same_text_is_not_used(self, served, rconn, monkeypatch, capsys, tmp_path):
        self.reply_line(-8 * 86400)
        path = transcript(tmp_path, assistant("reply", timestamp=iso(-5 * 3600)))
        submit(monkeypatch, capsys, "now", transcript=path)
        row = [r for r in records(rconn) if r["content"] == b"[claude] reply"][0]
        assert 586700 < rconn.ttl("mem:" + row["id"].decode()) <= 586800

    def test_unknown_time(self, served, rconn, monkeypatch, capsys, tmp_path):
        path = transcript(tmp_path, assistant("no time", timestamp=None))
        submit(monkeypatch, capsys, "now", transcript=path)
        assert contents(rconn) == ["[user] now"]
        assert any(r.get("reason") == "previous_reply_time_unknown" for r in audit())

    def test_helpers(self, tmp_path):
        stamp = iso()
        text, when = cli._last_assistant_entry(transcript(tmp_path, assistant("a", timestamp=stamp)), "p")
        assert text == "a" and abs(when - cli._epoch(stamp)) < 1e-6
        for offset in (-100, -50, -10):
            self.reply_line(offset)
        assert cli._stop_audit_epoch("sess", "reply", t=time.time() - 52) < time.time() - 40
        assert cli._stop_audit_epoch("sess", "reply") > time.time() - 20

    def test_only_one_stop_line_can_match(self):
        now = time.time()
        self.reply_line(-100, "OK")
        self.reply_line(-90, "OK, next topic")
        assert cli._stop_audit_epoch("sess", "OK", t=now - 101) is not None
        assert cli._stop_audit_epoch("sess", "OK", t=now - 94) is None  # first line after t is another reply
        assert cli._stop_audit_epoch("sess", "OK") is None  # the newest line is another reply
        assert cli._stop_audit_epoch("sess", "OK", t=now - 200) is None  # logged too late for this reply


@pytest.mark.parametrize("through_server", [True, False])
class TestStaleReplyNotRevived:
    """A reply past its 7 days is not given new days by another turn's Stop line."""

    def run(self, request, monkeypatch, capsys, tmp_path, through_server, stop_text, reply="OK", age=8 * 86400):
        if through_server:
            request.getfixturevalue("served")
        else:
            monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: False)
        if stop_text is not None:
            paths.audit_append({"ts": iso(-30), "hook": "Stop",
                                "payload": {"session_id": "sess", "last_assistant_message": stop_text}})
        path = transcript(tmp_path, user("old question"), assistant(reply, timestamp=iso(-age)))
        submit(monkeypatch, capsys, "now", transcript=path)

    @pytest.mark.parametrize("stop_text", [None, "OK, next topic", "OK", " OK \n"])
    def test_expired(self, request, rconn, monkeypatch, capsys, tmp_path, through_server, stop_text):
        self.run(request, monkeypatch, capsys, tmp_path, through_server, stop_text)
        assert contents(rconn) == ["[user] now"]
        assert not [k for k in rconn.keys("doc*")]

    def test_expired_document(self, request, rconn, monkeypatch, capsys, tmp_path, through_server):
        long = "OK. " * 400
        self.run(request, monkeypatch, capsys, tmp_path, through_server, long, reply=long)
        assert contents(rconn) == ["[user] now"] and rconn.keys("doc*") == []

    def test_in_time_reply_still_recovered(self, request, rconn, monkeypatch, capsys, tmp_path, through_server):
        self.run(request, monkeypatch, capsys, tmp_path, through_server, None, age=3600)
        assert contents(rconn) == ["[claude] OK", "[user] now"]
        row = records(rconn)[0]
        assert 601100 < rconn.ttl("mem:" + row["id"].decode()) <= 601200

    def test_stop_resend_is_one_record(self, request, rconn, monkeypatch, capsys, tmp_path, through_server):
        if through_server:
            request.getfixturevalue("served")
        else:
            monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: False)
        submit(monkeypatch, capsys, "q1")
        stop_turn(monkeypatch, "a1")
        stop_turn(monkeypatch, "a1")
        submit(monkeypatch, capsys, "q2", transcript=transcript(tmp_path, user("q1"), assistant("a1")))
        assert contents(rconn).count("[claude] a1") == 1


class TestFixedDeadline:
    def slow(self, monkeypatch, seconds):
        def embed(texts, kind, model):
            time.sleep(seconds)
            return conftest.fake_embed_many(texts, kind, model)

        monkeypatch.setattr(processor, "embed_many", embed)

    @pytest.mark.parametrize("body", ["deadline short", "deadline document. " * 40])
    def test_expires_during_embedding(self, db, monkeypatch, body):
        db.cfg["ttl_seconds"] = 3
        self.slow(monkeypatch, 1.6)
        assert db.save_memory(body, written_at=time.time() - 2)["status"] == "expired"
        assert db.client.keys("mem:*") + db.client.keys("doc*") == []

    @pytest.mark.parametrize("body", ["deadline fixed", "deadline fixed document. " * 40])
    def test_fixed_end(self, db, monkeypatch, body):
        self.slow(monkeypatch, 1.2)
        written = time.time() - 100
        db.save_memory(body, role="user", turn_id="t", written_at=written)
        keys = [k for k in db.client.keys("*") if k != b"__n3mc_test_db__"]
        end = expire_at_ms(written, 604800)
        assert {db.client.pexpiretime(k) for k in keys} == {end}
        db.search("deadline")
        assert {db.client.pexpiretime(k) for k in keys} == {end}
        assert db.save_memory(body, role="user", turn_id="t", written_at=written)["status"] == "duplicate"

    def test_values(self):
        assert expire_at_ms(1000.5, 10, now=2000) == 1010500 and expire_at_ms(None, 10) is None


class TestHookSearchOutput:
    def test_block(self, served, rconn, monkeypatch, capsys):
        first = submit(monkeypatch, capsys, "the otter lives by the river")
        assert first.startswith("# Recalled Memory Context\nSource: N3MC Lite (7-day working memory)\n"
                                "Search query: the otter lives by the river\n\n")
        assert "_No memories found._" in first
        out = submit(monkeypatch, capsys, "where does the otter\nlive?", session="other")
        assert "Search query: where does the otter live?" in out
        assert "### [" in out and " turn=" in out and " score=" in out and " saved=" in out
        assert "[user] the otter lives by the river" in out and "save_memory" not in out

    def test_no_server_with_notice(self, monkeypatch, capsys):
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: False)
        cli._notify("port_conflict", "conflict text")
        out = submit(monkeypatch, capsys, "q")
        assert out.startswith(f"{context.TITLE}\n{context.SOURCE}\n\n> ⚠️ N3MC notice: ")
        assert "_(memory search unavailable: the memory server is still starting" in out


class TestHookSearchException:
    @pytest.mark.parametrize("last", ["yesterday", [1], True])
    def test_broken_last_shown(self, last):
        cli._write_notices({"k": {"message": "m", "last_shown": last}})
        assert cli.take_due_notices() == ["m"]
        assert isinstance(cli._read_notices()["k"]["last_shown"], float)
        assert cli.take_due_notices() == []

    def test_exception_still_saves(self, cfg, rconn, monkeypatch, capsys):
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: False)

        def boom(*a):
            raise PermissionError("notices.json")

        monkeypatch.setattr(cli, "take_due_notices", boom)
        out = submit(monkeypatch, capsys, "still saved")
        assert "_(memory search unavailable: PermissionError)_" in out
        assert contents(rconn) == ["[user] still saved"] and records(rconn)[0]["turn_id"].decode() == turn_file()


class TestHookExitStatus:
    @pytest.mark.parametrize("module", ["n3mc_mcp.lite_hook", "n3mc_mcp.lite_stop_hook"])
    def test_exit_zero_with_everything_down(self, data_dir, tmp_path, module):
        conftest.write_config(data_dir, redis_url="redis://127.0.0.1:1/0", server_port=conftest.free_port())
        # a fresh failure marker: the child does not try to start a real server
        (data_dir / "server_start_failed").write_text("x", encoding="utf-8")
        payload = json.dumps({"prompt": "p", "session_id": "s", "last_assistant_message": "m",
                              "cwd": str(tmp_path)})
        done = subprocess.run([sys.executable, "-m", module], input=payload.encode(), capture_output=True,
                              cwd=str(conftest.REPO), timeout=90)
        assert done.returncode == 0
        if module.endswith("lite_hook"):
            assert b"# Recalled Memory Context" in done.stdout
        else:
            assert done.stdout == b""
