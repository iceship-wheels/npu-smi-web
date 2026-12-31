/**
 * 表格排期的快照同步、查询与 JSON 文件持久化。
 * 本模块不依赖 Express，所有同步写操作都在同一个 Node.js 事件循环中原子完成。
 */
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const net = require("net");

const SCHEDULE_WINDOW_DAYS = 8;
const MAX_WINDOW_MS = SCHEDULE_WINDOW_DAYS * 24 * 60 * 60 * 1000;
const MAX_CLOCK_SKEW_MS = 5 * 60 * 1000;
const MAX_SCHEDULES = 5000;
const MAX_RECEIPTS = 1000;
const ISO_PATTERN = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?(Z|[+-]\d{2}:\d{2})$/;

class ScheduleError extends Error {
  constructor(status, code, message, details = undefined) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

function initialState() {
  return {
    version: 0,
    last_sync_id: null,
    last_scanned_at: null,
    last_synced_at: null,
    schedules: [],
    sync_receipts: {},
  };
}

function loadState(file) {
  let text;
  try {
    text = fs.readFileSync(file, "utf8");
  } catch (error) {
    if (error.code === "ENOENT") return initialState();
    throw error;
  }
  let state;
  try {
    state = JSON.parse(text);
  } catch (error) {
    throw new Error(`排期数据文件不是有效 JSON，已停止启动以避免覆盖数据: ${file}: ${error.message}`);
  }
  if (!state || !Number.isInteger(state.version) || state.version < 0 ||
      !Array.isArray(state.schedules) || !state.sync_receipts || typeof state.sync_receipts !== "object") {
    throw new Error(`排期数据文件结构无效，已停止启动以避免覆盖数据: ${file}`);
  }
  return { ...initialState(), ...state };
}

function saveState(file, state) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const temporary = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(temporary, JSON.stringify(state, null, 2), "utf8");
  fs.renameSync(temporary, file);
}

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.keys(value).sort().map((key) => [key, canonical(value[key])]));
  }
  return value;
}

function fingerprint(value) {
  return crypto.createHash("sha256").update(JSON.stringify(canonical(value))).digest("hex");
}

function iso(ms) {
  return new Date(ms).toISOString();
}

function parseTimestamp(value, field, exactHour = false) {
  if (typeof value !== "string") {
    throw new ScheduleError(400, "INVALID_FIELD", `${field} 必须是带时区的 ISO 8601 时间`, { field });
  }
  const match = ISO_PATTERN.exec(value);
  if (!match) {
    throw new ScheduleError(400, "INVALID_TIME_RANGE", `${field} 必须是带时区的 ISO 8601 时间`, { field });
  }
  const [, yearText, monthText, dayText, hourText, minuteText, secondText = "0", fraction = "0", offset] = match;
  const year = Number(yearText), month = Number(monthText), day = Number(dayText);
  const hour = Number(hourText), minute = Number(minuteText), second = Number(secondText);
  const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
  if (month < 1 || month > 12 || day < 1 || day > daysInMonth || hour > 23 || minute > 59 || second > 59) {
    throw new ScheduleError(400, "INVALID_TIME_RANGE", `${field} 不是有效的日历时间`, { field });
  }
  const offsetMatch = /^([+-])(\d{2}):(\d{2})$/.exec(offset);
  if (offsetMatch) {
    const offsetHour = Number(offsetMatch[2]), offsetMinute = Number(offsetMatch[3]);
    if (offsetHour > 14 || offsetMinute > 59 || (offsetHour === 14 && offsetMinute !== 0)) {
      throw new ScheduleError(400, "INVALID_TIME_RANGE", `${field} 的时区偏移无效`, { field });
    }
  }
  const ms = Date.parse(value);
  if (!Number.isFinite(ms)) {
    throw new ScheduleError(400, "INVALID_TIME_RANGE", `${field} 不是有效时间`, { field });
  }
  if (exactHour && (minute !== 0 || second !== 0 || Number(fraction) !== 0)) {
    throw new ScheduleError(400, "INVALID_TIME_RANGE", `${field} 必须精确到整小时`, { field });
  }
  return ms;
}

