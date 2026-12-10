"""Layer 11: identical content, excerpt of a long parent document (spec §9)."""
import pytest

from n3mc_mcp import context
from n3mc_mcp.database import collapse_identical


class TestCollapse:
    def test_ranking_from_top_rest_from_newest(self):
        top = {"content": "yes", "score": 0.9, "filter_score": 0.8, "_version_group": 1, "id": "a",
               "session_id": "s1", "agent_name": "x", "turn_id": "t1", "timestamp_epoch": 1.0}
        newer = {"content": "yes", "score": 0.5, "filter_score": 0.4, "cos_sim": 0.3, "id": "b",
                 "session_id": "s2", "agent_name": "y", "turn_id": "t2", "timestamp_epoch": 2.0}
        other = dict(newer, content="no", id="c")
        merged, second = collapse_identical([top, other, newer])
        assert (merged["score"], merged["filter_score"], merged["_version_group"]) == (0.9, 0.8, 1)
        assert (merged["id"], merged["session_id"], merged["agent_name"], merged["turn_id"]) == ("b", "s2", "y", "t2")
        assert "cos_sim" not in merged and second["id"] == "c"


class TestSearch:
    def test_one_row(self, db):
        db.save_memory("はい、お願いします", role="user", turn_id="t1")
        second = db.save_memory("はい、お願いします", role="user", turn_id="t2")
        normal, weak, _ = db.search("お願いします")
        assert [r["id"] for r in normal + weak] == [second["id"]]


def document(answer_at):
    lines = [f"section {i}: routine filler about maintenance and schedules, nothing special here at all.\n" * 5
             for i in range(28)]
    lines[answer_at] = "The vault passphrase is zanzibar-kumquat.\n" + lines[answer_at]
    return "".join(lines)


class TestEvidenceExcerpt:
    QUERY = "vault passphrase zanzibar"

    @pytest.mark.parametrize("position", [0, 14, 27])
    def test_answer_is_shown(self, runner, db, cfg, position):
        body = document(position)
        saved = db.save_memory(body, role="claude", turn_id="t")
        assert saved["chunks"] >= 28
        text = runner.call("search_memory", {"query": self.QUERY})
        assert context.context_size(text) + 2 <= 9500
        assert "zanzibar-kumquat" in text and "_(Excerpt of this" in text and "--recall-thread t." in text
        assert "[claude " not in text
        normal = db.search(self.QUERY)[0]
        assert 1 <= len(normal[0]["_hit_texts"]) <= 3
        block = context.render_search([], normal, [], head=context.head_for(self.QUERY), max_chars=9500)
        assert "zanzibar-kumquat" in block and context.context_size(block) + 2 <= 9500
        assert db.client.hget("doc:" + saved["parent_id"], "content").decode() == "[claude] " + body.strip()

    def test_full_text_when_it_fits(self, runner, db):
        db.save_memory("small document sentence. " * 30)
        text = runner.call("search_memory", {"query": "small document"})
        assert "small document sentence. " * 5 in text and "Excerpt" not in text

    def test_two_parents_and_a_weak_row(self, db, cfg):
        db.save_memory(document(3))
        db.save_memory(document(20).replace("zanzibar-kumquat", "zanzibar-persimmon"))
        db.save_memory("vault door painted blue")
        normal, weak, _ = db.search(self.QUERY)
        out = context.render_search([], normal, weak, max_chars=9500)
        assert "zanzibar-kumquat" in out and "zanzibar-persimmon" in out and "painted blue" in out
        for rows in (normal, weak):
            for row in rows:
                if row.get("_doc"):
                    assert "zanzibar" in row["_hit_texts"][0]
