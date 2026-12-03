"""Render current or historical user-confirmed statements without inferring missing facts."""

from datetime import timedelta
import re


def personal_answer(state, context):
    question = state.question
    glossary = tuple(state.prepared_context.glossary_matched) if state.prepared_context else ()
    memories = tuple(getattr(context.assistant_context, "memories", ()))
    window = state.intent.time_window
    current_day = context.reference_date
    historic = window and window.end and window.start and window.start.date() < current_day
    label = ""
    if historic:
        if window.end.date() != window.start.date() + timedelta(days=1):
            return "你想核对哪一天生效的称呼或偏好？一段时间里可能有不同版本。"
        at = window.end - timedelta(microseconds=1)
        label = f"截至 {at.date().isoformat()}，我能核对的已确认说明："
        repository = getattr(context.repositories, "glossary", None)
        terms = list(dict.fromkeys(re.findall(r"[a-zA-Z0-9]{2,}|[\u3400-\u9fff]{2,}", question.lower())))
        segments = list(dict.fromkeys(part[i:i+2] for part in terms if not part.isascii()
                                      for i in range(len(part) - 1)))[:24]
        kind = "preference" if any(text in question for text in ("偏好", "喜欢什么")) else None
        try:
            glossary = repository.meanings_at(context.read_scope, question, at)
            memories = repository.chat_statements_at(context.read_scope, at, terms + segments, kind)
        except Exception:
            return "这个日期的已确认版本暂时无法核对。"
    folded = question.casefold()
    glossary = [term for term in glossary
                if any(value and value.casefold() in folded for value in (term.term, *term.aliases))]
    for term in glossary:
        matches = {other.term for other in glossary if any(
            word and word.casefold() in folded
            and word.casefold() in {item.casefold() for item in (other.term, *other.aliases)}
            for word in (term.term, *term.aliases))}
        if len(matches) > 1:
            return "这个称呼对应多个已确认的词条。你是在问哪一个？"

    rows = [f"- **{term.term}**：{term.description}" for term in glossary]
    for memory in memories:
        if isinstance(memory, dict):
            content, source_date, event_date, expiry = (memory.get(key) for key in
                                                        ("content", "source_date", "event_date", "expires_at"))
        else:
            content, source_date, event_date, expiry = (
                getattr(memory, key, None) for key in ("content", "source_date", "event_date", "expires_at")
            )
        if not content:
            continue
        dates = [f"来源 {source_date}"] if source_date else []
        if event_date:
            dates.append(f"事件日期 {event_date}")
        if expiry:
            dates.append(f"有效至 {str(expiry)[:10]}")
        rows.append(f"- {content}" + (f"（{'，'.join(dates)}）" if dates else ""))
    if not rows:
        return "这个时期没有找到可核对的已确认说明。" if historic else "目前没有找到匹配的已确认称呼或偏好。"
    return "\n".join([label or "你确认过的说明：", *rows])
