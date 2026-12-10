"""Layer 1: Redis / RediSearch (spec §9)."""
import array
import time

from n3mc_mcp import processor
from n3mc_mcp.database import Database, _s


def keys(client, pattern):
    return [k.decode() for k in client.scan_iter(match=pattern)]


def info(client):
    flat = client.execute_command("FT.INFO", "n3mc_idx")
    return {flat[i].decode(): flat[i + 1] for i in range(0, len(flat) - 1, 2)}


class TestIndexSetup:
    def test_created_and_idempotent(self, db):
        db.ensure_index()
        db.ensure_index()
        names, dim = db._index_shape()
        assert {"content_fts", "content_ngram", "embedding", "parent_id", "turn_id"} <= names
        assert dim == 768

    def test_recreated_after_flush(self, db):
        db.save_memory("alpha beta")
        db.client.execute_command("FT.DROPINDEX", "n3mc_idx")
        assert db.search("alpha")[0]


class TestInsertAndRetrieve:
    def test_hash_fields(self, db):
        result = db.save_memory("Python と Redis", agent_name="a", turn_id="t1")
        row = db.client.hgetall("mem:" + result["id"])
        assert row[b"content"].decode() == "Python と Redis"
        assert row[b"access_count"] == b"0" and row[b"parent_id"] == b""
        assert row[b"turn_id"] == b"t1" and row[b"session_id"] == b"test-session"
        assert len(row[b"embedding"]) == 768 * 4
        assert len(keys(db.client, "mem:sha:*")) == 1

    def test_without_embedding(self, db):
        result = db.save_memory("no vector here", embed=False)
        assert not db.client.hexists("mem:" + result["id"], "embedding")
        assert "warning" not in result

    def test_parent_id_on_chunks(self, db):
        result = db.save_memory("あいうえお。" * 120)
        assert result["chunks"] == len(result["ids"]) > 1
        for chunk in result["ids"]:
            assert db.client.hget("mem:" + chunk, "parent_id").decode() == result["parent_id"]
        assert db.client.hget("doc:" + result["parent_id"], "chunk_count") == str(result["chunks"]).encode()


class TestDedup:
    def test_exact_only(self, db):
        assert db.save_memory("the budget is 100")["saved"]
        assert db.save_memory("the budget is 100") == {"status": "duplicate", "saved": False}
        assert db.save_memory("the budget is 120")["saved"]

    def test_nfkc_equal_is_duplicate(self, db):
        assert db.save_memory("ＡＩ ２０２６")["saved"]
        assert db.save_memory("AI 2026")["status"] == "duplicate"

    def test_parent_guard(self, db):
        text = "document line\n" * 60
        first = db.save_memory(text)
        again = db.save_memory(text)
        assert again == {"status": "duplicate", "saved": False, "parent_id": first["parent_id"]}


class TestDelete:
    def test_single(self, db):
        result = db.save_memory("delete me")
        assert db.delete_memory(result["id"]) == {"status": "deleted", "id": result["id"]}
        assert not keys(db.client, "mem:*")

    def test_cascade(self, db):
        result = db.save_memory("cascade body. " * 80)
        outcome = db.delete_memory(result["parent_id"])
        assert outcome["chunks_deleted"] == result["chunks"]
        assert not keys(db.client, "mem:*") and not keys(db.client, "doc*")

    def test_chunk_delete_keeps_the_guard_of_a_same_text_single(self, db):
        long_text = "same words repeated here. " * 40
        document = db.save_memory(long_text)
        first_chunk = db.client.hget("mem:" + document["ids"][0], "content").decode()
        single = db.save_memory(first_chunk)
        assert single["saved"]
        db.delete_memory(document["ids"][0])
        assert db.save_memory(first_chunk)["status"] == "duplicate"
        db.delete_memory(single["id"])
        assert db.save_memory(first_chunk)["saved"]


class TestTTL:
    def test_seven_days_and_search_does_not_change_it(self, db):
        result = db.save_memory("ttl check entry")
        key = "mem:" + result["id"]
        assert 604700 < db.client.ttl(key) <= 604800 and result["ttl_seconds"] == 604800
        before = db.client.pexpiretime(key)
        db.search("ttl check entry")
        assert db.client.pexpiretime(key) == before

    def test_expired_entries_disappear(self, cfg, rconn):
        cfg["ttl_seconds"] = 1
        db = Database(cfg)
        db.ensure_connected()
        db.save_memory("short lived")
        time.sleep(1.5)
        assert db.search("short lived")[0] == [] and db.list_memories() == []


