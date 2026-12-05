"""Run the compiled graph through failures that previously looked like success."""
import json
from dataclasses import replace
from datetime import datetime, timezone
import pytest

from agent_core.runner import run_agent
from agent_data.history import HistoryMessage
from tests.agent_v2.agent_fakes import (
    SESSION_ID, USER_ID, FakeLlm, FakeRepositories, make_chunk, make_dependencies, make_recall,
    make_request, make_vault_item,
)


def run(llm, repos, *, question="分析这篇文章"):
    events = list(run_agent(make_request(question=question), make_dependencies(llm, repos)))
    terminal, = [event for event in events if event.kind in {"completed", "failed"}]
    return terminal, events


def body_intent():
    return dict(action_kind="read", route="hybrid", standalone_question="分析设计稿全文",
                content_type=None, moods=[], time_expression={"kind": "none"}, file_query_mode="body")


def plan(tool, args=None, *, done=True):
    return json.dumps({"calls": [{"tool": tool, "args": args or {}}], "done": done})


def test_optional_tool_error_still_analyzes_existing_authorized_evidence():
    llm = FakeLlm(plans=[plan("find_item", {"query": "设计稿"})], answer="记录说明项目已完成[1]。")
    terminal, _ = run(llm, FakeRepositories([make_chunk()], fail_find=True))
    assert terminal.kind == "completed"
    assert terminal.metadata["answer_text"].endswith("记录说明项目已完成[1]。")
    assert terminal.metadata["outcome"] == "partial_answer"
    assert "find_item:UNAVAILABLE" in terminal.metadata["metrics"]["degraded_reasons"]


@pytest.mark.parametrize("search_failed", [False, True])
def test_diary_overview_stream_starts_with_the_recap_instead_of_the_coverage_report(search_failed):
    question = "我最近都做了哪些事情？"
    previous = "月底想回头看看自己都忙了什么。"
    reply = "你把相机拿去修好了[1]。"
    if search_failed:
        reply += "再早一点的记录我没翻全。"
    reply += "最近是有什么事，让你想回头看看吗？"
    intent = {**FakeLlm().intent, "standalone_question": question, "route": "structured",
              "evidence_need": "overview", "time_expression": {"kind": "rolling_days", "days": 7}}
    plans = [plan("search_records", {"days": 7}, done=not search_failed)]
    if search_failed:
        plans.append(plan("search_records", {"query": "更早的记录"}))

    class RecapLlm(FakeLlm):
        answer_messages = None

        def chat_stream(self, messages, **kwargs):
            if "read-only planner for Mirror" not in messages[0]["content"]:
                self.answer_messages = messages
            return super().chat_stream(messages, **kwargs)

    repos = FakeRepositories([make_chunk(text="今天把相机拿去修好了。")])
    repos.history.messages = [
        HistoryMessage(902, USER_ID, SESSION_ID, "user", previous, False,
                       datetime(2026, 10, 20, tzinfo=timezone.utc)),
    ]
    search = repos.records.search

    def search_records(scope, filters=None, **kwargs):
        if getattr(filters, "keyword", None) == "更早的记录":
            raise RuntimeError("synthetic lookup failure")
        return search(scope, filters, **kwargs)

    repos.records.search = search_records
    llm = RecapLlm(intent=intent, plans=plans, answer=reply)
    terminal, events = run(llm, repos, question=question)

    assert terminal.kind == "completed"
    assert terminal.metadata["answer_text"] == reply
    assert "".join(event.content for event in events if event.kind == "delta") == reply
    assert terminal.metadata["outcome"] == "partial_answer"
    assert [source.record_id for source in terminal.metadata["sources"]] == [10]
    assert llm.answer_messages[-2:] == [
        {"role": "user", "content": previous},
        {"role": "user", "content": question},
    ]
    assert "近况回顾" in llm.answer_messages[0]["content"]
    assert "材料限制（必须在分析中保留）" not in llm.answer_messages[0]["content"]
    if search_failed:
        assert "search_records:UNAVAILABLE" in terminal.metadata["metrics"]["degraded_reasons"]


