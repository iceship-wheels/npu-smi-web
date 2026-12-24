#!/usr/bin/env python3
"""把「A3环境预约」共享表格解析成排期快照 JSON。

只处理「北京8机风冷环境」这一组（61.47.19.66/67/68/69/70/71/75/76）。

表格结构：
  - 第 1 行是表头；第 1/2/3 列是 环境分类 / 环境IP / root密码；第 4 列是「示例」，跳过。
  - 第 5 列起每个单元格日期（Excel 序列号）对应一天。
  - 一个单元格里可能挤了多条预约，用换行分隔。

单元格的自由格式形如：
    9:00~12:00，性能测试：陈浩轩
    14-19 dsv41训练 石荆山
    18:00~21:00 megamoe + elpb测试 罗泽纪
    9-18 dsv4.1 出口数据\n石荆山\n18:00~24:00 问题定位 魏世通
    9:00-21:00 GLM性能工具 姚XX
    21.00-9.00 石荆山

结束时间小于开始时间时视为跨零点（如 21:00-9:00 记为次日 9:00）。
导出时不拆分时段，按表格原义一条记录一条。

「长稳」规则（由使用者确认）：
    单元格整格只写「长稳」，表示该机器正在被测试占用、跑长时间稳定性测试，
    **不可预约**。连续多天写「长稳」即为跨多天的连续占用。
    解析时按当天 00:00-24:00 整天占位，user 标注为「长稳（被测试占用，不可预约）」，
    便于看板上一眼看出该机器不可约，而不是凭空编造一个具体时段。

其他整格标记（机房下电 / 封机）同样按整天占位处理。

用法：
    python3 tools/parse_a3_schedule.py --input A3环境预约.xlsx --output snap.json
    python3 tools/parse_a3_schedule.py --input A3环境预约.xlsx --print
"""

import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone

GROUP_NAME = "北京8机风冷环境"
TZ = timezone(timedelta(hours=8))

# 冒号时间：9:00 / 09：30 / 18:00
COLON_TIME = r"\d{1,2}\s*[:：]\s*\d{2}"
# 纯小时：14 / 9（前后不能紧跟数字，避免把 "9.30" 或 "930" 吃掉）
BARE_TIME = r"\d{1,2}(?![\d:：])"
# 单点时间："9:00" 或 "14"，分隔符可以是 ~ - — 至 到 . 或者空白
TIME_PAIR = re.compile(
    r"(" + COLON_TIME + r"|" + BARE_TIME + r")"
    r"\s*(?:~|～|-|—|–|至|到|\.|．|\s)\s*"
    r"(" + COLON_TIME + r"|" + BARE_TIME + r")"
)
# 只有开始时间、没有结束时间的情况本轮不猜测，直接跳过并报告。

SERIAL_EPOCH = date(1899, 12, 30)

# 整格只有文字、没有时间段时（如「长稳」「机房下电」），按整天占位处理。
# 这类是长期占用标记，不是写错；用整天区间表达比直接丢弃更接近实际。
FULL_DAY_MARKERS = ("长稳", "机房下电", "封机", "downtime")

# 整格标记 -> 展示文案。长稳表示机器被测试占用且不可预约。
FULL_DAY_LABELS = {
    "长稳": "长稳（被测试占用，不可预约）",
    "机房下电": "机房下电（不可用）",
    "封机": "封机（不可用）",
}


def parse_clock(text):
    """'9:00' / '09：30' / '14' -> 当天 0 点起的分钟数。"""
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
    """把单元格拆成若干条预约片段。

    表格里经常出现「时间段 + 任务名」写一行、占用人另起一行的情况，
    例如：
        9-18 dsv4.1 出口数据
        石荆山
        18:00~24:00 问题定位 魏世通

    因此遇到不含时间段的非空行，视为上一段时间的占用人续行。
    """
    lines = [ln.strip() for ln in str(cell).replace("\r\n", "\n").split("\n")]
    lines = [ln for ln in lines if ln]
    merged = []
    for line in lines:
        if TIME_PAIR.search(line) or not merged:
            merged.append(line)
        else:
            merged[-1] = merged[-1] + " " + line
    return merged


