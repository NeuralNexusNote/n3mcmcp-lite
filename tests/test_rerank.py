"""Layer 11: the cross-encoder rerank, the no-evidence judgement for fact questions, and the collapse of
identical content (spec §3.14 steps 6-8). A fake rerank model; the real one is never loaded. Classes
that save records need the test Redis."""
import json

import pytest

from n3mc_mcp import config as CF
from n3mc_mcp import context
from n3mc_mcp import database as D
from n3mc_mcp import processor as P


class FakeModel:
    """predict() gives each text the score of the first key it contains (default 0.0)."""

    def __init__(self, scores, fail=False):
        self.scores = scores
        self.fail = fail
        self.calls = []

    def predict(self, pairs, batch_size=16):
        self.calls.append(list(pairs))
        if self.fail:
            raise ValueError("boom")
        out = []
        for _q, text in pairs:
            out.append(next((v for k, v in self.scores.items() if k in text), 0.0))
        return out


def _use_model(monkeypatch, model):
    monkeypatch.setattr(P, "get_reranker", lambda no_wait=False: model)


def _row(i, content, fs, ts=None):
    return {"id": f"id{i}", "content": content, "score": fs, "filter_score": fs,
            "timestamp_epoch": str(ts if ts is not None else 1000 + i), "turn_id": f"t{i}"}


def _db(**over):
    cfg = dict(CF.DEFAULTS)
    cfg["version_order_enabled"] = False
    cfg.update(over)
    return D.Database(cfg)


class TestHelpers:
    def test_query_text(self):
        assert P.rerank_query_text("  short  ", 300) == "short"
        q = "a" * 200 + "b" * 200
        out = P.rerank_query_text(q, 300)
        assert out == "a" * 150 + " … " + "b" * 150

    @pytest.mark.parametrize("content,expect", [
        ("[user] 質問", "質問"), ("[claude 2/5] 答え", "答え"), ("[note] メモ", "メモ"),
        ("本文 [user] x", "本文 [user] x")])
    def test_prefix_removed(self, content, expect):
        assert P.rerank_text(content) == expect

    @pytest.mark.parametrize("q", ["販売開始日はいつ？", "担当は誰ですか", "どこで買える？", "価格はいくら",
                                   "何日に出しますか", "どれがいい？", "締め切りは", "When is the launch?",
                                   "how much does it cost", "容量は何 GB ですか？", "何km 走った",
                                   "なぜやめたのですか", "どうして遅いの", "どうやって直した？",
                                   "担当者のメールアドレスを教えて", "売上目標を教えてください。", "名前を知りたいです",
                                   "移行は決まりましたか？", "テストは通っていますか", "締め切りは昨日でしたか",
                                   "Why did the batch fail?", "How do we handle refunds?",
                                   "Tell me the name of the CEO.", "Did we sign the contract?",
                                   "Has the app been released?"])
    def test_fact_questions(self, q):
        assert P.is_fact_question(q)

    @pytest.mark.parametrize("q", ["いつか行きたい", "誰でも使える", "どこかに置いた", "何か案を出して",
                                   "これを直してください", "README を短くして", "", "いつ" * 100,
                                   "なぜか動かない", "どうしても直したい", "教えてくれてありがとう",
                                   "この関数を直してもらえますか？", "ライセンスを確認したい", "これでいいですか？",
                                   "Can you fix this?", "show me the diff", "ありがとうございました"])
    def test_not_fact_questions(self, q):
        assert not P.is_fact_question(q)

    def test_floor_by_script(self):
        cfg = dict(CF.DEFAULTS)
        assert P.evidence_floor("販売日はいつ", cfg) == 0.1
        assert P.evidence_floor("when is it", cfg) == 0.02


