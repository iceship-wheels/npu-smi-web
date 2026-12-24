/**
 * NPU 实时监控 + 排队占用管理服务 (Node.js)
 *
 * - 后台每 5 秒 SSH 到各宿主机执行 npu-smi 命令, 解析各卡 HBM / AI Core 占用
 * - 维护每台设备的排队占用列表 (未来一周, 过期自动删除, 落盘持久化)
 */
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const express = require("express");
const { Client } = require("ssh2");
const { StringDecoder } = require("string_decoder");
const { ScheduleStore, ScheduleError } = require("./schedule-store");

const BASE_DIR = __dirname;
const CONFIG = JSON.parse(fs.readFileSync(path.join(BASE_DIR, "config.json"), "utf-8"));
const DATA_DIR = path.join(BASE_DIR, "data");
const QUEUE_FILE = path.join(DATA_DIR, "queue.json");
const ANN_FILE = path.join(DATA_DIR, "announcements.json");
const scheduleStore = new ScheduleStore({
  dataDir: DATA_DIR,
  timeZone: CONFIG.schedule_timezone || process.env.TZ || "Asia/Shanghai",
});

const POLL_INTERVAL = 5 * 1000; // NPU 状态轮询间隔
const MODELS_INTERVAL = 30 * 1000; // 运行模型采集间隔
const MAX_FUTURE_DAYS = 7;      // 只能排未来一周
const MAX_OUTPUT_BYTES = 256 * 1024; // 限制异常命令输出，避免单主机无限占用内存
const MAX_RAW_RETAINED = 16 * 1024;  // HTTP 仅展示末尾 2KB，完整输出无需常驻内存

const HOSTS = {};
for (const h of CONFIG.hosts || []) HOSTS[h.name] = h;
const PRIVATE_KEYS = new Map();

function sshOptions(cfg) {
  let privateKey;
  if (cfg.key_path) {
    if (!PRIVATE_KEYS.has(cfg.key_path)) PRIVATE_KEYS.set(cfg.key_path, fs.readFileSync(cfg.key_path));
    privateKey = PRIVATE_KEYS.get(cfg.key_path);
  }
  return {
    host: cfg.host,
    port: cfg.port || 22,
    username: cfg.username,
    readyTimeout: 8000,
    ...(cfg.key_path ? { privateKey } : { password: cfg.password || "" }),
  };
}

function collectOutput(stream) {
  const decoder = new StringDecoder("utf8");
  const chunks = [];
  let size = 0;
  stream.on("data", (data) => {
    if (size >= MAX_OUTPUT_BYTES) return;
    const chunk = Buffer.from(data).subarray(0, MAX_OUTPUT_BYTES - size);
    size += chunk.length;
    chunks.push(decoder.write(chunk));
  });
  return () => chunks.join("") + decoder.end();
}

// config.json 中 "disabled": true 的主机完全不参与轮询与模型采集, 面板显示为"已停用"。
// 用途: 该主机凭据已失效/暂不接入时, 避免每 5s 反复重连产生无谓的失败认证日志。
function isDisabled(name) {
  return !!(HOSTS[name] && HOSTS[name].disabled);
}

// ---------------------------------------------------------------- 工具函数

function nowIso() {
  return new Date().toISOString();
}

function isValidLocalDT(s) {
  return typeof s === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(s) && !isNaN(new Date(s).getTime());
}

// ---------------------------------------------------------------- npu-smi 输出解析

/**
 * 解析 npu-smi 表格输出, 提取每张卡的 AI Core(%) 和 HBM 用量(MB).
 * 兼容任意表头含 AICore / HBM 关键字的表格, 如:
 *   | NPU-ID | AICore(%) | HBM-Usage(MB) |
 *   | 0      | 12        | 703 / 32768   |
 */
