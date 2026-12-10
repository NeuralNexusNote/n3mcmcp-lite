"""Layer 9: the context size limit (spec §9, §3.17). No model, no Redis."""
import io
import json
import sys

import pytest

from n3mc_mcp import cli, config, context, tools

from conftest import write_config


def row(i, size=600, **extra):
    return {"id": f"id{i}", "content": f"row{i} " + "x" * size, "timestamp_epoch": 1_800_000_000.0,
            "score": 1.0 - i / 100, "turn_id": "", **extra}


def shown(text):
    return [i for i in range(20) if f"[id{i}]" in text]


class TestContextSize:
    def test_counts(self):
        assert context.context_size("ab") == 2 and context.context_size("😀") == 2
        assert context.context_size("a\nb\n") == 6


class TestRenderLimit:
    rows = [row(i) for i in range(20)]

    def test_unlimited_and_fitting(self):
        full = context.render_search([], self.rows, [])
        assert len(full) > 10_000 and shown(full) == list(range(20))
        assert context.render_search([], self.rows[:2], [], max_chars=9500) == context.render_search(
            [], self.rows[:2], [])

    def test_lowest_rows_go_first(self):
        notices = ["shared_redis: n"]
        weak = [row(19, size=50, _weak=True)]
        out = context.render_search(notices, self.rows[:19], weak, max_chars=5000)
        kept = [i for i in shown(out) if i < 19]
        assert context.context_size(out) + 2 <= 5000 and kept == list(range(len(kept)))
        line = f"_({19 - len(kept)} lower-ranked match(es) omitted to keep this block within the context limit.)_"
        assert out.index(f"[id{kept[-1]}]") < out.index(line) < out.index(context.WEAK_HEADING)
        assert "shared_redis: n" in out and "[id19]" in out
        one_more = context._body(notices, [context.render_row(r) for r in self.rows[:len(kept) + 1]],
                                 [context.render_row(weak[0])], 18 - len(kept))
        assert not context.fits(one_more, 5000)

    def test_cut_when_three_remain(self):
        out = context.render_search([], [row(i, size=3000) for i in range(3)], [], max_chars=2000)
        assert out.endswith(context.CUT_LINE) and context.context_size(out) + 2 <= 2000

    def test_huge_parent(self):
        out = context.render_search([], [row(0, size=30_000, _doc=True, chunk_count=100)], [], max_chars=9500)
        assert out.endswith(context.CUT_LINE) and context.context_size(out) + 2 <= 9500

    def test_japanese_and_emoji(self):
        rows = [dict(row(i), content="記憶😀\n" * 300) for i in range(8)]
        out = context.render_search([], rows, [], max_chars=3000)
        assert context.context_size(out) + 2 <= 3000

    def test_tail_is_kept_and_counted(self):
        out = context.render_search([], self.rows, [], tail=tools._NUDGE_AFTER_SEARCH, max_chars=3000)
        assert out.endswith(tools._NUDGE_AFTER_SEARCH) and context.context_size(out) + 2 <= 3000


class TestHookUsesLimit:
    def test_hook_sends_the_limit_and_search_does_not(self, monkeypatch, capsys):
        bodies = []
        monkeypatch.setattr(cli, "ensure_server", lambda *a, **k: True)
        monkeypatch.setattr(cli, "_post", lambda port, path, body, timeout=30: (
            bodies.append((path, body)) or (200, {"text": "t", "status": "saved"})))
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps({"prompt": "p"}).encode())))
        cli.hook_submit()
        cli.main(["--search", "p"])
        searches = [b for path, b in bodies if path == "/search"]
        assert searches[0]["max_chars"] == 9500 and "max_chars" not in searches[1]


class TestConfigContextMaxChars:
    def test_default(self, cfg):
        assert cfg["context_max_chars"] == 9500

    @pytest.mark.parametrize("value,ok", [(1999, False), (10001, False), (9500.0, False), ("9500", False),
                                          (2000, True), (10000, True)])
    def test_range(self, data_dir, value, ok):
        write_config(data_dir, context_max_chars=value)
        loaded = config.load_config()
        assert loaded["context_max_chars"] == (value if ok else 9500)
        assert bool(loaded["_notices"]) != ok