def test_conversation_reaction_keeps_recent_dialogue_without_diary_lookup(monkeypatch):
    monkeypatch.setenv("MIRROR_DIARY_RECALL_POLICY", "evidence")
    question = "原来我是在路上买的牛奶啊，我以为是在摄影店买的"
    previous = "在摄影店试过相机，牛奶是在回家路上买的[1]。"
    reply = "对，牛奶是回家路上买的。这两段经历挨得近，容易记到一起。"

    class ConversationLlm(FakeLlm):
        def chat_stream(self, messages, **kwargs):
            assert messages[1:] == [
                {"role": "user", "content": "上个月我去摄影店买了什么"},
                {"role": "assistant", "content": previous},
                {"role": "user", "content": question},
            ]
            assert "先自然回应" in messages[0]["content"]
            return super().chat_stream(messages, **kwargs)

    repos = FakeRepositories()
    now = datetime(2026, 10, 20, tzinfo=timezone.utc)
    repos.history.messages = [
        HistoryMessage(902, USER_ID, SESSION_ID, "user", "上个月我去摄影店买了什么", False, now),
        HistoryMessage(903, USER_ID, SESSION_ID, "assistant", previous, False, now),
    ]
    intent = {**FakeLlm().intent, "action_kind": "conversation", "standalone_question": question}
    llm = ConversationLlm(intent=intent, answer=reply)
    terminal, events = run(llm, repos, question=question)

    assert terminal.kind == "completed"
    assert terminal.metadata["answer_text"] == reply
    assert not terminal.metadata["sources"]
    assert llm.plan_calls == 0
    assert all(event.kind != "tool_finished" for event in events)


def test_diary_trace_records_executed_reads_without_text(monkeypatch):
    monkeypatch.setenv("MIRROR_DIARY_RECALL_DIAGNOSTICS", "true")
    intent = {**FakeLlm().intent, "route": "hybrid", "evidence_need": "detail"}
    llm = FakeLlm(intent=intent, plans=[plan("read_record", {"record_id": 10})])
    terminal, _ = run(llm, FakeRepositories([make_chunk(text="TRACE_PRIVATE_TEXT")]))
    trace = terminal.metadata["metrics"]["diary_recall"]
    assert trace["candidate_record_ids"] == [10]
    assert trace["reads"] == [{"record_id": 10, "chunk_ids": [1], "offset": 0, "status": "full"}]
    assert trace["cited_record_ids"] == [10]
    assert "TRACE_PRIVATE_TEXT" not in str(trace)


def test_diary_detail_opens_body_and_cites_the_verified_tail(monkeypatch):
    monkeypatch.setenv("MIRROR_DIARY_RECALL_POLICY", "evidence")
    reason = "我没买那把琴，因为琴颈太粗了。"
    body = "开头只提到去试琴。" * 19 + reason
    question = "上次为什么没买那把琴？"
    intent = {**FakeLlm().intent, "route": "hybrid", "standalone_question": question,
              "evidence_need": "detail"}
    llm = FakeLlm(intent=intent, plans=[plan("search_records", {"query": "试琴"})],
                  answer=f"因为琴颈太粗了[1]。\n<diary_quote>{reason}</diary_quote>")
    repos = FakeRepositories([make_chunk(text=body)])
    repos.records.search_vector = lambda *args, **kwargs: []
    terminal, events = run(llm, repos, question=question)
    assert any(item.kind == "tool_finished" and item.metadata["tool"] == "read_record" for item in events)
    assert "因为琴颈太粗了" in terminal.metadata["answer_text"]
    assert "<diary_quote>" not in terminal.metadata["answer_text"]
    source, = terminal.metadata["sources"]
    assert source.quote == reason
    assert source.quote_start_cp == body.index(reason)


