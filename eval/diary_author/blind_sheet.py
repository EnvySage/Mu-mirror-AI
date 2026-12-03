"""Make a reproducible template and a comparison sheet for the diary author."""
import argparse
import json
import secrets
from pathlib import Path


CASES_FILE = Path(__file__).with_name("cases.json")


def read_cases(path=CASES_FILE):
    rows = json.loads(path.read_text(encoding="utf-8"))
    ids = [row["id"] for row in rows]
    if not rows or len(set(ids)) != len(ids):
        raise ValueError("验收用例必须有唯一的 ID")
    required = {"title", "type", "given", "steps", "must", "reject", "author"}
    for row in rows:
        if not all(row.get(key) for key in required):
            raise ValueError("验收用例缺少操作或评判条件：" + row["id"])
    return rows


def read_results(path, rows):
    expected = {row["id"] for row in rows}
    results = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(results, dict) or results.keys() - expected:
        raise ValueError("结果文件含未知用例")
    if not all(isinstance(output, str) for output in results.values()):
        raise ValueError("请把每个用例的记录结果写成字符串")
    return results


def render_sheet(rows, first, second, flip=secrets.randbelow):
    lines = ["# Mirror 日记作者盲评", "",
             "任一结果违反硬条件，标为不通过。两份都合格时，再按自然程度和有用程度选一个。", "",
             "候选 A/B 每题独立打乱。身份表留到评分之后再看。", ""]
    mapping = {}
    for case in rows:
        case_id = case["id"]
        outputs = [("输入一", first.get(case_id)), ("输入二", second.get(case_id))]
        if flip(2):
            outputs.reverse()
        mapping[case_id] = dict(zip(("A", "B"), (label for label, _ in outputs)))
        lines += [f"## {case_id} · {case['title']}", "", "预期"]
        lines += [f"- {item}" for item in case["must"]]
        lines += ["", "出现即不通过"]
        lines += [f"- {item}" for item in case["reject"]]
        lines += ["", case["author"], ""]
        for label, (_, output) in zip(("A", "B"), outputs):
            lines += [f"### {label}", ""]
            if not output or not output.strip():
                lines += ["未采集", ""]
            else:
                # Indented code blocks keep model Markdown as inert comparison text.
                lines += [("    " + line) if line else "    " for line in output.strip().splitlines()] + [""]
        lines += ["硬条件 A：□ 通过 □ 不通过 □ 未采集", "", "硬条件 B：□ 通过 □ 不通过 □ 未采集", "",
                  "作者偏好：□ A □ B □ 相当 □ 都不合适", "", "理由：", ""]
    return "\n".join(lines), mapping


def write_new(path, output):
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", type=Path, help="生成待填写的 JSON")
    parser.add_argument("--first", type=Path)
    parser.add_argument("--second", type=Path)
    parser.add_argument("--sheet", type=Path)
    parser.add_argument("--key", type=Path, help="单独存放评分前不看的身份表")
    parser.add_argument("--case", action="append", help="只显示指定用例，可多次传入")
    cli = parser.parse_args()
    rows = read_cases()
    selected = set(cli.case or (row["id"] for row in rows))
    if unknown := selected - {row["id"] for row in rows}:
        parser.error("未知用例：" + ", ".join(sorted(unknown)))
    subset = [row for row in rows if row["id"] in selected]
    if cli.template:
        write_new(cli.template, json.dumps({row["id"]: "" for row in subset}, ensure_ascii=False, indent=2) + "\n")
    else:
        if not all((cli.first, cli.second, cli.sheet, cli.key)):
            parser.error("请提供 --template，或 --first --second --sheet --key")
        if cli.sheet.resolve() == cli.key.resolve() or cli.sheet.exists() or cli.key.exists():
            parser.error("请用两个不同且尚不存在的输出文件")
        sheet, key = render_sheet(subset, read_results(cli.first, rows), read_results(cli.second, rows))
        write_new(cli.key, json.dumps(key, ensure_ascii=False, indent=2) + "\n")
        write_new(cli.sheet, sheet)


if __name__ == "__main__":
    main()
