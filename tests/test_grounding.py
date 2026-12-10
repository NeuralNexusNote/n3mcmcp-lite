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
        ("実家の犬の好きなおやつは？", ["実家", "犬", "好", "おやつ"]),
        ("Who approved the marketing budget?", ["approved", "marketing", "budget"]),
        ("Where are the database backups stored?", ["database", "backups"]),
        ("How long are database backups retained?", ["database", "backups"]),
        ("How long does the CI pipeline take?", ["CI", "pipeline"]),
        ("When will we upgrade numpy to 2.0?", ["numpy", "2.0"]),
        ("When is the mobile app launching?", ["mobile", "app", "launching"]),
    ])
    def test_fact_questions(self, query, terms):
        assert processor.asked_terms(query) == terms

    @pytest.mark.parametrize("query", [
        "", "コミットお願いします", "README の修正", "森下さんの電話番号", "何回もテストを流して",
        "このファイルは直して", "これはどうですか？", "翡翠は西へ", "今日の昼ごはんは何だった？",
        "What do you think about the logo?", "Fix the bug in the parser. What is wrong?",
        "Why did the staging release break?", "SameSite=Strict",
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

    @pytest.mark.parametrize("query, kind", [
        ("ミカンの箱はいくつある？", "amount"), ("家賃はいくら？", "amount"), ("How many nodes?", "amount"),
        ("記録はいつまで残る？", "duration"), ("How long are backups retained?", "duration"),
        ("水やりの頻度は？", "frequency"), ("How often do we change passwords?", "frequency"),
        ("歯医者の予約はいつ？", "time"), ("便は何時？", "time"), ("When is the launch?", "time"),
        ("猫の名前は？", None), ("Where are the backups stored?", None),
    ])
    def test_asked_kind(self, query, kind):
        assert processor.asked_kind(query) == kind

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


DOG = "[user] 実家の犬はコロという柴犬で、今年で九歳になる。"
MIKAN = "[user] 「ミカン」の箱は玄関の左の棚にしまった。"
BACKUP = "[claude] Nightly backups of the Postgres database are copied to an S3 bucket in us-east-1."
CI = "[claude] The CI pipeline runs on GitHub Actions and takes about 12 minutes per run."
LAPTOP = "[user] 仕事用のノートパソコンは ThinkPad X1 Carbon で、メモリは 32GB。"
LAUNCH = "[claude] The mobile app launch was moved to March 3 because the payment review was delayed."


class TestAnsweredOrOnlyNear:
    """Pairs on one record: a question it answers in other words stays, one it only touches moves."""

    @pytest.mark.parametrize("record, answered, near", [
        (DOG, "実家の犬の名前は？", "実家の犬の好きなおやつは？"),
        (DOG, "実家の犬は何歳？", "実家の犬の名前の由来は？"),
        (MIKAN, "ミカンの箱はどこ？", "ミカンの箱はいくつある？"),
        (BACKUP, "Where are the database backups stored?", "How long are database backups retained?"),
        (CI, "How long does the CI pipeline take?", "Who maintains the CI pipeline?"),
        (LAPTOP, "仕事用のパソコンのメモリは？", "仕事用のパソコンはいつ買った？"),
        (LAUNCH, "When is the mobile app launching?", "Who approved the mobile app launch?"),
    ])
    def test_pair(self, record, answered, near):
        assert processor.is_grounded(processor.asked_terms(answered), record, answered)
        assert not processor.is_grounded(processor.asked_terms(near), record, near)

    def test_naming_phrase_answers_a_name(self):
        assert processor.is_grounded(["犬", "名前"], DOG)
        assert processor.is_grounded(["dog", "name"], "Our dog is called Koro.", "What is the dog's name?")
        assert not processor.is_grounded(["犬", "名前"], "[user] 実家の犬は今年で九歳になる。")

    def test_value_of_the_asked_kind(self):
        assert processor.is_grounded(["箱"], "箱は3つある。", "箱はいくつ？")
        assert not processor.is_grounded(["箱"], "箱は棚にある。", "箱はいくつ？")
        assert processor.is_grounded(["backups"], "backups are kept for 30 days", "How long are backups kept?")
        assert not processor.is_grounded(["backups"], "backups go to S3 in us-east-1", "How long are backups kept?")
        assert not processor.is_grounded(["パソコン"], "パソコンのメモリは 32GB。", "パソコンはいつ買った？")
        assert processor.is_grounded(["パソコン"], "パソコンは去年の4月に買った。", "パソコンはいつ買った？")


class TestRefill:
    def test_next_grounded_row_takes_the_place(self, loose, monkeypatch):
        near = loose.save_memory(CAT)
        answer = loose.save_memory("[user] 猫の誕生日は5月3日。")
        real_rank = type(loose)._rank

        def near_first(self, *args, **kwargs):
            rows = real_rank(self, *args, **kwargs)
            return sorted(rows, key=lambda r: r["id"] != near["id"])

        monkeypatch.setattr(type(loose), "_rank", near_first)
        normal, weak, _ = loose.search("猫の誕生日はいつ？", limit=1)
        assert [r["id"] for r in normal] == [answer["id"]]
        assert weak and weak[0]["id"] == near["id"]

    def test_moved_rows_below_the_limit_are_not_listed_twice(self, loose):
        loose.save_memory(CAT)
        loose.save_memory("[user] 猫のごはんは朝と夜の2回。")
        normal, weak, _ = loose.search("猫の誕生日はいつ？", limit=1)
        ids = [r["id"] for r in weak]
        assert normal == [] and len(ids) == len(set(ids)) and len(ids) >= 1
