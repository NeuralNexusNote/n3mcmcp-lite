"""Layer 12 (spec §3.14 step 5b): a short fact question whose asked words are missing from
a row moves that row to the weak matches."""
import pytest

from n3mc_mcp import config, processor


class TestAskedTerms:
    @pytest.mark.parametrize("query, terms", [
        ("猫の誕生日はいつ？", ["猫", "誕生日"]),
        ("ミレイは何歳？", ["ミレイ", "歳"]),
        ("北海道で何泊した？", ["泊"]),
        ("N3MC Pro のライセンスは？", ["N3MC", "Pro", "ライセンス"]),
        ("請求書の承認は誰がしている？", ["請求書", "承認"]),
        ("What is the IP address of the staging server?", ["IP", "address", "staging", "server"]),
        ("Which GPU vendor do we use for inference?", ["GPU", "vendor"]),
        ("How many nodes does the production API run on?", ["nodes"]),
    ])
    def test_fact_questions(self, query, terms):
        assert processor.asked_terms(query) == terms

    @pytest.mark.parametrize("query", [
        "", "コミットお願いします", "README の修正", "森下さんの電話番号", "何回もテストを流して",
        "このファイルは直して", "これはどうですか？", "翡翠は西へ", "今日の昼ごはんは何だった？",
        "What do you think about the logo?", "Fix the bug in the parser. What is wrong?",
        "Who approved the marketing budget?", "SameSite=Strict",
        "テストを流して、失敗したら直してください。そのあとで、猫の誕生日はいつ？",
        "猫の誕生日はいつ？\n犬は？",
        "What is the " + "very " * 20 + "long question?",
    ])
    def test_not_a_short_fact_question(self, query):
        assert processor.asked_terms(query) == []

    def test_grounded(self):
        assert processor.is_grounded(["猫", "名前"], "[user] 猫の名前はモカ。")
        assert not processor.is_grounded(["猫", "誕生日"], "[user] 猫の名前はモカ。")
        assert processor.is_grounded(["node"], "three NODES behind nginx")
        assert processor.is_grounded(["nodes"], "one node")
        assert not processor.is_grounded(["IP"], "the ship sailed")
        assert processor.is_grounded(["ssid"], "SSID は n3-guest")

    def test_other_language_is_not_checked(self):
        assert processor.is_grounded(["license"], "Free と Lite のライセンスは Apache 2.0。", "What license?")
        assert processor.is_grounded(["削減"], "The budget was cut by 15 percent.", "budget の削減")
        assert not processor.is_grounded(["Pro"], "N3MC Free と Lite のライセンス", "N3MC Pro のライセンスは？")

    def test_default_on(self):
        assert config.DEFAULTS["grounding_check_enabled"] is True


CAT = "[user] 猫の名前はモカ。三毛猫で、朝5時に起こしに来る。"


@pytest.fixture
def loose(db):
    """Every keyword hit passes the floors, so only the grounding check decides."""
    db.cfg.update(min_score=0.0, relative_min_score_ratio=0.0)
    return db


class TestSearch:
    def test_topic_only_row_becomes_weak(self, loose):
        saved = loose.save_memory(CAT)
        normal, weak, _ = loose.search("猫の名前は？")
        assert [r["id"] for r in normal] == [saved["id"]]
        normal, weak, _ = loose.search("猫の誕生日はいつ？")
        assert normal == [] and weak[0]["id"] == saved["id"] and weak[0]["_weak"]

    def test_off_switch(self, loose):
        saved = loose.save_memory(CAT)
        loose.cfg["grounding_check_enabled"] = False
        normal, _, _ = loose.search("猫の誕生日はいつ？")
        assert [r["id"] for r in normal] == [saved["id"]]

    def test_strong_cosine_stays(self, loose, monkeypatch):
        saved = loose.save_memory(CAT)
        monkeypatch.setitem(loose.cfg, "vector_min_cos", 0.0)
        monkeypatch.setattr(processor, "GROUNDING_COS_MARGIN", 0.0)  # every cosine counts as strong
        normal, _, _ = loose.search("猫の誕生日はいつ？")
        assert [r["id"] for r in normal] == [saved["id"]]

    def test_request_in_a_hook_is_unchanged(self, loose):
        saved = loose.save_memory(CAT)
        normal, _, _ = loose.search("猫の誕生日のお祝いの準備をお願いします")
        assert [r["id"] for r in normal] == [saved["id"]]

    def test_weak_rows_are_not_repeated(self, loose):
        first = loose.save_memory(CAT)
        loose.save_memory("[user] 猫のごはんは朝と夜の2回。")
        normal, weak, _ = loose.search("猫の誕生日はいつ？")
        ids = [r["id"] for r in weak]
        assert normal == [] and len(ids) == len(set(ids)) and first["id"] in ids