function parseNpuTable(text) {
  const lines = text.split("\n").filter((l) => l.trim().startsWith("|"));
  let header = null, headerIdx = -1;
  for (let i = 0; i < lines.length; i++) {
    const cols = lines[i].split("|").slice(1, -1).map((c) => c.trim());
    const joined = cols.join(" ").toLowerCase();
    if (joined.includes("aicore") || joined.includes("hbm")) {
      header = cols.map((c) => c.toLowerCase());
      headerIdx = i;
      break;
    }
  }
  if (!header) return null;

  const chips = [];
  for (const line of lines.slice(headerIdx + 1)) {
    const cols = line.split("|").slice(1, -1).map((c) => c.trim());
    if (!cols.length || !/^\d+$/.test(cols[0])) continue;
    const chip = { id: parseInt(cols[0], 10), aicore: null, hbm_used: null, hbm_total: null };
    for (let j = 1; j < header.length && j < cols.length; j++) {
      if (header[j].includes("aicore")) {
        const m = cols[j].match(/[\d.]+/);
        chip.aicore = m ? parseFloat(m[0]) : 0;
      } else if (header[j].includes("hbm") || header[j].includes("memory")) {
        const nums = cols[j].match(/[\d.]+/g) || [];
        if (nums.length) {
          chip.hbm_used = parseFloat(nums[0]);
          if (nums.length > 1) chip.hbm_total = parseFloat(nums[1]);
        }
      }
    }
    if (chip.aicore !== null || chip.hbm_used !== null) chips.push(chip);
  }
  return chips.length ? chips : null;
}

// ---------------------------------------------------------------- NPU 状态采集

const RETRY_LIMIT = 5; // 连续失败(断连/解析失败)次数达到该值才标记为不可用, 期间保留上次成功状态

const status = {};
let hostSnapshotCache = null;

function monitorStatusSignature(s) {
  return JSON.stringify([s.connected, !!s.disabled, s.error, s.chips || [], s.raw || "", s.models || []]);
}

for (const name of Object.keys(HOSTS)) {
  if (isDisabled(name)) {
    status[name] = { connected: false, error: "已停用(不再轮询)", chips: [], raw: "", updated_at: null, consecutive_failures: 0, models: [], disabled: true };
  } else {
    status[name] = { connected: false, error: null, chips: [], raw: "", updated_at: null, consecutive_failures: 0, models: [] };
  }
}

function pollHost(name) {
  const cfg = HOSTS[name];
  return new Promise((resolve) => {
    let settled = false;
    const conn = new Client();
    const done = (result) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      try { conn.end(); } catch (_) { /* ignore */ }
      const prev = status[name];
      const previousSignature = monitorStatusSignature(prev);
      const ok = result.connected && (result.chips?.length || 0) > 0;
      if (ok) {
        status[name] = { ...result, updated_at: nowIso(), consecutive_failures: 0, models: status[name].models };
      } else {
        const fails = (prev.consecutive_failures || 0) + 1;
        if (fails >= RETRY_LIMIT) {
          status[name] = { ...result, updated_at: nowIso(), consecutive_failures: fails, models: prev.models };
        } else {
          status[name] = { ...prev, consecutive_failures: fails };
        }
      }
      hostSnapshotCache = null;
      if (monitorStatusSignature(status[name]) !== previousSignature) scheduleMonitorBroadcast();
      resolve();
    };
    const timer = setTimeout(() => done({ connected: false, error: "连接超时", chips: [], raw: "" }), 12000);
    conn
      .on("ready", () => {
        conn.exec(cfg.command || "npu-smi info -t 5", (err, stream) => {
          if (err) return done({ connected: false, error: String(err), chips: [], raw: "" });
          const readOut = collectOutput(stream);
          const readErr = collectOutput(stream.stderr);
          stream.on("close", () => {
            const out = readOut(), errOut = readErr();
            const chips = parseNpuTable(out);
            if (chips) done({ connected: true, error: null, chips, raw: "" });
            else done({ connected: true, error: "解析失败(无法识别 npu-smi 输出)", chips: [], raw: (out + "\n" + errOut).trim().slice(-MAX_RAW_RETAINED) });
          });
        });
      })
      .on("error", (e) => done({ connected: false, error: String(e), chips: [], raw: "" }))
      .connect(sshOptions(cfg));
  });
}