class TestConfig:
    def test_defaults(self, cfg):
        assert cfg["rerank_enabled"] is True and cfg["evidence_gate_enabled"] is True
        assert cfg["rerank_model"] == "hotchpotch/japanese-reranker-xsmall-v2"
        assert (cfg["rerank_alpha"], cfg["rerank_query_chars"], cfg["rerank_candidates"]) == (0.6, 300, 20)
        assert (cfg["evidence_min_rerank"], cfg["evidence_min_rerank_latin"]) == (0.1, 0.02)

    @pytest.mark.parametrize("key,value", [("rerank_alpha", 1.5), ("rerank_alpha", "0.5"),
                                           ("rerank_candidates", 1), ("rerank_candidates", 101),
                                           ("rerank_query_chars", 10), ("evidence_min_rerank", -0.1),
                                           ("evidence_min_rerank_latin", 2), ("rerank_enabled", "yes")])
    def test_bad_values_use_default(self, isolate, key, value):
        p = isolate["data"] / "config.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        d[key] = value
        p.write_text(json.dumps(d), encoding="utf-8")
        cfg = CF.load_config()
        assert cfg[key] == CF.DEFAULTS[key]
        assert any(key in n for n in cfg["_notices"])


class TestCrossRerank:
    def test_model_order_wins(self, monkeypatch):
        model = FakeModel({"answer": 0.9})
        _use_model(monkeypatch, model)
        rows = [_row(1, "[user] close words", 0.9), _row(2, "[claude 1/1] the answer", 0.8)]
        out = _db()._cross_rerank(rows, "q", False)
        assert [r["id"] for r in out] == ["id2", "id1"]
        assert out[0]["score"] == 0.8 and out[0]["filter_score"] == 0.8     # values are not rewritten
        assert out[0]["rerank_score"] == 0.9 and out[1]["rerank_score"] == 0.0
        assert [t for _q, t in model.calls[0]] == ["close words", "the answer"]

    def test_alpha_zero_keeps_order(self, monkeypatch):
        _use_model(monkeypatch, FakeModel({"answer": 0.9}))
        rows = [_row(1, "close words", 0.9), _row(2, "the answer", 0.8)]
        out = _db(rerank_alpha=0.0)._cross_rerank(rows, "q", False)
        assert [r["id"] for r in out] == ["id1", "id2"]

    def test_score_not_filter_score_breaks_equal_model_scores(self, monkeypatch):
        # same model score, same filter_score: the higher score (newer record, less time decay) comes first,
        # even against a slightly higher model score of the old record
        _use_model(monkeypatch, FakeModel({"old": 0.97, "new": 0.95}))
        old = _row(1, "restart plan old", 0.745, ts=1000)
        new = _row(2, "restart plan new", 0.745, ts=2000)
        old["score"], new["score"] = 0.29, 0.742            # filter_score × time_decay
        out = _db()._cross_rerank([new, old], "q", False)
        assert [r["id"] for r in out] == ["id2", "id1"]
        assert (out[1]["score"], out[1]["filter_score"]) == (0.29, 0.745)

    def test_clear_model_win_beats_time_decay(self, monkeypatch):
        _use_model(monkeypatch, FakeModel({"answer": 0.95, "chatter": 0.1}))
        old = _row(1, "the answer", 0.8, ts=1000)
        new = _row(2, "chatter", 0.8, ts=2000)
        old["score"] = 0.2
        out = _db()._cross_rerank([new, old], "q", False)
        assert [r["id"] for r in out] == ["id1", "id2"]

    def test_only_candidates_reordered(self, monkeypatch):
        model = FakeModel({"last": 0.9})
        _use_model(monkeypatch, model)
        rows = [_row(i, f"row {i}" + (" last" if i == 3 else ""), 1.0 - i * 0.01) for i in range(4)]
        out = _db(rerank_candidates=2)._cross_rerank(rows, "q", False)
        assert [r["id"] for r in out] == ["id0", "id1", "id2", "id3"]
        assert len(model.calls[0]) == 2

    def test_no_model_keeps_rows(self, monkeypatch):
        _use_model(monkeypatch, None)
        rows = [_row(1, "a", 0.9), _row(2, "b", 0.8)]
        out = _db()._cross_rerank(rows, "q", True)
        assert out is rows and "rerank_score" not in rows[0]

    def test_failure_keeps_rows(self, monkeypatch, capsys):
        _use_model(monkeypatch, FakeModel({}, fail=True))
        rows = [_row(1, "a", 0.9), _row(2, "b", 0.8)]
        out = _db()._cross_rerank(rows, "q", False)
        assert out is rows and "rerank_score" not in rows[0]
        assert "rerank skipped" in capsys.readouterr().err

    def test_disabled(self, monkeypatch):
        model = FakeModel({"b": 0.9})
        _use_model(monkeypatch, model)
        rows = [_row(1, "a", 0.9), _row(2, "b", 0.8)]
        assert _db(rerank_enabled=False)._cross_rerank(rows, "q", False) is rows
        assert model.calls == []

    def test_no_wait_is_passed(self, monkeypatch):
        seen = []
        monkeypatch.setattr(P, "get_reranker", lambda no_wait=False: seen.append(no_wait))
        _db()._cross_rerank([_row(1, "a", 0.9), _row(2, "b", 0.8)], "q", True)
        assert seen == [True]


