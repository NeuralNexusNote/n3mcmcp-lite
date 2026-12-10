"""Layer 4: regressions (spec §9). Embeddings are deterministic fakes."""
import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest

from n3mc_mcp import cli, config, context, paths, processor, server, tools
from n3mc_mcp.database import Database, create_client, _resolve_localhost

import conftest
from conftest import REDIS_TEST_URL, REPO, write_config


def call(runner, name, args=None, nudge=False):
    return runner.call(name, args or {}, nudge=nudge)


def data(text):
    return json.JSONDecoder().raw_decode(text)[0]


def every_key(client):
    return sorted(k.decode() for k in client.keys("*") if k.decode() != conftest.MARKER)


def age(db, record_id, seconds):
    db.client.hset("mem:" + record_id, "timestamp_epoch", time.time() - seconds)


class TestQueryCleaning:
    def test_removed(self):
        assert processor.prepare_query("「記憶装置」は？") == "記憶 憶装 装置 は"
        assert processor.drop_lone_cjk_tokens("記憶 憶装 装置 は") == "記憶 憶装 装置"
        assert processor.prepare_query("a\x00b _ （c）") == "a b c"
        assert processor.drop_lone_cjk_tokens("して ます") == "して ます"
        assert processor.drop_lone_cjk_tokens("して 天気") == "天気"

    def test_hit(self, db):
        db.save_memory("外部の記憶装置を交換した")
        assert db._bm25_search("「記憶装置」は？", 10, "")

    @pytest.mark.parametrize("query", ["\x00\x01", "{}[]<>", '"|~', "@field:{x}", "a-b", "「」『』", "_ __", "*",
                                       "-1", "%%x%%", "$vec", "a\\b", "😀", "&&", "=>[KNN 1]"])
    def test_no_exception(self, db, query, capsys):
        db.save_memory("anything")
        db.search(query)
        assert "keyword search skipped" not in capsys.readouterr().err


class TestExactOnlyDedup:
    def test_near_duplicates_are_saved(self, db):
        assert db.save_memory("budget 100 yen")["saved"] and db.save_memory("budget 120 yen")["saved"]
        document = "setting line value\n" * 40
        assert db.save_memory(document)["saved"]
        assert db.save_memory(document.replace("value", "VALUE", 1))["saved"]
        assert db.save_memory(document)["status"] == "duplicate"


class TestTimeWindow:
    def test_prefilter(self, db):
        old = db.save_memory("window target alpha beta")
        age(db, old["id"], 10 * 86400)
        for index in range(30):
            db.save_memory(f"window target alpha beta {index}")
        until = time.time() - 9 * 86400
        normal, weak, _ = db.search("window target alpha beta", limit=2, until=until)
        assert [r["id"] for r in normal + weak] == [old["id"]]


class TestShaping:
    def test_vector_floor_and_relative_cut(self, db, monkeypatch):
        db.cfg.update(min_results=0)
        db.save_memory("apple banana cherry")
        assert db.search("zzz qqq")[0] == []
        db.cfg.update(vector_min_cos=0.0, min_score=0.0)
        db.save_memory("unrelated words entirely")
        monkeypatch.setattr(db, "_bm25_search", lambda *a: [])
        assert [r["content"] for r in db.search("apple banana cherry")[0]] == ["apple banana cherry"]

    def test_newest_version_first(self, db):
        db.cfg.update(version_sim_threshold=0.9, min_results=0)
        words = " ".join(f"setting{i}" for i in range(30))
        old = db.save_memory(words + " oldvalue")
        age(db, old["id"], 3600)
        new = db.save_memory(words + " newvalue")
        normal = db.search("setting1 setting2 oldvalue")[0]
        assert [r["id"] for r in normal] == [new["id"], old["id"]]
        assert normal[0]["score"] > normal[1]["score"] and all(r["_version_group"] == 1 for r in normal)
        db.cfg.update(relative_min_score_ratio=1.0)
        assert len(db.search("setting1 setting2 oldvalue")[0]) == 2

    def test_short_rows_are_not_grouped(self, db):
        db.cfg.update(version_sim_threshold=0.5)
        db.save_memory("price 10")
        db.save_memory("price 20")
        assert not any("_version_group" in r for r in db.search("price")[0])


class TestRender:
    def row(self, **extra):
        return {"id": "i", "content": "body", "timestamp_epoch": 1_800_000_000.0, "score": 0.5, "turn_id": "",
                **extra}

    def test_saved_is_local(self):
        local = time.strftime("%Y-%m-%d %H:%M", time.localtime(1_800_000_000))
        text = context.render_search([], [self.row()], [])
        assert f"saved={local} (UTC" in text and text.startswith(context.VERSION_LINE) and "turn=" not in text

    def test_weak_layout(self):
        weak = [self.row(_weak=True)]
        both = context.render_search([], [self.row()], weak)
        assert both.index("### ") < both.index(context.WEAK_HEADING) < both.rindex("### ")
        only = context.render_search([], [], weak)
        assert only.startswith(f"{context.EMPTY}\n\n{context.WEAK_HEADING}") and context.VERSION_LINE not in only
        assert context.WEAK_HEADING not in context.render_search([], [self.row()], [])
        assert context.render_search([], [], []) == context.EMPTY

    def test_notices_once_and_late_ones_next_time(self, runner, cfg):
        config.add_notice(cfg, "shared_redis: first")
        assert "> ⚠️ N3MC notice: shared_redis: first" in call(runner, "search_memory", {"query": "x"})
        assert "shared_redis: first" not in call(runner, "search_memory", {"query": "x"})
        config.add_notice(cfg, "config_refused: later")
        assert "config_refused: later" in call(runner, "search_memory", {"query": "x"})


