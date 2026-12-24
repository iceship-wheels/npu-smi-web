# 机器使用排期：Agent、API 与网页使用文档

## 1. 这条链路如何工作

```text
共享表格
   │  Agent 每小时读取并解析自由格式内容
   ▼
标准化排期数组（姓名原文、整小时起止时间、明确 IP）
   │  agent/schedule_sync.py 或 Agent 自行发 HTTP
   ▼
POST /api/v1/schedules/sync（当前至未来一周的完整快照）
   │  服务端原子替换、记录版本并写入 data/schedules.json
   ▼
GET /api/v1/schedules
   │  页面每分钟自动刷新，也可点击“刷新排期”
   ▼
网页只读展示今天和明天的排期
```

用户不需要调用 API，也不能在网页上编辑排期。网页的排期来源只有共享表格快照。

**一致性时间边界**：Agent 每小时扫描一次，网页每分钟刷新一次，因此表格修改通常在下一次扫描后显示，最坏可能出现约一小时同步延迟。页面右上角显示最近一次表格扫描时间；超过 90 分钟没有新扫描时会提示“可能滞后”。

> 本功能按内网互信设计，没有登录、鉴权、签名或 HTTPS。不要直接暴露到不可信网络。

---

## 2. 网页使用

打开面板首页，顶部即“机器使用排期”。

- 默认时间范围是**服务器排期时区中今天 00:00 起 48 小时**，也就是今天和明天。
- 若配置了存在夏令时的时区，默认结束时间按“第三个本地日 00:00”计算，因此个别日期可能为 47 或 49 个自然小时，以保证今天和明天都完整显示。
- 显示与窗口有时间交集的记录；API 保留原始起止时间，网页按下方规则生成便于核对的时段视图。
- 按开始时间排序，再按日期分组。
- “进行中”使用暖黄色调，“已结束”使用弱化文本；二者仅用于帮助阅读，不改变表格数据。进行中的时段被关联时仍保留暖色状态条和标记，与浅青色关联高亮区分。
- 一次占用多台机器时，所有 IP 逐一项显示。
- 页面每 60 秒自动刷新；隐藏浏览器标签页时暂停刷新，恢复可见后立即刷新。
- 内容较少时，排期区域按自然高度展示，不显示调整滑柄，也不保留多余空白。
- 内容超过默认 360px 高度时，表格在独立区域内部滚动，并显示底部高度滑柄；拖动滑柄或使用方向键可调整高度，双击滑柄恢复默认高度。手机端因纵向排列较高，也可能出现内部滚动和滑柄。
- 读取失败时保留上次成功内容并显示错误，不会把旧数据伪装成最新数据。
- 没有排期与“尚未收到任何同步”使用不同提示，便于发现 Agent 未运行的问题。
- 点击**任意时段**（包括未开始、进行中或已结束）：时段和直接关联机器卡片统一使用浅色高亮。
- 点击**机器卡片**：当前显示窗口内所有关联时段以浅色高亮，这些时段涉及的其他机器也会浅高亮；只有被点击机器的边框稍粗，背景仍与其他关联项一致。
- 再次点击已选中的预约或机器可取消；也可以按 `Esc` 取消。键盘聚焦后按 `Enter` 或空格同样可选中。
- 自动刷新后保留联动状态；如果所选时段不再存在，则自动取消时段侧选中，时段结束本身不会取消选中。
- 关联按排期 `machines` 中的 IP 与机器配置 `host` 地址匹配；机器名称本身为 IP 时也支持匹配。因此表格 IP 必须与机器配置地址一致，才能正确联动。
- 点击公告、复制 PID 等卡片内部操作不会触发排期联动。

### 时段展示规则

网页只在**同一占用人 `user`** 内拆分和合并，不会把不同人的预约合并成一行。以张三的两条原始预约为例：

| 原始预约 | 机器 | 时间 |
| --- | --- | --- |
| A | 机器 1 | 16:00–18:00 |
| B | 机器 2 | 16:00–19:00 |

