import json
from datetime import date
from types import SimpleNamespace

import pytest

from agent_core.types import IntentResult, PreparedContext, RuntimeContext, TimeExpression
from agent_data.glossary import GlossaryTerm
from agent_data.scope import ReadScope
from services import intent_service


class FakeLlm:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def json_task(self, messages, **kwargs):
        self.calls.append(messages)
        self.options = kwargs
        return json.dumps(self.response, ensure_ascii=False)


def _scope():
    from uuid import UUID
    return ReadScope(
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        session_id=UUID("10000000-0000-0000-0000-000000000001"),
        user_message_id=904,
    )


def _prepared(history=(), glossary=()):
    return PreparedContext(
        glossary_top30=tuple(glossary),
        glossary_matched=tuple(glossary),
        glossary_for_intent=tuple(glossary),
        matched_ids=(),
        history_plan=tuple(history),
        history_answer=tuple(history[-6:]),
    )


def _runtime(llm, **kwargs):
    llm = kwargs.pop("llm", llm)
    return RuntimeContext(
        user_id=_scope().user_id,
        session_id=_scope().session_id,
        run_id="run-1",
        user_message_id=904,
        reference_date=date(2026, 10, 20),
        timezone="Asia/Shanghai",
        read_scope=_scope(),
        llm=llm,
        llm_config=kwargs.pop("llm_config", None),
        **kwargs,
    )


def test_understand_rewrites_followup_with_context_history_once(monkeypatch):
    llm = FakeLlm({
        "action_kind": "read",
        "route": "hybrid",
        "standalone_question": "继续分析刚才讨论的方案",
        "content_type": None,
        "moods": [],
        "time_expression": {"kind": "none"},
        "file_query_mode": "none",
    })
    rendered = {}

    def render(name, **kwargs):
        rendered["name"] = name
        rendered.update(kwargs)
        return "agent intent prompt"

    monkeypatch.setattr(intent_service.loader, "render", render)
    previous = SimpleNamespace(role="assistant", content="之前讨论的方案是先做小范围验证")
    result = intent_service.understand("继续分析", _prepared([previous]), _runtime(llm))

    assert isinstance(result, IntentResult)
    assert result.standalone_question == "继续分析刚才讨论的方案"
    assert result.time_expression == TimeExpression(kind="none")
    assert llm.calls == [[{"role": "user", "content": "agent intent prompt"}]]
    assert llm.options == {"timeout": None, "max_retries": 0}
    assert rendered["name"] == "agent_intent"
    assert rendered["question"] == "继续分析"
    assert rendered["history"] == "assistant: 之前讨论的方案是先做小范围验证"


def test_understand_accepts_only_java_registered_prepare_tools(monkeypatch):
    llm = FakeLlm({
        "action_kind": "prepare_action",
        "route": "structured",
        "standalone_question": "记录今天改 bug 改到头晕",
        "content_type": "work",
        "moods": [],
        "time_expression": {"kind": "none"},
        "file_query_mode": "none",
        "prepare_tool": "prepare_record",
        "prepare_args": {"kind": "record.create", "rawContent": "今天改 bug 改到头晕。"},
    })
    rendered = {}
    monkeypatch.setattr(intent_service.loader, "render", lambda name, **kwargs: rendered.update(kwargs) or "prompt")
    runtime = _runtime(llm, prepare_tools=({
        "name": "prepare_record", "description": "待用户确认的记录卡",
        "args_schema": "{kind:record.create,rawContent:string}",
    },))

    result = intent_service.understand("帮我写日记，我今天改 bug 改到头晕", _prepared(), runtime)

    assert result.action_kind == "prepare_action"
    assert result.prepare_tool == "prepare_record"
    assert result.prepare_args == {"kind": "record.create", "rawContent": "我今天改 bug 改到头晕"}
    assert "prepare_record" in rendered["prepare_tools"]
    assert llm.options["max_tokens"] >= 4096


