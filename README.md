<h1 align="center">NPU-SMI Monitor</h1>

<p align="center">NPU 集群的 8 天排期与实时负载监控</p>

<p align="center">
  <a href="#快速启动">快速启动</a> ·
  <a href="#接入排期">接入排期</a> ·
  <a href="docs/schedules.md">排期 API</a> ·
  <a href="AGENTS.md">部署排错</a>
</p>

![选中 09:00–11:00 的双机预约，时间轴和下方两张监控卡片同时高亮](docs/images/dashboard-overview.png)

<p align="center">选中预约，关联机器同步高亮（合成数据）</p>

## 查看排期和负载

**“无预约”只表示当前没有排期。** 使用机器前，请同时核对实时负载、运行模型和公告。

- **查找空档**　切换日期，搜索机器名、IP、占用人或备注。跨天预约按天展示，重叠预约分行显示。
- **定位机器**　点击时段高亮关联卡片，点击左侧 IP 跳到对应机器。再次点击选中项或按 `Esc` 取消。
- **反查预约**　点击卡片右上角带箭头的状态，跳到当前或下一条预约。
- **查看负载**　蓝色表示 AI Core，青色表示 HBM。悬停、聚焦或轻点柱条查看百分比及 HBM 容量。
- **交接任务**　在指标下方添加或编辑机器公告，在运行模型旁复制 PID。

## 快速启动

> [!IMPORTANT]
> 仅在可信内网运行。服务没有登录、鉴权或 HTTPS，请勿将端口直接暴露到公网。

### 配置主机

在仓库根目录执行以下命令。已有 `config.json` 时可跳过复制。

```bash
cp -n config.example.json config.json
```

参照[配置示例](config.example.json)编辑 `config.json`，为 `hosts` 中的每台机器填写 `name`、`host`、`username` 和 SSH 认证信息（`password` 或 `key_path`）。监控端需要能通过 SSH 访问目标主机。

| 目标主机的 `npu-smi` 输出 | `command` 配置 |
| --- | --- |
| 表格，表头包含 `AICore` 或 `HBM` | `timeout 10 npu-smi info -t 5` |
| 键值对 | 先在目标主机安装 [转换脚本](scripts/npu-monitor.sh)，再使用示例中的 `timeout 10 /usr/local/bin/npu-monitor.sh` |

### Docker 部署

以下示例适用于 ARM64。x86-64 主机请改用 `linux/amd64`。请先创建 `/var/lib/npu-smi-web`，确保容器内的 `node` 用户能写入该目录并读取配置文件。使用私钥时，还需将私钥只读挂载到 `key_path` 指定的位置。

```bash
docker build --build-arg TARGETPLATFORM=linux/arm64 -t npu-smi-web .

docker run -d --name npu-smi-web --restart=unless-stopped \
  -p 8000:8000 \
  -v /var/lib/npu-smi-web:/app/data \
  -v "$PWD/config.json:/app/config.json:ro" \
  npu-smi-web
```

<details>
<summary>本地开发也可以直接使用 Node.js 22</summary>

前端使用原生 HTML、CSS 和 JavaScript，无需单独构建。在仓库根目录执行以下命令。

```bash
npm ci
npm start
```

本地服务读取同一份 `config.json`。更新生产代码需另行[同步代码并重建容器](AGENTS.md#46-更新代码配置后重新部署)。

</details>

打开 [本机面板](http://localhost:8000/) 查看机器卡片。远程访问时将 `localhost` 换成部署机的内网地址。也可以用以下命令检查接口。

```bash
curl -fsS http://localhost:8000/api/hosts
curl -fsS http://localhost:8000/api/v1/schedules
```

## 接入排期

监控可以独立运行。接入排期时，先将共享表格解析成[标准化 JSON](agent/schedules.example.json)，再由 Agent 每小时上传一次**完整快照**。网页只读展示排期，修改预约请回到共享表格。

```bash
python3 agent/schedule_sync.py \
  --url http://127.0.0.1:8000 \
  --input /path/to/current-schedules.json
```

| 接口 | 时间范围 |
| --- | --- |
| [`POST /api/v1/schedules/sync`](docs/schedules.md#5-同步-api) | 从当前整点起的 8 天。新快照替换窗口内的排期，空数组会清空窗口内的记录。 |
| [`GET /api/v1/schedules`](docs/schedules.md#6-网页查询-api) | 默认从今天零点起展示 8 个本地日。排期时区由 `schedule_timezone` 指定，默认 `Asia/Shanghai`。 |

网页每分钟刷新排期。表格修改要等下一次 Agent 扫描并上传后才会显示，最近扫描时间见面板右上角。

<details>
<summary>A3 表格解析与诊断</summary>

解析工具使用 Python 3 和 `openpyxl`。表格分组、列位置或日期结构变化时，优先调整 [A3 解析规则](tools/a3_schedule_rules.json)。

```bash
python3 -m pip install openpyxl
python3 tools/diagnose_a3_schedule.py --input /path/to/schedule.xlsx
python3 tools/parse_a3_schedule.py --input /path/to/schedule.xlsx --report
```

上传前检查窗口覆盖范围、记录数、未解析片段和 `record_key` 稳定性。保留质量门禁，避免残缺快照覆盖已有排期。

</details>

<details>
<summary>旧版手工占用安排（Reservation）</summary>

旧版功能默认隐藏，可在 [static/app.js](static/app.js) 中启用 `SHOW_RESERVATIONS`。它与共享表格排期独立，仍限制在未来 7 天内。

</details>

## 开发与运维

- [监控服务](server.js) 使用 Express 和 ssh2，每 5 秒采集卡状态，每 30 秒采集模型和 PID。
- [监控面板](static/app.js) 通过 SSE 接收更新，支持降级轮询。[时间轴](static/timeline.js) 处理日期、跨天和重叠预约。
- [排期存储](schedule-store.js) 校验并保存快照。排期、公告和排队数据以 JSON 文件持久化到 `data/`。

[部署与排错手册](AGENTS.md) · [Agent 运维速查](SKILL/npu-smi-web-ops/SKILL.md) · [Dockerfile](Dockerfile) · [本地测试](#本地测试)

`config.json`、`ops/`、`data/` 和含密钥的本地脚本不得提交或打入镜像。提交前检查 `git status`，构建前检查 [.dockerignore](.dockerignore)。

## 本地测试

需要 Node.js 和 Python 3。测试使用合成主机与临时目录，无需真实 NPU 或生产配置。

```bash
npm ci
npm run test:api
python -m pip install playwright
python -m playwright install chromium
npm run test:browser
```

浏览器测试将桌面、手机和交互截图写入 `artifacts/`。文档截图仅使用合成数据。更多命令见[性能回归与测试说明](AGENTS.md#9-本地回归测试)。