网页显示为：

| 时段 | 占用人 | 机器 |
| --- | --- | --- |
| 16:00–18:00 | 张三 | 机器 1、机器 2 |
| 18:00–19:00 | 张三 | 机器 2 |

具体规则：

1. 以同一占用人所有预约的开始、结束时间为边界，拆分原子时段。
2. 每个时段合并覆盖它的所有机器 IP，并去重。
3. 同一时段的非空备注去重后用中文分号连接，不会静默丢弃备注。
4. 相邻时段如果机器集合和备注完全一致，会再次合并，避免重复预约同一机器造成无意义拆分。
5. 点击机器 2 时，上例两个时段都会高亮；点击机器 1 时只高亮 `16:00–18:00`。

该分组只是浏览器展示层处理，**不修改同步 API、原始预约记录或持久化数据**。Agent 仍按表格原义发送记录，无需自行拆分时段。

默认排期时区为 `Asia/Shanghai`。可在 `config.json` 中设置：

```json
{
  "schedule_timezone": "Asia/Shanghai",
  "hosts": []
}
```

---

## 3. Agent 每小时要做什么

1. 读取共享表格。
2. 将姓名/工号等内容保留为 `user` 原文，不要求唯一。
3. 将起止时间解析到整小时，并明确时区。
4. 将本次占用的所有 IP 放入 `machines`；不能只写机器数量而省略 IP。
5. 给每条记录一个稳定的 `record_key`。
6. 发送**当前至未来一周窗口内的完整快照**，不是只发新增或修改记录。
7. 检查 HTTP 状态与响应中的 `success`。

### 快照范围

同步窗口使用半开区间 `[window_start, window_end)`：

- `window_start` 通常为当前时间向下取整到小时。
- `window_end` 通常为 `window_start + 7天`，最长不能超过 7 天。
- 发送所有与窗口有交集的排期。
- 正在进行的排期允许 `start_time < window_start`，但 `end_time` 必须晚于 `window_start` 且不能晚于 `window_end`。
- `schedules: []` 是合法快照，表示删除窗口内所有旧排期。
- 窗口外历史记录不受影响。

### `record_key` 的要求

`record_key` 用来识别同一条表格记录，必须在多次扫描间保持稳定。推荐使用“工作表 ID + 行 ID”，例如 `sheet1-row-12`。

不要把姓名、时间和 IP 的内容哈希当作稳定 key：修改其中任意字段都会被当成另一条记录。若表格行可能被删除或插入，优先使用表格系统提供的行 ID，而不是当前行号。

---

## 4. 使用随附的 Agent 同步脚本

Agent 将解析结果保存为 JSON 数组，格式见 `agent/schedules.example.json`。然后运行：

```bash
python3 agent/schedule_sync.py \
  --url http://<面板地址>:8000 \
  --input /path/to/current-schedules.json
```

脚本只使用 Python 标准库，会自动生成：

- 唯一的 `sync_id`；
- 带 `+08:00` 时区的 `scanned_at`；
- 当前整点至未来 7 天的同步窗口。

网络错误或 HTTP 5xx 默认最多尝试 3 次，重试沿用同一个 `sync_id`。HTTP 4xx 表示请求本身或快照顺序有问题，不自动重试。

其他参数：

```text
--offset-hours 8   本地时区偏移，默认 +8
--timeout 15       单次请求超时秒数
--retries 3        最大尝试次数
```

可将“解析表格并生成 JSON，再执行脚本”组合为 Agent 的每小时任务。例如 cron 中调用你们自己的解析入口：

```cron
0 * * * * cd /path/to/npu-smi-web && /usr/bin/python3 /path/to/your-sheet-parser.py --output /tmp/current-schedules.json && /usr/bin/python3 agent/schedule_sync.py --url http://127.0.0.1:8000 --input /tmp/current-schedules.json >> /tmp/schedule-sync.log 2>&1
```

