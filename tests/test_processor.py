"""Layer 2: ranking math, text handling, chunking, embeddings (spec §9)."""
import array
import json
import math
import time

import pytest

from n3mc_mcp import config, processor

from conftest import REAL, REAL_HF_HOME, write_config


class TestCosineSim:
    @pytest.mark.parametrize("distance,expected", [(0.0, 1.0), (1.0, 0.0), (2.0, 0.0), (0.25, 0.75), (-0.1, 1.0)])
    def test_clamp(self, distance, expected):
        assert processor.cos_sim_from_distance(distance) == expected


class TestTimeDecay:
    def test_values(self):
        now = time.time()
        assert processor.time_decay(now, 3, now) == 1.0
        assert abs(processor.time_decay(now - 3 * 86400, 3, now) - 0.5) < 1e-9
        assert 0.19 < processor.time_decay(now - 7 * 86400, 3, now) < 0.21
        assert processor.time_decay(now + 100, 3, now) == 1.0

    @pytest.mark.parametrize("bad", [None, "x", float("nan"), 0])
    def test_bad(self, bad):
        assert processor.time_decay(bad, 3) == 1.0


class TestKeywordRelevance:
    def test_values(self):
        assert processor.keyword_relevance(0.05, 3, 0.1) == 0.0
        assert processor.keyword_relevance(1.5, 3, 0.1) == 0.5
        assert processor.keyword_relevance(-1.5, 3, 0.1) == 0.5
        assert processor.keyword_relevance(0.5, 0.5, 0.1) == 0.5
        assert processor.keyword_relevance(0.0, 0.0, 0.0) == 0.0


class TestFinalScore:
    def test_formula(self):
        assert abs(processor.final_score(0.8, 0.5, 0.5, 2.0, 0.6) - (0.56 + 0.15) * 0.6) < 1e-9


class TestBLocal:
    @pytest.mark.parametrize("value,expected", [(0.1, 0.5), (5, 2.0), (1.5, 1.5), ("x", 1.0), (float("nan"), 1.0),
                                                (None, 1.0)])
    def test_clamp(self, value, expected):
        assert processor.b_local(value) == expected


class TestRemovedCounterSettings:
    def test_ignored(self, data_dir):
        extra = {"access_count_enabled": "yes", "access_count_weight": -1, "access_count_max_boost": [],
                 "ttl_refresh_top_k": -5, "ttl_refresh_on_search": 3}
        write_config(data_dir, **extra)
        config.load_config()
        before = (data_dir / "config.json").read_bytes()
        cfg = config.load_config()
        assert cfg["_notices"] == []
        assert not set(extra) & set(config.DEFAULTS)
        assert (data_dir / "config.json").read_bytes() == before
        assert json.loads(before)["ttl_refresh_top_k"] == -5


class TestBigramSpeedup:
    """cjk_bigram_expand finds CJK runs with one regex; the output must not change by a character."""

    @staticmethod
    def reference(text):
        out, run = [], []

        def flush():
            if len(run) == 1:
                out.append(f" {run[0]} ")
            elif run:
                out.append(" " + " ".join(run[i] + run[i + 1] for i in range(len(run) - 1)) + " ")
            run.clear()

        for ch in text:
            if processor._is_cjk(ch):
                run.append(ch)
            else:
                flush()
                out.append(ch)
        flush()
        return "".join(out)

    def samples(self):
        texts = ["", "猫", "猫の名前はモカ。", "N3MC Lite のライセンス", "서울의 사무실은 강남역 근처", "ภาษาไทย",
                 "ພາສາລາວ", "မြန်မာ", "ភាសាខ្មែរ", "a猫b犬c", "猫a犬", "😀 emoji 漢字😀", "記号「」、。！？", "  空白  ",
                 "𠀋𠀋𠀋 ext-B", "豈更車", "ABC 123 def", "日本語とEnglishが交互に並ぶ文字列"]
        for low, high in processor._CJK_RANGES:
            for code in (low - 1, low, high, high + 1):
                ch = chr(code)
                texts += [ch, ch * 2, f"x{ch}y", f"{ch}猫{ch}"]
        return texts

    def test_same_output(self):
        for text in self.samples():
            assert processor.cjk_bigram_expand(text) == self.reference(text), repr(text)

    def test_lexical_bonus_from_parts(self):
        for query, content in [("quick fox", "the quick fox " * 5), ("猫の名前", "猫の名前はモカ"), ("", "x"),
                               ("短い", "短い")]:
            tokens, phrase = processor.lexical_query(query)
            parts = processor.lexical_content(content)
            assert processor.lexical_bonus_from(tokens, phrase, *parts, 0.3, 0.2) == \
                processor.lexical_bonus(query, content, 0.3, 0.2)