function requiredText(value, field, maxLength) {
  if (typeof value !== "string" || !value.trim() || value.length > maxLength) {
    throw new ScheduleError(400, "INVALID_FIELD", `${field} 必须是 1～${maxLength} 个字符的文本`, { field });
  }
  return value.trim();
}

function optionalText(value, field, maxLength) {
  if (value === undefined || value === null) return "";
  if (typeof value !== "string" || value.length > maxLength) {
    throw new ScheduleError(400, "INVALID_FIELD", `${field} 不能超过 ${maxLength} 个字符`, { field });
  }
  return value.trim();
}

function timeZoneParts(date, timeZone, includeTime = false) {
  const options = {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    ...(includeTime ? { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" } : {}),
  };
  const parts = new Intl.DateTimeFormat("en-US", options).formatToParts(date);
  return Object.fromEntries(parts.filter((part) => part.type !== "literal").map((part) => [part.type, Number(part.value)]));
}

function timeZoneOffset(date, timeZone) {
  const p = timeZoneParts(date, timeZone, true);
  const representedAsUTC = Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second);
  return representedAsUTC - Math.floor(date.getTime() / 1000) * 1000;
}

function startOfDay(date, timeZone) {
  const p = timeZoneParts(date, timeZone);
  const localMidnightAsUTC = Date.UTC(p.year, p.month - 1, p.day);
  // 先估算再校正，可覆盖午夜附近发生时区偏移变化的地区。
  const estimate = new Date(localMidnightAsUTC - timeZoneOffset(new Date(localMidnightAsUTC), timeZone));
  return new Date(localMidnightAsUTC - timeZoneOffset(estimate, timeZone));
}

function addCalendarDays(date, days, timeZone) {
  const p = timeZoneParts(date, timeZone);
  const targetAsUTC = Date.UTC(p.year, p.month - 1, p.day + days);
  const estimate = new Date(targetAsUTC - timeZoneOffset(new Date(targetAsUTC), timeZone));
  return new Date(targetAsUTC - timeZoneOffset(estimate, timeZone));
}

function overlaps(entry, startMs, endMs) {
  return Date.parse(entry.start_time) < endMs && Date.parse(entry.end_time) > startMs;
}

function sameContent(a, b) {
  return a.user === b.user && a.start_time === b.start_time && a.end_time === b.end_time &&
    a.note === b.note && JSON.stringify(a.machines) === JSON.stringify(b.machines);
}

class ScheduleStore {
  constructor({ dataDir, timeZone = "Asia/Shanghai" }) {
    this.file = path.join(dataDir, "schedules.json");
    this.timeZone = timeZone;
    // 启动时即校验时区，避免首次网页请求才暴露配置问题。
    new Intl.DateTimeFormat("en-US", { timeZone }).format(new Date());
    this.state = loadState(this.file);
  }

  sync(body) {
    if (!body || typeof body !== "object" || Array.isArray(body)) {
      throw new ScheduleError(400, "INVALID_FIELD", "请求体必须是 JSON 对象");
    }
    const syncId = requiredText(body.sync_id, "sync_id", 128);
    const requestHash = fingerprint(body);
    const previousReceipt = Object.hasOwn(this.state.sync_receipts, syncId)
      ? this.state.sync_receipts[syncId]
      : null;
    if (previousReceipt) {
      if (previousReceipt.request_hash !== requestHash) {
        throw new ScheduleError(409, "SYNC_ID_CONFLICT", "相同 sync_id 不能用于不同请求", { sync_id: syncId });
      }
      return previousReceipt.response;
    }

    const scannedMs = parseTimestamp(body.scanned_at, "scanned_at");
    if (scannedMs > Date.now() + MAX_CLOCK_SKEW_MS) {
      throw new ScheduleError(400, "INVALID_TIME_RANGE", "scanned_at 不能超过服务器当前时间 5 分钟以上", {
        field: "scanned_at",
      });
    }
    const windowStart = parseTimestamp(body.window_start, "window_start", true);
    const windowEnd = parseTimestamp(body.window_end, "window_end", true);
    if (windowEnd <= windowStart) {
      throw new ScheduleError(400, "INVALID_TIME_RANGE", "window_end 必须晚于 window_start");
    }
    if (windowEnd - windowStart > MAX_WINDOW_MS) {
      throw new ScheduleError(400, "SYNC_WINDOW_TOO_LARGE", `同步窗口最长为 ${SCHEDULE_WINDOW_DAYS} 天`);
    }
    if (this.state.last_scanned_at && scannedMs < Date.parse(this.state.last_scanned_at)) {
      throw new ScheduleError(409, "STALE_SNAPSHOT", "快照扫描时间早于已应用的最新快照", {
        last_scanned_at: this.state.last_scanned_at,
      });
    }
    if (!Array.isArray(body.schedules) || body.schedules.length > MAX_SCHEDULES) {
      throw new ScheduleError(400, "INVALID_FIELD", `schedules 必须是最多 ${MAX_SCHEDULES} 条记录的数组`, {
        field: "schedules",
      });
    }

    const incoming = body.schedules.map((raw, index) => {
      if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
        throw new ScheduleError(400, "INVALID_FIELD", "排期记录必须是 JSON 对象", { index });
      }
      const recordKey = requiredText(raw.record_key, "record_key", 200);
      try {
        const startMs = parseTimestamp(raw.start_time, "start_time", true);
        const endMs = parseTimestamp(raw.end_time, "end_time", true);
        if (endMs <= startMs) {
          throw new ScheduleError(400, "INVALID_TIME_RANGE", "end_time 必须晚于 start_time");
        }
        if (startMs >= windowEnd || endMs <= windowStart || endMs > windowEnd) {
          throw new ScheduleError(400, "INVALID_TIME_RANGE", "排期必须位于同步窗口内；进行中的排期可以早于 window_start", {
            window_start: iso(windowStart), window_end: iso(windowEnd),
          });
        }
        if (!Array.isArray(raw.machines) || raw.machines.length === 0 || raw.machines.length > 100) {
          throw new ScheduleError(400, "INVALID_FIELD", "machines 必须是包含 1～100 个 IP 的数组");
        }
        const machines = raw.machines.map((machine) => {
          if (typeof machine !== "string" || net.isIP(machine.trim()) === 0) {
            throw new ScheduleError(400, "INVALID_IP_ADDRESS", `无效机器 IP: ${String(machine)}`);
          }
          return machine.trim();
        });
        if (new Set(machines).size !== machines.length) {
          throw new ScheduleError(400, "INVALID_FIELD", "同一条排期中的 machines 不能重复");
        }
        return {
          record_key: recordKey,
          user: requiredText(raw.user, "user", 200),
          start_time: iso(startMs),
          end_time: iso(endMs),
          machines,
          note: optionalText(raw.note, "note", 2000),
        };
      } catch (error) {
        if (error instanceof ScheduleError) {
          error.details = { ...error.details, record_key: recordKey };
        }
        throw error;
      }
    });
    const incomingByKey = new Map();
    for (const entry of incoming) {
      if (incomingByKey.has(entry.record_key)) {
        throw new ScheduleError(400, "INVALID_FIELD", "同一快照中的 record_key 不能重复", {
          record_key: entry.record_key,
        });
      }
      incomingByKey.set(entry.record_key, entry);
    }

    const existingByKey = new Map(this.state.schedules.map((entry) => [entry.record_key, entry]));
    const next = this.state.schedules.filter((entry) =>
      !overlaps(entry, windowStart, windowEnd) && !incomingByKey.has(entry.record_key));
    const changes = { created: 0, updated: 0, deleted: 0 };
    for (const entry of this.state.schedules) {
      if (overlaps(entry, windowStart, windowEnd) && !incomingByKey.has(entry.record_key)) changes.deleted += 1;
    }
    const receivedAt = iso(Date.now());
    for (const item of incoming) {
      const old = existingByKey.get(item.record_key);
      if (!old) {
        changes.created += 1;
        next.push({
          ...item,
          id: crypto.randomUUID(),
          created_at: receivedAt,
          updated_at: receivedAt,
          sync_id: syncId,
        });
      } else {
        const changed = !sameContent(old, item);
        if (changed) changes.updated += 1;
        next.push({
          ...item,
          id: old.id,
          created_at: old.created_at,
          updated_at: changed ? receivedAt : old.updated_at,
          sync_id: syncId,
        });
      }
    }

    const version = this.state.version + 1;
    const response = {
      success: true,
      sync_id: syncId,
      version,
      received_at: receivedAt,
      schedule_count: incoming.length,
      changes,
    };
    const receipts = { ...this.state.sync_receipts, [syncId]: { request_hash: requestHash, response } };
    const receiptIds = Object.keys(receipts);
    if (receiptIds.length > MAX_RECEIPTS) delete receipts[receiptIds[0]];
    const state = {
      version,
      last_sync_id: syncId,
      last_scanned_at: iso(scannedMs),
      last_synced_at: receivedAt,
      schedules: next,
      sync_receipts: receipts,
    };
    saveState(this.file, state);
    this.state = state;
    return response;
  }

  query(params = {}, now = new Date()) {
    const hasExplicitStart = params.start !== undefined;
    const hasExplicitEnd = params.end !== undefined;
    const isDefaultCalendarWindow = !hasExplicitStart && !hasExplicitEnd;
    const startMs = hasExplicitStart
      ? parseTimestamp(String(params.start), "start")
      : startOfDay(now, this.timeZone).getTime();
    const endMs = hasExplicitEnd
      ? parseTimestamp(String(params.end), "end")
      : hasExplicitStart
        ? startMs + MAX_WINDOW_MS
        : addCalendarDays(new Date(startMs), SCHEDULE_WINDOW_DAYS, this.timeZone).getTime();
    if (endMs <= startMs) {
      throw new ScheduleError(400, "INVALID_TIME_RANGE", "end 必须晚于 start");
    }
    // 内部默认窗口按 8 个本地日历日计算，跨 DST 时可能为 191～193 小时。
    if (!isDefaultCalendarWindow && endMs - startMs > MAX_WINDOW_MS) {
      throw new ScheduleError(400, "QUERY_WINDOW_TOO_LARGE", `查询窗口最长为 ${SCHEDULE_WINDOW_DAYS} 天`);
    }
    let machine;
    if (params.machine !== undefined) {
      machine = String(params.machine).trim();
      if (net.isIP(machine) === 0) {
        throw new ScheduleError(400, "INVALID_IP_ADDRESS", "machine 必须是有效 IP", { field: "machine" });
      }
    }
    let user;
    if (params.user !== undefined) user = requiredText(String(params.user), "user", 200);

    const schedules = this.state.schedules
      .filter((entry) => overlaps(entry, startMs, endMs))
      .filter((entry) => !machine || entry.machines.includes(machine))
      .filter((entry) => !user || entry.user === user)
      .sort((a, b) => Date.parse(a.start_time) - Date.parse(b.start_time) ||
        a.user.localeCompare(b.user, "zh-CN") || a.id.localeCompare(b.id))
      .map((entry) => ({
        id: entry.id,
        user: entry.user,
        start_time: entry.start_time,
        end_time: entry.end_time,
        machines: [...entry.machines],
        note: entry.note || "",
      }));
    return {
      success: true,
      version: this.state.version,
      server_time: now.toISOString(),
      schedule_timezone: this.timeZone,
      window: { start: iso(startMs), end: iso(endMs) },
      last_scanned_at: this.state.last_scanned_at,
      last_synced_at: this.state.last_synced_at,
      schedules,
    };
  }
}

module.exports = { ScheduleStore, ScheduleError };