`agent/schedules.example.json` 只是字段示例，日期为固定示例值，正式运行时必须由 Agent 重新生成。

---

## 5. 同步 API

### `POST /api/v1/schedules/sync`

请求头：

```http
Content-Type: application/json; charset=utf-8
```

请求示例：

```json
{
  "sync_id": "01HF8Y6Q7N4Q4E7Q8D4J0E3W4A",
  "scanned_at": "2026-12-24T16:00:00+08:00",
  "window_start": "2026-12-24T16:00:00+08:00",
  "window_end": "2026-12-31T16:00:00+08:00",
  "schedules": [
    {
      "record_key": "sheet1-row-12",
      "user": "张三/A12345",
      "start_time": "2026-12-24T18:00:00+08:00",
      "end_time": "2026-12-24T22:00:00+08:00",
      "machines": ["61.47.19.71", "61.47.19.72"],
      "note": "训练任务"
    }
  ]
}
```

字段约束：

| 字段 | 约束 |
| --- | --- |
| `sync_id` | 必填，1～128 字符；每次新扫描使用新值，同次请求重试必须复用 |
| `scanned_at` | 必填，带时区的 ISO 8601 时间，表示实际扫描时刻；允许比服务器时间快最多 5 分钟 |
| `window_start` / `window_end` | 必填，带时区且精确到整小时；窗口最长 7 天 |
| `schedules` | 必填数组，最多 5000 条，允许空数组 |
| `record_key` | 必填，1～200 字符；同一快照内不能重复 |
| `user` | 必填，1～200 字符，保留用户原文 |
| `start_time` / `end_time` | 必填，带时区且精确到整小时；结束必须晚于开始 |
| `machines` | 必填，1～100 个不重复的 IPv4/IPv6 地址 |
| `note` | 可选，最长 2000 字符；缺省为空字符串 |

成功响应：

```json
{
  "success": true,
  "sync_id": "01HF8Y6Q7N4Q4E7Q8D4J0E3W4A",
  "version": 128,
  "received_at": "2026-12-24T08:00:03.000Z",
  "schedule_count": 1,
  "changes": {
    "created": 1,
    "updated": 0,
    "deleted": 0
  }
}
```

服务端输出时间统一规范化为 UTC ISO 8601（`Z` 后缀），网页会转换为浏览器本地时间显示。

### 一致性与重试规则

- **原子替换**：一批记录全部校验通过后才写入；任何一条非法，整批不生效。
- **修改**：相同 `record_key` 的内容发生变化，计为 `updated`，网页记录 ID 保持不变。
- **删除**：旧记录与同步窗口有交集，但本次快照没有该 `record_key`，计为 `deleted`。
- **幂等**：相同 `sync_id` 和相同请求内容直接返回首次响应，不重复修改数据。
- **批次冲突**：相同 `sync_id` 携带不同内容返回 `409 SYNC_ID_CONFLICT`。
- **乱序保护**：`scanned_at` 早于最近成功快照时返回 `409 STALE_SNAPSHOT`，旧数据不会覆盖新数据。
- **未来时钟保护**：`scanned_at` 比服务器时间快 5 分钟以上时返回 400，避免异常客户端时钟永久阻塞后续同步。
- **冲突展示**：同一 IP 的时间重叠不会导致同步失败，当前版本不代替团队协调占用冲突。
- 服务端保留最近 1000 个同步批次的幂等回执。

`curl` 示例：

```bash
curl -sS 'http://127.0.0.1:8000/api/v1/schedules/sync' \
  -H 'Content-Type: application/json; charset=utf-8' \
  --data-binary @snapshot.json
```

这里的 `snapshot.json` 是包含 `sync_id`、`scanned_at`、窗口和 `schedules` 的完整请求体。

---

## 6. 网页查询 API

### `GET /api/v1/schedules`

无参数：

```bash
curl -sS 'http://127.0.0.1:8000/api/v1/schedules'
```

默认查询今天和明天两个完整本地日。支持以下可选参数：