class TestConfig:
    def test_unreadable_file_is_untouched(self, data_dir):
        (data_dir / "config.json").write_text("{broken", encoding="utf-8")
        cfg = config.load_config()
        assert cfg["_unreadable"] and cfg["owner_id"] and cfg["_notices"][0].startswith("config_unreadable: ")
        assert (data_dir / "config.json").read_text(encoding="utf-8") == "{broken"

    def test_wrong_types(self, data_dir):
        write_config(data_dir, vector_min_cos="0.80", search_result_limit=True, min_score=0.3)
        before = (data_dir / "config.json").read_bytes()
        cfg = config.load_config()
        assert (cfg["vector_min_cos"], cfg["search_result_limit"], cfg["min_score"]) == (0.83, 20, 0.3)
        assert sum(n.startswith("config_type: ") for n in cfg["_notices"]) == 2
        assert (data_dir / "config.json").read_bytes() == before

    def test_bom_and_env_override(self, data_dir, monkeypatch):
        raw = (data_dir / "config.json").read_bytes()
        (data_dir / "config.json").write_bytes(b"\xef\xbb\xbf" + raw)
        monkeypatch.setenv("N3MC_REDIS_URL", "redis://elsewhere:1/0")
        cfg = config.load_config()
        assert not cfg["_unreadable"] and cfg["redis_url"] == "redis://elsewhere:1/0"
        assert "elsewhere" not in (data_dir / "config.json").read_text(encoding="utf-8-sig")

    def test_unreadable_save_warns(self, data_dir, rconn, monkeypatch):
        (data_dir / "config.json").write_text("[]", encoding="utf-8")
        monkeypatch.setenv("N3MC_REDIS_URL", REDIS_TEST_URL)
        cfg = config.load_config()
        db = Database(cfg)
        reply = data(call(tools.ToolRunner(cfg, db), "save_memory", {"content": "temporary owner"}))
        assert reply["warning"] == "config_unreadable" and "temporary owner_id" in reply["detail"]


class TestTestSafety:
    def test_live_url_is_refused(self, tmp_path):
        folder = tmp_path / "live" / ".n3mc-workingmemory"
        folder.mkdir(parents=True)
        body = json.dumps({"redis_url": "redis://localhost:6379/0"}).encode()
        (folder / "config.json").write_bytes(b"\xef\xbb\xbf" + body)
        live = conftest.live_redis_urls(str(tmp_path / "live"))
        assert live == {"redis://localhost:6379/0"}
        assert conftest.test_url_problem("redis://127.0.0.1:6379/0", live)
        assert conftest.test_url_problem("", live)
        assert conftest.test_url_problem("redis://127.0.0.1:6390/0", live) is None

    def test_unmarked_data_is_not_flushed(self, redis_client):
        redis_client.delete(conftest.MARKER)
        redis_client.set("someone:data", 1)
        with pytest.raises(pytest.skip.Exception):
            conftest.flush_test_db(redis_client)
        assert redis_client.get("someone:data") == b"1"
        redis_client.set(conftest.MARKER, 1)


class TestFilterScore:
    def test_old_and_other_session_survive(self, db, monkeypatch):
        cos = {"fresh": 0.86, "old": 0.95, "other": 0.99, "other2": 0.95}
        ids = {}
        for name in cos:
            session = "test-session" if name in ("fresh", "old") else "elsewhere"
            ids[name] = db.save_memory(f"record {name}", session_id=session)["id"]
        age(db, ids["old"], 3 * 86400)
        age(db, ids["other"], 86400)
        age(db, ids["other2"], 86400)
        rows = db._vector_search(processor.embed("record fresh", "query", "m"), 10, "")
        for row in rows:
            row["cos"] = cos[row["content"].split()[1]]
        monkeypatch.setattr(db, "_vector_search", lambda *a: [dict(r) for r in rows])
        monkeypatch.setattr(db, "_bm25_search", lambda *a: [])
        db.cfg.update(lexical_rerank_enabled=False, min_results=0)
        normal = db.search("q")[0]
        names = [r["content"].split()[1] for r in normal]
        assert names[0] == "fresh" and sorted(names) == ["fresh", "old", "other", "other2"]
        assert [r["score"] for r in normal] == sorted((r["score"] for r in normal), reverse=True)
        assert normal[0]["filter_score"] < min(r["filter_score"] for r in normal[1:])


class TestRedisTimeouts:
    def test_client_options(self, rconn):
        assert rconn.connection_pool.connection_kwargs["socket_timeout"] == 5

    def test_silent_server(self, cfg):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(5)
        try:
            cfg["redis_url"] = f"redis://127.0.0.1:{listener.getsockname()[1]}/0"
            db = Database(cfg)
            started = time.monotonic()
            assert db.ensure_connected() == "unreachable"
            assert time.monotonic() - started < 7
            first = db.client
            closed = []
            first.close = lambda: closed.append(True)
            db.ensure_connected()
            assert closed and db.client is not first
        finally:
            listener.close()


_LOAD = "from n3mc_mcp import config; print(config.load_config()['owner_id'])"