def test_diary_detail_can_read_without_a_configured_local_embedding_model(monkeypatch):
    monkeypatch.setenv("MIRROR_DIARY_RECALL_POLICY", "evidence")
    question = "为什么试琴之后没买？"
    reason = "试琴之后没买，因为琴颈太粗了。"
    intent = {**FakeLlm().intent, "route": "hybrid", "standalone_question": question,
              "evidence_need": "detail"}
    llm = FakeLlm(intent=intent, plans=[plan("search_records", {"query": "试琴"})],
                  answer=f"因为琴颈太粗了[1]。<diary_quote>{reason}</diary_quote>")
    request = make_request(question=question, embedding=False)
    request.embedding_config.source = "local"
    dependencies = replace(make_dependencies(llm, FakeRepositories([make_chunk(text=reason)])),
                           embedding_factory=None)

    events = list(run_agent(request, dependencies))

    terminal = events[-1]
    assert terminal.kind == "completed"
    assert terminal.metadata["sources"][0].quote == reason
    assert "embedding_unavailable:missing_client" in terminal.metadata["metrics"]["degraded_reasons"]


def test_diary_detail_stops_planning_and_repairs_the_missing_detail_message(monkeypatch):
    monkeypatch.setenv("MIRROR_DIARY_RECALL_POLICY", "evidence")
    question = "我上次为什么没买那把琴？"
    intent = {**FakeLlm().intent, "route": "hybrid", "standalone_question": question,
              "evidence_need": "detail"}

    class MissingDetailLlm(FakeLlm):
        def chat_stream(self, messages, **kwargs):
            return super().chat_stream(messages, **kwargs) if "read-only planner for Mirror" in messages[0]["content"] else iter([
                ("content", "```xml\n<diary_missing/>\n```" if "重新回答原问题" in messages[-1]["content"]
                 else "日记提到试琴，但是没有写原因。")
            ])

    planner = json.dumps({"calls": [{"tool": "search_records", "args": {"query": "试了琴"}},
                                    {"tool": "list_ledger_flows", "args": {}}], "done": False})
    llm = MissingDetailLlm(intent=intent, plans=[planner])
    terminal, events = run(llm, FakeRepositories([make_chunk(text="我试了琴，最后没买。")]), question=question)
    assert terminal.kind == "completed"
    assert "没有写到" in terminal.metadata["answer_text"]
    assert [event.metadata["tool"] for event in events if event.kind == "tool_finished"] == ["search_records", "read_record"]
    assert terminal.metadata["sources"] == []


@pytest.mark.parametrize("planner_query", ["没参加南桥摄影社活动", "南桥摄影社的活动"])
def test_diary_detail_checks_a_short_literal_phrase_after_a_narrow_query(monkeypatch, planner_query):
    monkeypatch.setenv("MIRROR_DIARY_RECALL_POLICY", "evidence")
    question = "我为什么没有参加南桥摄影社的活动？"
    intent = {**FakeLlm().intent, "route": "hybrid", "standalone_question": question, "content_type": "social",
              "evidence_need": "detail"}
    llm = FakeLlm(intent=intent, plans=[plan("search_records", {"query": planner_query, "content_type": "social"})])
    repos = FakeRepositories([make_chunk(record_id=10, text="南桥摄影社的外拍我没去，跟预约时间撞了。"),
                              make_chunk(chunk_id=2, record_id=11, text="这一场南桥摄影社的活动我也没去。")])
    repos.records.search_vector = lambda *args, **kwargs: []
    actual_search = repos.records.search
    repos.records.search = lambda scope, filters=None, **options: (
        [] if getattr(filters, "content_type", None) else actual_search(scope, filters, **options)
    )
    terminal, events = run(llm, repos, question=question)
    assert terminal.metadata["outcome"] == "clarification"
    assert "不止一篇" in terminal.metadata["answer_text"]
    assert not any(event.kind == "tool_finished" and event.metadata["tool"] == "read_record" for event in events)


def test_personal_statement_reply_is_displayed_without_becoming_history_evidence():
    question = "你记得我什么偏好？"
    intent = {**FakeLlm().intent, "standalone_question": question, "evidence_need": "personal"}
    terminal, _ = run(FakeLlm(intent=intent), FakeRepositories(), question=question)
    assert terminal.kind == "completed"
    assert "已确认称呼或偏好" in terminal.metadata["answer_text"]
    assert terminal.metadata["outcome"] == "answer"
    assert terminal.metadata["fallback"]


