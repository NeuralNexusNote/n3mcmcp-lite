"""Layer 11: the collapse of identical content (spec §3.14 step 5a) and the excerpt of a long parent document
made from the chunks that matched (spec §3.17 step 2). Classes that save records need the test Redis."""
import pytest

from n3mc_mcp import config as CF
from n3mc_mcp import context
from n3mc_mcp import database as D


def _row(i, content, fs, ts=None):
    return {"id": f"id{i}", "content": content, "score": fs, "filter_score": fs,
            "timestamp_epoch": str(ts if ts is not None else 1000 + i), "turn_id": f"t{i}"}


def _db(**over):
    cfg = dict(CF.DEFAULTS)
    cfg["version_order_enabled"] = False
    cfg.update(over)
    return D.Database(cfg)


class TestCollapse:
    def test_newest_values_rank_stays(self):
        old = dict(_row(1, "same", 0.9, ts=100), session_id="S1", agent_name="a1", _version_group=1)
        other = _row(2, "other", 0.8)
        new = dict(_row(3, "same", 0.5, ts=200), session_id="S2", agent_name="a2")
        out = _db()._collapse_identical([old, other, new])
        assert [r["content"] for r in out] == ["same", "other"]
        top = out[0]
        assert (top["id"], top["session_id"], top["agent_name"], top["turn_id"]) == ("id3", "S2", "a2", "t3")
        assert (top["score"], top["filter_score"], top["_version_group"]) == (0.9, 0.9, 1)

    def test_rank_key_missing_at_position_is_dropped(self):
        old = _row(1, "same", 0.9, ts=100)
        new = dict(_row(2, "same", 0.5, ts=200), _version_group=2)
        out = _db()._collapse_identical([old, new])
        assert "_version_group" not in out[0]


class TestSearch:
    """Through Database.search with the test Redis."""

    def test_identical_content_once(self, db):
        a = db.save_memory("同じ本文の記録です", session_id="S", role="user",
                           turn_id="11111111-1111-4111-8111-111111111111")
        b = db.save_memory("同じ本文の記録です", session_id="S", role="user",
                           turn_id="22222222-2222-4222-8222-222222222222")
        assert a["saved"] and b["saved"], (a, b)
        normal, weak, _m = db.search("同じ本文の記録")
        rows = [r for r in normal + weak if r["content"] == "[user] 同じ本文の記録です"]
        assert len(rows) == 1
        assert rows[0]["id"] == b["id"]


class TestEvidenceExcerpt:
    """A parent document too long for the limit shows the chunks that matched, not only its start."""

    FILL = "資料の書式を整え、改訂履歴を付録に残す。"
    ANSWER = "氷河観測所の避難集合場所は北側の青い時計塔です。"
    QUERY = "氷河観測所の避難集合場所はどこ？"

    def _doc(self, where, n=540):
        if where == "head":
            return self.ANSWER + self.FILL * n
        if where == "middle":
            return self.FILL * (n // 2) + self.ANSWER + self.FILL * (n // 2)
        return self.FILL * n + self.ANSWER

    @pytest.mark.parametrize("where", ["head", "middle", "tail"])
    def test_runner_and_hook_show_the_answer(self, db, runner, server, where):
        r = db.save_memory(self._doc(where), session_id="S", turn_id="turn-x", role="claude")
        assert r["chunks"] > 20
        text = runner.call("search_memory", {"query": self.QUERY, "session_id": "S"})
        assert "北側の青い時計塔" in text
        assert context.context_size(text) + 2 <= 9500
        assert f"[{r['parent_id']}]" in text and "Excerpt of this" in text
        assert "[claude " not in text.split("Excerpt of this", 1)[1]      # chunk labels are not shown
        from test_hooks import _submit
        hook = _submit(self.QUERY, session="S")
        assert "北側の青い時計塔" in hook and "Excerpt of this" in hook
        assert context.context_size(hook) + 2 <= 9500
        assert db._require().hget("doc:" + r["parent_id"], "content").decode() == "[claude] " + self._doc(where)

    def test_full_text_kept_when_it_fits(self, db, runner):
        doc = self.FILL * 60 + self.ANSWER
        db.save_memory(doc, session_id="S")
        text = runner.call("search_memory", {"query": self.QUERY, "session_id": "S"})
        assert doc in text and "Excerpt of this" not in text

    def test_rows_keep_the_hit_chunks(self, db, runner):
        r = db.save_memory(self._doc("tail"), session_id="S")
        normal, weak, _m = db.search(self.QUERY, session_id="S")
        rows = [x for x in normal + weak if x["id"] == r["parent_id"]]
        assert rows and rows[0]["_hit_texts"]
        text = runner.call("search_memory", {"query": self.QUERY, "session_id": "S"})
        assert "Excerpt of this" in text and context.context_size(text) + 2 <= 9500

    def _row(self, i, content, hits, doc=True):
        return {"id": f"p{i}", "_doc": doc, "chunk_count": 9, "content": content, "score": 1.0 - i / 10,
                "timestamp": "2026-12-01T00:00:00+00:00", "turn_id": f"t{i}",
                "_hit_texts": hits}

    def test_several_parents_and_weak(self):
        a = self._row(0, "A" * 6000 + "ANSWER-A", ["[claude 9/9] tail ANSWER-A", "[claude 1/9] AAAA"])
        b = self._row(1, "B" * 6000 + "ANSWER-B", ["[user 9/9] tail ANSWER-B"])
        w = self._row(2, "C" * 6000 + "ANSWER-C", ["ANSWER-C near the end"])
        out = context.render_search([a, b], [w], max_chars=9500)
        assert all(x in out for x in ("ANSWER-A", "ANSWER-B", "ANSWER-C"))
        assert out.index("tail ANSWER-A") < out.index("AAAA")              # best hit first
        assert "[claude 9/9]" not in out and "[user 9/9]" not in out
        assert context.WEAK_HEADING in out and context.context_size(out) + 2 <= 9500

    def test_short_rows_unchanged(self):
        s = self._row(0, "short single row", [], doc=False)
        out = context.render_search([s], [], max_chars=9500)
        assert out == context.render_search([s], [], max_chars=None)
