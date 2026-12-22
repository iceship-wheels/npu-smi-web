---
name: npu-smi-web-ops
description: Use when operating, debugging, or extending the npu-smi-web NPU monitoring dashboard — deploying/updating it, troubleshooting missing or incorrect host/model status, or modifying SSH polling, model collection, or timezone handling.
---

# npu-smi-web 运维

## Overview

Node.js 监控面板:每 5s SSH 轮询 NPU 主机采集卡占用,每 30s 独立采集运行模型。部署在 `node:22-alpine` 容器,数据持久化于 `data/`(挂载卷)。

## 职责边界

AI agent 运维本面板的速查手册。

**管**:
- 运行期采集故障: 模型不显示 / 模型名为空 / 容器名显示"宿主" / 断连与解析失败反复出现
- 采集机制改动: SSH 轮询、模型采集、重试、时区 (改前必读对应章节)
- agent 视角的部署/更新速查

**不管** (去仓库根 README.md):
- 面向人的完整部署手册 (前置准备/配置/构建/启动)
- 部署期排错 (构建失败/容器退出/挂载丢失)

主机凭据等运维材料在本地 `ops/` 目录 (不入库), 详见 README「运维材料」一节。

## 模型采集 (server.js parseModels / pollModels)

| 现象 | 原因 | 修复 |
| --- | --- | --- |
| 有进程但无模型 | 新版 sglang 用 `sglang serve`,采集只匹配 `sglang.launch_server` | 匹配 `grep -E "sglang(\\.launch_server\| serve)"`、`pgrep -f "sglang\\.launch_server\|sglang serve"` |
| 模型名为空 | `--model-path` 尾部带 `/`(如 `/home/weights/GLM-5.2-w8a8/`),`split("/").pop()` 得空串 | 先 `mp[1].replace(/\/+$/, "").split("/").pop()` |
| 容器名显示"宿主" | cgroup 有 `/docker/<id>`(docker 默认)与 `docker-<id>`(systemd)两种格式 | `grep -oE "docker[-/][0-9a-f]{12,}" \| head -1 \| cut -c 8-`(不可用 `tr -dc`,会残留 hex 字母) |
| 采集不到容器内进程 | 容器 PID namespace 隔离,宿主 `ps` 不可见 | 该机器当前可能真无服务;用 `docker top <容器>` 二次确认 |

**关键坑**:`pollModels` 用 `status[name] = { ...result, ..., models: status[name].models }` 保留 models 字段,否则 5s 的 `pollAll` 会覆盖清空。

## SSH 轮询与状态

- 断连/解析失败都计入 `consecutive_failures`,达 `RETRY_LIMIT`(默认 5)才置失败,期间保留上次成功状态
- 服务端 12s 连接超时只断本地连接,杀不掉远端命令;`command` 须包 `timeout 10` 让远端自杀,否则挂死进程在宿主机累积(症状: 偶发断连 + 主机上残留多个 npu-smi 进程)
- `ok = connected && chips.length > 0`
- 传输统一 UTC ISO(`new Date().toISOString()`,带 Z);前端 `new Date()` 按浏览器时区显示。勿写死时区偏移
- 服务器时钟慢时用 HTTP 响应 `Date` 头校准(NTP 可能未同步)

## 部署 / 更新

```bash
docker build --build-arg TARGETPLATFORM=linux/arm64 \
  --build-arg http_proxy=http://61.251.109.93:6688 --build-arg https_proxy=http://61.251.109.93:6688 \
  -t npu-smi-web:latest .
docker rm -f npu-smi-web
docker run -d --name npu-smi-web --restart=unless-stopped \
  -p 8080:8000 -v /home/c00931237/npu-smi-web/data:/app/data npu-smi-web:latest
```

- 镜像走代理需 `--build-arg http_proxy/https_proxy`;自签名证书 Dockerfile 已 `strict-ssl false`;代理地址 `61.251.109.93:6688`
- 容器内 `/app` 只读;快速改代码用 `docker cp 文件 npu-smi-web:/app/...` + `docker restart npu-smi-web`
- `config.json` 含密码不入库;键值版 npu-smi 用 `/usr/local/bin/npu-monitor.sh`(脚本需装到各主机)
- 端口:宿主 8080 → 容器 8000;API 在 `/api/hosts`
- **改代码后必须重建镜像再重建容器**, 勿复用旧镜像(会版本回退);重建后验证 `docker exec npu-smi-web md5sum /app/server.js` 与本地一致
- 长构建(docker build)用 `tool_exec_async` 后台跑 + `tool_job_status` 轮询, 避免 MCP 超时

## Common Mistakes

- 忘带 `grep -v grep` → 采集到自身
- 用 `tr -d "docker-/"` 或 `tr -dc "0-9a-f"` 处理容器 ID → 字母被吃或残留,docker 前缀固定 7 字符用 `cut -c 8-`
- 模型进程瞬时性:共享环境模型随跑随停,单次采样为空不代表逻辑坏,看 HBM 占用佐证
- 改代码后重建容器复用旧镜像 → **版本回退**, 容器内代码与仓库不一致(先 docker build 再重建, 用 md5 验证)
- `tool_sync_code` 同步 ops 后出现 `ops/ops/` 嵌套目录 → health-check 读旧 env.sh 报探活 000;同步后检查落点
- health-check 探活 000 但手动 curl 200 → 宿主机 `ops/env.sh` 的 `PANEL_PORT` 未同步/同步错位置
- docker build 卡在 npm install → 缺代理;用 `--build-arg http_proxy/https_proxy` 指向 `61.251.109.93:6688`
