# AGENTS.md

本文件为 AI agent / 协作者操作本仓库的指引，同时承载**部署、运维与排错**手册。
动任何运维/部署/排障工作前，必须先读完本节。

> 项目功能与技术栈速览见 [README.md](README.md)；排期功能见 [docs/schedules.md](docs/schedules.md)。

---

## 文档分工与任务入口

| 文档 | 职责 |
| --- | --- |
| `README.md` | 功能、截图、快速启动、技术栈与测试入口 |
| `AGENTS.md` | 协作者约束、部署、运维、排错与安全红线 |
| `docs/schedules.md` | 排期网页行为、Agent 接入与 API 完整契约 |
| `ops/` | 本机拓扑、执行通道、凭据与运维记录；不入库 |

| 任务 | 入口 |
| --- | --- |
| 首次部署 / 更新容器 | 第 3～4 节 |
| 日常巡检 / 故障定位 | 第 5～6 节；本机存在 harness 时先跑 health-check |
| 修改代码 / 推送 | 先对齐远端，再遵守第 7～8 节 |
| 调整表格解析 | 修改 `tools/a3_schedule_rules.json`，按第 9 节诊断和回归 |
| 修改排期窗口 / API | 同步更新服务端、Agent、A3 规则、测试与 `docs/schedules.md` |

---

## 1. 本仓库是什么

`npu-smi-web` 是一个实时监控 NPU 集群的 Web 面板，通过 SSH 轮询采集各宿主机每张卡的
AI Core 占用率与 HBM 用量，并展示由共享表格同步过来的机器使用排期。

本仓库是**开发副本**。生产部署在独立的宿主机上，以 Docker 单容器方式运行：

- 本机启动 `node server.js` 只用于本地开发，与生产无关。
- 改动必须**同步到部署机代码目录并重建容器**才生效。

> 具体部署机地址、端口、数据卷路径、执行通道、代理与凭据位置等**本地专属配置**，
> 记录在本机 `ops/LOCAL.md`（已被 gitignore，不入库）。本文件只描述通用做法。

## 2. 强制前置阅读（按顺序）

1. 本文件（部署 / 运维 / 排错）
2. `ops/README.md` — 本机环境运维入口：拓扑、凭据来源、harness 脚本清单、日常操作（本机存在 `ops/` 时）
3. `SKILL/npu-smi-web-ops/SKILL.md` — AI agent 运维速查：运行期采集故障、部署更新命令、常见坑

> 本机存在 `ops/harness/` 时，排障先跑 `ops/harness/health-check.sh` 一键巡检
> （容器 / HTTP / 各主机采集 / 排队 / 模型），再下结论；没有运维材料时按第 6 节通用步骤排查。

## 3. 关键事实

- 容器默认以 `node` 用户运行（镜像内 `USER node`），`/app` 内应用代码**只读**；
  代码改动需重建镜像，`data/` 已挂载为可写数据卷。
- 数据卷保存排队、公告与排期数据，**删除重建容器不丢**。
- `config.json` 采用**只读挂载**覆盖进容器：`-v .../config.json:/app/config.json:ro`。
  仅 `docker rm` + `docker run` 不会带入配置改动，必须靠挂载生效。
- 代码类改动需重建镜像；仅改 `config.json` 则 `docker restart` 即可。

---

## 4. 部署指导（详细步骤）

以下以部署一台监控主机、监控一台 NPU 主机为例。

### 4.0 前置准备

| 项 | 说明 |
| --- | --- |
| 镜像 | 宿主机已有 `node:22-alpine`（或可拉取）。若需代理，见步骤 4.3 |
| Docker | 宿主机安装 docker，且当前用户有权限（或用 root） |
| 网络 | 监控容器 → NPU 主机 22 端口可达：`timeout 5 bash -c 'cat < /dev/null > /dev/tcp/<host>/22' && echo OPEN` |
| npu-smi 版本 | 先确认输出格式，决定 `command` 配置（见步骤 4.5） |

### 4.1 同步代码

将项目目录完整拷贝到宿主机（**必须保留 `scripts/` 与 `static/`**）。

### 4.2 准备配置

```bash
cp config.example.json config.json
vi config.json
```