class TestConfigCreate:
    def run(self, count):
        processes = [subprocess.Popen([sys.executable, "-c", _LOAD], stdout=subprocess.PIPE, cwd=str(REPO),
                                      text=True) for _ in range(count)]
        return {p.communicate(timeout=60)[0].strip() for p in processes}

    def test_one_owner_id(self, data_dir):
        (data_dir / "config.json").unlink()
        owners = self.run(8)
        assert owners == {json.loads((data_dir / "config.json").read_text())["owner_id"]}

    def test_missing_ids_filled_once(self, data_dir):
        (data_dir / "config.json").write_text(json.dumps({"min_score": 0.3}), encoding="utf-8")
        owners = self.run(2)
        stored = json.loads((data_dir / "config.json").read_text())
        assert owners == {stored["owner_id"]} and stored["min_score"] == 0.3 and stored["local_id"]

    def test_update_uses_replace_and_migration_uses_link(self, data_dir, tmp_path, monkeypatch):
        used = []
        real_replace, real_link = os.replace, os.link
        monkeypatch.setattr(os, "replace", lambda a, b: used.append("replace") or real_replace(a, b))
        monkeypatch.setattr(os, "link", lambda a, b: used.append("link") or real_link(a, b))
        config.load_config()
        assert used == ["replace"]
        legacy = tmp_path / "legacy.json"
        legacy.write_text(json.dumps({"owner_id": "legacy-owner", "local_id": "l"}), encoding="utf-8")
        monkeypatch.setattr(paths, "legacy_config_path", lambda: str(legacy))
        monkeypatch.delenv("N3MC_DATA_DIR")
        used.clear()
        assert config.load_config()["owner_id"] == "legacy-owner"
        assert used[0] == "link" and legacy.exists()


class TestConfigRanges:
    @pytest.mark.parametrize("key,value", [
        ("ttl_seconds", 604800.5), ("ttl_seconds", 0), ("embedding_dim", 768.0), ("chunk_overlap", 400),
        ("chunk_threshold", 10), ("half_life_days", 0), ("min_score", 1.5), ("min_results", -1),
        ("min_results", 1.5)])
    def test_ignored(self, data_dir, key, value):
        write_config(data_dir, **{key: value})
        cfg = config.load_config()
        assert cfg[key] == config.DEFAULTS[key]
        assert any(f'"{key}"' in n for n in cfg["_notices"])

    def test_zero_min_results(self, data_dir):
        write_config(data_dir, min_results=0)
        assert config.load_config()["min_results"] == 0

    def test_overlap_follows_threshold(self, data_dir):
        write_config(data_dir, chunk_threshold=100)
        for _ in range(2):
            cfg = config.load_config()
            assert cfg["chunk_overlap"] == 25 and cfg["_notices"] == []
        assert json.loads((data_dir / "config.json").read_text())["chunk_overlap"] == 25


class TestLongSaveAtomic:
    def test_embed_failure_leaves_nothing(self, db, monkeypatch):
        body = "atomic long body. " * 60

        def boom(*a):
            raise RuntimeError("embed failed")

        monkeypatch.setattr(processor, "embed_many", boom)
        with pytest.raises(RuntimeError):
            db.save_memory(body)
        assert every_key(db.client) == []
        monkeypatch.setattr(processor, "embed_many", conftest.fake_embed_many)
        assert db.save_memory(body)["saved"]

    def test_one_script_writes_everything(self, db, monkeypatch):
        calls = []
        real = db._write
        monkeypatch.setattr(db, "_write", lambda *a: calls.append(a) or real(*a))
        result = db.save_memory("one script. " * 80)
        assert len(calls) == 1 and len(calls[0][2]) == result["chunks"] + 1


class TestGuardScriptAndPortReload:
    @pytest.mark.parametrize("body", ["interrupted short", "interrupted long. " * 60])
    def test_interrupted_send(self, db, monkeypatch, body):
        from n3mc_mcp.database import SAVE_WITH_GUARD

        real = db._script

        def broken(**kwargs):
            raise ConnectionError("cut while sending")

        monkeypatch.setattr(db, "_script", lambda source: broken if source == SAVE_WITH_GUARD else real(source))
        with pytest.raises(ConnectionError):
            db.save_memory(body)
        assert every_key(db.client) == []
        monkeypatch.setattr(db, "_script", real)
        assert db.save_memory(body)["saved"]
        assert db.save_memory(body)["status"] == "duplicate"
        assert all(db.client.ttl(k) > 0 for k in every_key(db.client))

    def test_only_own_guard_is_released(self, db):
        from n3mc_mcp.database import RELEASE_FAILED_GUARD

        db.client.set("mem:sha:x", "another-id")
        db._script(RELEASE_FAILED_GUARD)(keys=["mem:sha:x", "mem:missing"], args=["my-id"])
        assert db.client.get("mem:sha:x") == b"another-id"

    def test_thin_client_follows_server_port(self, data_dir, monkeypatch):
        seen = []

        def forward(cfg, name, args, nudge):
            seen.append((cfg["server_port"], cfg["owner_id"]))
            return "ok"

        monkeypatch.setattr(cli, "forward_tool", forward)
        monkeypatch.setattr(server, "_config", None)
        asyncio.run(server.call_tool("list_memories", {}))
        stored = json.loads((data_dir / "config.json").read_text())
        stored["server_port"] = 23456
        (data_dir / "config.json").write_text(json.dumps(stored), encoding="utf-8")
        asyncio.run(server.call_tool("list_memories", {}))
        (data_dir / "config.json").write_text("{broken", encoding="utf-8")
        asyncio.run(server.call_tool("list_memories", {}))
        assert [p for p, _ in seen] == [conftest.TEST_PORT, 23456, 23456]
        assert len({o for _, o in seen}) == 1


class TestIndexFailure:
    def test_plain_redis(self, cfg, rconn):
        import redis

        db = Database(cfg)

        def no_search():
            raise redis.ResponseError("unknown command 'FT.CREATE'")

        db._create_index = no_search
        assert db.ensure_connected() == "no_index"
        text = call(tools.ToolRunner(cfg, db), "list_memories")
        assert text.startswith("Error: memory backend unreachable. ") and "needs Redis Stack" in text
        del db._create_index
        assert db.ensure_connected() == "ok"

    def test_dimension_mismatch(self, db, cfg):
        cfg["embedding_dim"] = 16
        db.ensure_index()
        assert any(n.startswith("index_dim_mismatch: ") for n in cfg["_notices"])


