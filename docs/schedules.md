# 机器使用排期：Agent、API 与网页使用文档

## 1. 这条链路如何工作

```text
共享表格
   │  Agent 每小时读取并解析自由格式内容
   ▼
标准化排期数组（姓名原文、整小时起止时间、明确 IP）
   │  agent/schedule_sync.py 或 Agent 自行发 HTTP
   ▼
POST /api/v1/schedules/sync（当前整点至未来 8 天的完整快照）
   │  服务端原子替换、记录版本并写入 data/schedules.json
   ▼
GET /api/v1/schedules
   │  页面每分钟自动刷新，也可点击“刷新排期”
   ▼
网页只读展示今天及后续 7 天，共 8 个本地日
```

用户不需要调用 API，也不能在网页上编辑排期。网页的排期来源只有共享表格快照。

**一致性时间边界**：Agent 每小时扫描一次，网页每分钟刷新一次，因此表格修改通常在下一次扫描后显示，最坏可能出现约一小时同步延迟。页面右上角显示最近一次表格扫描时间；超过 90 分钟没有新扫描时会提示“可能滞后”。

> 本功能按内网互信设计，没有登录、鉴权、签名或 HTTPS。不要直接暴露到不可信网络。

---

## 2. 网页使用

### 查看机器的空档

首页默认打开今天的**时间轴**。点日期切换到未来七天中的任一天。排期使用服务器配置的时区，若与浏览器不同，面板右下角会显示排期时区。红线标出服务器当前时间。点击“今天”可回到当前时刻。

- 每行对应一台机器。预约条长度表示占用时长，青绿色表示进行中，浅蓝色表示未开始，灰色表示已结束。空白只表示当前快照里没有匹配的预约。
- 同一台机器上时间重叠的预约分行显示。跨午夜的预约在涉及的每一天显示当天部分。鼠标悬停、键盘聚焦或在触屏上轻点预约，可查看完整时段、占用人、机器 IP 和备注。
- 移动端左右滑动查看其他时刻。上下滚动时保留时间刻度，左右滚动时固定机器列。内容超过 360px 时可拖动底部滑柄或用方向键调整高度，双击恢复默认高度。
- 搜索框支持机器名、IP、占用人和备注。日期、搜索词和监控筛选条件会保存在页面地址里。蓝色轮廓标出所选时段及关联项。

![机器排期时间轴与实时监控](images/dashboard-overview.png)

### 在排期与监控之间跳转

- 点击时段可高亮相关机器。点击时间轴左侧的可用 IP 可定位到监控卡片。
- 点击机器卡片可高亮相关时段及共同预约的其他机器。点击卡片右上角带箭头的状态可定位到该机器正在进行或下一条预约。若预约均已结束，则显示最近一条。仅在当前搜索条件会隐藏目标时清空搜索框。
- 再次点击选中项或按 `Esc` 取消，键盘可用 `Enter` 或空格选中。编辑公告和复制 PID 不会触发联动。自动刷新保留仍然存在的选中项。
- 联动按预约 `machines` 中的 IP 匹配配置里的 `host` 地址或作为名称使用的 IP。
- “占用中”和“无预约”只反映当前排期。请通过 AI Core、HBM 和运行模型判断实际负载。已停用、断连和解析失败优先显示采集状态。
- AI Core 使用蓝色，HBM 使用青色。使用率越高，柱条越长、颜色越深。鼠标悬停、键盘聚焦或在触屏上轻点柱条可查看百分比，HBM 还会显示已用容量和总容量。

![重叠预约与时间轴高度调整](images/schedule-resizable.png)

### 刷新与时间范围

- 默认窗口从服务器排期时区的今天 00:00 起，到第九个本地日 00:00 截止。跨夏令时切换时，八天可能包含 191 或 193 个自然小时。
- 页面每 60 秒刷新，隐藏标签页时暂停，恢复可见后立即刷新。读取失败会提示错误并保留上次成功的内容。尚未收到同步与已有同步但无排期分别提示。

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

该分组只影响网页展示，保留原始预约记录和持久化数据。Agent 仍按表格原义发送记录，无需自行拆分时段。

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
6. 发送**当前整点至未来 8 天窗口内的完整快照**，不是只发新增或修改记录。
7. 检查 HTTP 状态与响应中的 `success`。

### 快照范围

同步窗口使用半开区间 `[window_start, window_end)`：

- `window_start` 通常为当前时间向下取整到小时。
- `window_end` 通常为 `window_start + 8天`，最长不能超过 8 天。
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
- 当前整点至未来 8 天的同步窗口。

网络错误或 HTTP 5xx 默认最多尝试 3 次，重试沿用同一个 `sync_id`。HTTP 4xx 表示请求本身或快照顺序有问题，不自动重试。

其他参数：

```text
--offset-hours 8   本地时区偏移，默认 +8
--timeout 15       单次请求超时秒数
--retries 3        最大尝试次数
--no-proxy         忽略系统代理，直连内网面板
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
    "window_end": "2027-01-01T16:00:00+08:00",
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
| `window_start` / `window_end` | 必填，带时区且精确到整小时；窗口最长 8 天 |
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

默认查询今天及后续 7 天，共 8 个完整本地日。支持以下可选参数：

| 参数 | 说明 |
| --- | --- |
| `start` | 查询起点，带时区的 ISO 8601 时间；缺省为今天 00:00 |
| `end` | 查询终点；显式传 `start` 时缺省为 `start + 8天`，完全默认查询时按 8 个本地日历日计算 |
| `machine` | 按一个 IPv4/IPv6 地址精确过滤 |
| `user` | 按用户原文精确过滤 |

响应中的 `schedule_timezone` 为服务器配置的排期时区，供网页划分日期和显示时刻。时间戳仍以 UTC 返回。Agent 上传快照时无需传入该字段。

查询窗口最长 8 天。筛选示例：

```bash
curl -sS 'http://127.0.0.1:8000/api/v1/schedules?machine=61.47.19.71'
```

响应示例：

```json
{
  "success": true,
  "version": 128,
  "server_time": "2026-12-24T08:21:00.000Z",
  "schedule_timezone": "Asia/Shanghai",
  "window": {
    "start": "2026-12-23T16:00:00.000Z",
    "end": "2026-12-31T16:00:00.000Z"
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
| 400 | `SYNC_WINDOW_TOO_LARGE` | 同步窗口超过 8 天 |
| 400 | `QUERY_WINDOW_TOO_LARGE` | 查询窗口超过 8 天 |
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
- 历史记录目前没有自动清理策略；完全退出滚动同步窗口的记录会继续保留在文件中，备份和容量规划时需考虑这一点。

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