`hosts` 每项字段：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `name` | ✓ | 设备显示名，前端卡片标题 |
| `host` | ✓ | NPU 主机 IP |
| `port` | | SSH 端口，默认 22 |
| `username` | ✓ | SSH 用户，通常 root |
| `password` | 二选一 | 密码认证 |
| `key_path` | 二选一 | 私钥路径（优先于 password），容器内需能读到该路径 |
| `command` | | 采集命令，建议 `timeout 10 npu-smi info -t 5`；键值版用 `timeout 10 /usr/local/bin/npu-monitor.sh`（见 4.5） |
| `disabled` | | 设为 `true` 可临时停用该主机，完全不轮询 |

`schedule_timezone` 决定网页排期默认查询窗口，默认 `Asia/Shanghai`。

> ⚠️ `config.json` 含密码，已在 `.gitignore` 中，**不要提交入库**。

### 4.3 构建镜像

```bash
docker build --build-arg TARGETPLATFORM=linux/arm64 -t npu-smi-web:latest .
```

- `TARGETPLATFORM` 按宿主机架构填 `linux/arm64`（aarch64）或 `linux/amd64`。**不填会报 `invalid argument`**。
- 若构建需走代理（npm 拉包），追加：

```bash
docker build \
  --build-arg TARGETPLATFORM=linux/arm64 \
  --build-arg http_proxy="http://user:pass@proxy:port" \
  --build-arg https_proxy="http://user:pass@proxy:port" \
  --build-arg no_proxy="127.0.0.1,*.huawei.com,localhost,local,.local,inhuawei.com" \
  -t npu-smi-web:latest .
```

> 构建默认保持 npm TLS 严格校验。企业代理使用自签名证书时，优先配置可信 CA。
> 仅在受控构建环境且明确接受中间人风险时，临时追加 `--build-arg NPM_STRICT_SSL=false`。
> 不要把真实代理用户名或密码写进会留在 shell 历史中的命令。
> `apk add python3 make g++` 已从 Dockerfile 移除：express/ssh2 为纯 JS，无需编译；且 apk 经代理下载 APKINDEX 易损坏。
> 构建较慢属正常，耐心等待 `Successfully tagged`。

**离线构建**：若 Docker 守护进程访问不了 Docker Hub，`FROM node:22-alpine` 会因证书失败。
此时用现有镜像的 **hash** 作为 `FROM` 构建，全程零网络拉取（`ops/Dockerfile.reuse`）。
依赖 `package.json` 未变动时才能这样做；依赖有变必须真正安装。

### 4.4 启动容器

> 仅限可信内网。服务没有登录、鉴权或 HTTPS，不要把 8000 端口直接暴露到公网。

```bash
mkdir -p /var/lib/npu-smi-web          # 持久化目录（排队/公告/排期）
docker run -d --name npu-smi-web --restart=unless-stopped \
  -p 8000:8000 \
  -v /var/lib/npu-smi-web:/app/data \
  -v $(pwd)/config.json:/app/config.json:ro \
  npu-smi-web:latest
```

- 端口：宿主机 `8000` 映射容器 `8000`。冲突时改 `-p <其他端口>:8000`。
- `config.json` 必须挂载进容器；`:ro` 用于防止容器进程改写配置。宿主机修改已挂载文件后执行 `docker restart` 生效。
- `restart=unless-stopped`：手动 `docker stop` 后不会自动拉起，需 `docker start`。

**验证**：

```bash
docker ps --filter name=npu-smi-web
curl -s http://localhost:8000/api/hosts                            # 应返回 hosts 状态
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8000/     # 200
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8000/api/v1/schedules  # 200
```

### 4.5 配置 npu-smi 采集命令（关键，易错）

不同 npu-smi 版本输出格式不同，web 端解析器只认 `|` 管道表格（表头含 `AICore` 或 `HBM`）。

**先在 NPU 主机上确认格式**：

```bash
npu-smi info -t 5               # ① 旧版表格版：可用，command 填 timeout 10 npu-smi info -t 5
npu-smi info -t usages -i 0     # ② 键值版（Ascend910）：输出 "Key : Value"，解析器无法直接识别
```

**② 键值版必须使用转换脚本** `scripts/npu-monitor.sh`，安装到每台 NPU 主机：