const hostsPolling = new Set();
function pollAll() {
  for (const name of Object.keys(HOSTS)) {
    if (isDisabled(name) || hostsPolling.has(name)) continue;
    hostsPolling.add(name);
    pollHost(name).finally(() => hostsPolling.delete(name)).catch(() => { /* 单机失败保留上次状态 */ });
  }
}
pollAll();
setInterval(pollAll, POLL_INTERVAL);

// ---------------------------------------------------------------- 运行模型采集

/**
 * 解析模型采集输出, 提取每个推理服务的 模型名/容器名/PID/运行时长.
 * 采集命令分段输出:
 *   @PS   ps -eo pid,etime,args | grep "sglang.launch_server" 或 "sglang serve" (宿主进程)
 *   @DC   docker ps --format "{{.Names}}|{{.ID}}"
 *   @CG   <pid> <容器ID>  (从 /proc/<pid>/cgroup 提取)
 *   @CT   docker top 容器内扫描: <容器内pid>\t<etime>\t<容器名>\t<args>
 *         (用于容器 PID namespace 隔离, 宿主 ps 看不到容器内进程的场景)
 */
function parseModels(text) {
  const psLines = [], dcLines = [], cgLines = [], ctLines = [];
  let cur = null;
  for (const line of String(text || "").split("\n")) {
    const t = line.trim();
    if (t === "@PS") cur = psLines;
    else if (t === "@DC") cur = dcLines;
    else if (t === "@CG") cur = cgLines;
    else if (t === "@CT") cur = ctLines;
    else if (cur && t) cur.push(t);
  }
  const dcMap = {};
  for (const l of dcLines) {
    const idx = l.indexOf("|");
    if (idx > 0) dcMap[l.slice(idx + 1).trim().slice(0, 12).toLowerCase()] = l.slice(0, idx).trim();
  }
  const cgMap = {};
  for (const l of cgLines) {
    const m = l.match(/^(\d+)\s+([0-9a-f]{6,64})$/i);
    if (m) cgMap[m[1]] = m[2].toLowerCase();
  }
  const models = [];
  const seen = new Set();
  const push = (model, container, pid, uptime) => {
    const key = model + "|" + container;
    if (seen.has(key)) return;
    seen.add(key);
    models.push({ model: model.replace(/\/+$/, "").split("/").pop(), container, pid: parseInt(pid, 10), uptime });
  };
  for (const l of psLines) {
    const m = l.match(/^(\d+)\s+(\S+)\s+(.*)$/);
    if (!m) continue;
    const pid = m[1], etime = m[2], args = m[3];
    const mp = args.match(/--model(?:-path)?\s+(\S+)/);
    if (!mp) continue;
    const cid = cgMap[pid];
    const container = (cid && dcMap[cid.slice(0, 12)]) || "宿主";
    push(mp[1], container, pid, etime);
  }
  for (const l of ctLines) {
    const parts = l.split("\t");
    if (parts.length < 4) continue;
    const pid = parts[0], etime = parts[1], container = parts[2], args = parts.slice(3).join(" ");
    const mp = args.match(/--model(?:-path)?\s+(\S+)/);
    if (!mp) continue;
    push(mp[1], container, pid, etime);
  }
  return { models };
}

