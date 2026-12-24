# NPU-SMI Monitor

Real-time NPU status dashboard with reservation queue. Polls hosts via SSH every 5s.

- 实时监控各 NPU 宿主机每张卡的 **AI Core 占用率** 与 **HBM 用量**
- 共享表格排期由 Agent 每小时快照同步，网页只读展示**今天和明天（48 小时）**的机器占用
- 占用安排的前端界面暂时隐藏（服务端 API、冲突检测与持久化逻辑保留，可通过 `SHOW_RESERVATIONS` 恢复）
- 每台设备独立公告栏（双击编辑）
- HBM 悬停或键盘聚焦即时显示详细容量；运行模型的 PID 支持图标一键复制

## 文档导航

| 你是谁 / 要做什么 | 看哪里 |
| --- | --- |
| 使用网页排期、接入表格 Agent、调用排期 API | [docs/schedules.md](docs/schedules.md) |
| 部署、升级、日常运维本面板 | 本文档（README） |
| 排查部署期问题（构建失败 / 容器退出 / 断连 / 解析失败） | 本文档「排错」一节 |
| 排查运行期采集问题（模型不显示 / 容器名显示「宿主」） | [SKILL/npu-smi-web-ops/SKILL.md](SKILL/npu-smi-web-ops/SKILL.md) |
| 找运维材料（主机凭据 / 环境清单） | 本文档「运维材料」一节 → 本地 `ops/` 目录 |
| AI agent 运维本面板 | [SKILL/npu-smi-web-ops/SKILL.md](SKILL/npu-smi-web-ops/SKILL.md) |

## 目录结构

```
npu-smi-web/
├── server.js             # 后端: SSH 轮询 + HTTP API
├── schedule-store.js     # 排期快照同步、查询与原子持久化
├── static/               # 前端页面
├── agent/                # Agent 标准化快照同步脚本与示例
├── docs/schedules.md     # 排期使用与 API 文档
├── config.example.json   # 配置模板 (复制为 config.json 后填写)
├── scripts/
│   └── npu-monitor.sh    # 键值版 npu-smi 输出转换脚本 (需安装到各 NPU 主机)
├── Dockerfile            # node:22-alpine 镜像
├── SKILL/                # AI agent 运维技能手册
└── data/                 # 运行时持久化 (queue / announcements / schedules, 不入库)
```

## 架构

```
浏览器 ──HTTP:8000──> npu-smi-web 容器 (Node.js)
                          │ SSH:22
                          ▼
              各 NPU 宿主机: /usr/local/bin/npu-monitor.sh
                          │
                          ▼
                  npu-smi (CANN toolkit)
```

### 刷新与负载控制

- 默认通过 `/api/events` 使用 SSE：初始返回完整监控快照，之后仅在 NPU、模型或公告的实际展示内容变化时推送，不再周期请求 API。
- 隐藏标签页会断开 SSE，恢复可见时重新获取最新快照；25 秒注释心跳仅用于维持连接。SSE 不可用或占用功能开启时，降级为 5 秒状态 / 10 秒辅助信息轮询。
- 前端按主机的语义签名跳过未变化卡片，只替换内容真正变化的 DOM 区域，不打断公告编辑；历史表单输入同样受保护。
- API 使用弱 ETag / 304 复用未变化的语义数据；`/api/dashboard?hostsOnly=1` 只返回 NPU 状态。
- 服务端跨客户端复用已序列化快照，同轮更新合并广播，慢客户端不会累积发送缓冲；队列和公告使用内存写穿缓存，直接手工修改 `data/` 后需重启进程才能重新加载。
- 每台主机的状态、模型采集均为单飞，超时期间不会叠加 SSH 连接；单路命令输出限制为 256 KiB，私钥只在首次使用时读取。

监控 web 与 NPU 宿主机之间通过 **SSH** 采集，需要：
- web 所在服务器能 SSH 到每台 NPU 主机（密码或密钥认证）
- NPU 主机上有 `npu-smi` 命令（CANN toolkit）

---

## 部署指导（详细步骤）