def test_understand_downgrades_unregistered_prepare_tools_to_clarification(monkeypatch):
    llm = FakeLlm({
        "action_kind": "prepare_action", "route": "structured", "standalone_question": "删除一条记录",
        "content_type": None, "moods": [], "time_expression": {"kind": "none"},
        "file_query_mode": "none", "prepare_tool": "delete_record",
        "prepare_args": {"recordId": 5},
    })
    monkeypatch.setattr(intent_service.loader, "render", lambda name, **kwargs: "prompt")

    result = intent_service.understand("删除这条记录", _prepared(), _runtime(llm))

    assert result.action_kind == "clarification"
    assert result.prepare_tool is None
    assert "unavailable_prepare_tool" in result.validation_issues


@pytest.mark.parametrize(("question", "reply", "has_tool", "expected"), [
    ("今天读完一本书。", "你想记录今天的什么内容？", True, "prepare_action"),
    ("先别记了，我想聊点别的。", "你想记录今天的什么内容？", True, "conversation"),
    ("今天读完一本书。", "那我们先聊聊别的。", True, "conversation"),
    ("今天读完一本书。", "你想记录今天的什么内容？", False, "conversation"),
])
def test_diary_followup_is_bound_to_an_active_request_and_registered_tool(question, reply, has_tool, expected):
    llm = FakeLlm({
        "action_kind": "conversation", "route": "hybrid", "standalone_question": question,
        "time_expression": {"kind": "none"}, "file_query_mode": "none",
    })
    prepared = _prepared([
        SimpleNamespace(role="user", content="帮我创建日记"),
        SimpleNamespace(role="assistant", content=reply),
    ])
    tools = ({"name": "prepare_record", "description": "待确认记录卡"},) if has_tool else ()

    result = intent_service.understand(question, prepared, _runtime(llm, prepare_tools=tools))

    assert result.action_kind == expected
    if expected == "prepare_action":
        assert result.prepare_args["rawContent"] == question
    else:
        assert result.prepare_args is None


def test_understand_normalizes_confirmed_glossary_alias_before_retrieval(monkeypatch):
    llm = FakeLlm({
        "action_kind": "read",
        "route": "hybrid",
        "standalone_question": "小章鱼项目最近有什么进展？",
        "content_type": None,
        "moods": [],
        "time_expression": {"kind": "none"},
        "file_query_mode": "none",
    })
    monkeypatch.setattr(intent_service.loader, "render", lambda name, **kwargs: "prompt")
    term = GlossaryTerm(
        id=1,
        user_id=_scope().user_id,
        term="章鱼计划",
        aliases=("小章鱼项目", "章鱼项目"),
        description="当前工作项目",
        query_hit_count=3,
        last_confirmed_at=None,
    )

    result = intent_service.understand(
        "小章鱼项目最近有什么进展？", _prepared(glossary=(term,)), _runtime(llm),
    )

    assert result.standalone_question == "章鱼计划最近有什么进展？"


def test_understand_does_not_resolve_alias_shared_by_confirmed_terms(monkeypatch):
    llm = FakeLlm({
        "action_kind": "read",
        "route": "hybrid",
        "standalone_question": "镜子最近有什么进展？",
        "content_type": None,
        "moods": [],
        "time_expression": {"kind": "none"},
        "file_query_mode": "none",
    })
    monkeypatch.setattr(intent_service.loader, "render", lambda name, **kwargs: "prompt")
    first = GlossaryTerm(1, _scope().user_id, "章鱼计划", ("镜子",), "", 1, None)
    second = GlossaryTerm(2, _scope().user_id, "个人项目", ("镜子",), "", 1, None)

    result = intent_service.understand(
        "镜子最近有什么进展？", _prepared(glossary=(first, second)), _runtime(llm),
    )

    assert result.standalone_question == "镜子最近有什么进展？"


