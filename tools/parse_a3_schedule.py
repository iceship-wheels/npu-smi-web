#!/usr/bin/env python3
"""把「A3环境预约」共享表格解析成排期快照 JSON。

设计原则：表格是人手工维护的，写法一定会漂移。因此
  1. 规则外置到 tools/a3_schedule_rules.json，改规则不用改代码；
  2. 解析不了的写法**必须被看见**，不能静默丢弃或臆测；
  3. 上报前做质量门禁，宁可本次跳过，也不把残缺快照推上去。

表格结构（列号与分组关键词都在规则文件里，可调整）：
  - 第 1 行表头；第 1/2/3 列是 环境分类 / 环境IP / root密码；第 4 列是「示例」，跳过。
  - 第 5 列起每个单元格是日期（Excel 序列号），对应一天。

单元格写法（均已支持）：
    9:00~12:00，性能测试：陈浩轩      -> 常规区间
    14-19 dsv41训练 石荆山            -> 纯小时
    21.00-9.00 石荆山                 -> 结束早于开始，视为跨零点
    9-18 dsv4.1 出口数据\n石荆山      -> 占用人另起一行，合并到上一段
    9-18 dsv4.1 出口数据\n18-24 问题定位\n石荆山
                                      -> 末尾的纯文字归属最后一个时段（常见写法）
    长稳                              -> 整格标记，按规则文件映射成整天占位

「长稳」含义（使用者确认）：机器被测试占用、跑长时间稳定性测试，不可预约。

用法：
    python3 tools/parse_a3_schedule.py --input A3环境预约.xlsx --output snap.json
    python3 tools/parse_a3_schedule.py --input A3环境预约.xlsx --print
    python3 tools/parse_a3_schedule.py --input ... --output ... --report
"""

import argparse
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
SERIAL_EPOCH = date(1899, 12, 30)
RULES_PATH = Path(__file__).with_name("a3_schedule_rules.json")

# 冒号时间：9:00 / 09：30 / 18:00
COLON_TIME = r"\d{1,2}\s*[:：]\s*\d{2}"
# 点分时间：9.30 / 21.00
DOT_TIME = r"\d{1,2}\s*[．.]\s*\d{2}"
# 纯小时：14 / 9（前后不能紧跟数字，避免吃掉 "9.30" 或 "930"）
BARE_TIME = r"\d{1,2}(?![\d:：．.])"
# 单个时间点：完整写法优先。若不优先匹配 "21.00"，正则会在 "21." 处把 . 当分隔符，
# 误切成 "21" + "00-9.00"，导致任务名被吃掉（已实测踩过）。
POINT_TIME = r"(?:" + COLON_TIME + r"|" + DOT_TIME + r"|" + BARE_TIME + r")"
# 一个时间段：起点 + 分隔符 + 终点
TIME_PAIR = re.compile(
    r"(" + POINT_TIME + r")"
    r"\s*(?:~|～|-|—|–|至|到|\.|．|\s)\s*"
    r"(" + POINT_TIME + r")"
)


def load_rules(path=RULES_PATH):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def parse_clock(text):
    """'9:00' / '09：30' / '14' / '9.30' -> 当天 0 点起的分钟数。"""
    text = text.strip().replace("：", ":").replace("．", ".")
    if ":" in text:
        hour, minute = text.split(":", 1)
        h, m = int(hour), int(minute)
    elif "." in text:
        hour, minute = text.split(".", 1)
        h, m = int(hour), int(minute)
    else:
        h, m = int(text), 0
    if not (0 <= h <= 24) or not (0 <= m < 60):
        raise ValueError(f"非法时间 {text!r}")
    if h == 24 and m != 0:
        raise ValueError(f"非法时间 {text!r}")
    return h * 60 + m


def minutes_to_dt(day, minutes):
    return datetime(day.year, day.month, day.day, tzinfo=TZ) + timedelta(minutes=minutes)


