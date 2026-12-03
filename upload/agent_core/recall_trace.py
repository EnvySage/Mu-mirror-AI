"""Bounded metadata about one diary lookup. Never copy model/tool text here."""

from datetime import timedelta


def diary_trace(state):
    if state.action_kind != "read" or state.intent is None or state.intent.file_query_mode != "none":
        return None
    intent = state.intent
    window = intent.time_window
    reads = []
    for item in state.observations:
        if item.tool != "read_record":
            continue
        data = item.data if isinstance(item.data, dict) else {}
        args = data.get("requested_args", {})
        record_id = data.get("record_id") or args.get("record_id")
        if not isinstance(record_id, int) or record_id <= 0:
            continue
        chunks = [entry.chunk_id for entry in item.evidence if entry.chunk_id]
        status = ("failed" if not item.success else "empty" if not chunks
                  else "full" if data.get("complete") else "partial")
        reads.append(dict(record_id=record_id, chunk_ids=chunks[:20],
                          offset=data.get("offset", args.get("offset", 0)), status=status))
    search_hits = [entry for item in state.observations if item.tool == "search_records" for entry in item.evidence]
    return {
        "problem_type": intent.evidence_need or "diary",
        "date_from": window.start.date().isoformat() if window and window.start else "",
        "date_to": ((window.end - timedelta(microseconds=1)).date().isoformat() if window and window.end else ""),
        "candidate_record_ids": list(dict.fromkeys(
            entry.record_id for entry in (*state.evidence, *search_hits)
            if entry.kind == "diary" and entry.record_id and entry.origin != "read_record"))[:20],
        "reads": reads[:12],
        "coverage": ({"partial": "partial", "ambiguous": "ambiguous", "body_complete": "full",
                      "empty": "empty", "failed": "failed"}.get(state.material_status)
                     or ("full" if reads and len({row["record_id"] for row in reads}) == 1
                         and state.material_status == "sufficient" and reads[-1]["status"] == "full"
                         else "failed" if state.stop_reason == "read_error" else "unknown")),
        "cited_record_ids": list(dict.fromkeys(source.record_id for source in state.sources
                                               if getattr(source, "record_id", None)))[:20],
        "stop_reason": state.stop_reason or "done",
    }