function pollModels(name) {
  const cfg = HOSTS[name];
  return new Promise((resolve) => {
    let settled = false;
    const conn = new Client();
    const done = (result) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      try { conn.end(); } catch (_) { /* ignore */ }
      const previousSignature = monitorStatusSignature(status[name]);
      status[name] = { ...status[name], ...result };
      hostSnapshotCache = null;
      if (monitorStatusSignature(status[name]) !== previousSignature) scheduleMonitorBroadcast();
      resolve();
    };
    const timer = setTimeout(() => done({}), 15000);
    const cmd = [
      'echo "@PS"; ps -eo pid,etime,args | grep -E "sglang(\\.launch_server| serve)" | grep -v grep',
      'echo "@DC"; docker ps --format "{{.Names}}|{{.ID}}"',
      'echo "@CG"; for p in $(pgrep -f "sglang\\.launch_server|sglang serve"); do echo "$p $(grep -oE "docker[-/][0-9a-f]{12,}" /proc/$p/cgroup 2>/dev/null | head -1 | cut -c 8-)"; done',
      'echo "@CT"; for c in $(docker ps --format "{{.Names}}"); do docker top "$c" -eo pid,etime,args 2>/dev/null | awk -v c="$c" \'NR>1 && ($0 ~ /sglang\\.launch_server/ || $0 ~ /sglang serve/) { pid=$1; et=$2; sub(/^[^ \\t]+[ \\t]+[^ \\t]+[ \\t]+/, ""); print pid"\\t"et"\\t"c"\\t"$0 }\'; done',
    ].join("; ");
    conn
      .on("ready", () => {
        conn.exec(cmd, (err, stream) => {
          if (err) return done({});
          const readOut = collectOutput(stream);
          stream.stderr.on("data", () => {});
          stream.on("close", () => done(parseModels(readOut())));
        });
      })
      .on("error", () => done({}))
      .connect(sshOptions(cfg));
  });
}

const modelsPolling = new Set();
function pollModelsAll() {
  for (const name of Object.keys(HOSTS)) {
    if (isDisabled(name) || modelsPolling.has(name)) continue;
    modelsPolling.add(name);
    pollModels(name).finally(() => modelsPolling.delete(name)).catch(() => { /* 单机失败保留上次模型 */ });
  }
}
pollModelsAll();
setInterval(pollModelsAll, MODELS_INTERVAL);

// ---------------------------------------------------------------- 排队占用管理

function loadQueue() {
  try {
    return JSON.parse(fs.readFileSync(QUEUE_FILE, "utf-8"));
  } catch (_) {
    return [];
  }
}

function saveQueue(q) {
  fs.mkdirSync(DATA_DIR, { recursive: true });
  fs.writeFileSync(QUEUE_FILE, JSON.stringify(q, null, 2), "utf-8");
  queueCache = q;
  queueViewCache = null;
  queueSnapshotCache = null;
  dashboardSnapshotCache = null;
}

/** 删除超过结束时间的占用 */
function cleanup(q) {
  const now = Date.now();
  const kept = q.filter((e) => new Date(e.end).getTime() >= now);
  if (kept.length !== q.length) saveQueue(kept);
  return kept;
}

function getQueue() {
  return cleanup(queueCache);
}

/** 解析卡范围文本, 返回卡号数组; 返回 null 表示全部/无法解析(保守视为全部) */
function parseCards(text) {
  const t = String(text || "").trim().toLowerCase();
  if (!t || ["all", "*", "全部", "所有"].includes(t)) return null;
  const cards = new Set();
  for (const part of t.split(/[,，;；\s]+/)) {
    const m = part.match(/^(\d+)-(\d+)$/);
    if (m) {
      for (let i = +m[1]; i <= +m[2]; i++) cards.add(i);
    } else if (/^\d+$/.test(part)) {
      cards.add(parseInt(part, 10));
    } else {
      return null;
    }
  }
  return [...cards];
}

/** 两请求时间与卡范围是否重叠 */
function overlap(a, b) {
  if (a.host !== b.host) return false;
  if (!(new Date(a.start) < new Date(b.end) && new Date(b.start) < new Date(a.end))) return false;
  const ca = parseCards(a.cards), cb = parseCards(b.cards);
  if (!ca || !cb) return true;
  return ca.some((c) => cb.includes(c));
}

// ---------------------------------------------------------------- 公告栏

function loadAnn() {
  try {
    return JSON.parse(fs.readFileSync(ANN_FILE, "utf-8"));
  } catch (_) {
    return {};
  }
}

