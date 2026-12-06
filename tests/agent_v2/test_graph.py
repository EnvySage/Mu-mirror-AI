import json
from datetime import datetime, timezone
from uuid import UUID

import pytest

from agent_core.runner import canonical_tool_args, run_agent
from agent_data.history import HistoryMessage
from generated import common_pb2
from tests.agent_v2.agent_fakes import (
    FakeLlm,
    FakeRepositories,
    make_chunk,
    make_dependencies,
    make_recall,
    make_request,
    make_vault_item,
)


def _run(llm, repos, *, question="查一下我的记录", intent=None, run_id="run-1"):
    if intent is not None:
        llm.intent = intent
    return list(run_agent(make_request(run_id=run_id, question=question), make_dependencies(llm, repos)))


def _terminal(events):
    terminals = [event for event in events if event.kind in {"completed", "failed"}]
    assert len(terminals) == 1
    return terminals[0]


def _read_intent(**overrides):
    value = {
        "action_kind": "read",
        "route": "semantic",
        "standalone_question": "查一下我的记录",
        "content_type": None,
        "moods": [],
        "time_expression": {"kind": "none"},
        "file_query_mode": "none",
    }
    value.update(overrides)
    return value


def test_emotional_reply_receives_current_tarot_without_using_it_in_planning():
    card = "星星（正位）"

    class TarotReplyLlm(FakeLlm):
        def json_task(self, messages, **kwargs):
            assert all(card not in message["content"] for message in messages)
            return super().json_task(messages, **kwargs)

        def chat_stream(self, messages, **kwargs):
            assert card in messages[0]["content"]
            assert "先回应用户此刻的感受" in messages[0]["content"]
            return super().chat_stream(messages, **kwargs)

    question = "我今天心里挺难受的。"
    request = make_request(question=question)
    request.assistant_context.current_date = request.reference_date
    draw = request.assistant_context.divination
    draw.draw_id = "today-card"
    draw.draw_date = request.reference_date
    draw.entertainment_only = True
    draw.mention_mode = "casual"
    draw.cards.add(card_name="星星", orientation="upright", interpretation="给自己一点恢复的时间")
    llm = TarotReplyLlm(intent=_read_intent(action_kind="conversation", standalone_question=question),
                        answer="听起来你今天过得很不容易。")

    terminal = _terminal(list(run_agent(request, make_dependencies(llm, FakeRepositories()))))

    assert terminal.kind == "completed"
    assert terminal.metadata["tool_call_count"] == 0
    assert llm.answer_calls == 1


def test_done_true_with_calls_executes_the_final_batch_then_completes():
    llm = FakeLlm(plans=['{"calls":[{"tool":"search_records","args":{"query":"镜子"}}],"done":true}'])
    repos = FakeRepositories([make_chunk()])

    events = _run(llm, repos)

    terminal = _terminal(events)
    assert terminal.kind == "completed"
    assert terminal.metadata["stop_reason"] == "done"
    assert terminal.metadata["plan_rounds"] == 1
    assert terminal.metadata["tool_call_count"] == 1
    assert len(repos.records.search_calls) == 1
    assert terminal.metadata["sources"][0].record_id == 10


def test_empty_plan_stops_normally_and_preserves_no_material_fallback():
    llm = FakeLlm(plans=['{"calls":[],"done":false}'])
    repos = FakeRepositories()

    events = _run(llm, repos)

    terminal = _terminal(events)
    assert terminal.kind == "completed"
    assert terminal.metadata["stop_reason"] == "empty_calls"
    assert terminal.metadata["fallback"] is True
    assert terminal.metadata["tool_call_count"] == 0
    assert "已授权记录" in terminal.metadata["answer_text"]


def test_fourth_planning_round_executes_its_calls_but_never_starts_a_fifth():
    plans = [
        json.dumps({"calls": [{"tool": "search_records", "args": {"query": f"第{i}"}}], "done": False})
        for i in range(4)
    ]
    llm = FakeLlm(plans=plans)
    repos = FakeRepositories([make_chunk()])

    events = _run(llm, repos)

    terminal = _terminal(events)
    assert terminal.kind == "completed"
    assert terminal.metadata["stop_reason"] == "max_rounds"
    assert terminal.metadata["plan_rounds"] == 4
    assert terminal.metadata["tool_call_count"] == 4
    assert llm.plan_calls == 4


