"""构造一份包含各种刁钻写法的测试表格，验证解析器的灵活性。

覆盖：
- 分组名带不同后缀
- 新增日期列（未来日期）
- 跨零点、纯小时、冒号时间混用
- 一段一行 / 占用人另起一行 / 末尾文字归属最后一段
- 未在规则里登记的整格文字（应报未解析，而不是臆测成整天）
- 同格多条
"""

import sys
from datetime import date, timedelta

import openpyxl

EPOCH = date(1899, 12, 30)


def serial(d):
    return (d - EPOCH).days


def build(path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"

    today = date(2026, 12, 24)
    days = [today + timedelta(days=i) for i in range(10)]
    header = ["环境分类", "环境IP", "root密码（请勿私自修改）", "示例"] + [serial(d) for d in days]
    ws.append(header)

    # 目标分组，名字带新后缀
    ws.append(["北京8机风冷环境（看板地址换成新的了）", "61.47.19.66", "x", 0] + [None] * len(days))

    # 各种写法，都填在第 0 天
    ws.cell(row=2, column=5, value="9:00~12:00，性能测试：陈浩轩")
    # 纯小时 + 跨零点
    ws.cell(row=2, column=6, value="21.00-9.00 石荆山")
    # 末尾文字归属最后一个时段（启用新逻辑后应能识别）
    ws.cell(row=2, column=7, value="9-18 dsv4.1 出口数据\n18-24 问题定位\n石荆山")
    # 同格多条
    ws.cell(row=2, column=8, value="0-9 Megamoe 验证\n10-16 用例测试\n21-24 路径验证")
    # 已知整格标记
    ws.cell(row=2, column=9, value="长稳")
    # 未登记的整格文字：应报未解析
    ws.cell(row=2, column=10, value="待定")
    # 含数字但不是时间段的怪写法：应报未解析
    ws.cell(row=2, column=11, value="约 3 卡 待确认")

    ws.append(["苏州蓝区A3集群", "199.17.2.1", "x", 0] + [None] * len(days))
    ws.cell(row=3, column=5, value="9:00~12:00 苏区测试 不应出现")

    ws.append([None, "61.47.19.67", "x", 0] + [None] * len(days))
    ws.cell(row=4, column=6, value="维护")

    wb.save(path)
    print(f"已生成 {path}")


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else "test_a3.xlsx")