def _old_index(client, dim):
    client.execute_command("FT.CREATE", "n3mc_idx", "ON", "HASH", "PREFIX", 1, "mem:", "SCHEMA", "content", "TEXT",
                           "embedding", "VECTOR", "FLAT", 6, "TYPE", "FLOAT32", "DIM", dim,
                           "DISTANCE_METRIC", "COSINE")


class TestIndexFtsField:
    def test_prefix_and_code_are_not_indexed(self, db):
        short = db.save_memory("hello ```x``` there", role="user", turn_id="t")
        row = db.client.hgetall("mem:" + short["id"])
        assert row[b"content"] == b"[user] hello [code omitted] there"
        assert b"user" not in row[b"content_fts"] and b"omitted" not in row[b"content_fts"] + row[b"content_ngram"]
        long = db.save_memory("long reply text. " * 50, role="claude", turn_id="t")
        chunk = db.client.hgetall("mem:" + long["ids"][0])
        assert chunk[b"content"].startswith(b"[claude 1/") and b"claude" not in chunk[b"content_fts"]
        manual = db.save_memory("a ```b``` c")
        assert b"omitted" not in db.client.hget("mem:" + manual["id"], "content_fts")
        assert db._bm25_search("claude", 10, "") == [] and db._bm25_search("omitted", 10, "") == []

    def test_old_index_is_rebuilt_once(self, cfg, rconn):
        rconn.hset("mem:old", mapping={"content": "old record", "content_ngram": "old record",
                                       "owner_id": cfg["owner_id"]})
        _old_index(rconn, 768)
        db = Database(cfg)
        assert db.ensure_connected() == "ok"
        assert "content_fts" in db._index_shape()[0] and rconn.exists("mem:old")
        commands = []
        real = db.client.execute_command
        db.client.execute_command = lambda *a, **k: commands.append(a[0]) or real(*a, **k)
        db.ensure_index()
        assert "FT.DROPINDEX" not in commands

    def test_other_dimension_is_not_rebuilt(self, cfg, rconn):
        _old_index(rconn, 8)
        db = Database(cfg)
        db.ensure_connected()
        assert "content_fts" not in db._index_shape()[0]
        assert any(n.startswith("index_dim_mismatch: ") for n in cfg["_notices"])


class TestEnforceEphemeral:
    OTHER = "n3mc-test-other-db"

    def other_db(self, client, *command):
        pipe = client.pipeline(transaction=False)
        pipe.execute_command("SELECT", 1)
        pipe.execute_command(*command)
        pipe.execute_command("SELECT", 0)
        pipe.execute()

    def spy(self, cfg, monkeypatch, info=None, refuse=False):
        import redis

        db = Database(cfg)
        db.client = create_client(REDIS_TEST_URL)
        calls = []

        def config_set(key, value):
            if refuse:
                raise redis.ResponseError("unknown command CONFIG")
            calls.append(key)

        monkeypatch.setattr(db.client, "config_set", config_set)
        if info is not None:
            monkeypatch.setattr(db.client, "info", info)
        db.enforce_ephemeral()
        db.client.close()
        return calls

    def shared(self, cfg):
        return any(n.startswith("shared_redis: ") for n in cfg["_notices"])

    def test_empty_and_n3mc_only(self, cfg, rconn, monkeypatch):
        self.other_db(rconn, "DEL", self.OTHER)
        rconn.delete(conftest.MARKER)
        try:
            assert self.spy(cfg, monkeypatch) == ["appendonly", "save"]
            for key in ("mem:a", "doc:b", "docsha:c", "mem:sha:d"):
                rconn.set(key, 1)
            assert self.spy(cfg, monkeypatch) == ["appendonly", "save"]
        finally:
            rconn.flushdb()
            rconn.set(conftest.MARKER, 1)

    def test_other_keys(self, cfg, rconn, monkeypatch):
        rconn.set("somebody", 1)
        assert self.spy(cfg, monkeypatch) == [] and self.shared(cfg)

    def test_other_database(self, cfg, rconn, monkeypatch):
        rconn.delete(conftest.MARKER)
        try:
            self.other_db(rconn, "SET", self.OTHER, 1, "EX", 60)
            assert self.spy(cfg, monkeypatch) == [] and self.shared(cfg)
        finally:
            self.other_db(rconn, "DEL", self.OTHER)
            rconn.set(conftest.MARKER, 1)

    def test_refused_info(self, cfg, rconn, monkeypatch):
        import redis

        def refused(*a):
            raise redis.ResponseError("no INFO")

        assert self.spy(cfg, monkeypatch, info=refused) == [] and self.shared(cfg)

    def test_config_refused(self, cfg, rconn, monkeypatch):
        rconn.delete(conftest.MARKER)
        try:
            self.spy(cfg, monkeypatch, refuse=True)
        finally:
            rconn.set(conftest.MARKER, 1)
        assert any(n.startswith("config_refused: ") for n in cfg["_notices"])


