"""Decide how much of a diary a detail question needs."""
from datetime import timedelta
import re

from agent_core.material import MaterialDecision, _body_decision, _target_id


def diary_detail_material(state):
    reads = [item for item in state.observations if item.tool == "read_record"]
    searches = [item for item in state.observations if item.tool == "search_records" and item.success]
    candidates = diary_candidates(state)
    if len(candidates) > 1:
        return MaterialDecision("ambiguous", "找到了不止一篇相关日记。你记得大概是哪一天，或能补充一个细节吗？")
    window = state.intent.time_window
    has_date = window is not None and bool(window.start or window.end)
    observed_queries = [(item.data.get("requested_args") or {}).get("query")
                        for item in searches if isinstance(item.data, dict)]
    # A longer planner query can miss the other occurrence of the same name.
    if not candidates or not has_date:
        keyword = _literal_keyword(state.question) or _literal_keyword(state.standalone_question)
        if keyword and keyword not in observed_queries:
            return MaterialDecision("read", tool="search_records", args={"query": keyword})
    if not candidates:
        date_searched = None in observed_queries
        if not date_searched and has_date:
            args = {}
            if window.start:
                args["date_from"] = window.start.date().isoformat()
            if window.end:
                args["date_to"] = (window.end - timedelta(microseconds=1)).date().isoformat()
            return MaterialDecision("read", tool="search_records", args=args)
        if any(not item.success for item in state.observations) or state.degraded_reasons:
            return MaterialDecision("failed", "本轮有查询未完成，暂时无法核对这件事。")
        if has_date and date_searched:
            return MaterialDecision("empty", "这次查询没有在当前范围内找到匹配的已授权日记。")
        return MaterialDecision("missing", "本轮没有定位到相关日记。你记得大概的日期、名字或关键词吗？")
    target = candidates[0]
    selected = [item for item in reads if _target_id(item, "record_id") == target]
    if not selected:
        return MaterialDecision("read", tool="read_record", args={"record_id": target})
    decision = _body_decision(state, "read_record", "record_id", selected)
    return MaterialDecision("body_complete") if decision.status == "sufficient" else decision


def diary_candidates(state):
    literal = _records(entry for item in state.observations
                       if item.tool == "search_records" and item.success for entry in item.evidence)
    initial = _records(entry for entry in state.evidence if entry.origin != "read_record")
    opened = [record_id for item in state.observations if item.tool == "read_record" and item.success
              and (record_id := _target_id(item, "record_id"))]
    return literal or list(dict.fromkeys(initial + opened))


def _records(entries):
    return list(dict.fromkeys(entry.record_id for entry in entries if entry.kind == "diary" and entry.record_id))


def _literal_keyword(question):
    parts = re.split(
        r"为什么|为何|什么原因|怎么会|没有|没去|当时|上次|那次|最后|还是|"
        r"参加(?:过|了)?|去过|去了|买过|买了|那把|那台|记录|日记|的|[^\w\u3400-\u9fff]+",
        question[:220],
    )
    phrases = [part.strip("_") for part in parts]
    phrases = [part for part in phrases if 4 <= len(part) <= 14 and not part.isdecimal()]
    return max(phrases, key=len, default="")
