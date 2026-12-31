"""Desktop/mobile visual and interaction checks with synthetic API data."""

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from frontend_perf import fixture, install_event_source


ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "artifacts"


def cards_in_first_row(page):
    return page.evaluate("""
      () => {
        const cards = [...document.querySelectorAll('.host-card')];
        const firstTop = cards[0].getBoundingClientRect().top;
        return cards.filter(card => Math.abs(card.getBoundingClientRect().top - firstTop) < 1).length;
      }
    """)


def wait_until(page, predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        page.wait_for_timeout(50)
    raise AssertionError("Condition did not become true before timeout")


class StaticHandler(SimpleHTTPRequestHandler):
    def translate_path(self, path):
        from urllib.parse import urlsplit
        url_path = urlsplit(path).path
        relative = url_path[len("/static/"):] if url_path.startswith("/static/") else "index.html"
        return str(ROOT / "static" / relative)


def check_timeline(page, hosts, now, schedule_entries):
    expect(page.locator("#schedule-dates button")).to_have_count(8)
    expect(page.locator(".machine-row")).to_have_count(6)
    expect(page.locator(".now-label")).to_have_text("10:36")
    expect(page.locator(".slot.is-active")).to_have_count(2)
    slot = page.locator(".slot.is-active").first
    slot.hover()
    expect(page.locator("#schedule-tooltip")).to_contain_text("训练任务")
    expect(page.locator("#schedule-tooltip")).to_contain_text("09:00–11:00")
    monitor_y = page.locator("#monitor").bounding_box()["y"]
    slot.click()
    expect(page.locator(".slot.is-source")).to_have_count(2)
    expect(page.locator("#schedule-tooltip")).to_be_hidden()
    assert page.locator("#monitor").bounding_box()["y"] == monitor_y
    expect(page.locator(".host-card.is-associated")).to_have_count(2)
    slot.press("Escape")
    expect(page.locator(".slot.is-source")).to_have_count(0)
    page.locator("#host-filter").select_option("reserved")
    expect(page.locator(".host-card:visible")).to_have_count(2)
    page.locator("#host-filter").select_option("all")
    page.locator("#schedule-search").fill("推理")
    expect(page.locator(".slot")).to_have_count(1)
    page.locator('.host-card[data-host="npu-03"] .show-schedule').click()
    expect(page.locator("#schedule-search")).to_have_value("推理")
    page.locator(".slot").click()
    expect(page.locator(".slot.is-source")).to_have_count(1)
    page.locator("#schedule-search").fill("训练")
    expect(page.locator(".slot.is-source")).to_have_count(0)
    expect(page.locator(".host-card.is-associated")).to_have_count(0)
    page.locator("#schedule-search").fill("")
    page.locator("#schedule-search").fill("npu-02")
    expect(page.locator(".machine-row")).to_have_count(1)
    expect(page.locator(".slot")).to_have_count(2)
    page.reload()
    expect(page.locator("#schedule-search")).to_have_value("npu-02")
    expect(page.locator(".machine-row")).to_have_count(1)
    page.locator("#schedule-search").fill("")
    midnight = now.replace(hour=0, minute=0)
    original_count = len(schedule_entries)
    for i, (user, start, end, machine, note) in enumerate([
        ("周航", 1, 7, 1, "长文本测试"), ("王欣", 14, 19, 1, "模型验证"),
        ("林晓", 17, 23, 2, "精度验证"), ("许言", 6, 12, 3, "吞吐测试"),
        ("陈宇", 18, 28, 3, "跨天验证"), ("刘洋", 2, 8, 4, "训练"),
        ("王欣", 14, 19, 4, "模型验证"), ("郑浩", 8, 15, 5, "推理"),
        ("沈明", 16, 20, 5, "验证"), ("林晓", 17, 23, 6, "精度验证"),
        ("柳青", 11, 12, 6, "调试"), ("郑浩", 25, 32, 5, "次日"),
    ]):
        schedule_entries.append({
            "id": f"demo-{i}", "user": user,
            "start_time": (midnight + timedelta(hours=start)).isoformat(),
            "end_time": (midnight + timedelta(hours=end)).isoformat(),
            "machines": [hosts[f"npu-{machine:02d}"]["address"]], "note": note,
        })
    page.evaluate("refreshSchedules()")
    slot.click()
    page.mouse.move(0, 0)
    expect(page.locator(".host-card.is-associated")).to_have_count(2)
    # Show the complete first row of cards and its matching booking in the README.
    page.screenshot(path=str(ARTIFACTS / "dashboard-overview.png"),
                    clip={"x": 0, "y": 0, "width": 1440, "height": 900})
    slot.press("Escape")
    page.screenshot(path=str(ARTIFACTS / "timeline.png"))
    colors = [page.locator(selector).first.evaluate("el => getComputedStyle(el).backgroundColor")
              for selector in [".slot.is-past", ".slot.is-active", ".slot:not(.is-past,.is-active)"]]
    assert len(set(colors)) == 3
    expect(page.locator("#schedule-mode, .schedule-table")).to_have_count(0)
    for width in [1280, 1024, 768, 390, 320]:
        page.set_viewport_size({"width": width, "height": 800})
        page.locator("#schedule-dates button").first.click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        # Tracks use the full meter width at every breakpoint, without inline readings.
        assert page.locator(".chip-table tbody tr").first.evaluate("""row => {
            const meters = [...row.querySelectorAll(".meter")];
            return meters.length === 2 && meters.every(meter =>
                !meter.textContent.trim() && meter.querySelector(".meter-track").offsetWidth === meter.offsetWidth);
        }""")
        expect(page.locator(".now-label")).to_be_in_viewport()
        if width == 390:
            page.mouse.move(0, 0)
            page.screenshot(path=str(ARTIFACTS / "timeline-narrow.png"))
            expect(page.locator('.slot[data-schedule-id="demo-3"] strong')).to_be_in_viewport()
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.locator("#schedule-dates button").nth(1).click()
    expect(page.locator(".now-label")).to_be_hidden()
    expect(page.locator(".slot")).to_have_count(2)
    overnight = page.locator('.slot[data-schedule-id="demo-4"]')
    assert overnight.evaluate("el => el.offsetLeft === 0 && Math.abs(el.offsetWidth * 6 - el.parentElement.offsetWidth) < 6")
    overnight.hover()
    expect(page.locator("#schedule-tooltip")).to_contain_text("跨天验证")
    overnight.click()
    page.evaluate("refreshSchedules()")
    expect(overnight).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    page.locator("#schedule-dates button").nth(7).click()
    expect(page.locator(".schedule-empty")).to_contain_text("当天没有排期")
    page.locator('.host-card[data-host="npu-03"] .show-schedule').click()
    expect(page.locator('.slot[data-schedule-id="demo-3"]')).to_be_focused()
    expect(page.locator("#schedule-dates button").first).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    # Overlap on the same machine must be visible and independently selectable.
    schedule_entries.append(dict(schedule_entries[0], id="overlap", user="赵琦"))
    page.evaluate("refreshSchedules()")
    first = page.locator('.machine-row[data-ip="61.47.19.71"]')
    assert first.locator(".slot.is-active").evaluate_all(
        "els => els.length === 2 && els[0].getBoundingClientRect().bottom <= els[1].getBoundingClientRect().top")
    # Splitting a single long reservation twice should not duplicate a selection ID.
    schedule_entries.append(dict(schedule_entries[0], id="long", user="测试",
                                 start_time=midnight.isoformat(), end_time=(midnight + timedelta(hours=15)).isoformat()))
    schedule_entries.append(dict(schedule_entries[0], id="nested", user="测试", machines=["192.0.2.6"]))
    page.evaluate("refreshSchedules()")
    split = first.locator('.slot[data-schedule-id^="long"]')
    expect(split).to_have_count(3)
    split.last.click()
    expect(page.locator(".slot.is-source")).to_have_count(1)
    page.keyboard.press("Escape")
    del schedule_entries[original_count:]
    page.evaluate("refreshSchedules()")


def check_dst(page):
    for start, end, hours in [
        ("2026-03-08T05:00:00Z", "2026-03-16T04:00:00Z", 23),
        ("2026-11-01T04:00:00Z", "2026-11-09T05:00:00Z", 25),
    ]:
        durations = page.evaluate("""([start, end]) => {
            buildCalendar({schedule_timezone: "America/New_York", window: {start, end}});
            return calendarDays.map(d => (d.end - d.start) / HOUR);
        }""", [start, end])
        assert durations == [hours] + [24] * 7


def check_meters(page):
    page.emulate_media(reduced_motion="reduce")
    result = page.evaluate("""() => {
        const core = document.querySelector(".meter.core");
        const hbm = document.querySelector(".meter.hbm");
        hbm.focus();
        const hosts = structuredClone(hostStatus);
        const ctx = document.createElement("canvas").getContext("2d");
        const rgb = meter => {
            ctx.fillStyle = getComputedStyle(meter.querySelector(".meter-fill")).backgroundColor;
            ctx.fillRect(0, 0, 1, 1);
            return [...ctx.getImageData(0, 0, 1, 1).data].slice(0, 3);
        };
        return [5, 49, 50, 84, 85, 95].map(value => {
            Object.assign(hosts["npu-01"].chips[0], {aicore: value, hbm_used: value, hbm_total: 100});
            applyDashboard({hosts});
            return {core: rgb(core), hbm: rgb(hbm), focused: document.activeElement === hbm};
        });
    }""")
    assert all(r["focused"] and r["core"] != r["hbm"] for r in result)
    for metric in ["core", "hbm"]:
        brightness = [0.213 * r + 0.715 * g + 0.072 * b for r, g, b in (row[metric] for row in result)]
        assert brightness == sorted(brightness, reverse=True)
        assert brightness[0] - brightness[-1] > 120
        for i in (1, 3):
            assert max(abs(a - b) for a, b in zip(result[i][metric], result[i + 1][metric])) <= 4
    expect(page.locator("#metric-tooltip")).to_have_text("HBM 95% · 95 MB / 100 MB")
    page.emulate_media(reduced_motion="no-preference")


def check_schedule_refresh(page):
    """A telemetry burst and a minute tick must not recreate the focused booking."""
    slot = page.locator(".slot.is-active").first
    slot.focus()
    assert page.evaluate("""() => {
        const focused = document.activeElement;
        const hosts = structuredClone(hostStatus);
        for (let i = 0; i < 10; i++) {
            hosts["npu-01"].chips[0].aicore = i;
            applyDashboard({hosts});
        }
        renderSchedules({...lastScheduleData, server_time: "2026-12-28T10:37:00+08:00"});
        return focused.isConnected && focused === document.activeElement;
    }""")
    expect(page.locator(".now-label")).to_have_text("10:37")
    page.evaluate('renderSchedules({...lastScheduleData, server_time: "2026-12-28T11:00:00+08:00"})')
    expect(page.locator(".slot.is-active")).to_have_count(1)
    expect(page.locator('.host-card[data-host="npu-01"] .badge')).to_have_text("无预约")
    page.evaluate("renderSchedules({...lastScheduleData, schedules: []})")
    expect(page.locator(".schedule-empty")).to_contain_text("未来八天没有排期")
    page.evaluate("renderSchedules({...lastScheduleData, last_synced_at: null, last_scanned_at: null})")
    expect(page.locator(".schedule-empty")).to_contain_text("尚未收到共享表格同步")
    expect(page.locator('.host-card[data-host="npu-01"] .badge')).to_have_text("在线")


def main():
    hosts, queue, announcements = fixture()
    hosts["npu-01"]["address"] = "61.47.19.71"
    hosts["npu-02"]["address"] = "61.47.19.72"
    hosts["npu-03"]["address"] = "90.90.81.179"
    for i in range(4, 7):
        hosts[f"npu-{i:02d}"]["address"] = f"192.0.2.{i}"
    now = datetime(2026, 12, 28, 10, 36, tzinfo=timezone(timedelta(hours=8)))
    active_start = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    future_start = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=3)
    schedule_entries = [
        {
            "id": "schedule-active-a",
            "user": "张三/A12345",
            "start_time": active_start.isoformat(),
            "end_time": (active_start + timedelta(hours=2)).isoformat(),
            "machines": ["61.47.19.71"],
            "note": "训练任务",
        },
        {
            "id": "schedule-active-b",
            "user": "张三/A12345",
            "start_time": active_start.isoformat(),
            "end_time": (active_start + timedelta(hours=4)).isoformat(),
            "machines": ["61.47.19.72"],
            "note": "训练任务",
        },
        {
            "id": "schedule-future",
            "user": "lisi",
            "start_time": future_start.isoformat(),
            "end_time": (future_start + timedelta(hours=2)).isoformat(),
            "machines": ["90.90.81.179"],
            "note": "推理验证",
        },
    ]
    schedule_fail = {"enabled": False}

    def schedule_body():
        return {
            "success": True,
            "version": 7,
            "server_time": now.isoformat(),
            "schedule_timezone": "Asia/Shanghai",
            "window": {
                "start": now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(),
                "end": (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=8)).isoformat(),
            },
            "last_scanned_at": now.isoformat(),
            "last_synced_at": now.isoformat(),
            "schedules": schedule_entries,
        }

    ARTIFACTS.mkdir(exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(StaticHandler, directory=str(ROOT / "static")))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000}, timezone_id="UTC")
            install_event_source(page, hosts, announcements)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            announcement_fail = {"enabled": False}

            def api(route):
                request = route.request
                path = request.url.split("/api/", 1)[1].split("?", 1)[0]
                if path == "v1/schedules" and request.method == "GET":
                    if schedule_fail["enabled"]:
                        route.fulfill(status=503, content_type="application/json", body=json.dumps({
                            "success": False, "error": {"code": "SYNTHETIC", "message": "模拟读取失败"},
                        }))
                        return
                    body = schedule_body()
                elif path == "dashboard":
                    body = {"hosts": hosts} if "hostsOnly=1" in request.url else {
                        "hosts": hosts, "queue": queue, "announcements": announcements,
                    }
                elif path == "queue" and request.method == "POST":
                    entry = json.loads(request.post_data)
                    entry["id"] = "browser-new"
                    entry["active"] = False
                    queue.append(entry)
                    body = {"entry": entry, "overlaps": []}
                elif path.startswith("queue/") and request.method == "DELETE":
                    entry_id = path.split("/", 1)[1]
                    queue[:] = [entry for entry in queue if entry["id"] != entry_id]
                    body = {"ok": True}
                elif path.startswith("announcements/") and request.method == "PUT":
                    host = path.split("/", 1)[1]
                    if announcement_fail["enabled"] and host == "npu-01":
                        route.fulfill(status=503, content_type="application/json", body='{"detail":"synthetic failure"}')
                        return
                    announcements[host] = json.loads(request.post_data)["text"]
                    body = {"ok": True, "announcements": announcements}
                else:
                    route.fulfill(status=404, content_type="application/json", body="{}")
                    return
                route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

            page.route("**/api/**", api)
            page.goto(f"http://127.0.0.1:{server.server_port}/?view=list")
            page.wait_for_selector(".timeline")
            assert "view=" not in page.url
            page.wait_for_load_state("networkidle")
            page.wait_for_selector(".host-card")
            assert page.locator(".host-card").count() == 6
            assert page.locator(".chip-table tbody tr").count() == 48
            expect(page.locator("h1")).to_have_text("机器排期")
            assert page.locator("#big-clock, #refresh-time, .host-updated").count() == 0
            assert page.locator("link[href*='fonts.googleapis']").count() == 0
            check_timeline(page, hosts, now, schedule_entries)
            expect(page.locator(".slot")).to_have_count(4)
            expect(page.locator("#schedule-resize-handle")).to_be_hidden()
            assert page.locator("#schedule-viewport").evaluate("el => el.style.height === 'auto'")
            expect(page.locator(".timeline")).to_contain_text("张三/A12345")
            expect(page.locator(".timeline")).to_contain_text("61.47.19.72")
            expect(page.locator(".slot.is-active")).to_have_count(2)
            expect(page.locator("#schedule-sync")).to_contain_text("表格扫描于")
            schedule_fail["enabled"] = True
            page.locator("#schedule-refresh").click()
            expect(page.locator("#schedule-error")).to_be_visible()
            expect(page.locator(".timeline")).to_contain_text("张三/A12345")
            schedule_fail["enabled"] = False
            page.locator("#schedule-refresh").click()
            expect(page.locator("#schedule-error")).to_be_hidden()

            active_row = page.locator('.slot[data-schedule-id="schedule-active-a+schedule-active-b"]').first
            machine2_tail = page.locator('.slot[data-schedule-id="schedule-active-b"]')
            future_row = page.locator('.slot[data-schedule-id="schedule-future"]')
            npu01 = page.locator('.host-card[data-host="npu-01"]')
            npu02 = page.locator('.host-card[data-host="npu-02"]')
            npu03 = page.locator('.host-card[data-host="npu-03"]')
            expect(npu01).to_have_class("host-card")
            expect(npu02).to_have_class("host-card")
            expect(npu03).to_have_class("host-card is-unreserved")
            expect(npu03.locator(".announce")).to_be_hidden()
            expect(npu03.locator(".notice-icon")).to_be_hidden()
            expect(npu01.locator(".notice-icon")).to_be_visible()
            expect(npu03.locator(".show-schedule")).to_be_enabled()
            expect(page.locator('[data-host="npu-04"] .show-schedule')).to_be_disabled()
            assert npu01.locator(".chip-table").bounding_box()["y"] == npu03.locator(".chip-table").bounding_box()["y"]
            npu03.hover()
            npu03.locator(".edit-announce").click()
            expect(npu03.locator(".announce")).to_be_focused()
            npu03.locator(".announce").fill("取消新增")
            npu03.locator(".announce").press("Escape")
            expect(npu03.locator(".announce")).to_be_hidden()
            assert not announcements.get("npu-03")
            npu03.locator(".edit-announce").focus()
            npu03.locator(".edit-announce").press("Enter")
            npu03.locator(".announce").fill("临时公告")
            npu03.locator(".save-announce").click()
            wait_until(page, lambda: announcements.get("npu-03") == "临时公告")
            expect(npu03.locator(".notice-icon")).to_be_visible()
            npu03.locator(".edit-announce").click()
            expect(npu03.locator(".notice-icon")).to_be_hidden()
            npu03.locator(".announce").fill("")
            npu03.locator(".announce").press("Enter")
            wait_until(page, lambda: announcements.get("npu-03") == "")
            expect(npu03.locator(".announce")).to_be_hidden()
            expect(npu03.locator(".notice-icon")).to_be_hidden()
            expect(npu01.locator(".badge-slot .badge")).to_have_text("占用中")
            expect(npu01.locator(".badge-slot .badge")).to_have_css("color", "rgb(8, 127, 116)")
            expect(npu01.locator(".badge-slot .badge")).to_have_attribute("title", "采集在线，当前存在进行中的预约；仅表示预约状态，不代表实际负载。")
            expect(npu03.locator(".badge-slot .badge")).to_have_text("无预约")
            expect(npu03.locator(".badge-slot .badge")).to_have_css("color", "rgb(99, 113, 137)")
            expect(npu03.locator(".badge-slot .badge")).to_have_attribute("title", "采集在线，当前没有进行中的预约；不代表机器实际空闲，未来预约可在排期表中查看。")
            expect(npu03).to_have_css("background-color", "rgb(255, 255, 255)")
            assert npu03.evaluate("el => getComputedStyle(el).backgroundImage") == "none"
            assert "已停用" in page.evaluate("badgeHTML({ disabled: true }, 'unreserved')")
            assert "无预约" not in page.evaluate("badgeHTML({ disabled: true }, 'unreserved')")
            expect(page.locator('.host-card[data-host="npu-04"]')).to_have_class("host-card is-unreserved")
            expect(active_row).to_have_css("background-color", "rgb(8, 127, 116)")
            active_row.click()
            expect(active_row).to_have_class("slot is-active is-source")
            expect(npu01).to_have_class("host-card is-associated")
            expect(npu02).to_have_class("host-card is-associated")
            expect(npu03).to_have_class("host-card is-unreserved")
            expect(active_row).to_have_css("outline-color", "rgb(35, 76, 188)")
            expect(npu01).to_have_css("background-color", "rgb(242, 246, 255)")
            expect(npu01).to_have_css("border-top-width", "1px")
            assert "61.47.19.71" in active_row.get_attribute("aria-label")
            assert "61.47.19.72" in active_row.get_attribute("aria-label")
            assert "61.47.19.72" in machine2_tail.get_attribute("aria-label")
            assert "61.47.19.71" not in machine2_tail.get_attribute("aria-label")
            page.screenshot(path=str(ARTIFACTS / "schedule-link-schedule.png"), full_page=False)
            active_row.click()
            expect(active_row).to_have_class("slot is-active")
            expect(npu01).to_have_class("host-card")
            expect(page.locator("#schedule-content .is-source, #schedule-content .is-associated, #hosts .is-source, #hosts .is-associated")).to_have_count(0)

            active_row.focus()
            active_row.press("Enter")
            expect(active_row).to_have_attribute("aria-pressed", "true")
            active_row.press("Escape")
            expect(page.locator("#schedule-content .is-source, #schedule-content .is-associated, #hosts .is-source, #hosts .is-associated")).to_have_count(0)

            # Future slots are directly selectable too, not only through a machine card.
            machine2_tail.click()
            expect(machine2_tail).to_have_class("slot is-source")
            expect(npu02).to_have_class("host-card is-associated")
            expect(npu01).to_have_class("host-card")
            machine2_tail.click()
            expect(machine2_tail).to_have_class("slot")
            expect(npu02).to_have_class("host-card")

            npu01.locator(".host-name").click()
            expect(npu01).to_have_class("host-card is-source")
            expect(npu02).to_have_class("host-card is-associated")
            expect(active_row).to_have_class("slot is-active is-associated")
            expect(npu01).to_have_css("background-color", "rgb(242, 246, 255)")
            expect(npu02).to_have_css("background-color", "rgb(242, 246, 255)")
            expect(npu01).to_have_css("border-top-width", "1px")
            assert "inset" in npu01.evaluate("el => getComputedStyle(el).boxShadow")
            expect(npu02).to_have_css("border-top-width", "1px")
            expect(future_row).not_to_have_class("slot is-associated")
            schedule_entries[0]["note"] = "训练任务（刷新后）"
            page.locator("#schedule-refresh").click()
            page.wait_for_function("() => !scheduleRefreshInFlight")
            assert "训练任务（刷新后）" in active_row.get_attribute("aria-label")
            expect(npu01).to_have_class("host-card is-source")
            expect(npu02).to_have_class("host-card is-associated")
            expect(active_row).to_have_class("slot is-active is-associated")
            page.screenshot(path=str(ARTIFACTS / "schedule-link-machine.png"), full_page=False)

            npu02.locator(".host-name").click()
            expect(npu02).to_have_class("host-card is-source")
            expect(npu01).to_have_class("host-card is-associated")
            expect(active_row).to_have_class("slot is-active is-associated")
            expect(machine2_tail).to_have_class("slot is-associated")

            npu03.locator(".host-name").click()
            expect(npu03).to_have_class("host-card is-unreserved is-source")
            expect(npu03).to_have_css("background-color", "rgb(242, 246, 255)")
            expect(npu03.locator(".badge-slot .badge")).to_have_text("无预约")
            assert npu03.evaluate("el => getComputedStyle(el).backgroundImage") == "none"
            expect(npu01).to_have_class("host-card")
            expect(npu02).to_have_class("host-card")
            expect(future_row).to_have_class("slot is-associated")
            expect(active_row).to_have_class("slot is-active")
            npu03.locator(".host-name").click()
            expect(npu03).to_have_class("host-card is-unreserved")
            expect(future_row).to_have_class("slot")

            # Only overflowing content gets a resize slider; short content remains naturally sized.
            original_schedule_count = len(schedule_entries)
            for index in range(24):
                schedule_entries.append({
                    "id": f"schedule-long-{index}",
                    "user": f"并行预约{index:02d}",
                    "start_time": future_start.isoformat(),
                    "end_time": (future_start + timedelta(hours=1)).isoformat(),
                    "machines": ["90.90.81.179"],
                    "note": "滚动区域测试",
                })
            page.locator("#schedule-refresh").click()
            page.wait_for_function("() => !scheduleRefreshInFlight")
            expect(page.locator(".slot")).to_have_count(28)
            viewport = page.locator("#schedule-viewport")
            resize_handle = page.locator("#schedule-resize-handle")
            expect(resize_handle).to_be_visible()
            assert viewport.evaluate("el => el.scrollHeight > el.clientHeight")
            label = page.locator('.machine-row[data-ip="90.90.81.179"] .machine-label')
            viewport.evaluate("el => el.scrollTop = el.scrollHeight / 2")
            expect(label).to_be_in_viewport()
            assert label.bounding_box()["y"] >= page.locator(".axis").bounding_box()["y"] + 37
            viewport.evaluate("el => el.scrollTop = 0")
            assert round(viewport.bounding_box()["height"]) == 360
            handle_box = resize_handle.bounding_box()
            page.mouse.move(handle_box["x"] + handle_box["width"] / 2, handle_box["y"] + handle_box["height"] / 2)
            page.mouse.down()
            page.mouse.move(handle_box["x"] + handle_box["width"] / 2, handle_box["y"] + handle_box["height"] / 2 + 120, steps=6)
            page.mouse.up()
            assert round(viewport.bounding_box()["height"]) == 480
            resize_handle.focus()
            resize_handle.press("ArrowUp")
            assert round(viewport.bounding_box()["height"]) == 504
            resize_handle.dblclick()
            assert round(viewport.bounding_box()["height"]) == 360
            resize_handle.blur()
            page.mouse.move(0, 0)
            page.screenshot(path=str(ARTIFACTS / "schedule-resizable.png"), full_page=False)
            del schedule_entries[original_schedule_count:]
            page.locator("#schedule-refresh").click()
            page.wait_for_function("() => !scheduleRefreshInFlight")
            expect(page.locator(".slot")).to_have_count(4)
            expect(resize_handle).to_be_hidden()
            assert viewport.evaluate("el => el.style.height === 'auto'")

            # Editing, cancelling and inspecting telemetry must leave the selected host intact.
            npu01.locator(".host-name").click()
            npu01.hover()
            edit = npu01.locator(".edit-announce")
            notice = npu01.locator(".announce")
            assert abs(edit.bounding_box()["y"] - notice.bounding_box()["y"]) < 10
            assert not npu01.locator(".host-head .edit-announce").count()
            edit.click()
            expect(notice).to_be_focused()
            notice.fill("中文输入法")
            notice.dispatch_event("keydown", {"key": "Enter", "isComposing": True})
            expect(notice).to_be_focused()
            notice.press("Escape")
            expect(edit).to_be_focused()
            expect(npu01).to_have_class("host-card is-source")
            edit.click()
            notice.fill("放弃本次修改")
            npu01.locator(".cancel-announce").click()
            expect(notice).to_have_text("夜间维护，请提前预约")
            assert announcements["npu-01"] == "夜间维护，请提前预约"
            page.mouse.move(0, 0)
            edit.focus()
            edit.press("Enter")
            notice.press("Tab")
            expect(npu01.locator(".save-announce")).to_be_focused()
            npu01.locator(".save-announce").press("Tab")
            expect(npu01.locator(".cancel-announce")).to_be_focused()
            npu01.locator(".cancel-announce").press("Enter")
            expect(edit).to_be_focused()
            first_hbm = page.locator(".meter.hbm").first
            first_hbm.click()
            expect(npu01).to_have_class("host-card is-source")
            first_hbm.press("Escape")
            expect(page.locator("#metric-tooltip")).to_be_hidden()
            expect(npu01).to_have_class("host-card is-source")
            page.locator("#host-filter").select_option("unreserved")
            expect(page.locator(".host-card.is-source, .slot.is-associated")).to_have_count(0)
            page.locator("#host-filter").select_option("all")
            page.locator(".host-name").first.hover()
            expect(first_hbm).to_have_attribute("aria-label", "HBM 19% · 12 GB / 64 GB")
            assert first_hbm.get_attribute("title") is None
            expect(first_hbm).not_to_contain_text("12 GB")
            first_hbm.hover()
            expect(page.locator("#metric-tooltip")).to_be_visible()
            expect(page.locator("#metric-tooltip")).to_have_text("HBM 19% · 12 GB / 64 GB")
            page.locator(".host-name").first.hover()
            expect(page.locator("#metric-tooltip")).to_be_hidden()
            npu01.locator(".show-schedule").press("Tab")
            first_core = npu01.locator(".meter.core").first
            expect(first_core).to_be_focused()
            expect(page.locator("#metric-tooltip")).to_have_text("AI Core 0%")
            first_core.press("Tab")
            expect(first_hbm).to_be_focused()
            expect(page.locator("#metric-tooltip")).to_be_visible()
            page.evaluate("document.activeElement.blur()")
            expect(page.locator("#metric-tooltip")).to_be_hidden()
            assert first_hbm.evaluate("el => el.getBoundingClientRect().width > 112")
            assert page.evaluate("""() => {
              const headers = document.querySelectorAll('.chip-table th');
              return Math.abs(headers[1].getBoundingClientRect().width - headers[2].getBoundingClientRect().width) < 1.1;
            }""")
            assert cards_in_first_row(page) == 4
            assert page.locator(".chip-table td").first.evaluate("el => getComputedStyle(el).borderBottomWidth") == "0px"
            assert page.locator(".chip-table tbody tr").first.evaluate("el => el.getBoundingClientRect().height <= 22")
            assert page.locator(".hbm-usage").count() == 0
            page.screenshot(path=str(ARTIFACTS / "final-desktop.png"), full_page=False)
            page.evaluate("""
              window.__copiedPID = '';
              Object.defineProperty(navigator, 'clipboard', {
                configurable: true,
                value: { writeText: async text => { window.__copiedPID = text; } },
              });
            """)
            copy_pid = page.locator(".copy-pid").first
            expect(npu01.locator(".model-pid")).to_contain_text("PID 1200")
            expect(npu01.locator(".model-pid .copy-pid")).to_have_count(1)
            copy_pid.click()
            expect(copy_pid).to_have_class("copy-pid done")
            expect(page.locator(".host-card.is-source, .host-card.is-associated")).to_have_count(0)
            assert page.evaluate("window.__copiedPID") == "1200"
            page.evaluate("""
              Object.defineProperty(navigator, 'clipboard', {
                configurable: true,
                value: { writeText: async () => { throw new Error('denied'); } },
              });
              Object.defineProperty(document, 'execCommand', { configurable: true, value: () => false });
            """)
            failed_copy = page.locator(".copy-pid").nth(1)
            failed_copy.click()
            expect(failed_copy).to_have_class("copy-pid err")
            expect(failed_copy).to_have_attribute("title", "复制失败，请手动复制 PID")
            assert page.evaluate("eventSource !== null && polling === false")
            assert page.evaluate("""() => {
              const source = eventSource;
              Object.defineProperty(document, 'hidden', { configurable: true, value: true });
              document.dispatchEvent(new Event('visibilitychange'));
              return eventSource === null && source.readyState === 2;
            }""")
            page.evaluate("""
              Object.defineProperty(document, 'hidden', { configurable: true, value: false });
              document.dispatchEvent(new Event('visibilitychange'));
            """)
            page.wait_for_selector(".host-card")
            assert page.evaluate("eventSource !== null && polling === false")

            reservations_enabled = page.evaluate("SHOW_RESERVATIONS")
            if reservations_enabled:
                form = page.locator(".resv-form").first
                page.locator(".reservation summary").first.click()
                form.locator("[name=owner]").fill("刷新保持测试")
                page.wait_for_timeout(5400)
                assert form.locator("[name=owner]").input_value() == "刷新保持测试"
                assert page.locator(".reservation").first.get_attribute("open") is not None
                form.locator("[name=owner]").fill("浏览器新增")
                form.locator(".submit-btn").click()
                page.wait_for_selector("text=占用已提交")
                page.wait_for_selector(".queue-list li:has-text('浏览器新增')")
            else:
                expect(page.locator(".queue-section, .reservation")).to_have_count(0)

            announcement = page.locator(".announce").first
            announcement.dblclick()
            announcement.fill("浏览器公告")
            announcement.press("Enter")
            wait_until(page, lambda: announcements["npu-01"] == "浏览器公告")

            # Escape in read-only mode must not cancel the next real edit.
            announcement.focus()
            announcement.press("Escape")
            announcement.press("Enter")
            announcement.fill("键盘公告")
            announcement.press("Enter")
            wait_until(page, lambda: announcements["npu-01"] == "键盘公告")

            # A failed save remains visible even after a fresh full server snapshot.
            announcement_fail["enabled"] = True
            announcement.dblclick()
            announcement.fill("尚未保存的公告")
            announcement.press("Enter")
            expect(page.locator(".announce-msg").first).to_be_visible()
            page.evaluate("auxRefreshNeeded = true; refreshDashboard()")
            expect(announcement).to_have_text("尚未保存的公告")
            announcement_fail["enabled"] = False
            announcement.dblclick()
            announcement.press("Enter")
            wait_until(page, lambda: announcements["npu-01"] == "尚未保存的公告")

            if reservations_enabled:
                new_item = page.locator(".queue-list li:has-text('浏览器新增')")
                new_item.locator(".del-btn").click()
                expect(page.locator(".queue-list li:has-text('浏览器新增')")).to_have_count(0)
                form.locator("[name=start]").fill("not-a-date")
                form.locator(".submit-btn").click()
                expect(form.locator(".form-msg")).to_contain_text("时间格式错误")
                queue[0]["owner"] = "超长占用人名称" * 12

            page.set_viewport_size({"width": 1580, "height": 1071})
            assert cards_in_first_row(page) == 5
            page.screenshot(path=str(ARTIFACTS / "final-wide.png"), full_page=False)
            page.set_viewport_size({"width": 2554, "height": 1319})
            assert cards_in_first_row(page) == 6
            page.screenshot(path=str(ARTIFACTS / "final-ultrawide.png"), full_page=False)
            page.set_viewport_size({"width": 919, "height": 1256})
            assert cards_in_first_row(page) == 2
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            page.screenshot(path=str(ARTIFACTS / "final-tablet.png"), full_page=False)

            mobile = browser.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=1, has_touch=True)
            install_event_source(mobile, hosts, announcements)
            mobile_errors = []
            mobile.on("pageerror", lambda error: mobile_errors.append(str(error)))
            mobile.route("**/api/**", api)
            mobile.goto(f"http://127.0.0.1:{server.server_port}/")
            mobile.wait_for_load_state("networkidle")
            mobile.wait_for_selector(".host-card")
            assert mobile.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            assert cards_in_first_row(mobile) == 1
            expect(mobile.locator(".now-label")).to_be_in_viewport()
            assert mobile.locator("#schedule-viewport").evaluate("el => el.scrollLeft > 0")
            mobile.screenshot(path=str(ARTIFACTS / "timeline-mobile.png"))
            slot = mobile.locator(".slot.is-active").first
            slot.tap()
            tooltip = mobile.locator("#schedule-tooltip")
            expect(tooltip).to_be_in_viewport()
            expect(tooltip).to_contain_text("61.47.19.72")
            expect(tooltip).to_contain_text("训练任务")
            expect(mobile.locator(".host-card.is-associated")).to_have_count(2)
            slot.tap()
            expect(tooltip).to_be_hidden()
            expect(mobile.locator(".host-card.is-associated")).to_have_count(0)
            card = mobile.locator(".host-card").first
            card.locator(".meter.core").first.tap()
            expect(mobile.locator("#metric-tooltip")).to_be_in_viewport()
            expect(mobile.locator("#metric-tooltip")).to_have_text("AI Core 0%")
            card.locator(".meter.hbm").first.tap()
            expect(mobile.locator("#metric-tooltip")).to_have_text("HBM 19% · 12 GB / 64 GB")
            expect(mobile.locator(".host-card.is-source")).to_have_count(0)
            card.locator(".edit-announce").tap()
            expect(mobile.locator("#metric-tooltip")).to_be_hidden()
            card.locator(".announce").fill("触屏编辑")
            card.locator(".cancel-announce").tap()
            expect(card.locator(".announce")).to_have_text("尚未保存的公告")
            expect(mobile.locator(".host-card.is-source")).to_have_count(0)
            expect(mobile.locator(".queue-section, .reservation")).to_have_count(0)
            mobile.screenshot(path=str(ARTIFACTS / "final-mobile.png"), full_page=False)
            check_meters(page)
            check_schedule_refresh(page)
            check_dst(page)
            assert not errors and not mobile_errors, (errors, mobile_errors)
            browser.close()
        print("Browser regression passed: timeline, overlaps, midnight, timezone/DST, search, bidirectional schedule/machine links, refresh/keyboard, mobile, tooltip, PID copy, SSE")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
