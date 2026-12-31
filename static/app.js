/* NPU 监控 - 前端逻辑 */
const $ = (sel) => document.querySelector(sel);
const SHOW_RESERVATIONS = false; // 暂时关闭占用安排；服务端 API 保留，恢复时改为 true。
const COPY_ICON = '<svg width="13" height="13" viewBox="0 0 16 16" aria-hidden="true"><rect x="5.5" y="5.5" width="8" height="8" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.3"></rect><path d="M10.5 3.5v-1a1 1 0 0 0-1-1h-6a1 1 0 0 0-1 1v6a1 1 0 0 0 1 1h1" fill="none" stroke="currentColor" stroke-width="1.3"></path></svg>';
const CHECK_ICON = '<svg width="13" height="13" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8.5l3.2 3.2L13 5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"></path></svg>';

function fmtDT(iso) {
  const d = new Date(iso);
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function toLocalInput(dt) {
  const p = (n) => String(n).padStart(2, "0");
  return `${dt.getFullYear()}-${p(dt.getMonth() + 1)}-${p(dt.getDate())} ${p(dt.getHours())}:${p(dt.getMinutes())}`;
}
function parseLocalDT(v) {
  return v ? new Date(v.trim().replace(" ", "T")) : new Date(NaN);
}
function plus1h(v) {
  const d = parseLocalDT(v);
  return isNaN(d.getTime()) ? "" : toLocalInput(new Date(d.getTime() + 3600 * 1000));
}
function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function formatMB(value) {
  const mb = Number(value);
  if (!Number.isFinite(mb)) return "-";
  if (mb < 1024) return `${mb} MB`;
  const gb = mb / 1024;
  return `${Number.isInteger(gb) ? gb : gb.toFixed(1)} GB`;
}
let activeMeter = null;

function bar(kind) {
  return `<span class="meter ${kind}" role="img" tabindex="0"><span class="meter-track" aria-hidden="true"><span class="meter-fill"></span></span></span>`;
}

function updateMeter(meter, pct, detail) {
  const numeric = Number(pct);
  const p = Number.isFinite(numeric) ? Math.max(0, Math.min(100, numeric)) : 0;
  const label = detail ? `HBM ${p.toFixed(0)}% · ${detail}` : `AI Core ${p.toFixed(0)}%`;
  if (meter.__value === p && meter.getAttribute("aria-label") === label) return;
  meter.__value = p;
  meter.querySelector(".meter-fill").style.setProperty("--value", `${p}%`);
  meter.setAttribute("aria-label", label);
  if (meter === activeMeter) showMetricTooltip(meter);
}

/** ps etime (SS / MM:SS / HH:MM:SS / D-HH:MM:SS) -> "已运行 1d 2h 3m" */
function fmtUptime(t) {
  let d = 0, h = 0, m = 0, s = 0;
  const mt = String(t || "").trim().match(/^(?:(\d+)-)?(\d+):(\d+)(?::(\d+))?$/);
  if (mt) {
    d = parseInt(mt[1] || "0", 10);
    h = parseInt(mt[2], 10);
    m = parseInt(mt[3], 10);
    s = parseInt(mt[4] || "0", 10);
    if (!mt[1] && !mt[4]) {
      m = parseInt(mt[2], 10);
      s = parseInt(mt[3], 10);
      h = 0;
    }
  } else if (/^\d+$/.test(String(t || "").trim())) {
    s = parseInt(String(t).trim(), 10);
  } else {
    return String(t || "");
  }
  m += Math.floor(s / 60);
  h += Math.floor(m / 60);
  m %= 60;
  d += Math.floor(h / 24);
  h %= 24;
  const parts = [];
  if (d) parts.push(`${d}d`);
  if (h) parts.push(`${h}h`);
  parts.push(`${m}m`);
  return `已运行 ${parts.join(" ")}`;
}

/* ---------------- 状态 ---------------- */
let hostNames = [];
let hostStatus = {};
let queueByHost = {};
let announcements = {};
let refreshInFlight = false;
let refreshPending = false;
let pollTick = 0;
let auxRefreshNeeded = true;
let eventSource = null;
let polling = false;
let scheduleRefreshInFlight = false;
let lastScheduleData = null;
let lastScheduleView = [];
let linkedSelection = null; // { type: "schedule", id } 或 { type: "machine", host }

function setHTML(el, html) {
  if (el.__renderedHTML === html) return;
  el.__renderedHTML = html;
  el.innerHTML = html;
}
function setText(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

const params = new URLSearchParams(location.search);
let dateKey = params.get("day");
let scheduleQuery = params.get("q") || "";
let scheduleNow = 0;
let selectedDay;
let scheduleMachines = new Map();

function updateURL() {
  const url = new URL(location.href);
  const filter = $("#host-filter").value;
  for (const [key, value] of Object.entries({
    view: "", // Discard the legacy view parameter when opening saved links.
    day: dateKey, q: scheduleQuery, hosts: filter === "all" ? "" : filter,
  })) {
    if (value) url.searchParams.set(key, value);
    else url.searchParams.delete(key);
  }
  if (url.href !== location.href) history.replaceState(null, "", url);
}

function matchesText(query, ...fields) {
  return !query || fields.some(field => field?.toLowerCase().includes(query));
}

function scheduleDisplayEntries(data) {
  const byUser = new Map();
  for (const entry of data.schedules) {
    if (!byUser.has(entry.user)) byUser.set(entry.user, []);
    byUser.get(entry.user).push({ ...entry, start: Date.parse(entry.start_time), end: Date.parse(entry.end_time) });
  }
  const result = [];
  for (const [user, entries] of byUser) {
    const boundaries = [...new Set(entries.flatMap(entry => [entry.start, entry.end]))].sort((a, b) => a - b);
    const segments = [];
    for (let i = 0; i < boundaries.length - 1; i++) {
      const start = boundaries[i], end = boundaries[i + 1];
      const covering = entries.filter(entry => entry.start <= start && entry.end >= end);
      if (!covering.length) continue;
      const machines = [...new Set(covering.flatMap((entry) => entry.machines))].sort();
      const note = [...new Set(covering.map((entry) => entry.note.trim()).filter(Boolean))].join("；");
      const sourceIds = [...new Set(covering.map((entry) => entry.id))].sort();
      const previous = segments[segments.length - 1];
      if (previous && previous.end === start && previous.note === note &&
          JSON.stringify(previous.machines) === JSON.stringify(machines)) {
        previous.end = end;
        previous.end_time = new Date(end).toISOString();
        previous.sourceIds = [...new Set([...previous.sourceIds, ...sourceIds])].sort();
        previous.id = previous.sourceIds.join("+");
      } else {
        segments.push({
          id: sourceIds.join("+"),
          sourceIds,
          start, end, user,
          start_time: new Date(start).toISOString(),
          end_time: new Date(end).toISOString(),
          machines,
          note,
        });
      }
    }
    // A long booking split around a shorter one can have the same source IDs twice.
    const seen = new Set();
    for (const segment of segments) {
      if (seen.has(segment.id)) segment.id += `@${segment.start}`;
      seen.add(segment.id);
      result.push(segment);
    }
  }
  return result.sort((a, b) => a.start - b.start ||
    a.user.localeCompare(b.user, "zh-CN") || a.id.localeCompare(b.id));
}

function highlightDay(key, reveal) {
  const dates = $("#schedule-dates");
  for (const button of dates.children) {
    const current = button.dataset.date === key;
    button.setAttribute("aria-pressed", String(current));
    if (current && reveal) dates.scrollLeft = button.offsetLeft - (dates.clientWidth - button.offsetWidth) / 2;
  }
}

function renderSchedules(data) {
  const previous = lastScheduleData;
  const newWindow = previous?.window.start !== data.window.start || previous?.window.end !== data.window.end ||
    previous?.schedule_timezone !== data.schedule_timezone;
  if (newWindow) buildCalendar(data);
  const previousTime = scheduleNow;
  scheduleNow = Date.parse(data.server_time);
  lastScheduleData = data;
  const changed = newWindow || !!previous.last_synced_at !== !!data.last_synced_at ||
    JSON.stringify(previous.schedules) !== JSON.stringify(data.schedules);
  if (changed) lastScheduleView = scheduleDisplayEntries(data);
  const sync = $("#schedule-sync");
  const syncedAt = data.last_scanned_at || data.last_synced_at;
  const stale = syncedAt && scheduleNow - Date.parse(syncedAt) > 90 * 60 * 1000;
  const stamp = value => `${scheduleDayKey(value).slice(5)} ${scheduleTime(value)}`;
  const scanned = syncedAt && (scheduleDayKey(syncedAt) === scheduleDayKey(scheduleNow) ? scheduleTime(syncedAt) : stamp(syncedAt));
  setText(sync, syncedAt ? `表格扫描于 ${scanned}${stale ? "（可能滞后）" : ""}` : "");
  sync.classList.toggle("stale", !!stale);
  const zone = calendarTime.resolvedOptions().timeZone;
  sync.title = data.last_synced_at ? `最近成功接收 ${stamp(data.last_synced_at)}（${zone}）` : "";
  setText($("#schedule-zone"), zone === Intl.DateTimeFormat().resolvedOptions().timeZone ? "" : zone);
  const crossedBoundary = lastScheduleView.some(({ start, end }) =>
    (previousTime < start) !== (scheduleNow < start) || (previousTime < end) !== (scheduleNow < end));
  if (changed || crossedBoundary) {
    drawSchedule(newWindow);
    updateCardReservationStates();
  } else {
    updateTimeMarker(selectedDay, scheduleNow);
  }
}

function drawSchedule(reset = false) {
  if (!lastScheduleData) return;
  const viewport = $("#schedule-viewport"), content = $("#schedule-content");
  const dates = $("#schedule-dates");
  const query = scheduleQuery.trim().toLowerCase();
  selectedDay = calendarDays.find(day => day.key === dateKey) || calendarDays[0];
  dateKey = selectedDay === calendarDays[0] ? null : selectedDay.key;
  const entries = lastScheduleView.filter(e => matchesText(query, e.user, e.note) ||
    e.machines.some(ip => matchesText(query, ip, scheduleMachines.get(ip))));
  const hasData = lastScheduleView.length > 0;
  $("#schedule-toolbar").hidden = !hasData && !query;
  const focusedDate = document.activeElement?.dataset.date;
  setHTML(dates, dateButtons(entries));
  highlightDay(selectedDay.key, reset);
  if (focusedDate && !dates.contains(document.activeElement)) {
    dates.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
  }
  let html = timelineHTML(selectedDay, entries, scheduleMachines, scheduleNow, query);
  $("#schedule-foot").hidden = !html;
  if (!html) {
    let message = query ? "没有匹配的排期" : "当天没有排期";
    if (!hasData) message = lastScheduleData.last_synced_at ? "未来八天没有排期" : "尚未收到共享表格同步";
    html = `<p class="schedule-empty">${message}</p>`;
  }
  const active = document.activeElement;
  const focusedId = active?.dataset.scheduleId;
  const ip = active?.closest(".machine-row")?.dataset.ip;
  if (html !== content.__renderedHTML) $("#schedule-tooltip").hidden = true;
  setHTML(content, html);
  if (focusedId && !active.isConnected) {
    const target = [...content.querySelectorAll("[data-schedule-id]")].find(el =>
      el.dataset.scheduleId === focusedId && el.closest(".machine-row")?.dataset.ip === ip);
    target?.focus({ preventScroll: true });
  }
  updateScheduleViewport();
  updateTimeMarker(selectedDay, scheduleNow);
  applyLinkedSelection();
  if (reset) {
    viewport.scrollTop = 0;
    viewport.scrollLeft = 0;
    if ($(".ruler") && viewport.scrollWidth > viewport.clientWidth) {
      const marker = !query && $(".now-label:not([hidden])");
      const first = marker || [...content.querySelectorAll(".slot")].reduce((a, b) =>
        a.offsetLeft < b.offsetLeft ? a : b);
      centerTime(first);
    }
  }
  updateURL();
}

function centerTime(el) {
  const viewport = $("#schedule-viewport");
  const width = viewport.clientWidth - $(".axis-heading").offsetWidth;
  viewport.scrollLeft = el.offsetLeft - width / 2;
}

function setScheduleViewportHeight(value) {
  const viewport = $("#schedule-viewport"), handle = $("#schedule-resize-handle");
  const height = Math.round(Math.max(180, Math.min(800, value)));
  viewport.style.height = `${height}px`;
  viewport.dataset.resized = "true";
  handle.setAttribute("aria-valuenow", String(height));
  handle.setAttribute("aria-valuetext", `${height} 像素`);
}

function updateScheduleViewport() {
  const viewport = $("#schedule-viewport"), content = $("#schedule-content"), handle = $("#schedule-resize-handle");
  const longContent = content.scrollHeight > 361;
  handle.hidden = !longContent;
  if (!longContent) {
    viewport.style.height = "auto";
    delete viewport.dataset.resized;
    return;
  }
  if (!viewport.dataset.resized) viewport.style.height = "360px";
  const height = Math.round(viewport.getBoundingClientRect().height);
  handle.setAttribute("aria-valuenow", String(height));
  handle.setAttribute("aria-valuetext", `${height} 像素`);
}

function initScheduleViewportResize() {
  const viewport = $("#schedule-viewport"), handle = $("#schedule-resize-handle");
  let drag = null;
  const stopDrag = (ev) => {
    if (!drag) return;
    if (handle.hasPointerCapture(drag.pointerId)) handle.releasePointerCapture(drag.pointerId);
    document.body.style.userSelect = drag.userSelect;
    handle.classList.remove("is-dragging");
    drag = null;
    if (ev) ev.preventDefault();
  };
  handle.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0 || handle.hidden) return;
    ev.preventDefault();
    handle.focus();
    drag = { pointerId: ev.pointerId, y: ev.clientY, height: viewport.getBoundingClientRect().height, userSelect: document.body.style.userSelect };
    handle.setPointerCapture(ev.pointerId);
    handle.classList.add("is-dragging");
    document.body.style.userSelect = "none";
  });
  handle.addEventListener("pointermove", (ev) => {
    if (!drag || ev.pointerId !== drag.pointerId) return;
    setScheduleViewportHeight(drag.height + ev.clientY - drag.y);
  });
  handle.addEventListener("pointerup", stopDrag);
  handle.addEventListener("pointercancel", stopDrag);
  handle.addEventListener("dblclick", () => {
    delete viewport.dataset.resized;
    updateScheduleViewport();
  });
  handle.addEventListener("keydown", (ev) => {
    const current = viewport.getBoundingClientRect().height;
    const offsets = { ArrowUp: 24, ArrowRight: 24, ArrowDown: -24, ArrowLeft: -24, PageUp: 96, PageDown: -96 };
    if (ev.key in offsets) setScheduleViewportHeight(current + offsets[ev.key]);
    else if (ev.key === "Home") setScheduleViewportHeight(180);
    else if (ev.key === "End") setScheduleViewportHeight(800);
    else return;
    ev.preventDefault();
  });
  updateScheduleViewport();
}

