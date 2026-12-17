"""Layer 11: answered exchanges of the same question (spec §3.14 step 4b). A later counter-question does not
hide the stored answer, and a question identical to the search whose exchanges are all counter-questions is
no basis for an answer."""
import pytest

from n3mc_mcp import processor
from n3mc_mcp.database import collapse_identical

Q = "青空展示の整理番号は？"


def exchange(db, turn, question, answer=None, chunks=None):
    db.save_memory(question, role="user", turn_id=turn)
    if answer is not None:
        db.save_memory(answer, role="claude", turn_id=turn)


def turns(rows):
    return list(dict.fromkeys(r["turn_id"] for r in rows))


@pytest.mark.parametrize("reply,tier", [
    ("45", 1), ("Friday", 1), ("120名です。ほかに確認しますか？", 2), ("120名です\nほかに確認しますか？", 2),
    ("1. 本館ですか？", 2), ("確認します。どのホールですか？", 2), ("どこの\nホールですか？", 2),
    ("どの件ですか？", 3), ("本館ですか？\n別館ですか？", 3), ("1.5倍ですか？", 3), ("", 3), (None, 3),
    ("本館ですか？」", 3), ("本当ですか?!", 3), ("「どこ？」と聞かれました。", 1), ("Which one do you mean?", 3),
])
def test_reply_tier(reply, tier):
    assert processor.reply_tier(reply) == tier


class TestSearch:
    def test_counter_question_does_not_hide_the_stored_answer(self, db):
        exchange(db, "g", Q, "45")
        exchange(db, "f", Q, "どの件ですか？")
        normal, weak, _ = db.search(Q)
        rows = [r for r in normal if r["content"] == "[user] " + Q]
        assert rows and rows[0]["turn_id"] == "g"
        assert "f" not in turns(normal)

    def test_newer_answer_wins_over_older_answer(self, db):
        exchange(db, "g", Q, "45")
        exchange(db, "h", Q, "46")
        exchange(db, "f", Q, "どの件ですか？")
        normal, _, _ = db.search(Q)
        assert [r for r in normal if r["content"] == "[user] " + Q][0]["turn_id"] == "h"

    def test_only_counter_questions_are_no_basis(self, db):
        exchange(db, "f", Q, "どの件ですか？")
        exchange(db, "n", Q)
        normal, _, _ = db.search(Q)
        assert "f" not in turns(normal) and "n" not in turns(normal)

    def test_long_reply_is_judged_by_its_end(self, db):
        exchange(db, "s", Q, "どの件ですか？" * 200 + "45番です。")
        assert db._reply_tiers({"s"}, "") == {"s": 1}
        normal, _, _ = db.search(Q)
        assert "s" in turns(normal)

    def test_identical_non_question_still_collapses_to_newest(self, db):
        db.save_memory("はい、お願いします", role="user", turn_id="t1")
        db.save_memory("了解しました。", role="claude", turn_id="t1")
        second = db.save_memory("はい、お願いします", role="user", turn_id="t2")
        normal, weak, _ = db.search("お願いします")
        assert [r["id"] for r in normal + weak if r["content"] == "[user] はい、お願いします"] == [second["id"]]


def test_collapse_uses_the_chosen_row():
    a = {"content": "[user] x？", "score": 0.9, "id": "a", "turn_id": "t1", "timestamp_epoch": 1.0}
    b = {"content": "[user] x？", "score": 0.5, "id": "b", "turn_id": "t2", "timestamp_epoch": 2.0}
    assert collapse_identical([a, b])[0]["id"] == "b"
    merged = collapse_identical([a, b], {"[user] x？": "a"})[0]
    assert merged["id"] == "a" and merged["score"] == 0.9