function saveAnn(a) {
  fs.mkdirSync(DATA_DIR, { recursive: true });
  fs.writeFileSync(ANN_FILE, JSON.stringify(a, null, 2), "utf-8");
  announcementsCache = a;
  announcementSnapshotCache = null;
  dashboardSnapshotCache = null;
  scheduleMonitorBroadcast();
}

// ---------------------------------------------------------------- HTTP 服务

// 磁盘只在启动和写操作时访问；读取不再阻塞 Node 的唯一事件循环。
let queueCache = loadQueue();
let announcementsCache = loadAnn();
let queueViewCache = null;
let queueViewValidUntil = 0;
let queueSnapshotCache = null;
let announcementSnapshotCache = null;
let dashboardSnapshotCache = null;

function makeSnapshot(json, etagSource, withNow = null) {
  return { json, etag: `W/"${crypto.createHash("sha1").update(etagSource).digest("base64url")}"`, withNow };
}

function sendSnapshot(req, res, snapshot) {
  res.set("Cache-Control", "no-cache");
  res.set("ETag", snapshot.etag);
  if (req.fresh) return res.status(304).end();
  res.type("application/json").send(snapshot.withNow ? snapshot.withNow() : snapshot.json);
}

function getHostSnapshot() {
  if (hostSnapshotCache) return hostSnapshotCache;
  const hosts = {};
  for (const [name, s] of Object.entries(status)) {
    hosts[name] = {
      address: HOSTS[name].host,
      connected: s.connected,
      disabled: !!s.disabled,
      error: s.error,
      chips: s.chips,
      updated_at: s.updated_at,
      raw: s.connected && !s.error ? "" : String(s.raw || "").slice(-2000),
      models: s.models || [],
    };
  }
  const hostsJSON = JSON.stringify(hosts);
  // updated_at 只表示采集时间，不影响面板内容；弱 ETag 允许相同遥测复用缓存。
  const semanticJSON = JSON.stringify(hosts, (key, value) => key === "updated_at" ? undefined : value);
  const withNow = () => `{"now":${JSON.stringify(nowIso())},"hosts":${hostsJSON}}`;
  hostSnapshotCache = {
    hostsJSON,
    semanticJSON,
    // 旧接口保留 updated_at 的条件请求语义；新面板接口可按内容复用弱缓存。
    snapshot: makeSnapshot(withNow(), hostsJSON, withNow),
    hostsOnlySnapshot: makeSnapshot(`{"hosts":${hostsJSON}}`, semanticJSON),
  };
  return hostSnapshotCache;
}

function getQueueView() {
  const now = Date.now();
  if (queueViewCache && now < queueViewValidUntil) return queueViewCache;
  const queue = getQueue()
    .map((e) => ({
      ...e,
      active: new Date(e.start).getTime() <= now && now < new Date(e.end).getTime(),
    }))
    .sort((a, b) => (a.host === b.host ? a.start.localeCompare(b.start) : a.host.localeCompare(b.host)));
  queueViewValidUntil = Infinity;
  for (const e of queue) {
    const start = new Date(e.start).getTime();
    const end = new Date(e.end).getTime();
    if (start > now) queueViewValidUntil = Math.min(queueViewValidUntil, start);
    if (end > now) queueViewValidUntil = Math.min(queueViewValidUntil, end);
  }
  queueViewCache = queue;
  queueSnapshotCache = null;
  dashboardSnapshotCache = null;
  return queueViewCache;
}

function getQueueSnapshot(view) {
  if (queueSnapshotCache && queueSnapshotCache.view === view) return queueSnapshotCache.snapshot;
  const queueJSON = JSON.stringify(view);
  const withNow = () => `{"now":${JSON.stringify(nowIso())},"queue":${queueJSON}}`;
  const snapshot = makeSnapshot(withNow(), queueJSON, withNow);
  queueSnapshotCache = { view, snapshot, queueJSON };
  return snapshot;
}

function getAnnouncementSnapshot() {
  if (announcementSnapshotCache) return announcementSnapshotCache;
  const json = JSON.stringify(announcementsCache);
  announcementSnapshotCache = makeSnapshot(json, json);
  return announcementSnapshotCache;
}