def test_agent_intent_prompt_renders_question_with_history():
    from mirror_core.prompts_loader import loader

    agent_prompt = loader.render("agent_intent", question="当前问题", history="历史", glossary="词典")

    assert "graph_v2" in agent_prompt
    assert "当前问题" in agent_prompt
    assert "历史" in agent_prompt
    assert "词典" in agent_prompt


def test_understand_builds_existing_llm_client_from_runtime_config(monkeypatch):
    config = SimpleNamespace(
        provider="openai", api_key="request-key", base_url="https://api.test",
        model="test-model", protocol=1,
    )
    llm = FakeLlm({
        "action_kind": "conversation",
        "route": "hybrid",
        "standalone_question": "打个招呼",
        "content_type": None,
        "moods": [],
        "time_expression": {"kind": "none"},
        "file_query_mode": "none",
    })
    seen = {}

    def factory(**kwargs):
        seen.update(kwargs)
        return llm

    monkeypatch.setattr(intent_service.loader, "render", lambda name, **kwargs: "prompt")
    runtime = _runtime(None, llm_config=config)
    intent_service.understand("你好", _prepared(), runtime, llm_factory=factory)

    assert seen == {
        "provider": "openai", "api_key": "request-key", "base_url": "https://api.test",
        "model": "test-model", "protocol": 1, "timeout": None, "max_retries": 0,
    }
    assert len(llm.calls) == 1


def test_understand_normalizes_explicit_date_with_runtime_reference_and_timezone(monkeypatch):
    llm = FakeLlm({
        "action_kind": "read", "route": "hybrid", "standalone_question": "昨天发生了什么",
        "content_type": None, "moods": [],
        "time_expression": {"kind": "day", "offset": -1}, "file_query_mode": "none",
    })
    monkeypatch.setattr(intent_service.loader, "render", lambda name, **kwargs: "prompt")

    result = intent_service.understand("昨天发生了什么", _prepared(), _runtime(llm))

    assert result.time_window.start.isoformat() == "2026-10-19T00:00:00+08:00"
    assert result.time_window.end.isoformat() == "2026-10-20T00:00:00+08:00"


def test_understand_requests_clarification_for_month_without_year(monkeypatch):
    llm = FakeLlm({
        "action_kind": "read", "route": "structured", "standalone_question": "看8月",
        "content_type": None, "moods": [],
        "time_expression": {"kind": "month", "month": "08"}, "file_query_mode": "none",
    })
    monkeypatch.setattr(intent_service.loader, "render", lambda name, **kwargs: "prompt")

    result = intent_service.understand("看8月", _prepared(), _runtime(llm))

    assert result.action_kind == "clarification"
    assert "ambiguous_year" in result.validation_issues


def test_understand_validates_dirty_model_fields(monkeypatch):
    llm = FakeLlm({
        "action_kind": [],
        "route": [],
        "standalone_question": "",
        "content_type": ["note"],
        "moods": "happy",
        "time_expression": {"kind": "surprise", "days": "seven"},
        "file_query_mode": "upload",
    })
    monkeypatch.setattr(intent_service.loader, "render", lambda name, **kwargs: "prompt")

    result = intent_service.understand("原问题", _prepared(), _runtime(llm))

    assert result.action_kind == "clarification"
    assert result.route == "hybrid"
    assert result.standalone_question == "原问题"
    assert result.content_type is None
    assert result.moods == ()
    assert result.time_expression == TimeExpression(kind="none")
    assert result.file_query_mode == "none"
    assert result.validation_issues


def test_understand_rejects_time_fields_that_conflict_with_kind(monkeypatch):
    llm = FakeLlm({
        "action_kind": "read",
        "route": "structured",
        "standalone_question": "查询",
        "content_type": None,
        "moods": [],
        "time_expression": {"kind": "none", "date": "2026-10-20"},
        "file_query_mode": "none",
    })
    monkeypatch.setattr(intent_service.loader, "render", lambda name, **kwargs: "prompt")

    result = intent_service.understand("查询", _prepared(), _runtime(llm))

    assert result.action_kind == "clarification"
    assert result.time_expression == TimeExpression(kind="none")
    assert "invalid_time_expression" in result.validation_issues


