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
function bar(pct, warn = 50, high = 85, kind = "", detail = "") {
  const numeric = Number(pct);
  const p = Number.isFinite(numeric) ? Math.max(0, Math.min(100, numeric)) : 0;
  const cls = p >= high ? "high" : p >= warn ? "warn" : "";
  const attrs = detail ? ` role="img" tabindex="0" data-detail="${esc(detail)}" aria-label="${esc(detail)}，使用率 ${p.toFixed(0)}%"` : "";
  return `<span class="meter ${kind} ${cls}"${attrs}><span class="meter-track" aria-hidden="true"><span class="meter-fill" style="--value:${p}%"></span></span><span class="meter-value">${p.toFixed(0)}<small>%</small></span></span>`;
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

function setHTML(el, html) {
  if (el.__renderedHTML === html) return;
  el.__renderedHTML = html;
  el.innerHTML = html;
}
function setText(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

/** 状态表格 + 断连/解析失败信息 */
function statusHTML(s) {
  if (s && s.disabled) {
    return `<div class="host-err">该主机已停用，不再轮询。</div>`;
  }
  if (s && s.connected && s.chips.length) {
    const rows = s.chips.map((c) => {
      const hasTotal = Number(c.hbm_total) > 0 && Number.isFinite(Number(c.hbm_used));
      const hbmPct = hasTotal ? (c.hbm_used / c.hbm_total) * 100 : null;
      const hbmDetail = `${formatMB(c.hbm_used)} / ${formatMB(c.hbm_total)}`;
      const hbmCell = hbmPct === null
        ? `<span class="hbm-usage" title="${esc(hbmDetail)}">${esc(formatMB(c.hbm_used))}</span>`
        : bar(hbmPct, 50, 85, "hbm", hbmDetail);
      return `<tr>
        <td><span class="chip-id">${esc(c.id)}</span></td>
        <td>${bar(c.aicore ?? 0, 50, 85, "core")}</td>
        <td>${hbmCell}</td>
      </tr>`;
    }).join("");
    const modelBlock = (s.models || []).length
      ? `<div class="model-box">
          <div class="section-label">运行模型</div>
          ${(s.models || []).map((m) => `
          <div class="model-item" title="${esc(m.model)}">
            <div class="model-heading"><span class="model-name">${esc(m.model)}</span><span class="model-cont">${esc(m.container)}</span></div>
            <div class="model-meta"><span>PID ${esc(m.pid)}</span><span>${esc(fmtUptime(m.uptime))}</span><button type="button" class="copy-pid" data-pid="${esc(m.pid)}" title="复制 PID" aria-label="复制 PID ${esc(m.pid)}">${COPY_ICON}</button></div>
          </div>`).join("")}
        </div>`
      : "";
    return `<table class="chip-table">
        <thead><tr><th scope="col">NPU</th><th scope="col">AI Core</th><th scope="col">HBM</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>${modelBlock}`;
  }
  if (s && s.connected) {
    return `<div class="host-err">${esc(s.raw || s.error || "")}</div>`;
  }
  if (s) {
    return `<div class="host-err">${esc(s.error || "连接失败")}</div>`;
  }
  return `<div class="host-err">正在读取设备状态…</div>`;
}

function badgeHTML(s) {
  if (!s) return '<span class="badge warn">加载中</span>';
  if (s.disabled) return '<span class="badge offline">已停用</span>';
  if (!s.connected) return '<span class="badge offline">已断连</span>';
  if (!s.chips.length) return '<span class="badge warn">解析失败</span>';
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
function hostCardShell(name) {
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
  return `<article class="host-card" data-host="${esc(name)}" aria-label="${esc(name)}">
    <div class="host-head"><span class="host-name">${esc(name)}</span><span class="badge-slot"></span></div>
    <div class="announce" title="双击编辑公告" tabindex="0" role="textbox" aria-label="${esc(name)} 公告" data-host="${esc(name)}"></div>
    <div class="announce-msg" role="status" hidden></div>
    <div class="status-box"></div>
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
      card.classList.toggle("offline", !!(s && (!s.connected || !s.chips.length)));
      setHTML(card.querySelector(".badge-slot"), badgeHTML(s));
      setHTML(card.querySelector(".status-box"), statusHTML(s));
    }
    if (SHOW_RESERVATIONS) {
      setHTML(card.querySelector(".queue-box"), queueHTML(name));
      setText(card.querySelector(".queue-count"), `${(queueByHost[name] || []).length} 条`);
    }
    const ann = card.querySelector(".announce");
    if (ann && document.activeElement !== ann && !ann.dataset.dirty) setText(ann, announcements[name] || "");
  }
}

function renderHosts() {
  const box = $("#hosts");
  box.innerHTML = hostNames.map(hostCardShell).join("");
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
  box.querySelectorAll(".announce").forEach((el) => {
    let editOrigin = "";
    const edit = () => {
      if (el.isContentEditable) return;
      editOrigin = el.textContent;
      el.contentEditable = "true";
      el.focus();
    };
    el.addEventListener("dblclick", edit);
    const save = async () => {
      if (!el.isContentEditable) return;
      el.contentEditable = "false";
      if (el.dataset.cancelled) {
        delete el.dataset.cancelled;
        return;
      }
      const text = el.textContent.trim();
      setText(el, text);
      const msg = el.parentElement.querySelector(".announce-msg");
      msg.hidden = true;
      el.removeAttribute("aria-invalid");
      try {
        const res = await fetch("/api/announcements/" + encodeURIComponent(el.dataset.host), {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        announcements[el.dataset.host] = text;
        delete el.dataset.dirty;
        if (!eventSource) {
          auxRefreshNeeded = true;
          refreshDashboard();
        }
      } catch {
        // 后台刷新不得覆盖未保存内容；用户重新编辑并失焦即可重试。
        el.dataset.dirty = "1";
        el.setAttribute("aria-invalid", "true");
        msg.textContent = "保存失败，内容已保留；请重新编辑后保存。";
        msg.hidden = false;
      }
    };
    el.addEventListener("blur", save);
    el.addEventListener("keydown", (ev) => {
      if (!el.isContentEditable && (ev.key === "Enter" || ev.key === "F2")) {
        ev.preventDefault();
        edit();
      } else if (ev.key === "Enter") {
        ev.preventDefault();
        el.blur();
      } else if (ev.key === "Escape" && el.isContentEditable) {
        el.dataset.cancelled = "1";
        setText(el, editOrigin);
        el.blur();
      }
    });
  });
  updateCards();
}

function applyDashboard(data) {
  hostStatus = data.hosts || {};
  if (data.announcements && typeof data.announcements === "object") announcements = data.announcements;
  if (SHOW_RESERVATIONS && Array.isArray(data.queue)) {
    queueByHost = {};
    for (const e of data.queue) (queueByHost[e.host] ||= []).push(e);
  }
  const names = Object.keys(hostStatus);
  if (names.join("\n") !== hostNames.join("\n")) {
    hostNames = names;
    renderHosts();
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

function initMetricTooltip() {
  const tooltip = $("#metric-tooltip");
  const box = $("#hosts");
  let current = null;
  const hide = () => {
    current = null;
    tooltip.hidden = true;
  };
  const show = (meter) => {
    if (current === meter) return;
    current = meter;
    tooltip.textContent = meter.dataset.detail;
    tooltip.style.visibility = "hidden";
    tooltip.hidden = false;
    const rect = meter.getBoundingClientRect();
    const width = tooltip.offsetWidth;
    const left = Math.max(8, Math.min(innerWidth - width - 8, rect.left + rect.width / 2 - width / 2));
    const top = Math.max(8, rect.top - tooltip.offsetHeight - 8);
    tooltip.style.left = `${left}px`;
    tooltip.style.top = `${top}px`;
    tooltip.style.visibility = "visible";
  };
  box.addEventListener("pointerover", (ev) => {
    const meter = ev.target.closest(".meter[data-detail]");
    if (meter) show(meter);
  });
  box.addEventListener("pointerout", (ev) => {
    if (current && !current.contains(ev.relatedTarget)) hide();
  });
  box.addEventListener("focusin", (ev) => {
    const meter = ev.target.closest(".meter[data-detail]");
    if (meter) show(meter);
  });
  box.addEventListener("focusout", hide);
  addEventListener("scroll", hide, { passive: true });
  addEventListener("resize", hide, { passive: true });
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
    const copyButton = ev.target.closest(".copy-pid");
    if (copyButton) {
      await copyPID(copyButton);
      return;
    }
    const button = ev.target.closest(".del-btn");
    if (!button) return;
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
  } else {
    startLiveUpdates();
  }
});
initActions();
initMetricTooltip();
startLiveUpdates();