@pytest.mark.parametrize("outcome", ["missing", "unverified", "withdrawn"])
def test_diary_detail_only_publishes_current_evidence(monkeypatch, outcome):
    monkeypatch.setenv("MIRROR_DIARY_RECALL_POLICY", "evidence")
    question = "为何没有买琴？"
    body = "试了琴，最后没买。"
    intent = {**FakeLlm().intent, "route": "hybrid", "standalone_question": question,
              "evidence_need": "detail"}
    answer = "<diary_missing/>" if outcome == "missing" else "太贵了[1]。<diary_quote>这把琴太贵了。</diary_quote>"
    if outcome == "withdrawn":
        answer = "最后没买[1]。<diary_quote>试了琴，最后没买。</diary_quote>"
    llm = FakeLlm(intent=intent, plans=[plan("search_records", {"query": "琴"})], answer=answer)
    repos = FakeRepositories([make_chunk(text=body)])
    if outcome == "withdrawn":
        checks = iter([{1: body}, {}])
        repos.records.current_segments = lambda *args: next(checks)
    terminal, events = run(llm, repos, question=question)
    if outcome == "missing":
        assert terminal.metadata["sources"] == []
        assert "没有写到" in terminal.metadata["answer_text"]
    else:
        assert terminal.kind == "failed"
        assert terminal.metadata["code"] == (
            "DIARY_SOURCE_CHANGED" if outcome == "withdrawn" else "OUTPUT_EVIDENCE_MISSING"
        )
        assert not [item for item in events if item.kind == "delta"]


def test_multiple_file_candidates_clarify_without_answer_model():
    llm = FakeLlm(intent=body_intent(), plans=[plan("find_item", {"query": "设计稿"})])
    terminal, _ = run(llm, FakeRepositories(items=[make_vault_item(31), make_vault_item(32)]))
    assert terminal.kind == "completed"
    assert terminal.metadata["outcome"] == "clarification"
    assert "哪" in terminal.metadata["answer_text"]
    assert llm.answer_calls == 0


def test_unconfirmed_file_body_never_reaches_analysis():
    item = make_vault_item(digest_status="pending")
    llm = FakeLlm(intent=body_intent(), plans=[plan("find_item", {"query": "设计稿"})])
    terminal, _ = run(llm, FakeRepositories(items=[item], recall=make_recall(item)))
    assert llm.answer_calls == 0
    assert "正文" in terminal.metadata["answer_text"]
    assert "没有找到" not in terminal.metadata["answer_text"]
    assert terminal.metadata["outcome"] == "insufficient_material"


def test_empty_answer_is_failure_even_with_valid_evidence():
    llm = FakeLlm(answer="")
    terminal, _ = run(llm, FakeRepositories([make_chunk()]))
    assert terminal.kind == "failed"
    assert terminal.metadata["code"] == "OUTPUT_EMPTY"


def test_invalid_done_call_is_corrected_instead_of_silent_fallback():
    llm = FakeLlm(plans=[plan("does_not_exist"), plan("search_records", {"query": "项目"})])
    repos = FakeRepositories([make_chunk()])
    terminal, events = run(llm, repos)
    assert terminal.kind == "completed"
    assert llm.plan_calls == 2
    assert [event.metadata["code"] for event in events if event.kind == "tool_finished"] == ["UNKNOWN", "OK"]


def test_no_material_tool_error_is_reported_as_read_failure():
    llm = FakeLlm(plans=[plan("find_item", {"query": "设计稿"})])
    terminal, _ = run(llm, FakeRepositories(fail_find=True))
    assert terminal.kind == "failed"
    assert terminal.metadata["code"] == "READ_UNAVAILABLE"
    assert llm.answer_calls == 0


def test_invalid_plan_shape_gets_bounded_correction():
    llm = FakeLlm(plans=['[]', plan("search_records", {"query": "项目"})])
    terminal, _ = run(llm, FakeRepositories([make_chunk()]))
    assert terminal.kind == "completed"
    assert llm.plan_calls == 2


