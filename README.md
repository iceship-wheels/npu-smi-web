# NPU-SMI Monitor

实时监控 NPU 集群状态，并把共享表格中的机器使用排期同步到同一个 Web 面板。
后端通过 SSH 采集每张卡的 AI Core、HBM 和运行模型信息；前端无需构建，直接由 Node.js 服务提供。

![NPU 实时监控与机器排期面板](docs/images/dashboard-overview.png)

> 截图使用合成数据，不包含真实主机状态或凭据。

## 文档导航

| 要做什么 | 文档 |
| --- | --- |
| 了解功能、启动服务、运行测试 | 本文档 |
| 查看网页排期、接入 Agent、调用排期 API | [docs/schedules.md](docs/schedules.md) |
| 部署、升级、日常运维与排错 | [AGENTS.md](AGENTS.md) |
| 查看 AI agent 运维速查 | [SKILL/npu-smi-web-ops/SKILL.md](SKILL/npu-smi-web-ops/SKILL.md) |
| 查找本机拓扑、执行通道和凭据来源 | 本地 `ops/`（不入库） |

## 功能

- **实时监控**：每 5 秒采集 AI Core 与 HBM，每 30 秒采集运行模型和 PID
- **8 天排期**：按日期查看机器时间轴，支持搜索机器、占用人和备注
- **表格同步**：Agent 每小时发送完整快照；服务端处理新增、修改、删除、幂等和乱序保护
- **联动高亮**：点击预约或机器卡片查看关联，点击卡片右上角带箭头的状态定位到对应时段
- **预约状态**：支持按当前预约和采集状态筛选机器。实际负载请查看 AI Core、HBM 和运行模型
- **时间轴高度**：排期较多时内部滚动，可拖动底部滑柄调整高度
- **公告与模型信息**：在指标下方点击“添加公告”或公告旁的铅笔。编辑时可保存或取消，模型 PID 旁可一键复制

> 旧的手工占用安排（Reservation）前端默认隐藏；如需恢复，修改 `static/app.js` 中的
> `SHOW_RESERVATIONS` 代码开关。它与共享表格排期是两套独立数据，仍保持未来 7 天限制。

## 架构

```text
共享表格 ──> Agent / tools 解析器 ──HTTP 快照──┐
                                               ▼
浏览器 ──HTTP/SSE──> npu-smi-web 容器（Node.js + Express）
                          │
                          └── SSH:22 ──> NPU 宿主机 ──> npu-smi
```

- 监控端需要能 SSH 到每台 NPU 主机，目标主机需安装 `npu-smi`。
- 排期保存到 `data/schedules.json`，网页只读展示，不在浏览器中编辑共享表格。
- 排期接口按内网互信设计，没有鉴权或加密，不应暴露到不可信网络。

## 快速开始

### Docker

> 仅部署在可信内网。当前服务没有登录、鉴权或 HTTPS，`-p 8000:8000` 也不应直接暴露到公网。

```bash
cp config.example.json config.json   # 然后填写 hosts 和认证信息

docker build --build-arg TARGETPLATFORM=linux/arm64 -t npu-smi-web .

docker run -d --name npu-smi-web --restart=unless-stopped \
  -p 8000:8000 \
  -v /var/lib/npu-smi-web:/app/data \
  -v $(pwd)/config.json:/app/config.json:ro \
  npu-smi-web
```

`TARGETPLATFORM` 按宿主机架构选择 `linux/arm64` 或 `linux/amd64`。
`config.json` 必须按上面方式只读挂载；真实配置已被 `.dockerignore` 排除，不会打入镜像。

验证：

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8000/
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8000/api/v1/schedules
```

完整部署、离线构建、配置更新和排错见 [AGENTS.md](AGENTS.md)。

### 本地开发

```bash
cp config.example.json config.json
npm install
npm start
```

本地服务只用于开发，不会自动更新生产部署；建议使用 Node.js 22。

## 排期与 Agent

默认查询窗口是 `Asia/Shanghai` 时区中今天 00:00 起 8 个本地日；可通过
`schedule_timezone` 修改时区。Agent 同步窗口为当前整点至未来 8 天。

```text
POST /api/v1/schedules/sync   上传完整快照
GET  /api/v1/schedules        查询默认 8 天窗口，可按时间、IP、用户过滤
```

通用 Agent 只需生成标准化 JSON，然后调用：

```bash
python3 agent/schedule_sync.py \
  --url http://<面板地址>:8000 \
  --input /path/to/current-schedules.json
```

A3 表格解析规则集中在 `tools/a3_schedule_rules.json`。表格结构变化时先调整规则并诊断，
不要为了通过同步而跳过质量门禁：

```bash
python3 tools/diagnose_a3_schedule.py --input /path/to/schedule.xlsx
python3 tools/parse_a3_schedule.py --input /path/to/schedule.xlsx --report
```

字段契约、重试规则、质量门禁和运维说明见 [docs/schedules.md](docs/schedules.md)。

## 技术栈

| 层 | 选型 |
| --- | --- |
| 运行时 | Node.js 22（Alpine 镜像） |
| 后端 | Express 4 + ssh2 |
| 前端 | 原生 HTML / CSS / JavaScript，无构建步骤 |
| 实时推送 | Server-Sent Events（SSE），支持降级轮询 |
| 持久化 | JSON 文件原子写入，挂载数据卷 |
| 表格工具 | Python 3 + openpyxl，规则与解析逻辑分离 |
| 部署 | Docker 单容器 |

## 目录结构

```text
npu-smi-web/
├── server.js               # SSH 轮询与 HTTP API
├── schedule-store.js       # 排期快照、查询与持久化
├── static/                 # 监控和排期前端
├── agent/                  # 通用快照同步脚本
├── tools/                  # A3 表格解析、诊断与规则
├── docs/                   # 排期文档和合成界面截图
├── tests/                  # API、浏览器和性能回归
├── scripts/npu-monitor.sh  # 键值版 npu-smi 输出转换
├── config.example.json
├── Dockerfile
└── data/                   # 运行时数据（不入库）
```

## 测试

测试使用合成主机与临时目录，不读取生产配置，也不访问生产环境：

```bash
npm run test:api
python -m pip install playwright
python -m playwright install chromium
npm run test:browser
```

浏览器测试同时生成桌面、手机、联动和时间轴滚动截图到已被 gitignore 的 `artifacts/`。
性能回归命令见 [AGENTS.md](AGENTS.md#9-本地回归测试)。

## 配置与安全

认证方式二选一：`password` 或 `key_path`，详见 `config.example.json`。

- `config.json`、`ops/`、`data/` 和本地密钥脚本不得提交、推送或打入镜像。
- 提交前检查 `git status`；构建前检查 `.dockerignore`。
- 文档截图只能使用合成数据，不得包含真实密码、令牌或敏感拓扑。
