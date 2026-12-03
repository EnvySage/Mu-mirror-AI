from datetime import date
from types import SimpleNamespace
from uuid import uuid4

from agent_core.types import RuntimeContext, ToolCall
from agent_data.scope import ReadScope
from agent_tools.command_client import CommandClient
from agent_tools.read_tools import execute_read_tool


def test_discipline_tool_reads_one_day_using_the_run_grant():
    calls = []

    def request(method, url, headers, body, timeout):
        calls.append((method, url, headers, body))
        return 200, (b'{"date":"2026-12-01","today":"2026-12-02","editable":false,'
                     b'"completed":0,"total":1,"items":[{"title":"Piano","completed":false}]}')

    user, session, run = [uuid4() for _ in range(3)]
    runtime = RuntimeContext(user_id=user, session_id=session, run_id=run, user_message_id=1,
                             reference_date=date(2026, 12, 2), timezone="Asia/Shanghai",
                             read_scope=ReadScope(user_id=user, session_id=session, user_message_id=1),
                             repositories=SimpleNamespace(), discipline_read_grant="read-grant",
                             command_client=CommandClient("http://127.0.0.1:9050", request=request))
    result = execute_read_tool(ToolCall("single", "get_discipline_day", {"date": "2026-12-01"}), runtime)
    assert result.success and result.has_material
    assert result.data["completed"] == 0 and result.data["total"] == 1
    assert not result.evidence
    assert calls == [("GET", "http://127.0.0.1:9050/api/internal/agent/commands/discipline-day/2026-12-01?runId=" + str(run),
                      {"X-Mirror-Command-Grant": "read-grant"}, None)]
    assert not execute_read_tool(ToolCall("bad", "get_discipline_day", {"date": "today", "days": 2}), runtime).success
    assert len(calls) == 1