function getDashboardSnapshot() {
  const host = getHostSnapshot();
  const view = getQueueView();
  getQueueSnapshot(view);
  const ann = getAnnouncementSnapshot();
  if (dashboardSnapshotCache && dashboardSnapshotCache.host === host &&
      dashboardSnapshotCache.view === view && dashboardSnapshotCache.ann === ann) {
    return dashboardSnapshotCache.snapshot;
  }
  const json = `{"hosts":${host.hostsJSON},"queue":${queueSnapshotCache.queueJSON},"announcements":${ann.json}}`;
  const snapshot = makeSnapshot(json, host.semanticJSON + queueSnapshotCache.queueJSON + ann.json);
  dashboardSnapshotCache = { host, view, ann, snapshot };
  return snapshot;
}

// 面板推送不包含已关闭的占用功能；仅在实际展示内容变化时广播。
let monitorSnapshotCache = null;
function getMonitorSnapshot() {
  const host = getHostSnapshot();
  const ann = getAnnouncementSnapshot();
  if (monitorSnapshotCache && monitorSnapshotCache.host === host && monitorSnapshotCache.ann === ann) {
    return monitorSnapshotCache.snapshot;
  }
  const json = `{"hosts":${host.hostsJSON},"announcements":${ann.json}}`;
  const snapshot = makeSnapshot(json, host.semanticJSON + ann.json);
  monitorSnapshotCache = { host, ann, snapshot };
  return snapshot;
}

const monitorClients = new Map(); // response -> 该客户端最后成功收到的语义版本
let monitorBroadcastTimer = null;

function writeMonitorChunk(res, chunk) {
  if (res.destroyed || res.writableEnded) return false;
  try {
    const ok = res.write(chunk);
    // 不让慢客户端阻塞事件循环或累积无限发送缓冲；浏览器会自动重连。
    if (!ok) res.end();
    return ok;
  } catch (_) {
    return false;
  }
}

function broadcastMonitor() {
  monitorBroadcastTimer = null;
  if (!monitorClients.size) return;
  const snapshot = getMonitorSnapshot();
  const event = `data: ${snapshot.json}\n\n`;
  for (const [res, lastETag] of monitorClients) {
    if (lastETag === snapshot.etag) continue;
    if (writeMonitorChunk(res, event)) monitorClients.set(res, snapshot.etag);
    else monitorClients.delete(res);
  }
}

function scheduleMonitorBroadcast() {
  if (!monitorClients.size || monitorBroadcastTimer) return;
  // 合并同一轮各主机几乎同时完成的更新，避免发送中间状态。
  monitorBroadcastTimer = setTimeout(broadcastMonitor, 40);
}

setInterval(() => {
  for (const res of monitorClients.keys()) {
    if (!writeMonitorChunk(res, ": keepalive\n\n")) monitorClients.delete(res);
  }
}, 25000).unref();

const app = express();
app.use(express.json({ limit: "2mb" }));
app.use("/static", express.static(path.join(BASE_DIR, "static")));

function sendScheduleError(res, error) {
  const known = error instanceof ScheduleError;
  if (!known) console.error("排期 API 内部错误:", error);
  const status = known ? error.status : 500;
  res.status(status).json({
    success: false,
    error: {
      code: known ? error.code : "INTERNAL_ERROR",
      message: known ? error.message : "服务端内部错误",
      ...(known && error.details ? { details: error.details } : {}),
    },
  });
}

app.post("/api/v1/schedules/sync", (req, res) => {
  try {
    res.json(scheduleStore.sync(req.body));
  } catch (error) {
    sendScheduleError(res, error);
  }
});

app.get("/api/v1/schedules", (req, res) => {
  try {
    res.set("Cache-Control", "no-store");
    res.json(scheduleStore.query(req.query));
  } catch (error) {
    sendScheduleError(res, error);
  }
});