def test_protocol_planner_is_used_and_recorded():
    class Native(FakeLlm):
        def plan(self, messages, tools, **kwargs):
            self.plan_calls += 1
            return {"calls": [], "done": True, "reason": "enough", "protocol": "native", "finish_reason": "stop"}
    llm = Native(answer="依据现有记录分析[1]。")
    terminal, _ = run(llm, FakeRepositories([make_chunk()]))
    assert terminal.kind == "completed"
    assert llm.plan_calls == 1
    assert terminal.metadata["metrics"]["diagnostics"]["planning_protocol"] == "native"


def test_body_pages_are_read_until_last_segment_is_available_to_model():
    from agent_data.vault import VaultRecall, VaultSnippet
    item = make_vault_item()
    class PagedVault:
        def __init__(self): self.offsets = []
        def find(self, *args, **kwargs): return [item]
        def recall(self, scope, item_id, query, embedder, *, offset=0, limit=3, **kwargs):
            self.offsets.append(offset)
            snippets = (VaultSnippet(55 + offset, 77, "开头事实" if offset == 0 else "结尾关键结论", item.created_at),)
            return VaultRecall(item, snippets, next_offset=1 if offset == 0 else None,
                               complete=offset == 1, content_scope="partial" if offset == 0 else "full")
    class Inspecting(FakeLlm):
        def chat_stream(self, messages, **kwargs):
            if "conversation engine" in messages[0]["content"]:
                assert "结尾关键结论" in messages[0]["content"]
            yield from super().chat_stream(messages, **kwargs)
    repos = FakeRepositories()
    repos.vault = PagedVault()
    llm = Inspecting(intent=body_intent(), plans=[plan("find_item", {"query": "设计稿"})], answer="文章结尾给出了关键结论[F1]。")
    terminal, _ = run(llm, repos)
    assert terminal.kind == "completed"
    assert repos.vault.offsets == [0, 1]
    assert terminal.metadata["metrics"]["diagnostics"]["material_status"] == "sufficient"


def test_repeated_bad_arguments_do_not_masquerade_as_empty_search():
    llm = FakeLlm(plans=[plan("search_records", {"unsupported": True})] * 4)
    terminal, _ = run(llm, FakeRepositories())
    assert llm.plan_calls == 4
    assert terminal.kind == "completed"
    assert "工具" in terminal.metadata["answer_text"]
    assert "没有找到" not in terminal.metadata["answer_text"]


def test_zero_todos_is_an_answerable_result_not_missing_diary_material():
    class Todos:
        def list(self, *args, **kwargs): return []
    repos = FakeRepositories()
    repos.todos = Todos()
    llm = FakeLlm(plans=[plan("list_todos")], answer="当前没有待办事项。")
    terminal, _ = run(llm, repos, question="我有哪些待办？")
    assert terminal.metadata["answer_text"] == "当前没有待办事项。"
    assert terminal.metadata["outcome"] == "answer"


def test_body_context_limit_never_claims_full_analysis():
    item = make_vault_item()
    recall = make_recall(item)
    recall = replace(recall, snippets=(replace(recall.snippets[0], text="正文" * 40_000),))
    llm = FakeLlm(intent=body_intent(), plans=[plan("recall_item", {"vault_item_id": item.id})], answer="片段揭示了核心论点[F1]。")
    terminal, _ = run(llm, FakeRepositories(items=[item], recall=recall))
    assert terminal.metadata["outcome"] == "partial_answer"
    assert "不能代表全文" in terminal.metadata["answer_text"]


