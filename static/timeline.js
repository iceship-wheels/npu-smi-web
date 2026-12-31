/* Calendar dates come from the configured schedule zone, never the device clock. */
const HOUR = 3600000;
let calendarDays = [];
let calendarDate, calendarTime;

function scheduleDayKey(value) {
  return calendarDate.format(new Date(value));
}

function scheduleTime(value) {
  return calendarTime.format(new Date(value));
}

function scheduleDayTitle(key) {
  const [, month, day] = key.split("-").map(Number);
  return `${month}月${day}日 周${"日一二三四五六"[new Date(key).getUTCDay()]}`;
}

function scheduleRange(entry) {
  const start = scheduleTime(entry.start_time);
  const end = scheduleTime(entry.end_time);
  const day = scheduleDayKey(entry.end_time);
  return scheduleDayKey(entry.start_time) === day ? `${start}–${end}` :
    `${start}–${scheduleDayTitle(day).split(" ")[0]} ${end}`;
}

function buildCalendar(data) {
  const timeZone = data.schedule_timezone;
  calendarDate = new Intl.DateTimeFormat("sv-SE", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" });
  calendarTime = new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  const limit = Date.parse(data.window.end);
  const days = [];
  for (let start = Date.parse(data.window.start); start < limit;) {
    const key = scheduleDayKey(start);
    let end = Math.min(start + 24 * HOUR, limit);
    // A clock change can move midnight away from the 24-hour estimate.
    if (end < limit && (scheduleDayKey(end) === key || scheduleTime(end) !== "00:00")) {
      let lo = start, hi = limit;
      while (hi - lo > 1) {
        const mid = Math.floor((hi + lo) / 2);
        if (scheduleDayKey(mid) === key) lo = mid;
        else hi = mid;
      }
      end = hi;
    }
    days.push({ key, start, end });
    start = end;
  }
  calendarDays = days;
}

function dateButtons(entries) {
  return calendarDays.map(({ key, start, end }, index) => {
    const [date, weekday] = scheduleDayTitle(key).split(" ");
    const hasEntries = entries.some(e => e.start < end && e.end > start);
    const label = index === 0 ? "今天" : index === 1 ? "明天" : weekday;
    return `<button type="button" data-date="${key}"
      title="${date} ${weekday}${hasEntries ? "" : "，无匹配排期"}" class="${hasEntries ? "" : "no-slots"}">
      <span>${label}</span>${Number(key.slice(5, 7))}/${Number(key.slice(8))}</button>`;
  }).join("");
}

function entryDescription(entry) {
  return [entry.user, scheduleDayTitle(scheduleDayKey(entry.start_time)), scheduleRange(entry),
    entry.machines.join("、"), entry.note].filter(Boolean).join("  ");
}

function timelineHTML(day, entries, machines, now, query) {
  const duration = day.end - day.start;
  const position = ms => `${100 * ms / duration}%`;
  const ticks = [];
  for (let elapsed = 0; elapsed < duration; elapsed += HOUR) {
    const time = scheduleTime(day.start + elapsed);
    ticks.push(`<span class="tick" style="left:${position(elapsed)}">${time}</span>`);
  }

  const rows = new Map();
  if (!query) {
    for (const ip of machines.keys()) rows.set(ip, []);
  }
  let hasSlots = false;
  for (const entry of entries) {
    if (entry.start >= day.end || entry.end <= day.start) continue;
    const personMatches = matchesText(query, entry.user, entry.note);
    for (const ip of entry.machines) {
      if (!personMatches && !matchesText(query, ip, machines.get(ip))) continue;
      if (!rows.has(ip)) rows.set(ip, []);
      rows.get(ip).push(entry);
      hasSlots = true;
    }
  }
  if (!hasSlots) return "";

  function machineRow([ip, reservations]) {
    const lanes = [];
    const bars = reservations.map(entry => {
      const start = Math.max(day.start, entry.start), end = Math.min(day.end, entry.end);
      // Entries arrive sorted. Reuse the first available lane, including touching intervals.
      let lane = lanes.findIndex(until => until <= start);
      if (lane < 0) lane = lanes.length;
      lanes[lane] = end;
      const state = entry.end <= now ? "is-past" : entry.start <= now ? "is-active" : "";
      const range = `${scheduleTime(start)}–${end === day.end ? "24:00" : scheduleTime(end)}`;
      return `<button type="button" class="${state ? "slot " + state : "slot"}" data-schedule-id="${esc(entry.id)}"
        aria-label="${esc(entryDescription(entry))}" aria-pressed="false"
        style="left:${position(start - day.start)};width:${position(end - start)};--lane:${lane}">
        <span class="slot-label"><strong>${esc(entry.user)}</strong><span>${range}</span></span></button>`;
    }).join("");
    const name = machines.get(ip);
    const label = `<code>${esc(ip)}</code>${name && name !== ip ? `<small>${esc(name)}</small>` : ""}`;
    return `<div class="machine-row" data-ip="${esc(ip)}" style="--lanes:${lanes.length || 1}">
      <div class="machine-column">
        ${name ? `<button type="button" class="machine-label" data-machine="${esc(name)}" title="查看 ${esc(name)} 的实时监控">${label}</button>`
          : `<div class="machine-label">${label}</div>`}
      </div>
      <div class="track">${bars}</div></div>`;
  }

  return `<div class="timeline" style="--hours:${duration / HOUR}">
    <div class="axis"><div class="axis-heading">机器 IP</div>
      <div class="ruler">${ticks.join("")}<span class="end-tick">24:00</span><time class="now-label" hidden></time></div>
    </div>
    <div class="tracks">
      <div class="grid-lines" aria-hidden="true">${ticks.map((_, i) => `<i style="left:${position(i * HOUR)}"></i>`).join("")}
        <i class="now-line" hidden></i></div>
      ${[...rows].sort((a, b) => Number(!a[1].length) - Number(!b[1].length)).map(machineRow).join("")}
    </div>
  </div>`;
}

function updateTimeMarker(day, now) {
  const axis = $(".ruler");
  if (!axis) return;
  const label = $(".now-label"), line = $(".now-line");
  label.hidden = line.hidden = now < day.start || now >= day.end;
  if (label.hidden) return;
  const left = (now - day.start) / (day.end - day.start) * 100;
  label.style.left = `clamp(24px, ${left}%, 100% - 24px)`;
  line.style.left = `${left}%`;
  setText(label, scheduleTime(now));
  const labelRect = label.getBoundingClientRect();
  const ticks = [...axis.querySelectorAll(".tick, .end-tick")];
  const collisions = ticks.map(tick => {
    const rect = tick.getBoundingClientRect();
    return rect.right + 5 > labelRect.left && rect.left - 5 < labelRect.right;
  });
  ticks.forEach((tick, i) => { tick.style.visibility = collisions[i] ? "hidden" : ""; });
}

function initTimelineInteractions() {
  const viewport = $("#schedule-viewport"), tooltip = $("#schedule-tooltip");
  const hide = () => { tooltip.hidden = true; };
  function show(slot) {
    tooltip.textContent = slot.getAttribute("aria-label");
    tooltip.hidden = false;
    const rect = slot.getBoundingClientRect();
    const left = rect.left + (rect.width - tooltip.offsetWidth) / 2;
    const top = rect.top - tooltip.offsetHeight - 6;
    tooltip.style.left = `${Math.max(8, Math.min(innerWidth - tooltip.offsetWidth - 8, left))}px`;
    tooltip.style.top = `${top < 8 ? rect.bottom + 6 : top}px`;
  }
  viewport.addEventListener("click", ev => {
    const slot = ev.target.closest(".slot");
    const machine = ev.target.closest("[data-machine]");
    hide();
    if (slot) {
      selectLinkedSchedule(slot.dataset.scheduleId);
      if (ev.pointerType === "touch" && slot.getAttribute("aria-pressed") === "true") show(slot);
    } else if (machine) showMachine(machine.dataset.machine);
  });
  viewport.addEventListener("pointerover", ev => {
    const slot = ev.target.closest(".slot");
    if (slot && ev.pointerType !== "touch") show(slot);
  });
  viewport.addEventListener("pointerout", hide);
  viewport.addEventListener("focusin", ev => {
    if (ev.target.matches(".slot:focus-visible")) show(ev.target);
  });
  viewport.addEventListener("focusout", hide);
  document.addEventListener("pointerdown", hide);
  document.addEventListener("keydown", ev => { if (ev.key === "Escape") hide(); });
  document.addEventListener("scroll", hide, { capture: true, passive: true });
  addEventListener("resize", () => {
    hide();
    updateScheduleViewport();
    updateTimeMarker(selectedDay, scheduleNow);
  });
}
