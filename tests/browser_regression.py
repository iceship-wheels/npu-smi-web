"""Desktop/mobile visual and interaction checks with synthetic API data."""

import json
import threading
import time
from datetime import datetime, timedelta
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


def main():
    hosts, queue, announcements = fixture()
    hosts["npu-01"]["address"] = "61.47.19.71"
    hosts["npu-02"]["address"] = "61.47.19.72"
    hosts["npu-03"]["address"] = "90.90.81.179"
    now = datetime.now().astimezone()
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
            "server_time": datetime.now().astimezone().isoformat(),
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
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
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
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            page.wait_for_load_state("networkidle")
            page.wait_for_selector(".host-card")
            assert page.locator(".host-card").count() == 6
            assert page.locator(".chip-table tbody tr").count() == 48
            expect(page.locator("h1")).to_have_text("机器使用排期")
            assert page.locator("#big-clock, #refresh-time, .host-updated").count() == 0
            assert page.locator("link[href*='fonts.googleapis']").count() == 0
            expect(page.locator(".schedule-table tbody tr")).to_have_count(3)
            expect(page.locator("#schedule-resize-handle")).to_be_hidden()
            assert page.locator("#schedule-viewport").evaluate("el => el.style.height === 'auto'")
            expect(page.locator(".schedule-days")).to_contain_text("张三/A12345")
            expect(page.locator(".schedule-days")).to_contain_text("61.47.19.72")
            expect(page.locator(".schedule-now")).to_have_text("进行中")
            expect(page.locator("#schedule-sync")).to_contain_text("表格扫描于")
            schedule_fail["enabled"] = True
            page.locator("#schedule-refresh").click()
            expect(page.locator("#schedule-error")).to_be_visible()
            expect(page.locator(".schedule-days")).to_contain_text("张三/A12345")
            schedule_fail["enabled"] = False
            page.locator("#schedule-refresh").click()
            expect(page.locator("#schedule-error")).to_be_hidden()

            active_row = page.locator('tr[data-schedule-id="schedule-active-a+schedule-active-b"]')
            machine2_tail = page.locator('tr[data-schedule-id="schedule-active-b"]')
            future_row = page.locator('tr[data-schedule-id="schedule-future"]')
            npu01 = page.locator('.host-card[data-host="npu-01"]')
            npu02 = page.locator('.host-card[data-host="npu-02"]')
            npu03 = page.locator('.host-card[data-host="npu-03"]')
            expect(npu01).to_have_class("host-card")
            expect(npu02).to_have_class("host-card")
            expect(npu03).to_have_class("host-card is-unreserved")
            expect(npu01.locator(".badge-slot .badge")).to_have_text("占用中")
            expect(npu01.locator(".badge-slot .badge")).to_have_css("color", "rgb(13, 118, 110)")
            expect(npu01.locator(".badge-slot .badge")).to_have_attribute("title", "采集在线，当前存在进行中的预约；仅表示预约状态，不代表实际负载。")
            expect(npu03.locator(".badge-slot .badge")).to_have_text("无预约")
            expect(npu03.locator(".badge-slot .badge")).to_have_css("color", "rgb(85, 127, 169)")
            expect(npu03.locator(".badge-slot .badge")).to_have_attribute("title", "采集在线，当前没有进行中的预约；不代表机器实际空闲，未来预约可在排期表中查看。")
            expect(npu03).to_have_css("background-color", "rgb(255, 255, 255)")
            assert npu03.evaluate("el => getComputedStyle(el).backgroundImage") == "none"
            assert "已停用" in page.evaluate("badgeHTML({ disabled: true }, 'unreserved')")
            assert "无预约" not in page.evaluate("badgeHTML({ disabled: true }, 'unreserved')")
            expect(page.locator('.host-card[data-host="npu-04"]')).to_have_class("host-card is-unreserved")
            expect(active_row).to_have_css("background-color", "rgb(255, 244, 223)")
            expect(page.locator(".schedule-now")).to_have_css("color", "rgb(154, 91, 24)")
            active_row.click()
            expect(active_row).to_have_class("is-active is-source")
            expect(npu01).to_have_class("host-card is-associated")
            expect(npu02).to_have_class("host-card is-associated")
            expect(npu03).to_have_class("host-card is-unreserved")
            expect(active_row).to_have_css("background-color", "rgb(229, 243, 239)")
            expect(npu01).to_have_css("background-color", "rgb(239, 248, 245)")
            expect(npu01).to_have_css("border-top-width", "1px")
            expect(active_row.locator(".schedule-machines")).to_contain_text("61.47.19.71")
            expect(active_row.locator(".schedule-machines")).to_contain_text("61.47.19.72")
            expect(machine2_tail.locator(".schedule-machines")).to_contain_text("61.47.19.72")
            expect(machine2_tail.locator(".schedule-machines")).not_to_contain_text("61.47.19.71")
            page.screenshot(path=str(ARTIFACTS / "schedule-link-schedule.png"), full_page=False)
            active_row.click()
            expect(active_row).to_have_class("is-active")
            expect(npu01).to_have_class("host-card")
            expect(page.locator("#schedule-content .is-source, #schedule-content .is-associated, #hosts .is-source, #hosts .is-associated")).to_have_count(0)

            active_row.focus()
            active_row.press("Enter")
            expect(active_row).to_have_attribute("aria-pressed", "true")
            active_row.press("Escape")
            expect(page.locator("#schedule-content .is-source, #schedule-content .is-associated, #hosts .is-source, #hosts .is-associated")).to_have_count(0)

            # Future slots are directly selectable too, not only through a machine card.
            machine2_tail.click()
            expect(machine2_tail).to_have_class("is-source")
            expect(npu02).to_have_class("host-card is-associated")
            expect(npu01).to_have_class("host-card")
            machine2_tail.click()
            expect(machine2_tail).to_have_class("")
            expect(npu02).to_have_class("host-card")

            npu01.locator(".host-name").click()
            expect(npu01).to_have_class("host-card is-source")
            expect(npu02).to_have_class("host-card is-associated")
            expect(active_row).to_have_class("is-active is-associated")
            expect(npu01).to_have_css("background-color", "rgb(239, 248, 245)")
            expect(npu02).to_have_css("background-color", "rgb(239, 248, 245)")
            expect(npu01).to_have_css("border-top-width", "2px")
            expect(npu02).to_have_css("border-top-width", "1px")
            expect(future_row).not_to_have_class("is-associated")
            schedule_entries[0]["note"] = "训练任务（刷新后）"
            page.locator("#schedule-refresh").click()
            page.wait_for_function("() => !scheduleRefreshInFlight")
            expect(active_row).to_contain_text("训练任务（刷新后）")
            expect(npu01).to_have_class("host-card is-source")
            expect(npu02).to_have_class("host-card is-associated")
            expect(active_row).to_have_class("is-active is-associated")
            page.screenshot(path=str(ARTIFACTS / "schedule-link-machine.png"), full_page=False)

            npu02.locator(".host-name").click()
            expect(npu02).to_have_class("host-card is-source")
            expect(npu01).to_have_class("host-card is-associated")
            expect(active_row).to_have_class("is-active is-associated")
            expect(machine2_tail).to_have_class("is-associated")

            npu03.locator(".host-name").click()
            expect(npu03).to_have_class("host-card is-unreserved is-source")
            expect(npu03).to_have_css("background-color", "rgb(239, 248, 245)")
            expect(npu03.locator(".badge-slot .badge")).to_have_text("无预约")
            assert npu03.evaluate("el => getComputedStyle(el).backgroundImage") == "none"
            expect(npu01).to_have_class("host-card")
            expect(npu02).to_have_class("host-card")
            expect(future_row).to_have_class("is-associated")
            expect(active_row).to_have_class("is-active")
            npu03.locator(".host-name").click()
            expect(npu03).to_have_class("host-card is-unreserved")
            expect(future_row).to_have_class("")

            # Only overflowing content gets a resize slider; short content remains naturally sized.
            original_schedule_count = len(schedule_entries)
            for index in range(24):
                schedule_entries.append({
                    "id": f"schedule-long-{index}",
                    "user": f"长列表{index:02d}",
                    "start_time": future_start.isoformat(),
                    "end_time": (future_start + timedelta(hours=1)).isoformat(),
                    "machines": ["90.90.81.179"],
                    "note": "滚动区域测试",
                })
            page.locator("#schedule-refresh").click()
            page.wait_for_function("() => !scheduleRefreshInFlight")
            expect(page.locator(".schedule-table tbody tr")).to_have_count(27)
            viewport = page.locator("#schedule-viewport")
            resize_handle = page.locator("#schedule-resize-handle")
            expect(resize_handle).to_be_visible()
            assert viewport.evaluate("el => el.scrollHeight > el.clientHeight")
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
            page.screenshot(path=str(ARTIFACTS / "schedule-resizable.png"), full_page=False)
            del schedule_entries[original_schedule_count:]
            page.locator("#schedule-refresh").click()
            page.wait_for_function("() => !scheduleRefreshInFlight")
            expect(page.locator(".schedule-table tbody tr")).to_have_count(3)
            expect(resize_handle).to_be_hidden()
            assert viewport.evaluate("el => el.style.height === 'auto'")

            first_hbm = page.locator(".meter.hbm").first
            expect(first_hbm).to_have_attribute("data-detail", "12 GB / 64 GB")
            assert first_hbm.get_attribute("title") is None
            expect(first_hbm).not_to_contain_text("12 GB")
            first_hbm.hover()
            expect(page.locator("#metric-tooltip")).to_be_visible()
            expect(page.locator("#metric-tooltip")).to_have_text("12 GB / 64 GB")
            page.locator(".host-name").first.hover()
            expect(page.locator("#metric-tooltip")).to_be_hidden()
            first_hbm.focus()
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

            mobile = browser.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=1)
            install_event_source(mobile, hosts, announcements)
            mobile_errors = []
            mobile.on("pageerror", lambda error: mobile_errors.append(str(error)))
            mobile.route("**/api/**", api)
            mobile.goto(f"http://127.0.0.1:{server.server_port}/")
            mobile.wait_for_load_state("networkidle")
            mobile.wait_for_selector(".host-card")
            assert mobile.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            assert cards_in_first_row(mobile) == 1
            expect(mobile.locator(".schedule-table tbody tr")).to_have_count(3)
            if mobile.locator("#schedule-resize-handle").is_visible():
                assert mobile.locator("#schedule-viewport").evaluate("el => el.scrollHeight > el.clientHeight")
            else:
                assert mobile.locator("#schedule-viewport").evaluate("el => el.style.height === 'auto'")
            expect(mobile.locator(".schedule-table td[data-label='机器 IP']").first).to_contain_text("61.47.19.71")
            mobile.locator('tr[data-schedule-id="schedule-active-a+schedule-active-b"]').click()
            expect(mobile.locator('.host-card[data-host="npu-01"]')).to_have_class("host-card is-associated")
            mobile.locator('tr[data-schedule-id="schedule-active-a+schedule-active-b"]').click()
            expect(mobile.locator(".queue-section, .reservation")).to_have_count(0)
            mobile.screenshot(path=str(ARTIFACTS / "final-mobile.png"), full_page=False)
            assert not errors and not mobile_errors, (errors, mobile_errors)
            browser.close()
        print("Browser regression passed: bidirectional schedule/machine links, refresh/keyboard, mobile, tooltip, PID copy, SSE")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
