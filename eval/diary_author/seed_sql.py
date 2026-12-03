"""Print fixture SQL for a named disposable Mirror database and synthetic account."""
import argparse
import json
import re
from datetime import date

from .blind_sheet import read_cases


def literal(value):
    return "'" + value.replace("'", "''") + "'"


def seed_sql(case, username, through=None):
    if not re.fullmatch(r"diary_author_[a-z0-9_]{1,7}", username):
        raise ValueError("请注册 diary_author_ 开头的短测试账号")
    given = case["given"]
    if case["type"] == "整理":
        raise ValueError("整理类用例请从写作弹窗直接提交")
    if through is not None and not 1 <= through <= len(given):
        raise ValueError("--through 必须是有效的资料条数")
    user = literal(username)
    lines = [
        "BEGIN;",
        "SET LOCAL standard_conforming_strings = on;",
        f"""DO $fixture$
BEGIN
  IF current_database() NOT IN ('mirror_diary_manual', 'mirror_diary_browser') THEN
    RAISE EXCEPTION 'author fixtures require an isolated diary database';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM users WHERE username = {user}) THEN
    RAISE EXCEPTION 'create the synthetic author account first';
  END IF;
END
$fixture$;""",
    ]
    for entry in given[:through]:
        when = literal(date.fromisoformat(entry["date"]).isoformat() + "T12:00:00+08:00")
        text = entry["text"]
        if entry.get("extend_middle"):
            parts = [part.strip() for part in text.splitlines()]
            if len(parts) != 4:
                raise ValueError("扩展正文用例需要四行")
            text = chr(10).join(parts[:2] + [parts[2]] * 12 + parts[3:])
        raw = literal(text)
        if entry.get("author_visibility") == "仅保存":
            status, reviewed, authorization, memory = "record_only", "false", "false", "NONE"
        else:
            status, reviewed, authorization, memory = "done", "true", "true", "READY"

        insert = f"""INSERT INTO records(user_id, content, source, status, user_reviewed,
      ai_processing_authorized, memory_state, index_policy_version, created_at, updated_at)
    SELECT u.id, {raw}, 'user', '{status}', {reviewed}, {authorization}, '{memory}',
      1, {when}::timestamptz, {when}::timestamptz
    FROM users u WHERE u.username = {user}
      AND NOT EXISTS (
        SELECT 1 FROM records r WHERE r.user_id = u.id AND r.content = {raw}
          AND r.created_at = {when}::timestamptz AND r.deleted_at IS NULL
      )"""
        if authorization == "false":
            lines.append(insert + ";")
        else:
            title = literal(json.dumps({"title": text.splitlines()[0][:30], "contentType": "note"}, ensure_ascii=False))
            lines.append(f"""WITH inserted AS ({insert} RETURNING id, user_id)
INSERT INTO chunks (user_id, record_id, content, segment, classified_segment,
    metadata, ai_memory_approved, embedding_enabled, created_at)
SELECT user_id, id, {raw}, {raw}, {raw}, {title}::jsonb, true, false, {when}::timestamptz
FROM inserted;""")
    return chr(10).join([*lines, "COMMIT;", ""])


def main():
    cases = {row["id"]: row for row in read_cases()}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, choices=cases)
    parser.add_argument("--username", required=True)
    parser.add_argument("--through", type=int, help="先加入前几条资料，用于按顺序确认词义")
    args = parser.parse_args()
    try:
        print(seed_sql(cases[args.case], args.username, args.through), end="")
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
