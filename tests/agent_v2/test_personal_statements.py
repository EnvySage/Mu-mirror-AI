from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace as NS

from agent_core.personal_statements import personal_answer


def test_personal_statement_uses_requested_version_without_current_memory():
    requested = datetime(2026, 11, 1, tzinfo=timezone(timedelta(hours=8)))
    current = NS(term="小蓝", description="现在指自行车", aliases=())
    historical = NS(term="小蓝", description="当时指蓝色雨伞", aliases=())
    repo = NS(meanings_at=lambda scope, question, at: [historical],
              chat_statements_at=lambda *args: [])
    state = NS(question="小蓝是什么意思", prepared_context=NS(glossary_matched=[current]),
               intent=NS(time_window=NS(start=requested, end=requested + timedelta(days=1))))
    context = NS(reference_date=date(2026, 11, 28), repositories=NS(glossary=repo),
                 read_scope=object(), assistant_context=NS(memories=[NS(content="当前偏好")]))
    historic = personal_answer(state, context)
    assert "蓝色雨伞" in historic and "现在指" not in historic and "当前偏好" not in historic
    state.intent.time_window = None
    assert "自行车" in personal_answer(state, context)


def test_personal_statement_does_not_guess_when_alias_is_ambiguous():
    terms = [NS(term="自行车", description="交通工具", aliases=("小蓝",)),
             NS(term="蓝雨伞", description="旧雨伞", aliases=("小蓝",))]
    state = NS(question="小蓝是什么意思", prepared_context=NS(glossary_matched=terms),
               intent=NS(time_window=None))
    assert "多个已确认" in personal_answer(state, NS(reference_date=date(2026, 11, 28), assistant_context=None))