以下以面板部署机部署、监控一台 NPU 主机为例。

### 0. 前置准备

| 项 | 说明 |
| --- | --- |
| 镜像 | 宿主机已有 `node:22-alpine`（或可拉取）。若需代理，见步骤 3 |
| Docker | 宿主机安装 docker，且当前用户有权限（或用 root） |
| 网络 | 监控容器 → NPU 主机 22 端口可达：`timeout 5 bash -c 'cat < /dev/null > /dev/tcp/<host>/22' && echo OPEN` |
| npu-smi 版本 | 先确认输出格式，决定 `command` 配置（见步骤 5） |

### 1. 同步代码

将项目目录完整拷贝到宿主机，例如 `/home/<user>/npu-smi-web`（**必须保留 `scripts/` 与 `static/`**）。

### 2. 准备配置

```bash
cd /home/<user>/npu-smi-web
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
| `command` | | 采集命令，建议 `timeout 10 npu-smi info -t 5`；键值版 npu-smi 用 `timeout 10 /usr/local/bin/npu-monitor.sh`（见步骤 5） |

> ⚠️ `config.json` 含密码，已在 `.gitignore` 中，**不要提交入库**。

### 3. 构建镜像

```bash
cd /home/<user>/npu-smi-web
docker build --build-arg TARGETPLATFORM=linux/arm64 -t npu-smi-web:latest .
```

- `TARGETPLATFORM` 按宿主机架构填 `linux/arm64`（aarch64）或 `linux/amd64`。不填会报 `invalid argument`。
- 若构建需走代理（npm 拉包），追加：

```bash
docker build \
  --build-arg TARGETPLATFORM=linux/arm64 \
  --build-arg http_proxy="http://user:pass@proxy:port" \
  --build-arg https_proxy="http://user:pass@proxy:port" \
  --build-arg no_proxy="127.0.0.1,*.huawei.com,localhost,local,.local,inhuawei.com" \
  -t npu-smi-web:latest .
```

> 代理是自签名证书时，Dockerfile 已内置 `npm config set strict-ssl false`。
> `apk add python3 make g++` 已从 Dockerfile 移除：express/ssh2 为纯 JS，无需编译；且 apk 经代理下载 APKINDEX 易损坏。
> 构建较慢属正常，耐心等待 `Successfully tagged`。

### 4. 启动容器

```bash
mkdir -p /var/lib/npu-smi-web          # 持久化目录 (排队/公告/排期数据)
docker run -d --name npu-smi-web --restart=unless-stopped \
  -p 8000:8000 \
  -v /var/lib/npu-smi-web:/app/data \
  npu-smi-web:latest
```

- 端口：宿主机 `8000` 映射容器 `8000`。冲突时改 `-p <其他端口>:8000`。
- 数据：`data/` 挂载到宿主机目录，容器删除重建后排队、公告与表格排期不丢。
- 容器默认以 `node` 用户运行（镜像内 `USER node`），`/app` 内代码只读，改配置需重建镜像或 `docker cp`（`data/` 例外，已挂载）。

**验证**：

```bash
docker ps --filter name=npu-smi-web
curl -s http://localhost:8000/api/hosts    # 应返回 hosts 状态
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8000/   # 200
```

浏览器访问 `http://<宿主机IP>:8000`。

### 5. 配置 npu-smi 采集命令（关键，易错）

不同 npu-smi 版本输出格式不同，web 端解析器只认 `|` 管道表格（表头含 `AICore` 或 `HBM`）。

**先在 NPU 主机上确认格式**：

```bash
npu-smi info -t 5        # ① 旧版表格版: 可用, command 填 timeout 10 npu-smi info -t 5
npu-smi info -t usages -i 0   # ② 键值版 (Ascend910): 输出 "Key : Value", 解析器无法直接识别
```

**② 键值版必须使用转换脚本** `scripts/npu-monitor.sh`，将其安装到每台 NPU 主机：

```bash
# 在任意能 SSH 到 NPU 主机的机器上 (含监控容器)
scp scripts/npu-monitor.sh root@<npu-host>:/usr/local/bin/npu-monitor.sh
ssh root@<npu-host> chmod +x /usr/local/bin/npu-monitor.sh
```