class TestCodeOmittedOnSave:
    def test_stored_without_code(self, db):
        short = db.save_memory("run ```make all``` with `-j`")
        assert db.client.hget("mem:" + short["id"], "content") == b"run [code omitted] with `-j`"
        long = db.save_memory("words " * 90 + "```" + "code " * 40)
        stored = db.client.hget("doc:" + long["parent_id"], "content").decode()
        assert stored.endswith("[code omitted]") and "code code" not in stored
        assert db.save_memory("run ```other``` with `-j`")["status"] == "duplicate"

    def test_skip_setting(self, db):
        db.cfg["skip_code_blocks"] = True
        assert db.save_memory("a ```b```") == {"status": "skipped_code", "saved": False}

    def test_old_record_is_purified_on_display(self, db, runner):
        saved = db.save_memory("placeholder")
        db.client.hset("mem:" + saved["id"], "content", "old ```raw code``` record")
        assert "raw code" not in call(runner, "list_memories")


class TestSurroundingWhitespace:
    def test_strip(self, db):
        saved = db.save_memory(" \nAAA\n ")
        assert db.client.hget("mem:" + saved["id"], "content") == b"AAA"
        assert db.save_memory("AAA")["status"] == "duplicate"
        body = "line one\n\nline two\n" * 30
        long = db.save_memory("\n  " + body)
        assert db.client.hget("doc:" + long["parent_id"], "content").decode() == body.strip()
        assert db.save_memory("   ")["reason"] == "empty content"


class TestModelWait:
    def test_keyword_only_while_loading(self, db, runner, monkeypatch):
        monkeypatch.setattr(processor, "embed_many", conftest.REAL["embed_many"])
        monkeypatch.setattr(processor, "MODEL_WAIT_SECONDS", 0.2)
        monkeypatch.setattr(processor, "_model", None)
        with processor._model_lock:
            saved = data(call(runner, "save_memory", {"content": "loading time note"}))
            text = call(runner, "search_memory", {"query": "loading note"})
        assert saved["warning"] == "embedding_unavailable" and "still loading" in saved["detail"]
        assert "> ⚠️ N3MC notice: The embedding model" in text and "still loading" in text
        assert "loading time note" in text

    def test_failed_load_is_reported(self, db, runner, monkeypatch):
        monkeypatch.setattr(processor, "embed_many", conftest.REAL["embed_many"])
        monkeypatch.setattr(processor, "_model", None)
        attempts = []

        def fail(name):
            attempts.append(name)
            raise OSError("offline")

        monkeypatch.setattr(processor, "_construct", fail)
        for _ in range(3):
            assert "could not be loaded (OSError: offline)" in call(runner, "search_memory", {"query": "x"})
        assert len(attempts) == 1


class TestListPaging:
    def test_singles_behind_many_chunks(self, db):
        db.save_memory("the lonely single")
        db.save_memory("".join(chr(0x4E00 + i % 2000) for i in range(78_100)))
        rows = db.list_memories(20)
        assert [r["content"][:5] for r in rows if not r.get("_doc")] == ["the l"] and len(rows) == 2


class TestNoTtlRefresh:
    def test_search_keeps_ttls(self, db):
        db.save_memory("ttl single otter")
        db.save_memory("ttl document otter. " * 50)
        keys = every_key(db.client)
        for key in keys:
            db.client.expire(key, 1000)
        db.search("otter")
        assert all(995 <= db.client.ttl(k) <= 1000 for k in keys)


class TestOrBm25:
    def test_any_term(self, db):
        db.save_memory("the quick fox")
        db.save_memory("記憶装置の交換")
        assert db._bm25_search("quick fox elephant", 10, "")
        assert db._bm25_search("what did the quick fox do", 10, "")
        assert db._bm25_search("記憶装置 大阪", 10, "")
        assert processor.lexical_bonus("note", "a note, written down for later reading and review", 0.3, 0) > 0.29


class TestTimeBoundsStrict:
    @pytest.mark.parametrize("value", ["yesterday", "2026/11/13", "2026-13-01"])
    def test_unreadable(self, value):
        with pytest.raises(ValueError, match="Error: since must be an ISO 8601"):
            processor.parse_time_bounds(value, None)

    def test_order(self):
        with pytest.raises(ValueError, match="since is later than until"):
            processor.parse_time_bounds("2026-11-14", "2026-11-13")
        assert processor.parse_time_bounds("", "") == (None, None)


class TestLexicalOncePerSearch:
    """One search splits each text into words once; the scores stay those of lexical_bonus."""

    LONG = ["long reply number {} about the deployment pipeline. ".format(i) * 12 for i in range(3)]

    def save(self, db):
        for text in self.LONG:
            assert db.save_memory(text)["saved"]
        for text in ("deployment pipeline short note", "another short note", "pipeline"):
            db.save_memory(text)

    def test_each_text_once(self, db, monkeypatch):
        self.save(db)
        monkeypatch.setattr(processor, "embed_many", lambda *a: None)  # the test vectors split words too
        seen = []
        real = processor.prepare_query
        monkeypatch.setattr(processor, "prepare_query", lambda text: seen.append(text) or real(text))
        query = "deployment pipeline reply"
        db.search(query)
        assert seen.count(query) == 2  # the BM25 query and the lexical tokens
        others = [t for t in seen if t != query]
        assert len(others) == len(set(others)) and others

    def test_scores_unchanged(self, db):
        self.save(db)
        db.cfg.update(min_score=0.0, relative_min_score_ratio=0.0)
        query = "deployment pipeline reply"
        normal, weak, _ = db.search(query)
        cfg = db.cfg
        rows = normal + weak
        assert any(r.get("_doc") for r in rows) and any(not r.get("_doc") for r in rows)
        for row in rows:
            match = cfg["b_session_match"] if row["session_id"] == db.default_session else cfg["b_session_mismatch"]
            base = processor.base_score(row["cos_sim"], row["keyword_relevance"]) * processor.b_local(row["importance"])
            bonus = processor.lexical_bonus(query, row["content"], cfg["rerank_weight"], cfg["rerank_phrase_weight"])
            assert row["filter_score"] == pytest.approx(base + bonus, abs=1e-12)
            decay = processor.time_decay(row["timestamp_epoch"], cfg["half_life_days"])
            final = processor.final_score(row["cos_sim"], row["keyword_relevance"], decay,
                                          processor.b_local(row["importance"]), match)
            assert row["score"] == pytest.approx(final + bonus, abs=1e-6)