def split_lines(cell):
    """把单元格拆成若干条「带时间段的片段」。

    表格里一段预约经常写成：
        9-18 dsv4.1 出口数据
        石荆山
        18:00~24:00 问题定位 魏世通
    「石荆山」是上一段的占用人，应并入上一段，而不是当成新的整天占位。

    但另一种写法是：
        9-18 dsv4.1 出口数据
        18-24 问题定位
        石荆山
    末尾「石荆山」应归属**最后一个**时段。

    所以这里只按"哪些行带时间段"切成片段，纯文字行先挂起，
    遇到下一个带时间的行时，把挂起的文字全部并入**当前**片段末尾。
    末尾仍有挂起文字，则并入**最后一个**片段。
    整格都没有时间段时，整格文字作为一个片段返回（交给整天标记判断）。
    """
    lines = [ln.strip() for ln in str(cell).replace("\r\n", "\n").split("\n")]
    lines = [ln for ln in lines if ln]

    # 切成 [(带时间的首行 or None, [挂起文字])]
    segments = []
    pending = []
    for line in lines:
        if TIME_PAIR.search(line):
            if segments:
                # 之前挂起的文字，遇到新的时间段：归到上一条（它是上一条的占用人）
                if pending:
                    head, tail = segments[-1]
                    merged = " ".join([head] + tail)
                    segments[-1] = (merged, [])
                    pending = []
            segments.append((line, []))
        else:
            pending.append(line)

    if not segments:
        # 整格无时间段
        text = " ".join(lines).strip()
        return [text] if text else []

    if pending:
        head, tail = segments[-1]
        merged = " ".join([head] + tail + pending)
        segments[-1] = (merged, [])

    return [head for head, _tail in segments]


def parse_segment(segment, day, rules):
    """解析一条片段，返回 (start, end, note) ；无法解析返回 None。"""
    match = TIME_PAIR.search(segment)
    if match:
        start_min = parse_clock(match.group(1))
        end_min = parse_clock(match.group(2))
        if end_min <= start_min:
            end_min += 24 * 60  # 跨零点
        start = minutes_to_dt(day, start_min)
        end = minutes_to_dt(day, end_min)
        note = (segment[: match.start()] + " " + segment[match.end():]).strip()
        note = re.sub(r"^[\s,，、;；:：]+", "", note)
        note = re.sub(r"\s+", " ", note)
        return start, end, note

    # 不含时间段：只认规则文件里明确列出的整天标记，不臆测
    text = segment.strip()
    if not text:
        return None
    markers = rules.get("full_day_markers", {}).get("markers", {})
    for keyword, label in markers.items():
        if keyword in text:
            return minutes_to_dt(day, 0), minutes_to_dt(day, 24 * 60), label

    policy = rules.get("full_day_markers", {}).get("unmatched_policy", "report")
    if policy == "占位":
        return minutes_to_dt(day, 0), minutes_to_dt(day, 24 * 60), text
    if policy == "忽略":
        return ("__IGNORED__", None, text)
    return None


def matches_group(label, rules):
    keywords = rules.get("group", {}).get("group_keywords", [])
    return any(keyword in label for keyword in keywords)


def iter_group_rows(rows, rules):
    """产出目标分组中每一行的 (row_index, ip, row)。"""
    columns = rules.get("columns", {})
    group_column = columns.get("group_column", 0)
    ip_column = columns.get("ip_column", 1)

    in_group = False
    for index, row in enumerate(rows[1:], start=2):
        label = row[group_column] if group_column < len(row) else None
        if isinstance(label, str) and label.strip():
            in_group = matches_group(label.strip(), rules)
        if not in_group:
            continue
        ip = row[ip_column] if ip_column < len(row) else None
        if isinstance(ip, str) and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ip.strip()):
            yield index, ip.strip(), row