class TestFTS:
    def test_punctuation_and_scores(self, db):
        db.save_memory("quick fox, jumps!")
        rows = db._bm25_search("(quick) \"fox\"?", 10, "")
        assert rows and rows[0]["bm25"] > 0

    def test_short_and_empty_query(self, db):
        db.save_memory("ab cd")
        assert db._bm25_search("ab", 10, "")
        assert db._bm25_search("!!! _ ", 10, "") == []

    def test_cjk(self, db):
        db.save_memory("外部記憶装置の容量")
        assert db._bm25_search("記憶装置", 10, "")[0]["bm25"] > 0

    def test_scores_stay_positive_after_many_saves(self, db):
        for index in range(30):
            db.save_memory(f"filler entry number {index}")
        db.save_memory("zebra migration notes")
        assert db._bm25_search("zebra", 10, "")[0]["bm25"] > 0.1


class TestVectorSearch:
    def test_knn_and_owner(self, db):
        db.save_memory("vector one")
        vector = processor.embed("vector one", "query", "m")
        assert db._vector_search(vector, 10, "")[0]["cos"] > 0.99
        db.cfg["owner_id"] = "someone-else"
        assert db._vector_search(vector, 10, "") == [] and db.list_memories() == []

    def test_empty_db(self, db):
        assert db.search("anything") == ([], [], None)

    def test_list_hides_chunks(self, db):
        db.save_memory("independent")
        db.save_memory("a long paragraph. " * 60)
        rows = db.list_memories()
        assert [bool(r.get("_doc")) for r in rows] == [True, False]


class TestCjkBigramExpand:
    def test_mixed(self):
        assert processor.cjk_bigram_expand("記憶装置").split() == ["記憶", "憶装", "装置"]
        assert processor.cjk_bigram_expand("AIの話").split() == ["AI", "の話"]
        assert processor.cjk_bigram_expand("a 字 b").split() == ["a", "字", "b"]
        assert "cafe" in processor.content_ngram("café").split()


class TestSearchWritesNothing:
    def test_no_hash_changes(self, db):
        db.cfg.update(access_count_enabled=True, ttl_refresh_top_k=5)
        db.save_memory("short record about otters")
        db.save_memory("otters again and again. " * 40)
        snapshot = {k: db.client.dump(k) for k in db.client.keys("*") if db.client.type(k) == b"hash"}
        first = db._bm25_search("otters", 10, "")[0]["bm25"]
        doc_id = info(db.client)["max_doc_id"]
        for _ in range(30):
            db.search("otters")
        assert {k: db.client.dump(k) for k in snapshot} == snapshot
        assert info(db.client)["max_doc_id"] == doc_id
        assert db._bm25_search("otters", 10, "")[0]["bm25"] == first


class TestFinalScoreProduct:
    def test_factors(self, db, monkeypatch):
        db.cfg.update(lexical_rerank_enabled=False, version_order_enabled=False, vector_min_cos=0.0)
        db.save_memory("factor check", importance=1.0, session_id="test-session")
        found = db._vector_search(processor.embed("factor check", "query", "m"), 5, "")
        monkeypatch.setattr(db, "_bm25_search", lambda *a: [dict(found[0], bm25=2.0)])

        def score():
            found[:] = db._vector_search(processor.embed("factor check", "query", "m"), 5, "")
            return db.search("factor check")[0][0]["score"]

        base = score()
        key = db.client.keys("mem:0*")[0]
        db.client.hset(key, "importance", 2.0)
        assert abs(score() - base * 2) < 1e-3
        db.client.hset(key, mapping={"importance": 1.0, "session_id": "other"})
        assert abs(score() - base * 0.6) < 1e-3
        db.client.hset(key, mapping={"session_id": "test-session", "timestamp_epoch": time.time() - 3 * 86400})
        assert abs(score() - base * 0.5) < 1e-3


class TestSerialization:
    def test_f32_little_endian(self, db):
        result = db.save_memory("binary round trip")
        blob = db.client.hget("mem:" + result["id"], "embedding")
        values = array.array("f")
        values.frombytes(blob)
        assert len(values) == 768 and abs(sum(v * v for v in values) - 1.0) < 1e-5


class TestSha1:
    def test_digest(self):
        assert processor.sha1_hex("abc") == "a9993e364706816aba3e25717850c26c9cd0d89d"
        assert len(processor.sha1_hex("")) == 40 and len(processor.sha1_hex("日本語" * 5000)) == 40
        assert processor.sha1_hex("ｱ") == processor.sha1_hex("ア")
        assert _s(None) == ""