def test_authorized_record_content_and_grant_take_deterministic_path():
    def forbidden_factory(**kwargs):
        raise AssertionError("authorized explicit create must not call the LLM")

    runtime = _runtime(
        llm=None,
        llm_config=None,
        command_grant="trusted-java-grant",
        authorized_record_content="原文内容",
        allowed_write_tools=("create_record",),
    )

    result = intent_service.understand("帮我保存", _prepared(), runtime, llm_factory=forbidden_factory)

    assert result.action_kind == "create_record"
    assert result.standalone_question == "帮我保存"
    assert result.time_expression == TimeExpression(kind="none")


def test_partial_or_malformed_write_authority_does_not_take_deterministic_path(monkeypatch):
    llm = FakeLlm({
        "action_kind": "create_record",
        "route": "structured",
        "standalone_question": "创建一条日记",
        "content_type": "note",
        "moods": [],
        "time_expression": {"kind": "none"},
        "file_query_mode": "none",
    })
    monkeypatch.setattr(intent_service.loader, "render", lambda name, **kwargs: "prompt")
    runtime = _runtime(
        llm,
        command_grant="trusted-java-grant",
        authorized_record_content="原文内容",
        allowed_write_tools="create_record",
    )

    result = intent_service.understand("帮我保存", _prepared(), runtime)

    assert result.action_kind == "clarification"
    assert "unauthorized_create_record" in result.validation_issues
    assert len(llm.calls) == 1


def test_model_create_suggestion_without_java_grant_is_downgraded(monkeypatch):
    llm = FakeLlm({
        "action_kind": "create_record",
        "route": "structured",
        "standalone_question": "创建一条日记",
        "content_type": "note",
        "moods": [],
        "time_expression": {"kind": "none"},
        "file_query_mode": "none",
    })
    monkeypatch.setattr(intent_service.loader, "render", lambda name, **kwargs: "prompt")

    result = intent_service.understand("帮我记下", _prepared(), _runtime(llm))

    assert result.action_kind == "clarification"
    assert result.file_query_mode == "none"
    assert "unauthorized_create_record" in result.validation_issues
    assert len(llm.calls) == 1


def test_understand_keeps_conversation_when_only_auxiliary_fields_are_dirty(monkeypatch):
    llm = FakeLlm({
        "action_kind": "conversation",
        "route": "hybrid",
        "standalone_question": "",
        "content_type": "life",
        "moods": "happy",
        "time_expression": {"kind": "none", "offset": 0},
        "file_query_mode": "upload",
    })
    monkeypatch.setattr(intent_service.loader, "render", lambda name, **kwargs: "prompt")

    result = intent_service.understand("今天中午吃了个猪扒包好撑", _prepared(), _runtime(llm))

    assert result.action_kind == "conversation"
    assert result.standalone_question == "今天中午吃了个猪扒包好撑"
    assert result.time_expression == TimeExpression(kind="none")


def test_understand_does_not_clarify_a_share_for_an_ambiguous_time_field(monkeypatch):
    llm = FakeLlm({
        "action_kind": "conversation",
        "route": "hybrid",
        "standalone_question": "今天中午吃了个猪扒包好撑",
        "content_type": None,
        "moods": [],
        "time_expression": {"kind": "month", "month": "08"},
        "file_query_mode": "none",
    })
    monkeypatch.setattr(intent_service.loader, "render", lambda name, **kwargs: "prompt")

    result = intent_service.understand("今天中午吃了个猪扒包好撑", _prepared(), _runtime(llm))

    assert result.action_kind == "conversation"
    assert result.time_window.start is None and result.time_window.end is None