def test_duplicate_json_args_are_normalized_before_repeat_detection():
    plans = [
        '{"calls":[{"tool":"search_records","args":{"query":"镜子","limit":5}}],"done":false}',
        '{"calls":[{"tool":"search_records","args":{"limit":5,"query":"镜子"}}],"done":false}',
    ]
    llm = FakeLlm(plans=plans)
    repos = FakeRepositories([make_chunk()])

    terminal = _terminal(_run(llm, repos))

    assert terminal.kind == "completed"
    assert terminal.metadata["stop_reason"] == "duplicate_call"
    assert terminal.metadata["plan_rounds"] == 2
    assert terminal.metadata["tool_call_count"] == 1
    assert len(repos.records.search_calls) == 1
    assert canonical_tool_args({"nested": {"b": 2, "a": 1}}) == canonical_tool_args(
        {"nested": {"a": 1, "b": 2}}
    )


def test_malformed_or_missing_planner_final_keeps_initial_retrieval_evidence():
    llm = FakeLlm(plans=["{\"calls\":["] , answer="记录里有这条事实[1]。")
    repos = FakeRepositories([make_chunk()])

    terminal = _terminal(_run(llm, repos))

    assert terminal.kind == "completed"
    assert terminal.metadata["stop_reason"] == "empty_calls"
    assert llm.plan_calls == 2  # Invalid JSON is reported back for one bounded correction.
    assert terminal.metadata["sources"][0].record_id == 10
    assert terminal.metadata["answer_text"] == "记录里有这条事实[1]。"


def test_requested_file_body_gets_one_narrow_auto_backstop_read():
    item = make_vault_item()
    llm = FakeLlm(
        intent=_read_intent(route="hybrid", file_query_mode="body"),
        plans=[
            '{"calls":[{"tool":"find_item","args":{"query":"设计稿"}}],"done":false}',
            '{"calls":[],"done":true}',
        ],
        answer="设计稿说明了边界[F1]。",
    )
    repos = FakeRepositories(items=[item], recall=make_recall(item))

    events = _run(llm, repos, intent=llm.intent)

    terminal = _terminal(events)
    assert terminal.kind == "completed"
    assert terminal.metadata["stop_reason"] == "empty_calls"
    assert [call[1] for call in repos.vault.recall_calls] == [item.id]
    tool_events = [event for event in events if event.kind == "tool_finished"]
    assert len(tool_events) == 2
    assert tool_events[-1].metadata["auto_backstop"] is True
    assert terminal.metadata["vault_refs"][0].vault_item_id == item.id


def test_failed_file_lookup_does_not_run_the_auto_backstop():
    llm = FakeLlm(
        intent=_read_intent(route="hybrid", file_query_mode="body"),
        plans=['{"calls":[{"tool":"find_item","args":{"query":"设计稿"}}],"done":false}'],
    )
    repos = FakeRepositories(fail_find=True)

    events = _run(llm, repos, intent=llm.intent)

    terminal = _terminal(events)
    assert terminal.kind == "failed"
    assert terminal.metadata["stop_reason"] == "read_error"
    assert repos.vault.find_calls
    assert repos.vault.recall_calls == []


def test_two_invocations_on_one_compiled_graph_start_with_fresh_state():
    llm = FakeLlm(plans=['{"calls":[],"done":true}', '{"calls":[],"done":true}'])
    repos = FakeRepositories([make_chunk()])
    dependencies = make_dependencies(llm, repos)

    first = list(run_agent(make_request(run_id="run-first", question="first"), dependencies))
    second = list(run_agent(make_request(run_id="run-second", question="second"), dependencies))

    first_terminal = _terminal(first)
    second_terminal = _terminal(second)
    assert first_terminal.metadata["plan_rounds"] == second_terminal.metadata["plan_rounds"] == 1
    assert [event.metadata["route"] for event in first if event.kind == "meta"] == ["semantic"]
    assert [event.metadata["route"] for event in second if event.kind == "meta"] == ["semantic"]
    assert llm.plan_calls == 2