class TestNoEvidence:
    def test_low_scores(self, monkeypatch):
        rows = [dict(_row(1, "a", 0.9), rerank_score=0.05), dict(_row(2, "b", 0.8), rerank_score=0.01)]
        assert _db()._no_evidence(rows, "販売開始日はいつ？", False)

    def test_one_high_score(self):
        rows = [dict(_row(1, "a", 0.9), rerank_score=0.05), dict(_row(2, "b", 0.8), rerank_score=0.5)]
        assert not _db()._no_evidence(rows, "販売開始日はいつ？", False)

    def test_latin_floor(self):
        rows = [dict(_row(1, "a", 0.9), rerank_score=0.05)]
        assert not _db()._no_evidence(rows, "When is the launch?", False)
        assert _db()._no_evidence(rows, "販売開始日はいつ？", False)

    def test_not_fact_question(self):
        rows = [dict(_row(1, "a", 0.9), rerank_score=0.0)]
        assert not _db()._no_evidence(rows, "これを直してください", False)

    def test_single_row_scored_here(self, monkeypatch):
        _use_model(monkeypatch, FakeModel({}))
        rows = [_row(1, "a", 0.9)]
        assert _db()._no_evidence(rows, "販売開始日はいつ？", False)
        assert rows[0]["rerank_score"] == 0.0

    def test_failed_rerank_no_judgement(self, monkeypatch):
        _use_model(monkeypatch, None)
        assert not _db()._no_evidence([_row(1, "a", 0.9), _row(2, "b", 0.8)], "販売開始日はいつ？", False)
        assert not _db()._no_evidence([_row(1, "a", 0.9)], "販売開始日はいつ？", False)

    @pytest.mark.parametrize("over", [{"evidence_gate_enabled": False}, {"rerank_enabled": False}])
    def test_disabled(self, over):
        rows = [dict(_row(1, "a", 0.9), rerank_score=0.0)]
        assert not _db(**over)._no_evidence(rows, "販売開始日はいつ？", False)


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


class TestRender:
    def test_note_and_weak(self):
        weak = [dict(_row(1, "related", 0.5), id="x1", timestamp="2026-12-01T00:00:00Z", _weak=True,
                     _no_evidence=True)]
        text = context.render_search([], weak)
        assert context.NO_MEMORIES in text and context.NO_EVIDENCE_NOTE in text
        assert context.VERSION_LINE not in text
        assert text.index(context.NO_EVIDENCE_NOTE) < text.index(context.WEAK_HEADING)

    def test_no_note_for_plain_weak(self):
        weak = [dict(_row(1, "related", 0.5), id="x1", timestamp="2026-12-01T00:00:00Z", _weak=True)]
        assert context.NO_EVIDENCE_NOTE not in context.render_search([], weak)