def test_record_page_from_middle_is_not_accepted_as_whole_record():
    class Records:
        def search(self, scope, filters=None, *, limit=20, record_id=None, offset=0):
            if record_id is None: return []
            return [make_chunk(1, text="第一段"), make_chunk(2, text="最后一段")][offset:offset + limit]
        def search_vector(self, *args, **kwargs): return []
    repos = FakeRepositories()
    repos.records = Records()
    class Inspect(FakeLlm):
        def chat_stream(self, messages, **kwargs):
            if "conversation engine" in messages[0]["content"]:
                assert "第一段" in messages[0]["content"]
            yield from super().chat_stream(messages, **kwargs)
    llm = Inspect(plans=[plan("read_record", {"record_id": 10, "offset": 1})], answer="分析了完整记录[1]。")
    terminal, _ = run(llm, repos)
    assert terminal.kind == "completed"
    assert terminal.metadata["tool_call_count"] == 2


def test_planner_service_error_does_not_retry_like_malformed_json():
    from mirror_core.errors import LlmUnavailableError
    class Unavailable(FakeLlm):
        def plan(self, messages, tools, **kwargs):
            self.plan_calls += 1
            raise LlmUnavailableError("synthetic unavailable")
    llm = Unavailable(answer="已有记录仍可分析[1]。")
    terminal, _ = run(llm, FakeRepositories([make_chunk()]))
    assert llm.plan_calls == 1
    assert terminal.kind == "completed"
    assert terminal.metadata["outcome"] == "partial_answer"


def test_initial_vector_query_failure_can_recover_through_keyword_tool():
    class Records:
        def search_vector(self, *args, **kwargs): raise RuntimeError("vector unavailable")
        def search(self, *args, **kwargs): return [make_chunk()]
    repos = FakeRepositories()
    repos.records = Records()
    llm = FakeLlm(plans=[plan("search_records", {"query": "项目"})])
    terminal, _ = run(llm, repos)
    assert terminal.kind == "completed"
    assert terminal.metadata["sources"][0].record_id == 10
    assert terminal.metadata["metrics"]["degraded_reasons"]


def test_ordered_body_read_replaces_earlier_excerpt_of_the_same_chunk():
    item = make_vault_item()
    full = "开头" * 2000 + "关键结论在文章最后，不得遗漏。"
    class Vault:
        def recall(self, scope, item_id, query, embedder, **kwargs):
            result = make_recall(item)
            snippet = replace(result.snippets[0], text=full[:500] if query else full)
            return replace(result, snippets=(snippet,), complete=not query,
                           content_scope="excerpt" if query else "full")
    class Inspect(FakeLlm):
        def chat_stream(self, messages, **kwargs):
            if "conversation engine" in messages[0]["content"]:
                assert "关键结论在文章最后，不得遗漏。" in messages[0]["content"]
            yield from super().chat_stream(messages, **kwargs)
    repos = FakeRepositories()
    repos.vault = Vault()
    llm = Inspect(intent=body_intent(), plans=[plan("recall_item", {"vault_item_id": item.id, "query": "结论"})])
    terminal, _ = run(llm, repos)
    assert terminal.kind == "completed"
    assert terminal.metadata["metrics"]["diagnostics"]["material_status"] == "sufficient"


def test_answer_transport_failure_preserves_visible_partial_status():
    from mirror_core.errors import LlmUnavailableError
    class Disconnect(FakeLlm):
        def answer_stream(self, messages, **kwargs):
            yield "content", "已经生成的分析正文。"
            raise LlmUnavailableError("synthetic disconnection")
    terminal, events = run(Disconnect(), FakeRepositories([make_chunk()]))
    assert any(event.kind == "delta" for event in events)
    assert terminal.kind == "failed"
    assert terminal.metadata["has_partial_answer"] is True
    assert terminal.metadata["stop_reason"] == "output_error"
    assert terminal.metadata["code"] == "OUTPUT_UNAVAILABLE"


def paged_diary(count=21, *, clock=None):
    """A scoped repository double: no vector hits, independently readable diary fragments."""
    class Records:
        def __init__(self):
            self.calls = []
            self.rows = [make_chunk(i + 1, text=f"授权日常第{i + 1}段") for i in range(count)]
        def search_vector(self, *args, **kwargs): return []
        def search(self, scope, filters=None, *, limit=20, record_id=None, offset=0):
            self.calls.append((filters, record_id, offset, limit))
            if clock and record_id is not None and offset == 0 and limit > 1:
                clock.advance(181)
            return self.rows[offset:offset + limit]
    repos = FakeRepositories()
    repos.records = Records()
    return repos