class TestRepairReembed:
    def test_adds_vectors(self, db, runner):
        ids = [db.save_memory(f"repair entry {i}", embed=False)["id"] for i in range(205)]
        for record_id in ids:
            db.client.expire("mem:" + record_id, 500)
        first = data(call(runner, "repair_memory"))
        assert (first["reembedded"], first["remaining"]) == (200, 5)
        assert data(call(runner, "repair_memory"))["reembedded"] == 5
        assert db.client.hexists("mem:" + ids[0], "embedding") and db.client.ttl("mem:" + ids[0]) <= 500

    def test_keyword_score_kept(self, db):
        """Adding `embedding` to indexed records must not lower their BM25 score (§3.10)."""
        for i in range(5):
            db.save_memory(f"filler record number {i} about gardens and weather", embed=False)
        db.save_memory("The vault passphrase is zanzibar kumquat", embed=False)

        def score():
            return [round(r["bm25"], 6) for r in db._bm25_search("vault passphrase", 10, "")]

        before = score()
        assert db.repair()["reembedded"] == 6
        assert score() == before and len(before) == 1
        normal, _, _ = db.search("vault passphrase")
        assert normal and "zanzibar" in normal[0]["content"]

    def test_no_rebuild_without_vectors(self, db, monkeypatch):
        db.save_memory("already has a vector")
        calls = []
        monkeypatch.setattr(db, "_rebuild_index", lambda: calls.append(1))
        assert db.repair()["reembedded"] == 0 and calls == []


class TestDeleteOwner:
    def test_other_owner(self, db):
        long = db.save_memory("owned body. " * 60)
        owner = db.cfg["owner_id"]
        db.cfg["owner_id"] = "intruder"
        assert db.delete_memory(long["parent_id"])["status"] == "not_found"
        assert db.delete_memory(long["ids"][0])["status"] == "not_found"
        db.cfg["owner_id"] = owner
        assert db.delete_memory(long["parent_id"])["chunks_deleted"] == long["chunks"]


