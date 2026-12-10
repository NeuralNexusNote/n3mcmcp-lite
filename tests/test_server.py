"""Layer 3: the tool handlers end to end (spec §9)."""
import asyncio
import json

from n3mc_mcp import server
from n3mc_mcp.tooldefs import TOOLS


def call(runner, name, args=None):
    return runner.call(name, args or {}, nudge=False)


def data(text):
    return json.JSONDecoder().raw_decode(text)[0]


class TestToolRegistration:
    def test_seven_tools(self):
        tools = asyncio.run(server.list_tools())
        assert [t.name for t in tools] == ["search_memory", "save_memory", "list_memories", "delete_memory",
                                           "delete_memories_by_session", "repair_memory", "recall_thread"]
        for tool in TOOLS:
            assert tool.description and tool.inputSchema["type"] == "object"


class TestSaveAndSearch:
    def test_round_trip(self, runner):
        assert data(call(runner, "save_memory", {"content": "the launch is on Friday"}))["saved"]
        assert "the launch is on Friday" in call(runner, "search_memory", {"query": "launch Friday"})

    def test_duplicate_and_empty(self, runner):
        call(runner, "save_memory", {"content": "once"})
        assert data(call(runner, "save_memory", {"content": "once"}))["status"] == "duplicate"
        assert data(call(runner, "save_memory", {"content": "  \n "}))["reason"] == "empty content"
        assert data(call(runner, "save_memory", {"content": "\x00​"}))["reason"] == (
            "empty content (no visible characters)")

    def test_code_is_omitted(self, runner):
        call(runner, "save_memory", {"content": "see this ```python\nsecret_code()\n``` snippet"})
        text = call(runner, "list_memories")
        assert "[code omitted]" in text and "secret_code" not in text

    def test_importance(self, runner):
        reply = data(call(runner, "save_memory", {"content": "x1", "importance": "nan"}))
        assert reply == {"saved": False, "status": "error", "reason": "importance must be numeric (got nan)"}
        assert data(call(runner, "save_memory", {"content": "x2", "importance": 9}))["saved"]
        assert data(call(runner, "save_memory", {"content": "x3", "turn_id": 12}))["reason"] == (
            "turn_id must be a string (got int)")

    def test_limit_over_100(self, runner):
        call(runner, "save_memory", {"content": "limit check"})
        assert "limit check" in call(runner, "search_memory", {"query": "limit check", "limit": 500})
        assert "limit check" in call(runner, "search_memory", {"query": "limit check", "limit": 0})


class TestDeleteBySession:
    def test_counts(self, runner, db):
        long_text = "session document body. " * 40
        document = data(call(runner, "save_memory", {"content": long_text, "session_id": "S"}))
        for text in ("single one", "single two"):
            call(runner, "save_memory", {"content": text, "session_id": "S"})
        call(runner, "save_memory", {"content": "other session", "session_id": "T"})
        db.client.set("mem:sha:foreign", "some-other-id")
        reply = data(call(runner, "delete_memories_by_session", {"session_id": "S"}))
        assert reply == {"status": "deleted", "session_id": "S", "documents_deleted": 1,
                         "chunks_deleted": document["chunks"], "singles_deleted": 2,
                         "deleted": 3 + document["chunks"]}
        assert not db.client.keys("doc*") and db.client.get("mem:sha:foreign") == b"some-other-id"
        assert "other session" in call(runner, "list_memories")
        assert data(call(runner, "save_memory", {"content": long_text}))["saved"]
        assert data(call(runner, "delete_memories_by_session", {"session_id": "S"})) == {
            "status": "not_found", "session_id": "S", "deleted": 0}
        assert data(call(runner, "delete_memories_by_session", {"session_id": " "}))["reason"] == "session_id required"


class TestOwnerMismatch:
    def test_rejected(self, runner):
        assert data(call(runner, "save_memory", {"content": "x", "owner_id": "nobody"})) == {
            "status": "error", "saved": False, "reason": "owner_id mismatch"}


class TestListAndDelete:
    def test_list_newest_first(self, runner):
        assert call(runner, "list_memories") == "_No memories stored._"
        for text in ("first", "second", "third"):
            call(runner, "save_memory", {"content": text})
        text = call(runner, "list_memories", {"limit": 2})
        assert text.index("third") < text.index("second") and "first" not in text
        assert "third" in call(runner, "list_memories", {"limit": -3})

    def test_delete_unknown(self, runner):
        assert data(call(runner, "delete_memory", {"id": "nope"})) == {"status": "not_found", "id": "nope"}


class TestRepair:
    def test_empty(self, runner):
        assert data(call(runner, "repair_memory")) == {"status": "ok", "message": "index ensured",
                                                       "reembedded": 0, "remaining": 0}


class TestUnknownTool:
    def test_text(self, runner):
        assert call(runner, "nope") == "Error: unknown tool 'nope'"


class TestParentDocRecall:
    def test_verbatim(self, runner, db):
        body = "架空都市「不知火」の設定資料。\n" + "".join(f"第{i}区は霧の港で、灯台が{i}本ある。\n" for i in range(40))
        saved = data(call(runner, "save_memory", {"content": body}))
        text = call(runner, "search_memory", {"query": "不知火 霧の港 灯台"})
        assert f"[doc×{saved['chunks']}]" in text and body.strip() in text
        assert text.count("### ") == 1
        assert data(call(runner, "delete_memory", {"id": saved["parent_id"]}))["chunks_deleted"] == saved["chunks"]
        assert not db.client.keys("mem:*")


class TestEncodingSafetyE2E:
    def test_surrogates(self, runner):
        assert data(call(runner, "save_memory", {"content": "ok\ud800 text"}))["saved"]
        assert data(call(runner, "save_memory", {"content": "\ud800\ud801"}))["reason"] == "empty content"
        assert "ok text" in call(runner, "search_memory", {"query": "text\udcff"})
