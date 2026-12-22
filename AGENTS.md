# AGENTS.md

本文件为 AI agent / 协作者操作本仓库的强制指引。**动任何运维/排障/部署工作前，必须先读完本节。**

## 本仓库是什么

- 本仓库是 `npu-smi-web` 的**本地开发副本**（`D:\Repos\npu-smi-web`）。
- **生产部署不在本机**：面板部署在 NPU 宿主机 **61.47.19.70** 的 Docker 容器 `npu-smi-web`（宿主端口 `8080` → 容器 `8000`）。
- 在本机启动 `node server.js` 只用于本地开发，与生产无关。

## 强制前置阅读（按顺序）

1. **`ops/README.md`** — 运维手册唯一入口：拓扑、凭据来源（`ops/env.sh`）、harness 脚本清单、日常操作、排错速查。
2. **`SKILL/npu-smi-web-ops/SKILL.md`** — AI agent 运维速查：运行期采集故障、部署/更新命令、常见坑。
3. **仓库根 `README.md`** — 面向人的完整部署手册（构建/配置/排错表）。

> 排障时**先跑 `ops/harness/health-check.sh`** 一键巡检（容器/HTTP/各主机采集/排队/模型），再下结论。

## 关键事实（避免重蹈覆辙）

- 面板主机 `61.47.19.70`，容器 `npu-smi-web`，数据卷 `/home/c00931237/npu-smi-web/data`（排队/公告，重建容器不丢）。
- 宿主机代码目录 `/home/c00931237/npu-smi-web`；本仓库是本地开发副本，**改动要同步到宿主机才生效**。
- 网络拓扑：面板机可 SSH 直通 `61.47.19.*` 段（NPU 主机）；**无法**直连 `90.90.81.*` 段（GPU 主机），GPU 主机只能走 `remote-env-179` / `remote-env-182`。

## 执行通道（优先顺序）

| 操作对象 | 通道 |
| --- | --- |
| 面板主机 61.47.19.70（宿主机 shell / docker） | `remote-env-70` 的 `tool_exec`（首选），或 `ops/harness/*.sh` |
| 61.47.19.70 容器 `sgl_cqh` | `remote-env-70-sgl-cqh` |
| 61.47.19.71 容器 `sgl_cqh` | `remote-env-71-sgl-cqh` |
| GPU 主机 90.90.81.179 / 182 容器 | `remote-env-179` / `remote-env-182` |
| 跨主机批量执行（NPU 段） | `bash ops/harness/host-exec.sh <host> -- <cmd>` |

- **不要**在本机（Windows）用 `netstat`/`tasklist` 排查生产问题——那是开发机，不是部署机。
- 有现成 harness 就复用（`health-check.sh` / `deploy.sh` / `backup.sh` / `logs.sh` / `check-models.sh`），不要临时造轮子。

## 安全红线

- `ops/` 目录与 `config.json` 含全部主机密码，已 gitignore，**严禁** `git add` / `commit` / `push` / 打入镜像 / 上传公网。
- 不要凭想象编造主机凭据；以 `ops/env.sh` 与 `ops/README.md` 为准。
- 新排查出问题后，在 `ops/records/` 追加记录并在 `ops/README.md` 登记。