def test_vector_empty_then_keyword_lookup_and_full_read_recovers_tail_fact():
    repos = paged_diary(1)
    repos.records.rows = [make_chunk(text="前文" * 100 + "陈记牛肉面太咸，以后不去了")]
    class Inspect(FakeLlm):
        def chat_stream(self, messages, **kwargs):
            if "conversation engine" in messages[0]["content"]:
                assert "陈记牛肉面太咸，以后不去了" in messages[0]["content"]
            yield from super().chat_stream(messages, **kwargs)
    llm = Inspect(plans=[plan("search_records", {"query": "陈记牛肉面"}, done=False),
                         plan("read_record", {"record_id": 10})])
    terminal, events = run(llm, repos, question="我对陈记牛肉面评价如何？")
    assert terminal.kind == "completed"
    assert [e.metadata["code"] for e in events if e.kind == "tool_finished"] == ["OK", "OK"]
    assert terminal.metadata["metrics"]["diagnostics"]["material_status"] == "sufficient"


def test_record_21_fragment_read_continues_after_planner_done():
    repos = paged_diary()
    class Inspect(FakeLlm):
        def chat_stream(self, messages, **kwargs):
            if "conversation engine" in messages[0]["content"]:
                assert "授权日常第21段" in messages[0]["content"]
            yield from super().chat_stream(messages, **kwargs)
    terminal, _ = run(Inspect(plans=[plan("read_record", {"record_id": 10})]), repos)
    assert terminal.kind == "completed"
    assert terminal.metadata["tool_call_count"] == 2
    assert terminal.metadata["metrics"]["diagnostics"]["material_status"] == "sufficient"


def test_date_recap_without_planned_query_pages_all_21_fragments_with_zero_embedding():
    from tests.agent_v2.agent_fakes import FakeEmbedder
    from datetime import datetime, timezone
    repos = paged_diary()
    repos.records.rows = [replace(row, created_at=datetime(2026, 10, 19, 10, tzinfo=timezone.utc))
                          for row in repos.records.rows]
    llm = FakeLlm(intent={**body_intent(), "route": "structured", "file_query_mode": "none",
                         "time_expression": {"kind": "day", "offset": -1}},
                  answer="从本次记录摘录看，昨天有日常活动[1]。")
    embedder = FakeEmbedder()
    deps = replace(make_dependencies(llm, repos), embedding_factory=lambda **_: embedder)
    events = list(run_agent(make_request(question="昨天做了什么？"), deps))
    terminal, = [event for event in events if event.kind in {"completed", "failed"}]
    calls = [(f, offset) for f, record_id, offset, limit in repos.records.calls if record_id is None]
    assert embedder.calls == []
    assert any(offset == 20 for _, offset in calls)
    assert all(f.keyword is None and f.start_at.isoformat() == "2026-10-19T00:00:00+08:00"
               and f.end_at.isoformat() == "2026-10-20T00:00:00+08:00" for f, _ in calls)
    assert terminal.metadata["outcome"] == "partial_answer"
    assert "摘录" in terminal.metadata["answer_text"]


def test_search_list_pagination_does_not_accept_an_early_done_as_complete_coverage():
    repos = paged_diary()
    terminal, _ = run(FakeLlm(plans=[plan("search_records", {"days": 30})]), repos)
    assert any(offset == 20 for _, _, offset, _ in repos.records.calls)
    assert terminal.metadata["outcome"] == "partial_answer"
    assert "摘录" in terminal.metadata["answer_text"]


def test_record_read_stops_at_loop_budget_and_exposes_partial_coverage():
    from tests.agent_v2.agent_fakes import FakeClock
    clock = FakeClock()
    repos = paged_diary(clock=clock)
    llm = FakeLlm(plans=[plan("read_record", {"record_id": 10})])
    events = list(run_agent(make_request(), make_dependencies(llm, repos, clock=clock)))
    terminal, = [event for event in events if event.kind in {"completed", "failed"}]
    assert terminal.kind == "completed" and terminal.metadata["outcome"] == "partial_answer"
    assert terminal.metadata["tool_call_count"] == 1
    assert "预算" in terminal.metadata["answer_text"]