def test_prepare_action_emits_java_request_without_saving_or_answering_first():
    intent = {
        "action_kind": "prepare_action",
        "route": "structured",
        "standalone_question": "创建今天的工作记录",
        "content_type": "work",
        "moods": [],
        "time_expression": {"kind": "none"},
        "file_query_mode": "none",
        "prepare_tool": "prepare_record",
        "prepare_args": {"kind": "record.create", "rawContent": "今天改 bug 改到头晕。"},
    }
    tool = common_pb2.ToolSpec(
        name="prepare_record", description="准备待确认记录卡",
        args_schema="{kind:record.create,rawContent:string}", effect="PREPARE_WRITE",
    )
    llm = FakeLlm(intent=intent)
    repos = FakeRepositories([make_chunk()])

    events = list(run_agent(
        make_request(question="帮我写日记，今天改 bug 改到头晕", prepare_tools=[tool]),
        make_dependencies(llm, repos),
    ))

    proposals = [event for event in events if event.kind == "prepare_action"]
    terminal = _terminal(events)
    assert len(proposals) == 1
    assert proposals[0].metadata["tool"] == "prepare_record"
    assert json.loads(proposals[0].metadata["args_json"])["rawContent"] == "今天改 bug 改到头晕"
    assert terminal.kind == "completed"
    assert terminal.metadata["answer_text"] == ""
    assert terminal.metadata["outcome"] == "action_prepared"
    assert repos.records.search_calls == []
    assert not any(event.kind == "tool_finished" for event in events)


@pytest.mark.parametrize("followup", [False, True])
@pytest.mark.parametrize("model_prepared_card", [False, True])
def test_explicit_diary_request_prepares_card_with_original_paragraphs(followup, model_prepared_card):
    content = "中午逛了书店。\n\n下午终于把那本书读完了。"
    original_request = "帮我创建日记"
    tool = common_pb2.ToolSpec(
        name="prepare_record", description="准备待确认记录卡",
        args_schema="{kind:record.create,rawContent:string}", effect="PREPARE_WRITE",
    )
    repos = FakeRepositories()
    llm = FakeLlm(intent=_read_intent(action_kind="conversation", standalone_question=content))
    dependencies = make_dependencies(llm, repos)
    question = content if followup else f"帮我记录一下--{content}"
    request = make_request(question=question, prepare_tools=[tool])
    if followup:
        first_request = make_request(question=original_request, prepare_tools=[tool])
        first = _terminal(list(run_agent(first_request, dependencies)))
        assert first.metadata["outcome"] == "clarification"
        repos.history.messages = [
            HistoryMessage(
                request.user_message_id - 2 + i, UUID(request.user_id), UUID(request.session_id),
                role, text, False, datetime(2026, 10, 20, tzinfo=timezone.utc),
            )
            for i, (role, text) in enumerate((
                ("user", original_request), ("assistant", first.metadata["answer_text"]),
            ))
        ]
    if model_prepared_card:
        llm.intent = _read_intent(
            action_kind="prepare_action", standalone_question="创建日记", prepare_tool="prepare_record",
            prepare_args={"kind": "record.create", "rawContent": content.replace("\n\n", ""), "mode": "ONLY_SAVE"},
        )

    events = list(run_agent(request, dependencies))

    proposals = [event for event in events if event.kind == "prepare_action"]
    assert len(proposals) == 1
    assert proposals[0].metadata["tool"] == "prepare_record"
    assert json.loads(proposals[0].metadata["args_json"]) == {
        "kind": "record.create", "rawContent": content,
        "mode": "ONLY_SAVE" if model_prepared_card else "AI_ASSISTED",
    }
    terminal = _terminal(events)
    assert terminal.metadata["outcome"] == "action_prepared"
    assert not terminal.metadata.get("created_records")
    assert not any(event.kind == "tool_finished" for event in events)


def test_clarification_without_a_question_answers_from_the_current_context():
    question = "今天中午吃了个猪扒包好撑"
    answer = "猪扒包听着挺管饱的。要我帮你记成今天的记录，还是记一笔午饭？"
    llm = FakeLlm(intent=_read_intent(action_kind="clarification", standalone_question=question),
                  answer=answer)

    terminal = _terminal(list(run_agent(make_request(question=question), make_dependencies(llm, FakeRepositories()))))

    assert terminal.metadata["outcome"] == "clarification"
    assert terminal.metadata["answer_text"] == answer
    assert llm.answer_calls == 1


def test_clarification_without_a_question_falls_back_when_the_model_returns_nothing():
    class EmptyClarifyLlm(FakeLlm):
        def chat_stream(self, messages, **kwargs):
            def generate():
                try:
                    yield "finish", "stop"
                finally:
                    self.closed_streams += 1
            return generate()

    question = "今天中午吃了个猪扒包好撑"
    llm = EmptyClarifyLlm(intent=_read_intent(action_kind="clarification", standalone_question=question))

    terminal = _terminal(list(run_agent(make_request(question=question), make_dependencies(llm, FakeRepositories()))))

    assert terminal.metadata["outcome"] == "clarification"
    assert terminal.metadata["answer_text"]
    assert "我还差一点信息" not in terminal.metadata["answer_text"]