app.get("/api/announcements", (req, res) => sendSnapshot(req, res, getAnnouncementSnapshot()));
app.get("/api/events", (req, res) => {
  res.writeHead(200, {
    "Content-Type": "text/event-stream; charset=utf-8",
    "Cache-Control": "no-cache, no-transform",
    Connection: "keep-alive",
    "X-Accel-Buffering": "no",
  });
  const snapshot = getMonitorSnapshot();
  // 每个客户端独立记录水位，避免新连接或 ABA 状态回退让其他连接漏事件。
  if (writeMonitorChunk(res, `data: ${snapshot.json}\n\n`)) monitorClients.set(res, snapshot.etag);
  req.on("close", () => monitorClients.delete(res));
});
app.get("/api/dashboard", (req, res) => sendSnapshot(req, res,
  req.query.hostsOnly === "1" ? getHostSnapshot().hostsOnlySnapshot : getDashboardSnapshot()));

app.put("/api/announcements/:host", (req, res) => {
  if (!HOSTS[req.params.host]) return res.status(400).json({ detail: `未知设备: ${req.params.host}` });
  const text = String((req.body || {}).text || "").trim();
  const a = { ...announcementsCache };
  if (text) a[req.params.host] = text;
  else delete a[req.params.host];
  saveAnn(a);
  res.json({ ok: true, announcements: a });
});

app.get("/", (_req, res) => res.sendFile(path.join(BASE_DIR, "static", "index.html")));

app.get("/api/hosts", (req, res) => sendSnapshot(req, res, getHostSnapshot().snapshot));

app.get("/api/queue", (req, res) => sendSnapshot(req, res, getQueueSnapshot(getQueueView())));

app.post("/api/queue", (req, res) => {
  const { host, cards, start, end, owner } = req.body || {};
  if (!HOSTS[host]) return res.status(400).json({ detail: `未知设备: ${host}` });
  if (!String(owner || "").trim()) return res.status(400).json({ detail: "请填写占用人" });
  if (!isValidLocalDT(start) || !isValidLocalDT(end)) return res.status(400).json({ detail: "时间格式错误" });

  const s = new Date(start), e = new Date(end), now = new Date();
  if (s >= e) return res.status(400).json({ detail: "开始时间必须早于结束时间" });
  if (e <= now) return res.status(400).json({ detail: "结束时间已过期" });
  if (e > new Date(now.getTime() + MAX_FUTURE_DAYS * 86400000)) {
    return res.status(400).json({ detail: `只能排未来 ${MAX_FUTURE_DAYS} 天内的占用` });
  }

  const entry = {
    id: crypto.randomBytes(6).toString("hex"),
    host,
    cards: String(cards || "").trim() || "全部",
    start, end,
    owner: String(owner).trim(),
    created_at: nowIso(),
  };
  const q = [...getQueue()];
  const overlaps = q.filter((o) => overlap(entry, o));
  q.push(entry);
  saveQueue(q);
  res.json({ entry, overlaps });
});

app.delete("/api/queue/:id", (req, res) => {
  const q = getQueue();
  const kept = q.filter((e) => e.id !== req.params.id);
  if (kept.length === q.length) return res.status(404).json({ detail: "记录不存在" });
  saveQueue(kept);
  res.json({ ok: true });
});

// JSON 解析错误也使用统一错误结构，避免 Agent 收到 Express 默认 HTML 错误页。
app.use((error, _req, res, next) => {
  if (error && error.type === "entity.too.large") {
    return sendScheduleError(res, new ScheduleError(413, "PAYLOAD_TOO_LARGE", "JSON 请求体超过 2MB 限制"));
  }
  if (error instanceof SyntaxError && error.status === 400 && "body" in error) {
    return sendScheduleError(res, new ScheduleError(400, "INVALID_JSON", "请求体不是有效 JSON"));
  }
  next(error);
});

const PORT = CONFIG.port || 8000;
app.listen(PORT, () => {
  console.log(`NPU monitor 已启动: http://localhost:${PORT}`);
});