| 参数 | 说明 |
| --- | --- |
| `start` | 查询起点，带时区的 ISO 8601 时间；缺省为今天 00:00 |
| `end` | 查询终点；显式传 `start` 时缺省为 `start + 48小时`，完全默认查询时按两个本地日历日计算 |
| `machine` | 按一个 IPv4/IPv6 地址精确过滤 |
| `user` | 按用户原文精确过滤 |

查询窗口最长 7 天。筛选示例：

```bash
curl -sS 'http://127.0.0.1:8000/api/v1/schedules?machine=61.47.19.71'
```

响应示例：

```json
{
  "success": true,
  "version": 128,
  "server_time": "2026-12-24T08:21:00.000Z",
  "window": {
    "start": "2026-12-23T16:00:00.000Z",
    "end": "2026-12-25T16:00:00.000Z"
  },
  "last_scanned_at": "2026-12-24T08:00:00.000Z",
  "last_synced_at": "2026-12-24T08:00:03.000Z",
  "schedules": [
    {
      "id": "4f01a628-9a3d-4e62-b50f-d228f502067e",
      "user": "张三/A12345",
      "start_time": "2026-12-24T10:00:00.000Z",
      "end_time": "2026-12-24T14:00:00.000Z",
      "machines": ["61.47.19.71", "61.47.19.72"],
      "note": "训练任务"
    }
  ]
}
```

---

## 7. 错误处理

错误响应统一为：

```json
{
  "success": false,
  "error": {
    "code": "INVALID_TIME_RANGE",
    "message": "end_time 必须晚于 start_time",
    "details": {
      "record_key": "sheet1-row-12"
    }
  }
}
```

| HTTP | 错误码 | 含义 |
| --- | --- | --- |
| 400 | `INVALID_JSON` | 请求体不是合法 JSON |
| 400 | `INVALID_FIELD` | 字段缺失、类型错误、超长或 key 重复 |
| 400 | `INVALID_TIME_RANGE` | 时间格式、整小时、先后顺序或窗口范围错误 |
| 400 | `INVALID_IP_ADDRESS` | IP 格式错误 |
| 400 | `SYNC_WINDOW_TOO_LARGE` | 同步窗口超过 7 天 |
| 400 | `QUERY_WINDOW_TOO_LARGE` | 查询窗口超过 7 天 |
| 409 | `STALE_SNAPSHOT` | 旧扫描快照晚于新快照到达，已拒绝 |
| 409 | `SYNC_ID_CONFLICT` | 同一个批次 ID 对应不同内容 |
| 413 | `PAYLOAD_TOO_LARGE` | JSON 请求体超过 2MB |
| 500 | `INTERNAL_ERROR` | 服务端内部错误 |

Agent 遇到 4xx 应先修复输入或任务顺序，不要持续重试；遇到网络错误或 5xx 可使用原请求体重试。

---

## 8. 持久化与运维

- 数据文件：`data/schedules.json`。
- 写入方式：先写临时文件，再原子重命名；进程重启后恢复排期、版本和同步回执。
- 与旧 `queue.json` 完全独立，不影响原排队接口。
- Docker 部署必须继续挂载 `/app/data`，例如 `-v /var/lib/npu-smi-web:/app/data`。
- 备份时连同 `schedules.json` 一起备份。
- 不要手工编辑运行中的 JSON 文件；如需变更，通过下一次完整快照同步完成。
- 当前存储面向单个 Node.js 进程，不要让多个服务实例共享并并发写入同一个文件。

部署代码更新后，需要按项目 README 重建并重启面板容器；仅修改共享表格不需要重启。

---

## 9. 本地验证

```bash
npm run test:api
python -m pip install playwright
python -m playwright install chromium
npm run test:browser
```

测试只启动合成主机和临时数据目录，不读取生产 `config.json`，也不访问生产面板。浏览器测试覆盖桌面/手机排期、刷新失败保留旧内容和原有监控交互。