function cardMatchesIP(card, ip) {
  return card.dataset.address === ip || card.dataset.host === ip;
}

function entryMatchesCard(entry, card) {
  return entry.machines.some((ip) => cardMatchesIP(card, ip));
}

function updateCardReservationStates() {
  const reserved = new Set(), owners = new Map();
  for (const entry of lastScheduleView) {
    for (const ip of entry.machines) {
      reserved.add(ip);
      if (entry.start > scheduleNow || scheduleNow >= entry.end) continue;
      if (!owners.has(ip)) owners.set(ip, []);
      owners.get(ip).push(`${entry.user} 至 ${scheduleRange(entry).split("–")[1]}`);
    }
  }
  for (const card of document.querySelectorAll("#hosts .host-card")) {
    const { host, address } = card.dataset;
    const current = owners.get(address) || owners.get(host) || [];
    const unreserved = !!lastScheduleData?.last_synced_at && !current.length;
    const owner = card.querySelector(".host-owner");
    setText(owner, current.join("、"));
    if (owner.title !== owner.textContent) owner.title = owner.textContent;
    const jump = card.querySelector(".show-schedule");
    jump.disabled = !reserved.has(address) && !reserved.has(host);
    jump.title = jump.disabled ? "" : `查看 ${host} 的排期`;
    if (jump.disabled) jump.removeAttribute("aria-description");
    else jump.setAttribute("aria-description", jump.title);
    card.classList.toggle("is-unreserved", unreserved);
    updateBadge(card, hostStatus[host]);
  }
  filterHosts();
}

