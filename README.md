# NPU-SMI Monitor

实时监控 NPU 集群状态的 Web 面板。通过 SSH 轮询采集各宿主机每张卡的 AI Core 占用率与 HBM 用量，
并展示共享表格同步过来的机器使用排期。

## 功能

- **实时监控**：每 5 秒采集每张卡的 AI Core 占用率与 HBM 用量，每 30 秒采集运行模型 PID
- **排期展示**：共享表格经 Agent 快照同步，网页只读展示今天和明天（48 小时）的机器占用
- **联动高亮**：点击机器卡片高亮其全部占用时段，反之亦然
- **公告栏**：每台设备独立公告，双击编辑
- **模型信息**：展示运行中的模型名称，PID 支持一键复制

> 占用安排（Reservation）的前端界面暂时隐藏，服务端 API、冲突检测与持久化逻辑保留，
> 可通过环境变量 `SHOW_RESERVATIONS` 恢复。

## 技术栈

| 层 | 选型 |
| --- | --- |
| 运行时 | Node.js 22（Alpine 镜像） |
| 后端 | Express 4 + ssh2（SSH 采集） |
| 前端 | 原生 HTML / CSS / JavaScript，无构建步骤 |
| 实时推送 | Server-Sent Events（SSE），支持降级轮询 |
| 持久化 | JSON 文件（原子写入），挂载为数据卷 |
| 部署 | Docker，单容器 |

## 架构

```
浏览器 ──HTTP:8000──> npu-smi-web 容器 (Node.js)
                          │ SSH:22
                          ▼
             各 NPU 宿主机: npu-monitor.sh
                          │
                          ▼
                  npu-smi (CANN toolkit)
```

监控端与 NPU 宿主机之间通过 **SSH** 采集，要求监控端能 SSH 到每台 NPU 主机，
且目标主机上装有 `npu-smi`（CANN toolkit）。

## 目录结构

```
npu-smi-web/
├── server.js             # 后端：SSH 轮询 + HTTP API
├── schedule-store.js     # 排期快照同步、查询与原子持久化
├── static/               # 前端页面
├── agent/                # Agent 标准化快照同步脚本与示例
├── tools/                # 排期表格解析工具
├── docs/schedules.md     # 排期功能与 API 文档
├── config.example.json   # 配置模板
├── scripts/
│   └── npu-monitor.sh    # 键值版 npu-smi 输出转换脚本
├── tests/                # 回归测试
├── Dockerfile
└── data/                 # 运行时持久化（不入库）
```

## 快速开始

```bash
cp config.example.json config.json   # 填写 hosts
docker build --build-arg TARGETPLATFORM=linux/arm64 -t npu-smi-web .
docker run -d --name npu-smi-web -p 8000:8000 \
  -v /var/lib/npu-smi-web:/app/data npu-smi-web
```

配置、部署步骤与排错见 [AGENTS.md](AGENTS.md)；排期功能见 [docs/schedules.md](docs/schedules.md)。

## 测试

测试只使用合成主机与临时数据目录，不读取生产配置：

```bash
npm run test:api
npm run test:browser      # 需先安装 playwright
```

## 配置

详见 `config.example.json` 内的 `_说明` 字段。认证方式二选一：`password` 或 `key_path`。

> ⚠️ `config.json` 含主机密码，已在 `.gitignore` 中，**不要提交入库**。