class TestSearch:
    """Through Database.search with the test Redis."""

    def test_rerank_moves_answer_up(self, db, monkeypatch):
        db.save_memory("launch plan launch plan launch plan notes")
        db.save_memory("launch plan the date is december tenth")
        _use_model(monkeypatch, FakeModel({"december": 0.95}))
        normal, _w, _m = db.search("launch plan")
        assert normal and "december" in normal[0]["content"]

    def test_fact_question_without_answer(self, db, monkeypatch):
        db.save_memory("販売の準備を進めている。ストアの文面を直した。")
        db.save_memory("販売の準備としてストアの画像を差し替えた。")
        _use_model(monkeypatch, FakeModel({}))
        normal, weak, _m = db.search("販売開始日はいつ？")
        assert normal == []
        assert weak and all(r.get("_weak") for r in weak)
        assert any(r.get("_no_evidence") for r in weak)
        text = context.render_search(normal, weak)
        assert context.NO_EVIDENCE_NOTE in text and context.VERSION_LINE not in text

    def test_fact_question_with_answer(self, db, monkeypatch):
        db.save_memory("販売の準備を進めている。ストアの文面を直した。")
        db.save_memory("販売開始日は 12 月 10 日に決めた。")
        _use_model(monkeypatch, FakeModel({"12 月 10 日": 0.9}))
        normal, _w, _m = db.search("販売開始日はいつ？")
        assert normal and "12 月 10 日" in normal[0]["content"]

    def test_request_keeps_rows(self, db, monkeypatch):
        db.save_memory("販売の準備を進めている。ストアの文面を直した。")
        db.save_memory("販売の準備としてストアの画像を差し替えた。")
        _use_model(monkeypatch, FakeModel({}))
        normal, _w, _m = db.search("販売の準備を確認して")
        assert normal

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


class TruncatingModel(FakeModel):
    """Like the real model (max_length 512 tokens): it reads only the first `limit` characters of a text."""

    def __init__(self, scores, limit=500):
        super().__init__(scores)
        self.limit = limit

    def predict(self, pairs, batch_size=16):
        return super().predict([(q, t[:self.limit]) for q, t in pairs], batch_size)