```bash
scp scripts/npu-monitor.sh root@<npu-host>:/usr/local/bin/npu-monitor.sh
ssh root@<npu-host> chmod +x /usr/local/bin/npu-monitor.sh
```

验证输出：

```bash
ssh root@<npu-host> /usr/local/bin/npu-monitor.sh
# | NPU-ID | AICore(%) | HBM-Usage(MB) |
# | 0 | 0 | 3276 / 65536 |  ...
```

然后将该主机 `command` 设为 `timeout 10 /usr/local/bin/npu-monitor.sh`。

> 无论哪种格式，`command` 都建议包一层 `timeout 10`：远端命令 10 秒未返回则自杀
> （先于服务端 12 秒连接超时），避免宿主机上残留挂死的采集进程。

### 4.6 更新代码/配置后重新部署

```bash
# 1) 重新同步代码到宿主机
# 2) 重建镜像
docker build --build-arg TARGETPLATFORM=linux/arm64 -t npu-smi-web:latest .
# 3) 重建容器
docker rm -f npu-smi-web
docker run -d --name npu-smi-web --restart=unless-stopped \
  -p 8000:8000 \
  -v /var/lib/npu-smi-web:/app/data \
  -v $(pwd)/config.json:/app/config.json:ro \
  npu-smi-web:latest
```

通过页面或 API 修改排队/公告**无需重建**，立即生效并写回 `data/`；
表格 Agent 同步排期同样无需重建。直接手工修改排队/公告 JSON 后需重启进程；
排期应通过快照 API 更新，**不要手工编辑**。

---

## 5. 日常运维

| 操作 | 命令 |
| --- | --- |
| 查看状态 | `docker ps --filter name=npu-smi-web` |
| 查看日志 | `docker logs -f npu-smi-web` |
| 重启 | `docker restart npu-smi-web` |
| 停止/删除 | `docker rm -f npu-smi-web`（`data/` 已挂载，数据不丢） |
| 备份数据 | `cp -r /var/lib/npu-smi-web /backup/` |

优先使用 `ops/harness/` 下的现成脚本，不要临时造轮子：
`health-check.sh` / `deploy.sh` / `backup.sh` / `logs.sh` / `check-models.sh` / `host-exec.sh`。

---

## 6. 排错

### 6.1 部署期问题

| 现象 | 排查 |
| --- | --- |
| badge 显示「已断连」 | 检查容器→NPU 主机 22 端口连通；检查用户名/密码；npu-smi 是否在该主机 PATH 中 |
| 显示「解析失败」且 raw 是 `Usage:` 帮助文本 | `npu-smi info -t 5` 不受支持，改用 `npu-monitor.sh`（4.5） |
| 显示「解析失败」且 raw 是键值文本 | 同上：确认 command 指向 `timeout 10 /usr/local/bin/npu-monitor.sh` |
| 镜像构建报 `invalid argument` | 补 `--build-arg TARGETPLATFORM=linux/<arch>` |
| 构建时 npm 报 `SELF_SIGNED_CERT_IN_CHAIN` | 优先配置可信 CA；仅在明确接受风险时临时使用 `--build-arg NPM_STRICT_SSL=false` |
| 构建卡在 `FROM node:22-alpine` 拉取 | Docker 访问不了 Hub，改用 hash 作为 `FROM` 做离线构建（见 4.3） |
| 容器启动即退出 | `docker logs npu-smi-web` 看报错；确认 8000 未被占用 |
| 排队数据丢失 | 检查 `-v` 挂载是否正确；`/app/data` 是否可写 |
| 改了 `config.json` 却不生效 | 确认用了 `-v .../config.json:/app/config.json:ro`，仅 `docker rm+run` 不够 |
| 偶发断连，NPU 主机残留多个挂死的 `npu-smi` 进程 | 采集命令阻塞，`command` 未包 `timeout`，改为 `timeout 10 ...`（4.5） |

> 运行期采集问题（模型不显示、模型名为空、容器名显示「宿主」）不在此表，
> 见 `SKILL/npu-smi-web-ops/SKILL.md` 的故障模式表。

### 6.2 排期功能问题