function updateBadge(card, status) {
  const state = card.classList.contains("is-unreserved") ? "unreserved" : "reserved";
  setHTML(card.querySelector(".badge-slot"), badgeHTML(status, lastScheduleData?.last_synced_at ? state : null));
}

function filterHosts() {
  const filter = $("#host-filter").value;
  const cards = document.querySelectorAll("#hosts .host-card");
  let visible = 0;
  for (const card of cards) {
    const match = filter === "offline" ? card.classList.contains("offline") : card.querySelector(`.badge.${filter}`);
    const hide = filter !== "all" && !match;
    if (card.hidden !== hide) card.hidden = hide;
    if (!hide) visible++;
  }
  $("#hosts-empty").hidden = !cards.length || !!visible;
  if (linkedSelection?.type === "machine" && $("#hosts .host-card.is-source[hidden]")) {
    linkedSelection = null;
    applyLinkedSelection();
  }
}

function applyLinkedSelection() {
  const rows = [...document.querySelectorAll("#schedule-content [data-schedule-id]")];
  const cards = [...document.querySelectorAll("#hosts .host-card")];
  const entries = lastScheduleView;
  let selectedEntry = null;
  let selectedCard = null;
  if (linkedSelection?.type === "schedule") {
    selectedEntry = entries.find((entry) => entry.id === linkedSelection.id) || null;
    if (!selectedEntry || !rows.some(row => row.dataset.scheduleId === selectedEntry.id)) {
      selectedEntry = null;
      linkedSelection = null;
    }
  } else if (linkedSelection?.type === "machine") {
    selectedCard = cards.find((card) => card.dataset.host === linkedSelection.host) || null;
    if (!selectedCard) linkedSelection = null;
  }

  let linkedCards = [], linkedEntries = [];
  if (selectedEntry) {
    linkedCards = cards.filter((card) => entryMatchesCard(selectedEntry, card));
  } else if (selectedCard) {
    linkedEntries = entries.filter((entry) => entryMatchesCard(entry, selectedCard));
    linkedCards = cards.filter((card) => card !== selectedCard &&
      linkedEntries.some((entry) => entryMatchesCard(entry, card)));
  }
  const associatedIds = new Set(linkedEntries.map(entry => entry.id));
  for (const row of rows) {
    const source = !!selectedEntry && row.dataset.scheduleId === selectedEntry.id;
    const associated = associatedIds.has(row.dataset.scheduleId);
    row.classList.toggle("is-source", source);
    row.classList.toggle("is-associated", associated);
    if (row.getAttribute("aria-pressed") !== String(source)) row.setAttribute("aria-pressed", String(source));
  }
  for (const card of cards) {
    card.classList.toggle("is-source", card === selectedCard);
    card.classList.toggle("is-associated", linkedCards.includes(card));
  }
}