class TestParentEvidenceInChunks:
    """A parent document is scored by its hit chunks, so an answer far from its start still counts."""

    FILL = "資料の書式を整え、改訂履歴を付録に残す。"
    ANSWER = "氷河観測所の避難集合場所は北側の青い時計塔です。"
    QUERY = "氷河観測所の避難集合場所はどこ？"
    SHORT = ["青葉計画の予算は百二十万円です。", "北斗実験の開始日は五月十二日です。",
             "白鷺会議の議事録は杉山さんが担当します。", "作業日誌は毎朝記入します。"]

    def _doc(self, where):
        if where == "head":
            return self.ANSWER + self.FILL * 110
        if where == "middle":
            return self.FILL * 55 + self.ANSWER + self.FILL * 55
        return self.FILL * 110 + self.ANSWER

    @pytest.mark.parametrize("where", ["head", "middle", "tail"])
    def test_parent_first_once(self, db, monkeypatch, where):
        r = db.save_memory(self._doc(where), session_id="S")
        assert r["status"] == "saved" and r["chunks"] > 3
        for t in self.SHORT:
            db.save_memory(t, session_id="S")
        _use_model(monkeypatch, TruncatingModel({"北側の青い時計塔": 0.99}))
        normal, weak, _m = db.search(self.QUERY, session_id="S")
        assert normal and normal[0]["id"] == r["parent_id"] and normal[0]["_doc"]
        assert [x["id"] for x in normal + weak].count(r["parent_id"]) == 1
        assert normal[0]["content"] == self._doc(where)          # the parent's full text is returned

    def test_short_answers_and_unknown_kept(self, db, monkeypatch):
        db.save_memory(self._doc("tail"), session_id="S")
        for t in self.SHORT:
            db.save_memory(t, session_id="S")
        for q, key in (("青葉計画の予算はいくら？", "百二十万円"), ("北斗実験の開始日はいつ？", "五月十二日"),
                       ("白鷺会議の議事録は誰が担当？", "杉山さん")):
            _use_model(monkeypatch, TruncatingModel({key: 0.99}))     # the model scores only this answer
            normal, _w, _m = db.search(q, session_id="S")
            assert normal and key in normal[0]["content"], q
        _use_model(monkeypatch, TruncatingModel({}))
        for q in ("紅葉祭の会場はどこ？", "銀河計画の締切はいつ？", "黒潮会議の司会は誰？"):
            normal, _w, _m = db.search(q, session_id="S")
            assert normal == [], q

    def test_single_parent_row_uses_chunks(self, db, monkeypatch):
        r = db.save_memory(self._doc("tail"), session_id="S")
        _use_model(monkeypatch, TruncatingModel({"北側の青い時計塔": 0.99}))
        normal, _w, _m = db.search(self.QUERY, session_id="S")
        assert normal and normal[0]["id"] == r["parent_id"] and normal[0]["rerank_score"] >= 0.99

    def test_model_reads_at_most_the_cap(self, monkeypatch):
        m = FakeModel({})
        rows = [{"id": "p", "_doc": True, "content": "whole", "_rerank_texts": ["a", "b", "c"]},
                {"id": "s", "content": "single"}]
        assert D.Database._model_scores(m, "q", rows) == [0.0, 0.0]
        assert [t for _q, t in m.calls[0]] == ["a", "b", "c", "single"]
        assert D.RERANK_DOC_CHUNKS == 3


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
    def test_runner_and_hook_show_the_answer(self, db, runner, server, monkeypatch, where):
        r = db.save_memory(self._doc(where), session_id="S", turn_id="turn-x", role="claude")
        assert r["chunks"] > 20
        _use_model(monkeypatch, TruncatingModel({"北側の青い時計塔": 0.99}))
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

    def test_full_text_kept_when_it_fits(self, db, runner, monkeypatch):
        doc = self.FILL * 60 + self.ANSWER
        db.save_memory(doc, session_id="S")
        _use_model(monkeypatch, TruncatingModel({"北側の青い時計塔": 0.99}))
        text = runner.call("search_memory", {"query": self.QUERY, "session_id": "S"})
        assert doc in text and "Excerpt of this" not in text

    def test_without_model_uses_hit_chunks(self, db, runner, monkeypatch):
        r = db.save_memory(self._doc("tail"), session_id="S")
        monkeypatch.setattr(P, "get_reranker", lambda no_wait=False: None)
        normal, weak, _m = db.search(self.QUERY, session_id="S")
        rows = [x for x in normal + weak if x["id"] == r["parent_id"]]
        assert rows and "_evidence" not in rows[0] and rows[0]["_rerank_texts"]
        text = runner.call("search_memory", {"query": self.QUERY, "session_id": "S"})
        assert "Excerpt of this" in text and context.context_size(text) + 2 <= 9500

    def _row(self, i, content, evidence, doc=True):
        return {"id": f"p{i}", "_doc": doc, "chunk_count": 9, "content": content, "score": 1.0 - i / 10,
                "timestamp": "2026-12-01T00:00:00+00:00", "turn_id": f"t{i}",
                "_evidence": evidence, "_rerank_texts": list(reversed(evidence))}

    def test_several_parents_and_weak(self):
        a = self._row(0, "A" * 6000 + "ANSWER-A", ["[claude 9/9] tail ANSWER-A", "[claude 1/9] AAAA"])
        b = self._row(1, "B" * 6000 + "ANSWER-B", ["[user 9/9] tail ANSWER-B"])
        w = self._row(2, "C" * 6000 + "ANSWER-C", ["ANSWER-C near the end"])
        out = context.render_search([a, b], [w], max_chars=9500)
        assert all(x in out for x in ("ANSWER-A", "ANSWER-B", "ANSWER-C"))
        assert out.index("tail ANSWER-A") < out.index("AAAA")              # best evidence first
        assert "[claude 9/9]" not in out and "[user 9/9]" not in out
        assert context.WEAK_HEADING in out and context.context_size(out) + 2 <= 9500

    def test_short_rows_unchanged(self):
        s = self._row(0, "short single row", [], doc=False)
        out = context.render_search([s], [], max_chars=9500)
        assert out == context.render_search([s], [], max_chars=None)
