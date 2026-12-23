"""Desktop/mobile visual and interaction checks with synthetic API data."""

import json
import threading
import time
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
                if path == "dashboard":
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
            assert page.locator("h1, #big-clock, #refresh-time, .host-updated").count() == 0
            assert page.locator("link[href*='fonts.googleapis']").count() == 0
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
            expect(mobile.locator(".queue-section, .reservation")).to_have_count(0)
            mobile.screenshot(path=str(ARTIFACTS / "final-mobile.png"), full_page=False)
            assert not errors and not mobile_errors, (errors, mobile_errors)
            browser.close()
        print("Browser regression passed: instant hover/focus tooltip, PID copy/failure, adaptive layout, SSE visibility")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