class TestGuardNx:
    def test_concurrent(self, db):
        results = []
        threads = [threading.Thread(target=lambda: results.append(db.save_memory("raced text"))) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert [r["saved"] for r in results].count(True) == 1 and len(db.client.keys("mem:0*")) == 1


class TestAccessCountNoGhost:
    def test_deleted_during_search(self, db, monkeypatch):
        saved = db.save_memory("vanishing record")
        real = db._version_order

        def delete_then_order(rows):
            db.delete_memory(saved["id"])
            return real(rows)

        monkeypatch.setattr(db, "_version_order", delete_then_order)
        db.search("vanishing record")
        assert every_key(db.client) == []


class TestRecallOrphanChunks:
    def test_parent_then_orphans(self, db, runner):
        long = db.save_memory("orphan body text. " * 60, turn_id="T")
        text = call(runner, "recall_thread", {"turn_id": "T"})
        assert text.count("▶ ") == 1 and f"[doc×{long['chunks']}]" in text
        db.client.delete("doc:" + long["parent_id"])
        text = call(runner, "recall_thread", {"turn_id": "T"})
        assert text.count("▶ ") == long["chunks"] and "[doc" not in text


class TestRecallThreadSessions:
    def save(self, db, text, session, turn):
        db.save_memory(text, session_id=session, turn_id=turn)
        time.sleep(0.01)

    def test_sessions_are_not_mixed(self, db, runner):
        self.save(db, "before in SA", "SA", "Z")
        self.save(db, "question A", "SA", "A")
        self.save(db, "noise from SB", "SB", "B")
        self.save(db, "answer A", "SA", "A")
        self.save(db, "after in SA", "SA", "C")
        text = call(runner, "recall_thread", {"turn_id": "A", "before": 0, "after": 0})
        assert text.count("▶ ") == 2 and "noise" not in text and "before in" not in text
        wide = call(runner, "recall_thread", {"turn_id": "A", "before": 1, "after": 1})
        assert "before in SA" in wide and "after in SA" in wide and "noise" not in wide
        self.save(db, "same turn elsewhere", "SB", "A")
        reply = data(call(runner, "recall_thread", {"turn_id": "A"}))
        assert reply["status"] == "ambiguous" and reply["session_ids"] == ["SA", "SB"]
        only = call(runner, "recall_thread", {"turn_id": "A", "session_id": "SB", "before": 0, "after": 0})
        assert "same turn elsewhere" in only and "question A" not in only
        assert data(call(runner, "recall_thread", {"turn_id": "A", "session_id": "SC"}))["status"] == "not_found"
        assert data(call(runner, "recall_thread", {"turn_id": ""}))["reason"] == "turn_id required"


class TestResaveAfterDeleteLiteralPrefix:
    @pytest.mark.parametrize("text", ["[user] literal note", "[user] literal long " + "abc " * 120])
    def test_resave(self, db, text):
        key = "parent_id" if len(text) > 400 else "id"
        first = db.save_memory(text, turn_id="manual")
        db.delete_memory(first[key])
        assert db.save_memory(text, turn_id="manual", session_id="S")["saved"]
        db.delete_by_session("S")
        assert db.save_memory(text, turn_id="manual")["saved"]

    @pytest.mark.parametrize("body", ["literal both", "literal both long " + "abc " * 120])
    def test_the_other_guard_stays(self, db, body):
        body = body.strip()
        mcp = db.save_memory(f"[user] {body}", turn_id="m")
        hook = db.save_memory(body, role="user", turn_id="m")
        assert mcp["saved"] and hook["saved"]
        assert len(db.client.keys("*sha:*")) == 2
        db.delete_memory(mcp.get("parent_id") or mcp["id"])
        left = db.client.keys("*sha:*")
        assert len(left) == 1 and db.client.get(left[0]).decode() == (hook.get("parent_id") or hook["id"])
        assert db.client.ttl(left[0]) > 0


class TestParentDeleteTouchesOnlyItsKeys:
    def test_other_keys_survive(self, db):
        db.client.set("__n3mc_none__", "keep")
        db.client.set("other:data", "keep")
        long = db.save_memory("scoped delete. " * 60, session_id="S")
        guard = db.client.keys("docsha:*")[0]
        db.client.set(guard, "another-parent")
        db.delete_memory(long["parent_id"])
        assert db.client.get("__n3mc_none__") == b"keep" and db.client.get("other:data") == b"keep"
        assert db.client.get(guard) == b"another-parent"
        db.save_memory("another one. " * 60, session_id="S")
        db.save_memory("single", session_id="S")
        db.delete_by_session("S")
        assert every_key(db.client) == sorted(["__n3mc_none__", "other:data", guard.decode()])


class TestDeleteIdPrefix:
    def test_prefixes(self, db):
        long = db.save_memory("prefix body. " * 60)
        pid = long["parent_id"]
        assert db.delete_memory(f"doc:doc:{pid}")["status"] == "not_found"
        assert db.delete_memory(f"doc:{pid}") == {"status": "deleted", "id": pid, "chunks_deleted": long["chunks"]}
        single = db.save_memory("single prefix")
        assert db.delete_memory(f"mem:{single['id']}") == {"status": "deleted", "id": single["id"]}
        assert every_key(db.client) == []
        db.save_memory("guarded")
        assert db.delete_memory(db.client.keys("mem:sha:*")[0].decode())["status"] == "not_found"


class TestNudgeOnErrors:
    def test_each_error_ends_with_the_generic_reminder(self, runner, db, cfg, monkeypatch):
        for name, args, start in (
                ("save_memory", {"content": "x", "importance": "abc"}, '{"saved": false'),
                ("search_memory", {"query": "x", "since": "yesterday"}, "Error: since")):
            text = call(runner, name, args, nudge=True)
            assert text.startswith(start) and text.endswith(tools._NUDGE_GENERIC)

        def boom(*a, **k):
            raise RuntimeError("surprise")

        monkeypatch.setattr(db, "list_memories", boom)
        assert call(runner, "list_memories", nudge=True) == "Error: surprise" + tools._NUDGE_GENERIC
        cfg["redis_url"] = "redis://127.0.0.1:1/0"
        db.client.close()
        db.client = None
        text = call(runner, "search_memory", {"query": "x"}, nudge=True)
        assert text.startswith("Error: memory backend unreachable. Redis Stack is not reachable at 127.0.0.1:1.")
        assert text.endswith(tools._NUDGE_GENERIC)
        assert data(call(runner, "save_memory", {"content": "x"}))["status"] == "error"
        assert data(call(runner, "delete_memory", {"id": "x"}))["status"] == "error"
        assert data(call(runner, "repair_memory"))["message"].startswith("Redis Stack is not reachable")

    def test_success_reminders(self, runner):
        assert call(runner, "save_memory", {"content": "n"}, nudge=True).endswith(tools._NUDGE_AFTER_SAVE)
        assert call(runner, "search_memory", {"query": "n"}, nudge=True).endswith(tools._NUDGE_AFTER_SEARCH)
        assert call(runner, "list_memories", nudge=True).endswith(tools._NUDGE_GENERIC)


class TestConditionalWrites:
    def test_script(self, db):
        from n3mc_mcp.database import HSET_IF_EXISTS

        key = "mem:" + db.save_memory("conditional")["id"]
        db.client.expire(key, 100)
        assert db._script(HSET_IF_EXISTS)(keys=[key], args=["embedding", b"x"]) == 1
        assert db.client.ttl(key) <= 100
        assert db._script(HSET_IF_EXISTS)(keys=["mem:gone"], args=["embedding", b"x"]) == 0
        assert not db.client.exists("mem:gone")

    def test_repair_of_vanished_record(self, db, monkeypatch):
        saved = db.save_memory("vanish before repair", embed=False)

        def embed_then_delete(texts, kind, model):
            db.client.delete("mem:" + saved["id"])
            return conftest.fake_embed_many(texts, kind, model)

        monkeypatch.setattr(processor, "embed_many", embed_then_delete)
        assert db.repair()["reembedded"] == 0 and not db.client.exists("mem:" + saved["id"])

    def test_every_key_has_a_ttl(self, db):
        db.save_memory("ttl one", embed=False)
        db.save_memory("ttl two. " * 80)
        db.search("ttl")
        db.repair()
        assert all(db.client.ttl(k) > 0 for k in every_key(db.client))


class TestHangulFiller:
    @pytest.mark.parametrize("filler", ["ㅤ", "ᅟ", "ᅠ", "ﾠ", "⠀"])
    def test_blank_looking(self, db, filler):
        assert db.save_memory(filler * 3)["reason"] == "empty content (no visible characters)"
        saved = db.save_memory(f"x{filler}y")
        assert db.client.hget("mem:" + saved["id"], "content").decode() == f"x{filler}y"


class TestWeakMatches:
    def test_fill_to_three(self, db):
        db.save_memory("alpha beta gamma delta")
        for text in ("alpha unrelated one two", "beta unrelated three four", "nothing at all here"):
            db.save_memory(text)
        db.cfg.update(min_score=0.6)
        normal, weak, _ = db.search("alpha beta gamma delta")
        assert len(normal) == 1 and len(weak) == 2 and all(r["_weak"] for r in weak)
        assert weak[0]["filter_score"] >= weak[1]["filter_score"] >= 1e-6
        assert len(db.search("alpha beta gamma delta", limit=2)[1]) == 1
        db.cfg["min_results"] = 0
        assert db.search("alpha beta gamma delta")[1] == []
        db.cfg["min_results"] = 3
        assert db.search("   ")[1] == [] and db.search("")[1] == []

    def test_real_cosine_below_floor(self, db, monkeypatch):
        db.save_memory("floor check one two three four")
        monkeypatch.setattr(db, "_bm25_search", lambda *a: [])
        db.cfg["lexical_rerank_enabled"] = False
        normal, weak, _ = db.search("floor check")
        assert normal == [] and 0.4 < weak[0]["cos_sim"] < 0.83

    def test_one_row_per_parent(self, db):
        db.save_memory("parent weak words. " * 60)
        normal, weak, _ = db.search("parent weak words")
        assert len(normal) + len(weak) == 1

    def test_related_terms(self):
        assert processor.related_terms("[claude 1/2] N3MCの設定を Amber で [code omitted]") == {
            "n3mc", "の設", "設定", "定を", "amber"}
        assert config.DEFAULTS["weak_related_bonus"] == 0.025 and config.DEFAULTS["min_results"] == 3

    def test_related_bonus_order(self, db):
        def row(i, content, turn, score=0.1):
            return {"id": str(i), "content": content, "turn_id": turn, "filter_score": score, "timestamp_epoch": 1.0}

        normal = [row(1, "kestrel project plan", "a"), row(2, "kestrel budget", "b")]
        pool = [row(3, "higher scoring filler", "c", 0.11)] + [row(10 + i, f"noise {i}", "n", 0.05) for i in range(8)]
        pool.append(row(4, "kestrel meeting", "d", 0.10))
        assert [r["id"] for r in db._weak_matches("question", normal, pool, 2)] == ["4", "3"]
        same_turn = [row(1, "kestrel project plan", "a"), row(2, "kestrel budget", "a")]
        assert db._weak_matches("question", same_turn, pool, 1)[0]["id"] == "3"
        db.cfg["weak_related_bonus"] = 0
        assert db._weak_matches("question", normal, pool, 1)[0]["id"] == "3"


class TestGuardReleasedOnAnyFailure:
    @pytest.mark.parametrize("body", ["guard short", "guard long. " * 60])
    def test_bad_types_leave_nothing(self, db, body):
        assert db.save_memory(body, turn_id=12)["status"] == "error"
        assert every_key(db.client) == []
        saved = db.save_memory(body, agent_name="a\ud800", session_id="s\udfff", turn_id="t\ud800")
        key = "doc:" + saved["parent_id"] if "parent_id" in saved else "mem:" + saved["id"]
        assert db.client.hmget(key, "agent_name", "session_id", "turn_id") == [b"a", b"s", b"t"]


PLUGIN = REPO / "plugins" / "n3mc-workingmemory" / "hooks"


def run_plugin_script(home, path=None):
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
    if path is not None:
        env["PATH"] = path
    return subprocess.run([sys.executable, str(PLUGIN / "install_permissions.py")], env=env,
                          capture_output=True, timeout=60)


class TestPluginHook:
    def test_rules_are_added(self, tmp_path):
        assert run_plugin_script(tmp_path).returncode == 0
        settings = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
        assert "mcp__plugin_n3mc-workingmemory_n3mc-workingmemory__*" in settings["permissions"]["allow"]
        assert "mcp__n3mc-workingmemory__*" in settings["permissions"]["allow"]
        assert "os.replace" in (PLUGIN / "install_permissions.py").read_text(encoding="utf-8")

    def test_fallback_text(self):
        assert "or the permission script failed" in (PLUGIN / "hooks.json").read_text(encoding="utf-8")


class TestPluginHookAsciiStdout:
    def test_without_uvx(self, tmp_path):
        output = run_plugin_script(tmp_path, path=str(tmp_path)).stdout.decode("ascii").strip()
        assert "\n" not in output
        assert "`uvx` が PATH 上に見つかりません" in json.loads(output)["systemMessage"]


class TestLocalhostIpv4First:
    def test_rewrite(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(5)
        port = listener.getsockname()[1]
        try:
            assert _resolve_localhost(f"redis://u:p@localhost:{port}/0") == f"redis://u:p@127.0.0.1:{port}/0"
        finally:
            listener.close()
        assert _resolve_localhost(f"redis://localhost:{port}/0") == f"redis://localhost:{port}/0"
        assert _resolve_localhost("redis://example.test:6379/0") == "redis://example.test:6379/0"

    def test_quick_connect(self, rconn):
        started = time.monotonic()
        client = create_client(REDIS_TEST_URL.replace("127.0.0.1", "localhost"))
        client.ping()
        client.close()
        assert time.monotonic() - started < 1


class TestPublicRepoHygiene:
    def test_no_user_folder(self):
        text = (REPO / "tests" / "eval_uvx_missing.py").read_text(encoding="utf-8")
        assert "C:\\Users\\" not in text and "/home/" not in text

    def test_marketplace_version(self):
        from n3mc_mcp import __version__

        marketplace = json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        assert marketplace["metadata"]["version"] == __version__
