"""Shared AI service functions must preserve the current legacy wire behavior."""

import json
from types import SimpleNamespace

from generated import common_pb2
from generated import mirror_chat_pb2 as pb2
from services import answer_service




def test_build_answer_messages_preserves_legacy_history_and_empty_glossary(monkeypatch):
    rendered = {}

    def render(name, **kwargs):
        rendered["name"] = name
        rendered.update(kwargs)
        return "rendered legacy prompt"

    monkeypatch.setattr(answer_service.loader, "render", render)
    monkeypatch.setattr(answer_service, "format_glossary", lambda glossary: "")
    history = [SimpleNamespace(role="assistant", content="之前聊到的方案")]

    messages = answer_service.build_answer_messages(
        "继续说", history, [], [], [],
    )

    assert messages == [
        {"role": "system", "content": "rendered legacy prompt"},
        {"role": "assistant", "content": "之前聊到的方案"},
        {"role": "user", "content": "继续说"},
    ]
    assert rendered == {
        "name": "chat",
        "question": "继续说",
        "history": "assistant: 之前聊到的方案",
        "context": answer_service._CONTEXT_NOT_SEARCHED,
        "glossary": "",
        "tool_results": "",
    }


def test_stream_answer_preserves_event_order_cross_chunk_filter_and_source_numbers():
    chunks = [
        SimpleNamespace(
            record_id=i, title=f"标题{i}", content=f"正文{i}", created_at=f"2026-10-{i:02}",
        )
        for i in range(1, 6)
    ]
    tool_results = [SimpleNamespace(
        tool="find_item", success=True, payload_json='{"item":{"vault_item_id":9}}', summary="文件",
    ), SimpleNamespace(
        tool="get_stats", success=True, payload_json="{}", summary="统计",
    )]

    class FakeLlm:
        def chat_stream(self, messages):
            yield "thinking", "先思考"
            yield "content", "引用 [1"
            yield "content", "] 和 [5] [F1] [get_"
            yield "content", "stats]"

    events = list(answer_service.stream_answer(
        [{"role": "user", "content": "问题"}], chunks, tool_results, FakeLlm(),
    ))

    assert [event.kind for event in events] == ["thinking", "delta", "delta", "done"]
    assert events[0].content == "先思考"
    assert "".join(event.content for event in events if event.kind == "delta") == "引用 [1] 和 [5] [F1]"
    assert [source.n for source in events[-1].sources] == [1, 5]
    assert [source.record_id for source in events[-1].sources] == [1, 5]


def test_legacy_chat_servicer_translates_shared_answer_events_without_wire_changes(monkeypatch):
    from services import chat_service

    chunks = [
        pb2.RetrievedChunk(
            record_id=i, title=f"标题{i}", content=f"正文{i}", created_at=f"2026-10-{i:02}",
            content_type="thought",
        )
        for i in range(1, 4)
    ]
    tool_results = [common_pb2.ToolResult(tool="get_stats", success=True, payload_json="{}")]

    class FakeLlm:
        def chat_stream(self, messages):
            assert messages == [
                {"role": "system", "content": "legacy prompt"},
                {"role": "assistant", "content": "既有上下文"},
                {"role": "user", "content": "问题"},
            ]
            yield "thinking", "先想"
            yield "content", "见 [1"
            yield "content", "] 和 [3] [get_"
            yield "content", "stats]"

    monkeypatch.setattr(chat_service, "create_llm", lambda **kwargs: FakeLlm())
    monkeypatch.setattr(answer_service.loader, "render", lambda name, **kwargs: "legacy prompt")
    monkeypatch.setattr(answer_service, "format_glossary", lambda glossary: "")
    request = pb2.ChatRequest(
        question="问题",
        history=[pb2.ChatMessage(role="assistant", content="既有上下文")],
        chunks=chunks,
        llm_config=common_pb2.LlmConfig(provider="openai", model="test", protocol=1),
        tool_results=tool_results,
    )

    chunks_out = list(chat_service.MirrorChatServicer().Chat(request, context=None))

    assert chunks_out[0].HasField("thinking") and chunks_out[0].thinking == "先想"
    assert "".join(chunk.content for chunk in chunks_out if chunk.content) == "见 [1] 和 [3]"
    assert chunks_out[-1].done is True
    assert [source.n for source in chunks_out[-1].sources] == [1, 3]


def test_daily_diary_recap_only_receives_supplied_diary_material(monkeypatch):
    from services import chat_service

    class RecapLlm:
        def chat_stream(self, messages):
            assert "日记回顾" in messages[0]["content"]
            assert "任何追问" in messages[0]["content"]
            assert messages[1:] == [{"role": "user", "content": "去了秋叶店。试了相机，最后没买。"}]
            yield "content", "去了秋叶店，试了相机，最后没买。"

    monkeypatch.setattr(chat_service, "create_llm", lambda **kwargs: RecapLlm())
    request = pb2.ChatRequest(
        question="去了秋叶店。![照片说明](vault:42)试了相机，最后没买。",
        history=[pb2.ChatMessage(role="assistant", content="这台相机手感不好。")],
        daily_diary_recap=True,
    )
    chunks = list(chat_service.MirrorChatServicer().Chat(request, context=None))
    assert "".join(chunk.content for chunk in chunks) == "去了秋叶店，试了相机，最后没买。"
    assert chunks[-1].done


def test_legacy_record_context_and_citations_omit_diary_images():
    material = [pb2.RetrievedChunk(
        record_id=17, content="晚霞很红。![照片说明](vault:42)回家修了台灯。",
    )]

    messages = answer_service.build_answer_messages("昨天做了什么？", [], material, [], [])
    assert "晚霞很红。回家修了台灯。" in messages[0]["content"]
    assert "vault:42" not in messages[0]["content"]
    assert answer_service._extract_sources("见 [1]", material, [])[0].quote == "晚霞很红。回家修了台灯。"


def test_legacy_search_records_quote_omits_diary_markers():
    results = [common_pb2.ToolResult(tool="search_records", success=True, payload_json=json.dumps({
        "records": [{"record_id": 42, "quote": "到了新书店。![照片说明](vault:88)买了书。"}],
    }))]

    messages, sources = answer_service.build_answer_bundle("买了什么？", [], [], [], results)

    assert "到了新书店。买了书。" in messages[0]["content"]
    assert "vault:88" not in messages[0]["content"]
    assert sources[0]["quote"] == "到了新书店。买了书。"