def test_search_pagination_stops_at_page_budget_and_reports_available_excerpts(monkeypatch):
    monkeypatch.setattr("agent_core.material.MAX_BODY_PAGES", 1)
    repos = paged_diary()
    terminal, _ = run(FakeLlm(plans=[plan("search_records", {"days": 30})]), repos)
    assert terminal.metadata["tool_call_count"] == 1
    assert terminal.metadata["outcome"] == "partial_answer"
    assert "部分" in terminal.metadata["answer_text"]


def test_search_loop_budget_keeps_already_available_excerpts_as_partial_answer():
    from tests.agent_v2.agent_fakes import FakeClock
    clock = FakeClock()
    repos = paged_diary()
    original = repos.records.search
    def search(*args, **kwargs):
        result = original(*args, **kwargs)
        clock.advance(181)
        return result
    repos.records.search = search
    llm = FakeLlm(plans=[plan("search_records", {"days": 30})])
    events = list(run_agent(make_request(), make_dependencies(llm, repos, clock=clock)))
    terminal, = [event for event in events if event.kind in {"completed", "failed"}]
    assert terminal.metadata["outcome"] == "partial_answer"
    assert terminal.metadata["tool_call_count"] == 1
    assert "预算" in terminal.metadata["answer_text"]


@pytest.mark.parametrize("args,moods", [
    ({"query": "陈记牛肉面"}, ("exhausted", "calm")),
    ({"query": "陈记牛肉面", "days": 30, "moods": ["calm"]}, ("calm",)),
    ({"query": "陈记牛肉面", "date": "2026-10-18"}, None),
    ({"query": "陈记牛肉面", "content_type": "work"}, None),
    ({"query": "陈记牛肉面", "moods": ["sad"]}, None),
])
def test_planner_cannot_drop_or_widen_hard_intent_filters_on_any_search_page(args, moods):
    repos = paged_diary()
    llm = FakeLlm(intent={**body_intent(), "route": "hybrid", "file_query_mode": "none",
                         "content_type": "health", "moods": ["exhausted", "calm"],
                         "time_expression": {"kind": "day", "offset": -1}},
                  plans=[plan("search_records", args)])
    terminal, events = run(llm, repos, question="昨天疲惫或平静的健康记录里，陈记牛肉面评价如何？")
    assert terminal.kind == "completed"
    if moods is None:
        assert not repos.records.calls
        assert any(e.metadata.get("code") == "INVALID_ARGS" for e in events if e.kind == "tool_finished")
    else:
        assert any(offset == 20 for _, _, offset, _ in repos.records.calls)
        for filters, _, _, _ in repos.records.calls:
            assert filters.start_at.isoformat() == "2026-10-19T00:00:00+08:00"
            assert filters.end_at.isoformat() == "2026-10-20T00:00:00+08:00"
            assert filters.content_type == "health" and filters.moods == moods


def test_equal_initial_evidence_and_body_page_still_count_as_partial_body_at_budget():
    from tests.agent_v2.agent_fakes import FakeClock
    clock = FakeClock()
    repos = paged_diary()
    repos.records.search_vector = lambda *args, **kwargs: repos.records.rows[:1]
    original = repos.records.search
    def search(*args, **kwargs):
        result = original(*args, **kwargs)
        clock.advance(181)
        return result
    repos.records.search = search
    llm = FakeLlm(plans=[plan("read_record", {"record_id": 10, "limit": 1})])
    events = list(run_agent(make_request(), make_dependencies(llm, repos, clock=clock)))
    terminal, = [event for event in events if event.kind in {"completed", "failed"}]
    assert terminal.metadata["tool_call_count"] == 1
    assert terminal.metadata["outcome"] == "partial_answer"
    assert "预算" in terminal.metadata["answer_text"]