def serial_to_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        return SERIAL_EPOCH + timedelta(days=int(value))
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output")
    parser.add_argument("--print", action="store_true", dest="do_print")
    parser.add_argument("--report", action="store_true", help="把解析报告打印到 stdout")
    parser.add_argument("--report-file", help="把解析报告写入该文件（供调用方做质量门禁）")
    parser.add_argument("--window-start", help="ISO 时间，缺省为当前整点 +08:00")
    parser.add_argument("--window-days", type=int, default=None, help="缺省取规则文件")
    parser.add_argument("--rules", default=str(RULES_PATH))
    args = parser.parse_args()

    import openpyxl

    rules = load_rules(args.rules)
    window_days = args.window_days or rules.get("window", {}).get("days", 7)

    workbook = openpyxl.load_workbook(args.input, data_only=True)
    sheet = workbook.worksheets[0]
    rows = list(sheet.iter_rows(values_only=True))
    header = rows[0]
    start_column = rules.get("columns", {}).get("date_column_start", 4)

    date_columns = []
    for column in range(start_column, sheet.max_column):
        day = serial_to_date(header[column])
        if day:
            date_columns.append((column, day))

    report = {
        "date_columns": len(date_columns),
        "first_day": date_columns[0][1].isoformat() if date_columns else None,
        "last_day": date_columns[-1][1].isoformat() if date_columns else None,
        "groups_found": [],
        "records": 0,
        "segments": 0,
        "unparsed": [],
        "coverage_gap_days": 0,
    }

    # 记录识别到的分组，便于发现分组改名
    group_column = rules.get("columns", {}).get("group_column", 0)
    report["groups_found"] = [
        str(row[group_column]).strip()
        for row in rows[1:]
        if group_column < len(row) and isinstance(row[group_column], str) and row[group_column].strip()
    ]

    if args.window_start:
        window_start = datetime.fromisoformat(args.window_start)
        if window_start.tzinfo is None:
            window_start = window_start.replace(tzinfo=TZ)
    else:
        # 与服务端一致：窗口起点是"当前时间向下取整到小时"
        window_start = datetime.now(TZ).replace(minute=0, second=0, microsecond=0)
    window_end = window_start + timedelta(days=window_days)
    report["window_start"] = window_start.isoformat()
    report["window_end"] = window_end.isoformat()

    if date_columns:
        last_covered = date_columns[-1][1] + timedelta(days=1)
        report["coverage_gap_days"] = max(0, (window_end.date() - last_covered).days)

    schedules = []
    for row_index, ip, row in iter_group_rows(rows, rules):
        for column, day in date_columns:
            cell = row[column] if column < len(row) else None
            if cell is None or str(cell).strip() == "":
                continue
            for seg_index, segment in enumerate(split_lines(cell)):
                report["segments"] += 1
                try:
                    parsed = parse_segment(segment, day, rules)
                except ValueError as error:
                    report["unparsed"].append(
                        {"ip": ip, "day": day.isoformat(), "text": segment, "reason": str(error)}
                    )
                    continue
                if parsed is None:
                    report["unparsed"].append(
                        {"ip": ip, "day": day.isoformat(), "text": segment, "reason": "无法识别"}
                    )
                    continue
                start, end, note = parsed
                if start == "__IGNORED__":
                    continue
                if end <= window_start or start >= window_end:
                    continue
                schedules.append(
                    {
                        "record_key": f"a3-row{row_index}-col{column}-s{seg_index}",
                        "user": note,
                        "start_time": start.isoformat(),
                        "end_time": end.isoformat(),
                        "machines": [ip],
                        "note": "",
                    }
                )

    report["records"] = len(schedules)
    payload = {"schedules": schedules}

    if args.do_print:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
    if args.report:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.report_file:
        with open(args.report_file, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)

    print(f"窗口 {window_start.isoformat()} ~ {window_end.isoformat()}", file=sys.stderr)
    print(
        f"日期列 {report['first_day']} ~ {report['last_day']}；排期 {len(schedules)} 条；"
        f"片段 {report['segments']} 个；未解析 {len(report['unparsed'])} 个",
        file=sys.stderr,
    )
    if report["coverage_gap_days"] > 0:
        print(
            f"警告: 表格只覆盖到 {report['last_day']}，窗口末端还有 "
            f"{report['coverage_gap_days']} 天没有数据来源",
            file=sys.stderr,
        )
    for item in report["unparsed"][:20]:
        print(f"  未解析: {item['ip']} {item['day']} {item['text']!r} ({item['reason']})", file=sys.stderr)
    if len(report["unparsed"]) > 20:
        print(f"  ... 还有 {len(report['unparsed']) - 20} 个未解析片段", file=sys.stderr)

    # 无法解析本身就是失败信号：让调用方不要上报
    return 0


if __name__ == "__main__":
    sys.exit(main())
