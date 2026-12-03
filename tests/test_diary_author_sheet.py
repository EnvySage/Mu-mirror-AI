from eval.diary_author.blind_sheet import read_cases, read_results, render_sheet


def test_fixed_diary_author_cases_cover_the_main_flow():
    rows = read_cases()
    assert len(rows) == 11
    assert {r["type"] for r in rows} == {"整理", "日报", "词典", "对话", "权限"}
    assert all(row["must"] and row["reject"] for row in rows)


def test_blind_sheet_preserves_output_and_marks_missing_samples(tmp_path):
    path = tmp_path / "input.json"
    path.write_text('{"organize-turn": "保留四十分钟\\n然后说练顺了"}', encoding="utf-8")
    rows = read_cases()
    sheet, key = render_sheet(rows[:2], read_results(path, rows), {}, flip=lambda _: 1)
    assert key["organize-turn"] == {"A": "输入二", "B": "输入一"}
    assert "输入一" not in sheet
    assert "未采集" in sheet
    assert "    保留四十分钟\n    然后说练顺了" in sheet



def test_seed_only_targets_synthetic_accounts_and_keeps_private_record_private():
    import pytest
    from eval.diary_author.seed_sql import seed_sql

    rows = {case["id"]: case for case in read_cases()}
    with pytest.raises(ValueError):
        seed_sql(rows["report-mixed"], "existing_user")
    full = seed_sql(rows["report-mixed"], "diary_author_demo")
    assert "current_database() NOT IN" in full
    assert "'record_only', false, false, 'NONE'" in full
    assert full.count("INSERT INTO chunks") == 2
    old = seed_sql(rows["word-revision"], "diary_author_demo", through=1)
    assert "蓝色通勤自行车" not in old
    assert "蓝色长柄雨伞" in old