function selectLinkedSchedule(id) {
  linkedSelection = linkedSelection?.type === "schedule" && linkedSelection.id === id
    ? null
    : { type: "schedule", id };
  applyLinkedSelection();
}

function selectLinkedMachine(host) {
  linkedSelection = linkedSelection?.type === "machine" && linkedSelection.host === host
    ? null
    : { type: "machine", host };
  applyLinkedSelection();
}

function showMachine(host) {
  const card = [...document.querySelectorAll(".host-card")].find(el => el.dataset.host === host);
  if (!card) return;
  if (card.hidden) {
    $("#host-filter").value = "all";
    filterHosts();
    updateURL();
  }
  if (linkedSelection?.type !== "schedule" || !card.classList.contains("is-associated")) {
    linkedSelection = { type: "machine", host };
    applyLinkedSelection();
  }
  card.focus({ preventScroll: true });
  card.scrollIntoView({ block: "center" });
}

function showMachineSchedule(card) {
  const entries = lastScheduleView.filter(entry => entryMatchesCard(entry, card));
  const entry = entries.find(e => e.end > scheduleNow) || entries.at(-1);
  if (!entry) return;
  linkedSelection = { type: "machine", host: card.dataset.host };
  dateKey = scheduleDayKey(Math.max(calendarDays[0].start, entry.start));
  const { host, address } = card.dataset;
  if (!matchesText(scheduleQuery.trim().toLowerCase(), entry.user, entry.note, host, address)) {
    scheduleQuery = $("#schedule-search").value = "";
  }
  drawSchedule(true);
  const row = [...document.querySelectorAll(".machine-row")].find(el => cardMatchesIP(card, el.dataset.ip));
  const slot = [...(row?.querySelectorAll(".slot") || [])].find(el => el.dataset.scheduleId === entry.id);
  if (!slot) return;
  slot.focus({ preventScroll: true });
  slot.scrollIntoView({ block: "center" });
  centerTime(slot);
}

function initScheduleLinking() {
  const filter = $("#host-filter"), search = $("#schedule-search");
  filter.value = params.get("hosts") || "all";
  if (!filter.value) filter.value = "all";
  filter.addEventListener("change", () => { filterHosts(); updateURL(); });
  search.value = scheduleQuery;
  search.addEventListener("input", () => {
    scheduleQuery = search.value;
    drawSchedule(true);
  });
  $("#schedule-dates").addEventListener("click", ev => {
    const button = ev.target.closest("button[data-date]");
    if (!button) return;
    dateKey = button.dataset.date;
    drawSchedule(true);
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape" || ev.isComposing || ev.defaultPrevented || !$("#metric-tooltip").hidden) return;
    if (linkedSelection && !ev.target.closest("input, select, .announcement")) {
      linkedSelection = null;
      applyLinkedSelection();
    }
  });
}