def parse_segment(segment, day):
    """解析一条预约片段，返回 (start, end, note) 或 None。"""
    match = TIME_PAIR.search(segment)
    if not match:
        # 不含时间的整格标记：按当天 00:00-24:00 整天占位
        text = segment.strip()
        if text and len(text) <= 20 and not re.search(r"\d", text):
            start = minutes_to_dt(day, 0)
            end = minutes_to_dt(day, 24 * 60)
            # 长稳等标记换成明确文案，避免看板上一格只有「长稳」看不出含义
            label = FULL_DAY_LABELS.get(text, text)
            return start, end, label
        return None
    start_text, end_text = match.group(1), match.group(2)
    start_min = parse_clock(start_text)
    end_min = parse_clock(end_text)
    if end_min <= start_min:
        end_min += 24 * 60  # 跨零点
    start = minutes_to_dt(day, start_min)
    end = minutes_to_dt(day, end_min)
    note = (segment[: match.start()] + " " + segment[match.end():]).strip()
    note = re.sub(r"^[\s,，、;；:：]+", "", note)
    note = re.sub(r"\s+", " ", note)
    return start, end, note


def iter_group_rows(rows):
    """产出北京8机风冷环境中每一行的 (row_index, ip, row)。"""
    in_group = False
    for index, row in enumerate(rows[1:], start=2):
        label = row[0]
        if isinstance(label, str) and label.strip():
            # 新的环境分类出现，判断是否为目标组
            in_group = GROUP_NAME in label
            if in_group:
                pass
        if not in_group:
            continue
        ip = row[1]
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
    parser.add_argument("--window-start", help="ISO 时间，缺省为今天 00:00+08:00")
    parser.add_argument("--window-days", type=int, default=7)
    args = parser.parse_args()

    import openpyxl

    workbook = openpyxl.load_workbook(args.input, data_only=True)
    sheet = workbook.worksheets[0]
    rows = list(sheet.iter_rows(values_only=True))

    header = rows[0]
    date_columns = []
    for column in range(4, sheet.max_column):
        day = serial_to_date(header[column])
        if day:
            date_columns.append((column, day))

    if args.window_start:
        window_start = datetime.fromisoformat(args.window_start)
        if window_start.tzinfo is None:
            window_start = window_start.replace(tzinfo=TZ)
    else:
        # 与服务端及 agent/schedule_sync.py 保持一致：窗口起点是"当前时间向下取整到小时"。
        # 这里不能用当天 00:00——那样会把已经过去的整点也放进来，导致窗口右端超出
        # 而让服务端以 INVALID_TIME_RANGE 拒绝整批快照。
        window_start = datetime.now(TZ).replace(minute=0, second=0, microsecond=0)
    window_end = window_start + timedelta(days=args.window_days)

    schedules = []
    unparsed = []
    for row_index, ip, row in iter_group_rows(rows):
        for column, day in date_columns:
            cell = row[column] if column < len(row) else None
            if cell is None or str(cell).strip() == "":
                continue
            # 一个单元格里可能挤了多条预约，因此 record_key 必须带格内序号，
            # 否则同格多条会产生重复 key 而被服务端整批拒绝。
            # 序号按"格内出现顺序"，只要表格不重新排列就保持稳定。
            for seg_index, segment in enumerate(split_lines(cell)):
                try:
                    parsed = parse_segment(segment, day)
                except ValueError as error:
                    unparsed.append((ip, day.isoformat(), segment, str(error)))
                    continue
                if parsed is None:
                    unparsed.append((ip, day.isoformat(), segment, "未找到时间段"))
                    continue
                start, end, note = parsed
                # 与同步窗口有交集的才发送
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

    payload = {"schedules": schedules}
    if args.do_print:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        print(f"已写入 {args.output}：{len(schedules)} 条排期", file=sys.stderr)

    print(f"窗口 {window_start.isoformat()} ~ {window_end.isoformat()}", file=sys.stderr)
    print(f"排期 {len(schedules)} 条；未解析 {len(unparsed)} 处", file=sys.stderr)
    for item in unparsed:
        print("  未解析:", item, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