| 现象 | 排查 |
| --- | --- |
| 页面提示「尚未收到任何同步」 | Agent 未运行；检查定时任务与扫描日志 |
| 页面提示「可能滞后」 | 超过 90 分钟无新扫描，检查 Agent 是否存活 |
| 同步返回 `INVALID_TIME_RANGE` | `window_start` 未对齐整点；窗口最长 8 天；进行中的排期可早于 `window_start` |
| 同步返回 `INVALID_FIELD` 且提示 key 重复 | 同一快照内 `record_key` 重复；一个单元格多条预约需带序号 |
| 同步返回 409 `STALE_SNAPSHOT` | 旧快照晚到，检查 Agent 并发或时钟 |
| 同步返回 409 `SYNC_ID_CONFLICT` | 同一 `sync_id` 携带了不同内容 |
| 机器联动不高亮 | 表格里的 IP 必须与 config 中该机器的 `host` 完全一致 |

---

## 7. 代码同步与推送

部署机与本地可能各自演进，**改代码前先对齐**，别假设本地最新。
最稳的方式是逐个文件 `scp`，不要用 base64 拼接（CRLF 会破坏文件）。

对比时注意 **CRLF/LF 差异会干扰 md5**，需归一化换行后再比，否则会误判成文件不同。

推送前务必 `git status` 确认 `ops/`、`config.json`、含密码的脚本**不在**待提交清单里。
构建镜像前同样检查 `.dockerignore`，真实配置必须通过只读挂载提供，不能依赖构建上下文复制。

> 推送需要的代理与凭证配置属于本机专属，见 `ops/LOCAL.md`。

---

## 8. 安全红线

- `ops/` 目录与 `config.json` 含全部主机密码，已 gitignore，
  **严禁** `git add` / `commit` / `push` / 打入镜像 / 上传公网。
- 硬编码密码的脚本（如 `scripts/ssh-run.cjs`）同样严禁入库。
- 不要凭想象编造主机凭据；以 `ops/env.sh` 与 `ops/README.md` 为准。
- 新排查出问题后，在 `ops/records/` 追加记录并在 `ops/README.md` 登记。

## 9. 本地回归测试

测试仅使用合成主机与临时目录，不读取本机 `config.json`，也不访问生产环境：

```bash
npm run test:api
python -m pip install playwright
python -m playwright install chromium
npm run test:browser
```

可用同一组合成遥测对比浏览器请求、DOM 写入与更新耗时（结果写入已被 gitignore 的 `artifacts/`）：

```bash
python tests/frontend_perf.py --duration 20.6 --output artifacts/frontend-optimized.json
```

### A3 表格解析器维护

表格分组、列位置或日期结构变化时，优先修改 `tools/a3_schedule_rules.json`，不要先在解析器中硬编码特例。
诊断和解析均使用合成或获授权的表格文件：

```bash
python tools/diagnose_a3_schedule.py --input /path/to/schedule.xlsx
python tools/parse_a3_schedule.py --input /path/to/schedule.xlsx --report
```

- 服务端与 Agent 的共享表格排期窗口均为 8 天；旧 Reservation 队列的 7 天限制保持不变。
- 未解析比例、记录数下限、记录数骤降等质量门禁用于阻止残缺快照，不得为了强制上报而绕过。
- 规则修改后检查窗口覆盖、记录数、未解析片段和 `record_key` 稳定性。

## 10. 刷新与负载控制（实现参考）

- 默认通过 `/api/events` 使用 SSE：初始返回完整监控快照，之后仅在 NPU、模型或公告的实际展示内容变化时推送。
- 隐藏标签页断开 SSE，恢复可见时重新获取最新快照；25 秒注释心跳仅用于维持连接。
  SSE 不可用或占用功能开启时，降级为 5 秒状态 / 10 秒辅助信息轮询。
- 前端按主机的语义签名跳过未变化卡片，只替换真正变化的 DOM 区域，不打断公告编辑。
- API 使用弱 ETag / 304 复用未变化的语义数据；`/api/dashboard?hostsOnly=1` 只返回 NPU 状态。
- 服务端跨客户端复用已序列化快照，同轮更新合并广播，慢客户端不会累积发送缓冲；
  队列和公告使用内存写穿缓存，直接手工修改 `data/` 后需重启进程才能重新加载。
- 每台主机的状态、模型采集均为单飞，超时期间不会叠加 SSH 连接；
  单路命令输出限制为 256 KiB，私钥只在首次使用时读取。