async function refreshSchedules() {
  if (scheduleRefreshInFlight || document.hidden) return;
  scheduleRefreshInFlight = true;
  const button = $("#schedule-refresh");
  const content = $("#schedule-content");
  button.disabled = true;
  content.setAttribute("aria-busy", "true");
  try {
    const response = await fetch("/api/v1/schedules", { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error?.message || `HTTP ${response.status}`);
    renderSchedules(data);
    $("#schedule-error").hidden = true;
  } catch (error) {
    const notice = $("#schedule-error");
    notice.textContent = `排期读取失败：${error.message}。${lastScheduleData ? "当前保留上次成功获取的内容。" : "请检查服务后重试。"}`;
    notice.hidden = false;
    if (!lastScheduleData) {
      setHTML(content, '<p class="schedule-empty">暂时无法读取排期，请点击“刷新排期”重试。</p>');
      updateScheduleViewport();
    }
  } finally {
    scheduleRefreshInFlight = false;
    button.disabled = false;
    content.setAttribute("aria-busy", "false");
  }
}

/** 状态表格 + 断连/解析失败信息 */
function statusHTML(s) {
  if (s && s.disabled) {
    return `<div class="host-err">该主机已停用，不再轮询。</div>`;
  }
  if (s && s.connected && s.chips.length) {
    const rows = s.chips.map((c) => {
      const hasTotal = Number(c.hbm_total) > 0 && Number.isFinite(Number(c.hbm_used));
      const hbmCell = hasTotal ? bar("hbm") :
        `<span class="hbm-usage" title="${esc(formatMB(c.hbm_used))} / ${esc(formatMB(c.hbm_total))}">${esc(formatMB(c.hbm_used))}</span>`;
      return `<tr>
        <td><span class="chip-id">${esc(c.id)}</span></td>
        <td>${bar("core")}</td>
        <td>${hbmCell}</td>
      </tr>`;
    }).join("");
    return `<table class="chip-table">
        <thead><tr><th scope="col">NPU</th><th scope="col">AI Core</th><th scope="col">HBM</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>`;
  }
  if (s && s.connected) {
    return `<div class="host-err">${esc(s.raw || s.error || "")}</div>`;
  }
  if (s) {
    return `<div class="host-err">${esc(s.error || "连接失败")}</div>`;
  }
  return `<div class="host-err">正在读取设备状态…</div>`;
}

function updateStatus(box, status) {
  // Keep the meter elements alive across samples so width and color can interpolate.
  setHTML(box, statusHTML(status));
  const table = box.querySelector(".chip-table");
  if (table) status.chips.forEach((chip, i) => {
    const row = table.tBodies[0].rows[i];
    updateMeter(row.querySelector(".core"), chip.aicore);
    const hbm = row.querySelector(".hbm");
    if (hbm) updateMeter(hbm, chip.hbm_used / chip.hbm_total * 100,
      `${formatMB(chip.hbm_used)} / ${formatMB(chip.hbm_total)}`);
  });
  const models = table ? status.models || [] : [];
  setHTML(box.parentElement.querySelector(".model-slot"), models.length ? `<div class="model-box">
    ${models.map(m => `
      <div class="model-item" title="${esc(m.model)}">
        <div class="model-heading"><span class="model-name">${esc(m.model)}</span><span class="model-cont">${esc(m.container)}</span></div>
        <div class="model-meta">
          <span class="model-pid">PID ${esc(m.pid)}<button type="button" class="copy-pid" data-pid="${esc(m.pid)}" title="复制 PID" aria-label="复制 PID ${esc(m.pid)}">${COPY_ICON}</button></span>
          <span>${esc(fmtUptime(m.uptime))}</span>
        </div>
      </div>`).join("")}
    </div>` : "");
}

function badgeHTML(s, reservationState = null) {
  if (!s) return '<span class="badge warn">加载中</span>';
  if (s.disabled) return '<span class="badge offline">已停用</span>';
  if (!s.connected) return '<span class="badge offline">已断连</span>';
  if (!s.chips.length) return '<span class="badge warn">解析失败</span>';
  if (reservationState === "unreserved") {
    return '<span class="badge unreserved" title="采集在线，当前没有进行中的预约；不代表机器实际空闲，未来预约可在排期表中查看。" aria-label="无预约：采集在线，当前没有进行中的预约，不代表机器实际空闲。">无预约</span>';
  }
  if (reservationState === "reserved") {
    return '<span class="badge reserved" title="采集在线，当前存在进行中的预约；仅表示预约状态，不代表实际负载。" aria-label="占用中：采集在线，当前存在进行中的预约，不代表实际负载。">占用中</span>';
  }
  return '<span class="badge online">在线</span>';
}

function queueHTML(name) {
  const items = queueByHost[name] || [];
  if (!items.length) return '<div class="queue-empty">暂无占用安排</div>';
  return `<ul class="queue-list">${items.map((e) => `
    <li class="${e.active ? "active" : ""}">
      <span class="q-body">
        <span class="q-main"><span>${fmtDT(e.start)} 至 ${fmtDT(e.end)}</span>${e.active ? '<span class="tag-now">进行中</span>' : ""}</span>
        <span class="q-sub"><span>${esc(e.owner)}</span><span>卡 ${esc(e.cards)}</span></span>
      </span>
      <button type="button" class="del-btn" title="删除占用" aria-label="删除 ${esc(e.owner)} 的占用" data-id="${esc(e.id)}">×</button>
    </li>`).join("")}</ul>`;
}

/** 卡片骨架只在设备列表变化时重建，避免刷新打断输入。 */
function hostCardShell(name, address) {
  const now = new Date();
  const reservation = SHOW_RESERVATIONS ? `<div class="queue-section">
    <div class="queue-title"><span>占用安排</span><span class="queue-count"></span></div>
    <div class="queue-box"></div>
  </div>
  <details class="reservation">
    <summary>新增占用</summary>
    <form class="resv-form" data-host="${esc(name)}" novalidate>
      <div class="resv-grid">
        <label>卡范围<input name="cards" type="text" placeholder="0-3" value="all"></label>
        <label>占用人<input name="owner" type="text" placeholder="你的名字" required></label>
        <label>开始时间<input name="start" type="text" placeholder="YYYY-MM-DD HH:MM" value="${toLocalInput(now)}" required></label>
        <label>结束时间<input name="end" type="text" placeholder="YYYY-MM-DD HH:MM" value="${plus1h(toLocalInput(now))}" required></label>
      </div>
      <button type="submit" class="submit-btn">确认占用</button>
      <div class="form-msg" role="status"></div>
    </form>
  </details>` : "";
  const machineAddress = address || name;
  const addressHTML = address && address !== name ? `<span class="host-address">${esc(address)}</span>` : "";
  return `<article class="host-card" data-host="${esc(name)}" data-address="${esc(machineAddress)}" tabindex="0" aria-label="${esc(name)} ${esc(machineAddress)} 机器卡片，点击关联排期">
    <div class="host-head">
      <div class="host-identity">
        <span class="host-name" title="${esc(name)}">${esc(name)}</span>
        ${addressHTML}
      </div>
      <button class="show-schedule" type="button" disabled>
        <span class="badge-slot"></span>
        <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M6 18 18 6M7 6h11v11"/></svg>
        <span class="host-owner"></span>
      </button>
    </div>
    <div class="status-box"></div>
    <div class="announcement">
      <svg class="notice-icon" aria-hidden="true" viewBox="0 0 24 24">
        <path d="M3 9h5l11-5v15L8 14H3zM8 9v5l2 6H6l-2-6M22 10v3"/>
      </svg>
      <div class="announce" title="双击编辑公告" tabindex="0" role="textbox" aria-readonly="true" aria-label="${esc(name)} 公告" data-host="${esc(name)}"></div>
      <button class="edit-announce" type="button" aria-label="编辑 ${esc(name)} 公告" title="编辑公告">
        <svg aria-hidden="true" viewBox="0 0 24 24"><path d="m4 16 12-12a2.8 2.8 0 0 1 4 4L8 20l-5 1zM14 6l4 4"/></svg>
        <span>添加公告</span>
      </button>
      <button class="save-announce" type="button">保存</button>
      <button class="cancel-announce" type="button">取消</button>
      <div class="announce-msg" role="status" hidden></div>
    </div>
    <div class="model-slot" aria-label="运行模型"></div>
    ${reservation}
  </article>`;
}

/** 仅替换变化的 HTML；表单和公告编辑状态始终保持。 */
function updateCards() {
  const box = $("#hosts");
  for (const card of box.querySelectorAll(".host-card")) {
    const name = card.dataset.host;
    const s = hostStatus[name];
    // updated_at 不参与渲染；有效数据未变时，连 HTML 字符串也不再生成。
    const signature = s ? JSON.stringify([s.connected, !!s.disabled, s.error, s.chips, s.raw, s.models || []]) : "";
    if (card.__statusSignature !== signature) {
      card.__statusSignature = signature;
      card.classList.toggle("offline", !!(s && (s.disabled || !s.connected || !s.chips.length)));
      updateBadge(card, s);
      updateStatus(card.querySelector(".status-box"), s);
    }
    if (SHOW_RESERVATIONS) {
      setHTML(card.querySelector(".queue-box"), queueHTML(name));
      setText(card.querySelector(".queue-count"), `${(queueByHost[name] || []).length} 条`);
    }
    const ann = card.querySelector(".announce");
    if (!ann.isContentEditable && !ann.dataset.dirty) setText(ann, announcements[name] || "");
  }
  if ($("#host-filter").value !== "all") filterHosts();
  if (activeMeter && (!activeMeter.isConnected || activeMeter.closest("[hidden]"))) hideMetricTooltip();
}

function initAnnouncement(row) {
  const el = row.querySelector(".announce");
  const trigger = row.querySelector(".edit-announce");
  const msg = row.querySelector(".announce-msg");
  let original = "";
  let pending = Promise.resolve();
  let revision = 0;

  function edit() {
    if (el.isContentEditable) return;
    original = el.textContent;
    el.contentEditable = "true";
    el.setAttribute("aria-readonly", "false");
    el.focus();
  }

  function finish(save, returnFocus) {
    if (!el.isContentEditable) return;
    const text = save ? el.textContent.trim() : original;
    el.contentEditable = "false";
    el.setAttribute("aria-readonly", "true");
    // Clear any placeholder <br> left by the browser when deleting a notice.
    el.textContent = text;
    if (returnFocus) trigger.focus({ preventScroll: true });
    if (!save || (text === original && !el.dataset.dirty)) return;

    // Keep the draft through dashboard updates, including while the PUT is pending.
    el.dataset.dirty = "1";
    row.setAttribute("aria-busy", "true");
    msg.hidden = true;
    el.removeAttribute("aria-invalid");
    const id = ++revision;
    pending = pending.then(() => persist(text, id));
  }

  async function persist(text, id) {
    try {
      const res = await fetch("/api/announcements/" + encodeURIComponent(el.dataset.host), {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      announcements[el.dataset.host] = text;
      if (id !== revision) return;
      delete el.dataset.dirty;
      if (!eventSource) {
        auxRefreshNeeded = true;
        refreshDashboard();
      }
    } catch {
      if (id !== revision) return;
      el.setAttribute("aria-invalid", "true");
      msg.textContent = "保存失败，内容已保留。请重新编辑后保存。";
      msg.hidden = false;
    } finally {
      if (id === revision) row.removeAttribute("aria-busy");
    }
  }

  trigger.addEventListener("click", edit);
  el.addEventListener("dblclick", edit);
  el.addEventListener("click", ev => { if (ev.pointerType === "touch") edit(); });
  // Buttons may not receive focus on pointer down (notably in Safari).
  for (const button of row.querySelectorAll(".save-announce, .cancel-announce")) {
    button.addEventListener("pointerdown", ev => ev.preventDefault());
    button.addEventListener("click", () => finish(button.classList.contains("save-announce"), true));
  }
  row.addEventListener("focusout", ev => {
    if (!row.contains(ev.relatedTarget)) finish(true, false);
  });
  row.addEventListener("keydown", ev => {
    if (ev.isComposing) return;
    if (ev.key === "Escape" && el.isContentEditable) {
      ev.preventDefault();
      ev.stopPropagation();
      finish(false, true);
    } else if (ev.target === el && (ev.key === "Enter" || ev.key === "F2")) {
      ev.preventDefault();
      if (!el.isContentEditable) edit();
      else if (ev.key === "Enter") finish(true, true);
    }
  });
}

function renderHosts() {
  const box = $("#hosts");
  box.innerHTML = hostNames.map((name) => hostCardShell(name, hostStatus[name]?.address)).join("");
  box.querySelectorAll(".resv-form").forEach((form) => {
    const start = form.elements.start, end = form.elements.end;
    start.addEventListener("change", () => { end.value = plus1h(start.value); });
    end.addEventListener("change", () => {
      const s = parseLocalDT(start.value);
      let d = parseLocalDT(end.value);
      if (!end.value || !start.value || isNaN(d) || isNaN(s)) return;
      for (let i = 0; i < 8 && (d <= s || d <= new Date()); i++) {
        d = new Date(d.getTime() + 86400000);
      }
      end.value = toLocalInput(d);
    });
  });
  box.querySelectorAll(".announcement").forEach(initAnnouncement);
  updateCards();
  updateCardReservationStates();
  applyLinkedSelection();
}

function applyDashboard(data) {
  const previous = hostStatus;
  hostStatus = data.hosts || {};
  if (data.announcements && typeof data.announcements === "object") announcements = data.announcements;
  if (SHOW_RESERVATIONS && Array.isArray(data.queue)) {
    queueByHost = {};
    for (const e of data.queue) (queueByHost[e.host] ||= []).push(e);
  }
  const names = Object.keys(hostStatus);
  const machinesChanged = names.length !== hostNames.length || names.some((name, index) =>
    name !== hostNames[index] || hostStatus[name]?.address !== previous[name]?.address);
  if (machinesChanged) {
    scheduleMachines = new Map(names.map(name => [hostStatus[name]?.address || name, name]));
    hostNames = names;
    renderHosts();
    drawSchedule();
  } else {
    updateCards();
  }
  $("#connection-status").hidden = true;
  $("#hosts").setAttribute("aria-busy", "false");
}

/** 轮询仅作为 SSE 不可用或占用功能开启时的降级路径。 */
async function refreshDashboard() {
  if (refreshInFlight) {
    refreshPending = true;
    return;
  }
  if (document.hidden) return;
  refreshInFlight = true;
  const includeAux = auxRefreshNeeded || pollTick % 2 === 0;
  auxRefreshNeeded = false;
  pollTick += 1;
  try {
    const res = await fetch(includeAux ? "/api/dashboard" : "/api/dashboard?hostsOnly=1");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    applyDashboard(await res.json());
  } catch {
    if (includeAux) auxRefreshNeeded = true;
    $("#connection-status").hidden = false;
  } finally {
    $("#hosts").setAttribute("aria-busy", "false");
    refreshInFlight = false;
    if (refreshPending) {
      refreshPending = false;
      auxRefreshNeeded = true;
      refreshDashboard();
    }
  }
}

async function poll() {
  if (!polling) return;
  if (!document.hidden) await refreshDashboard();
  setTimeout(poll, document.hidden ? 15000 : 5000);
}

function startPolling() {
  if (polling) return;
  polling = true;
  poll();
}

function startLiveUpdates() {
  if (SHOW_RESERVATIONS || typeof EventSource === "undefined") {
    startPolling();
    return;
  }
  if (eventSource || document.hidden) return;
  const source = new EventSource("/api/events");
  eventSource = source;
  source.onopen = () => {
    if (eventSource === source) $("#connection-status").hidden = true;
  };
  source.onmessage = (event) => {
    if (eventSource !== source) return;
    try { applyDashboard(JSON.parse(event.data)); } catch { /* 保留上一次有效快照 */ }
  };
  source.onerror = () => {
    if (eventSource !== source) return;
    $("#connection-status").hidden = false;
    // 服务端明确关闭连接时降级到轮询；网络波动由 EventSource 自动重连。
    if (source.readyState === EventSource.CLOSED) {
      source.close();
      eventSource = null;
      startPolling();
    }
  };
}

function hideMetricTooltip() {
  activeMeter = null;
  $("#metric-tooltip").hidden = true;
}

function showMetricTooltip(meter) {
  const tooltip = $("#metric-tooltip");
  activeMeter = meter;
  setText(tooltip, meter.getAttribute("aria-label"));
  tooltip.hidden = false;
  const rect = meter.getBoundingClientRect();
  const width = tooltip.getBoundingClientRect().width;
  const left = rect.left + (rect.width - width) / 2;
  const top = rect.top - tooltip.offsetHeight - 6;
  tooltip.style.left = `${Math.max(8, Math.min(document.documentElement.clientWidth - width - 8, left))}px`;
  tooltip.style.top = `${top < 8 ? rect.bottom + 6 : top}px`;
}

function initMetricTooltip() {
  const box = $("#hosts");
  const inspect = (ev) => {
    const meter = ev.target.closest(".meter");
    if (meter && activeMeter !== meter) showMetricTooltip(meter);
  };
  box.addEventListener("pointerover", (ev) => {
    if (ev.pointerType !== "touch") inspect(ev);
  });
  box.addEventListener("pointerout", (ev) => {
    if (activeMeter && !activeMeter.contains(ev.relatedTarget)) hideMetricTooltip();
  });
  box.addEventListener("click", (ev) => {
    if (ev.pointerType === "touch") inspect(ev);
  });
  box.addEventListener("focusin", inspect);
  box.addEventListener("focusout", hideMetricTooltip);
  document.addEventListener("pointerdown", ev => {
    if (activeMeter && !activeMeter.contains(ev.target)) hideMetricTooltip();
  });
  document.addEventListener("keydown", ev => { if (ev.key === "Escape") hideMetricTooltip(); });
  addEventListener("scroll", hideMetricTooltip, { passive: true });
  addEventListener("resize", hideMetricTooltip, { passive: true });
}

async function copyPID(button) {
  const text = button.dataset.pid;
  let copied = false;
  try {
    await navigator.clipboard.writeText(text);
    copied = true;
  } catch {
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.style.cssText = "position:fixed;opacity:0;pointer-events:none";
    document.body.appendChild(textarea);
    textarea.select();
    try { copied = document.execCommand("copy"); } catch { /* 由下方显示失败状态 */ }
    textarea.remove();
    button.focus({ preventScroll: true });
  }
  clearTimeout(button.__copyTimer);
  button.classList.toggle("done", copied);
  button.classList.toggle("err", !copied);
  button.innerHTML = copied ? CHECK_ICON : COPY_ICON;
  button.title = copied ? "已复制" : "复制失败，请手动复制 PID";
  button.setAttribute("aria-label", copied ? "已复制" : `复制失败，请手动复制 PID ${text}`);
  if (copied) {
    button.__copyTimer = setTimeout(() => {
      button.classList.remove("done");
      button.innerHTML = COPY_ICON;
      button.title = "复制 PID";
      button.setAttribute("aria-label", `复制 PID ${text}`);
    }, 1500);
  }
}

/* 删除和提交均使用事件委托，不随 DOM 刷新重复绑定。 */
function initActions() {
  const box = $("#hosts");
  box.addEventListener("click", async (ev) => {
    if (ev.target.closest(".show-schedule:enabled")) {
      showMachineSchedule(ev.target.closest(".host-card"));
      return;
    }
    const copyButton = ev.target.closest(".copy-pid");
    if (copyButton) {
      await copyPID(copyButton);
      return;
    }
    const button = ev.target.closest(".del-btn");
    if (button) {
      button.disabled = true;
      try {
        const res = await fetch("/api/queue/" + encodeURIComponent(button.dataset.id), { method: "DELETE" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        auxRefreshNeeded = true;
        await refreshDashboard();
      } catch {
        button.disabled = false;
        $("#connection-status").hidden = false;
      }
      return;
    }
    if (ev.target.closest("button, input, summary, a, .announcement, .meter, [contenteditable]")) return;
    const selection = window.getSelection();
    if (!selection.isCollapsed && selection.containsNode(ev.target, true)) return;
    const card = ev.target.closest(".host-card");
    if (card) selectLinkedMachine(card.dataset.host);
  });

  box.addEventListener("keydown", (ev) => {
    const card = ev.target.closest(".host-card");
    if (card && ev.target === card && (ev.key === "Enter" || ev.key === " ")) {
      ev.preventDefault();
      selectLinkedMachine(card.dataset.host);
    }
  });

  box.addEventListener("submit", async (ev) => {
    const form = ev.target.closest(".resv-form");
    if (!form) return;
    ev.preventDefault();
    const msg = form.querySelector(".form-msg");
    const submit = form.querySelector(".submit-btn");
    const start = parseLocalDT(form.elements.start.value);
    const end = parseLocalDT(form.elements.end.value);
    if (isNaN(start) || isNaN(end)) {
      msg.className = "form-msg err";
      msg.textContent = "时间格式错误，请使用 YYYY-MM-DD HH:MM";
      return;
    }
    const body = {
      host: form.dataset.host,
      cards: form.elements.cards.value.trim() || "all",
      start: start.toISOString(),
      end: end.toISOString(),
      owner: form.elements.owner.value.trim(),
    };
    msg.className = "form-msg";
    msg.textContent = "提交中…";
    submit.disabled = true;
    try {
      const res = await fetch("/api/queue", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok) {
        msg.className = "form-msg err";
        msg.textContent = "失败：" + (data.detail || res.status);
        return;
      }
      if (data.overlaps.length) {
        msg.className = "form-msg warn";
        msg.textContent = "已提交，但与以下占用存在重叠，请自行协调：\n" +
          data.overlaps.map((o) => `${fmtDT(o.start)} 至 ${fmtDT(o.end)} ${o.owner}（卡 ${o.cards}）`).join("\n");
      } else {
        msg.className = "form-msg ok";
        msg.textContent = "占用已提交";
      }
      auxRefreshNeeded = true;
      await refreshDashboard();
    } catch (e) {
      msg.className = "form-msg err";
      msg.textContent = "提交失败：" + e;
    } finally {
      submit.disabled = false;
    }
  });
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    if (eventSource) eventSource.close();
    eventSource = null;
  } else if (polling) {
    auxRefreshNeeded = true;
    refreshDashboard();
    refreshSchedules();
  } else {
    startLiveUpdates();
    refreshSchedules();
  }
});
$("#schedule-refresh").addEventListener("click", refreshSchedules);
initActions();
initScheduleLinking();
initScheduleViewportResize();
initMetricTooltip();
initTimelineInteractions();
startLiveUpdates();
refreshSchedules();
setInterval(() => { if (!document.hidden) refreshSchedules(); }, 60000);