验证脚本输出：

```bash
ssh root@<npu-host> /usr/local/bin/npu-monitor.sh
# 应输出:
# | NPU-ID | AICore(%) | HBM-Usage(MB) |
# | 0 | 0 | 3276 / 65536 |  ...
```

然后在 `config.json` 中将该主机 `command` 设为 `timeout 10 /usr/local/bin/npu-monitor.sh`。

> 无论哪种格式，`command` 都建议包一层 `timeout 10`：远端命令 10 秒未返回则自杀（先于服务端 12 秒连接超时），避免宿主机上残留挂死的采集进程。

### 6. 更新代码/配置后重新部署

```bash
# 1) 重新同步代码到宿主机
# 2) 重建镜像 (配置改动时 config.json 也需在镜像内, 或用 docker cp 覆盖)
docker build --build-arg TARGETPLATFORM=linux/arm64 -t npu-smi-web:latest .
# 3) 重建容器
docker rm -f npu-smi-web
docker run -d --name npu-smi-web --restart=unless-stopped \
  -p 8000:8000 -v /var/lib/npu-smi-web:/app/data npu-smi-web:latest
```

通过页面或 API 修改排队/公告无需重建，立即生效并写回 `data/`；表格 Agent 同步排期同样无需重建。直接手工修改排队/公告 JSON 文件后需重启进程；排期应通过快照 API 更新，不要手工编辑。

## 日常运维

| 操作 | 命令 |
| --- | --- |
| 查看状态 | `docker ps --filter name=npu-smi-web` |
| 查看日志 | `docker logs -f npu-smi-web` |
| 重启 | `docker restart npu-smi-web` |
| 停止/删除 | `docker rm -f npu-smi-web`（`data/` 已挂载，数据不丢） |
| 备份数据 | `cp -r /var/lib/npu-smi-web /backup/` |

## 本地回归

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

## 排错

| 现象 | 排查 |
| --- | --- |
| `badge` 显示「已断连」 | 检查容器→NPU 主机 22 端口连通；检查用户名/密码；npu-smi 是否在该主机 PATH 中 |
| 显示「解析失败」且 raw 是 `Usage:` 帮助文本 | `npu-smi info -t 5` 不受支持，改用 `npu-monitor.sh`（步骤 5） |
| 显示「解析失败」且 raw 是键值文本 | 同左：确认 command 指向 `timeout 10 /usr/local/bin/npu-monitor.sh` |
| 镜像构建报 `invalid argument` | 补 `--build-arg TARGETPLATFORM=linux/<arch>` |
| 构建时 npm 报 `SELF_SIGNED_CERT_IN_CHAIN` | 代理中间人证书，Dockerfile 已含 `strict-ssl false` |
| 容器启动即退出 | `docker logs npu-smi-web` 看报错；确认 8000 未被占用 |
| 排队数据丢失 | 检查 `-v` 挂载是否正确；`/app/data` 是否可写 |
| 偶发断连，且 NPU 主机上残留多个挂死的 `npu-smi` 进程 | 采集命令阻塞，`command` 未包 `timeout`，改为 `timeout 10 ...`（步骤 5） |

> 运行期采集问题（模型不显示、模型名为空、容器名显示「宿主」）不在此表，见 [SKILL/npu-smi-web-ops/SKILL.md](SKILL/npu-smi-web-ops/SKILL.md) 的故障模式表。

## config.example.json 说明

详见文件内 `_说明` 字段。认证方式二选一：填 `password` 或 `key_path`。

## 运维材料（ops/）

环境清单、主机凭据、运维手册等运维材料存放在**本地** `ops/` 目录，已被 `.gitignore` 与 `.dockerignore` 排除，**不入库、不进镜像、严禁上传公网**。

- 本机存在 `ops/`：一切运维以其 `README.md` 为入口，harness 位于 `ops/harness/`
- 本机不存在：说明这是未附带运维材料的副本，联系管理员获取，**不要凭空猜测主机凭据**