class TestLexicalRerank:
    def test_coverage_and_phrase(self):
        full = processor.lexical_bonus("quick fox", "the quick fox " * 5, 0.3, 0.2)
        assert abs(full - 0.5) < 1e-9
        half = processor.lexical_bonus("quick fox", "the quick dog ran far away from the hills " * 2, 0.3, 0.2)
        assert abs(half - 0.15) < 1e-9

    def test_short_content_is_damped(self):
        assert processor.lexical_bonus("quick fox", "quick fox", 0.3, 0.2) < 0.1

    def test_zero_coverage(self):
        assert processor.lexical_bonus("zebra", "nothing here", 0.3, 0.2) == 0.0
        assert processor.lexical_bonus("  ", "nothing here", 0.3, 0.2) == 0.0

    def test_cjk(self):
        assert processor.lexical_bonus("記憶装置は？", "記憶装置の話。" * 10, 0.3, 0.2) > 0.2


class TestPurification:
    def test_blocks(self):
        assert processor.purify("a\n```py\nx = 1\n```\nb") == "a\n[code omitted]\nb"
        assert processor.purify("use `x` here") == "use `x` here"
        assert processor.purify("```a``` and ```b```") == "[code omitted] and [code omitted]"
        assert processor.purify("start ```unclosed\nmore") == "start [code omitted]"


class TestChunkText:
    def test_short(self):
        assert processor.chunk_text("abc", 400, 100) == ["abc"]

    def test_overlap_without_breaks(self):
        text = "".join(chr(0x4E00 + i) for i in range(1000))
        chunks = processor.chunk_text(text, 400, 100)
        assert [len(c) for c in chunks] == [400, 400, 400]
        assert chunks[1].startswith(chunks[0][-100:])

    def test_soft_break(self):
        text = "x" * 350 + ". " + "y" * 300
        chunks = processor.chunk_text(text, 400, 100)
        assert chunks == ["x" * 350 + ". ", "y" * 300]

    def test_short_tail_is_joined(self):
        text = "x" * 399 + " " + "PIN: 4471-ZX."
        chunks = processor.chunk_text(text, 400, 100)
        assert chunks == [text]

    @pytest.mark.parametrize("length", [401, 777, 1200, 2013])
    def test_every_character_is_covered(self, length):
        text = "".join(chr(0x4E00 + i) if i % 13 else "\n" for i in range(length))
        chunks = processor.chunk_text(text, 400, 100)
        position = 0
        for chunk in chunks:
            start = text.find(chunk, max(0, position - 100))
            assert 0 <= start <= position
            position = start + len(chunk)
        assert position == length

    def test_terminates_with_large_overlap(self):
        assert processor.chunk_text("z" * 500, 100, 100)[-1].endswith("z")


class TestEncodingSafety:
    def test_sanitize(self):
        assert processor.sanitize_surrogates("a\ud800b") == "ab"
        assert processor.sanitize_surrogates(["\udcff", {"k": "x\udfff"}]) == ["", {"k": "x"}]
        assert processor.sanitize_surrogates(None) is None
        assert processor.sanitize_surrogates("\ud800\ud801") == ""
        processor.sanitize_surrogates("q\ud800").encode("utf-8")

    def test_visible(self):
        assert not processor.has_visible_text("\x00​﻿ ️")
        assert processor.has_visible_text("A\x00B") and processor.has_visible_text("゚")


class TestTimeBounds:
    def test_date_only_is_local(self):
        since, until = processor.parse_time_bounds("2026-11-13", "2026-11-13")
        assert since == time.mktime((2026, 11, 13, 0, 0, 0, 0, 0, -1))
        assert abs(until - since - 86399.999999) < 1e-3

    def test_offsets(self):
        assert (processor.parse_time_bounds("2026-11-13T09:00:00+09:00", None)[0]
                == processor.parse_time_bounds("2026-11-13 00:00:00Z", None)[0])


@pytest.mark.slow
class TestEmbedding:
    @pytest.fixture(autouse=True)
    def _model(self, monkeypatch):
        monkeypatch.setenv("HF_HOME", REAL_HF_HOME)
        monkeypatch.setattr(processor, "embed_many", REAL["embed_many"])
        monkeypatch.setattr("huggingface_hub.constants.HF_HUB_CACHE", f"{REAL_HF_HOME}/hub")
        if processor.get_model("intfloat/multilingual-e5-base") is None:
            pytest.skip(f"the model is not available: {processor.model_status()}")

    @staticmethod
    def vector(text, kind):
        values = array.array("f")
        values.frombytes(processor.embed(text, kind, "intfloat/multilingual-e5-base"))
        return values

    def test_dimension_norm_and_similarity(self):
        a = self.vector("猫がソファで寝ている", "passage")
        b = self.vector("猫がソファで眠っている", "query")
        c = self.vector("四半期の売上報告", "passage")
        assert len(a) == 768 and abs(math.sqrt(sum(x * x for x in a)) - 1) < 1e-3
        dot = lambda x, y: sum(i * j for i, j in zip(x, y))  # noqa: E731
        assert dot(a, b) > 0.85 > dot(c, b)
