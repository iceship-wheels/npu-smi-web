"""诊断：解析器对当前表格的覆盖情况。

检查点：
1. 表格日期列是否覆盖了同步窗口（覆盖不足 = 未来几天的排期会凭空消失）。
2. 有哪些单元格写法解析不了（当前只计数不报明细，容易漏）。
3. 分组名是否还能按固定字符串匹配上。

用法：
    python tools/diagnose_a3_schedule.py --input A3环境预约.xlsx
"""

import argparse
import re
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, __file__.rsplit("\\", 1)[0].rsplit("/", 1)[0])

from parse_a3_schedule import (  # noqa: E402
    RULES_PATH,
    SERIAL_EPOCH,
    TZ,
    iter_group_rows,
    load_rules,
    matches_group,
    parse_segment,
    split_lines,
)


def serial_to_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        return SERIAL_EPOCH + timedelta(days=int(value))
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--window-days", type=int, default=8)
    parser.add_argument("--rules", default=str(RULES_PATH))
    args = parser.parse_args()

    import openpyxl

    rules = load_rules(args.rules)
    workbook = openpyxl.load_workbook(args.input, data_only=True)
    sheet = workbook.worksheets[0]
    rows = list(sheet.iter_rows(values_only=True))
    header = rows[0]

    date_columns = []
    odd_headers = []
    start_column = rules.get("columns", {}).get("date_column_start", 4)
    for column in range(start_column, sheet.max_column):
        day = serial_to_date(header[column])
        if day:
            date_columns.append((column, day))
        elif header[column] is not None:
            odd_headers.append((column, header[column]))

    window_start = datetime.now(TZ).replace(minute=0, second=0, microsecond=0)
    window_end = window_start + timedelta(days=args.window_days)

    print("=" * 70)
    print("1. 日期列覆盖")
    print("=" * 70)
    first_day, last_day = date_columns[0][1], date_columns[-1][1]
    print(f"  表格日期范围 : {first_day} ~ {last_day} (共 {len(date_columns)} 列)")
    print(f"  同步窗口     : {window_start.date()} ~ {window_end.date()}")
    covered_end = min(last_day + timedelta(days=1), window_end.date())
    uncovered = (window_end.date() - (last_day + timedelta(days=1))).days
    if uncovered > 0:
        print(f"  [警告] 表格只覆盖到 {last_day}，窗口还差 {uncovered} 天没有任何数据来源")
        print(f"         这 {uncovered} 天的排期会从看板上消失，需要表格补日期列")
    else:
        print("  [正常] 表格覆盖完整窗口")
    if odd_headers:
        print(f"  [注意] 第 5 列起存在非日期表头: {odd_headers}")

    print()
    print("=" * 70)
    print("2. 分组匹配")
    print("=" * 70)
    group_column = rules.get("columns", {}).get("group_column", 0)
    groups = [str(r[group_column]).strip() for r in rows[1:]
              if isinstance(r[group_column], str) and r[group_column].strip()]
    for name in groups:
        mark = "匹配" if matches_group(name, rules) else "跳过"
        print(f"  [{mark}] {name}")
    if not any(matches_group(g, rules) for g in groups):
        keywords = rules.get("group", {}).get("group_keywords", [])
        print(f"  [错误] 没有任何分组匹配规则关键词 {keywords!r}，解析结果会是空的")
        return 1

    print()
    print("=" * 70)
    print("3. 无法解析的单元格写法")
    print("=" * 70)
    total = 0
    unparsed = []
    for row_index, ip, row in iter_group_rows(rows, rules):
        for column, day in date_columns:
            cell = row[column] if column < len(row) else None
            if cell is None or str(cell).strip() == "":
                continue
            for segment in split_lines(cell):
                total += 1
                try:
                    if parse_segment(segment, day, rules) is None:
                        unparsed.append((ip, day, segment))
                except ValueError as error:
                    unparsed.append((ip, day, f"{segment}  ({error})"))
    print(f"  共 {total} 个片段，无法解析 {len(unparsed)} 个")
    for ip, day, segment in unparsed[:30]:
        print(f"    {ip} {day} {segment!r}")
    if len(unparsed) > 30:
        print(f"    ... 还有 {len(unparsed) - 30} 个")

    print()
    print("=" * 70)
    print("4. 时段与日期列的对应（抽样最后 3 天）")
    print("=" * 70)
    for column, day in date_columns[-3:]:
        hits = []
        for row_index, ip, row in iter_group_rows(rows, rules):
            cell = row[column] if column < len(row) else None
            if cell and str(cell).strip():
                hits.append(ip)
        print(f"  {day}: 有内容的机器 {len(hits)} 台 {hits}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
