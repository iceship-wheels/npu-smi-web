"""Reproducible browser rendering/network baseline with synthetic telemetry."""

import argparse
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]


def fixture():
    now = datetime.now(timezone.utc)
    hosts = {}
    for host_index in range(6):
        chips = []
        for chip_id in range(8):
            chips.append({
                "id": chip_id,
                "aicore": (chip_id * 11 + host_index * 7) % 100,
                "hbm_used": 12288 + chip_id * 2048,
                "hbm_total": 65536,
            })
        hosts[f"npu-{host_index + 1:02d}"] = {
            "connected": True,
            "disabled": False,
            "error": None,
            "chips": chips,
            "updated_at": now.isoformat(),
            "raw": "",
            "models": [{
                "model": "Qwen3-32B",
                "container": "sglang",
                "pid": 1200 + host_index,
                "uptime": "2-03:04:05",
            }] if host_index < 2 else [],
        }
    queue = []
    for host_index in range(6):
        start = now + timedelta(hours=host_index + 1)
        queue.append({
            "id": f"queue-{host_index}",
            "host": f"npu-{host_index + 1:02d}",
            "cards": "0-3",
            "start": start.isoformat(),
            "end": (start + timedelta(hours=2)).isoformat(),
            "owner": "测试用户",
            "active": False,
        })
    announcements = {f"npu-{i + 1:02d}": "夜间维护，请提前预约" for i in range(2)}
    return hosts, queue, announcements


INSTRUMENT = r"""
window.__writes = { badge: 0, status: 0, queue: 0, total: 0, durationMs: 0 };
window.__domMutations = 0;
const innerHTML = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');
Object.defineProperty(Element.prototype, 'innerHTML', {
  configurable: true,
  enumerable: innerHTML.enumerable,
  get: innerHTML.get,
  set(value) {
    const start = performance.now();
    window.__writes.total += 1;
    if (this.classList.contains('badge-slot')) window.__writes.badge += 1;
    if (this.classList.contains('status-box')) window.__writes.status += 1;
    if (this.classList.contains('queue-box')) window.__writes.queue += 1;
    const result = innerHTML.set.call(this, value);
    window.__writes.durationMs += performance.now() - start;
    return result;
  }
});
addEventListener('DOMContentLoaded', () => {
  new MutationObserver(records => {
    for (const record of records) {
      window.__domMutations += record.addedNodes.length + record.removedNodes.length;
    }
  }).observe(document.body, { childList: true, subtree: true });
});
"""


def install_event_source(page, hosts, announcements):
    """Deliver one realistic SSE message without periodic application requests."""
    initial = json.dumps({"hosts": hosts, "announcements": announcements}, ensure_ascii=False)
    page.add_init_script(f"""
      class SyntheticEventSource {{
        constructor() {{
          this.readyState = 1;
          const initial = {initial};
          setTimeout(() => {{
            this.onopen?.();
            this.onmessage?.({{ data: JSON.stringify(initial) }});
          }}, 0);
        }}
        close() {{ this.readyState = 2; }}
      }}
      SyntheticEventSource.CLOSED = 2;
      window.EventSource = SyntheticEventSource;
    """)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration", type=float, default=10.6)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--screenshot", type=Path)
    parser.add_argument("--static-dir", type=Path, default=ROOT / "static")
    args = parser.parse_args()
    hosts, queue, announcements = fixture()
    network = {"requests": 0, "bytes": 0, "paths": {}, "samples": []}
    lock = threading.Lock()
    measure_start = time.monotonic()

    class StaticHandler(SimpleHTTPRequestHandler):
        def translate_path(self, path):
            from urllib.parse import urlsplit
            url_path = urlsplit(path).path
            relative = url_path[len("/static/"):] if url_path.startswith("/static/") else "index.html"
            return str(args.static_dir / relative)

    handler = partial(StaticHandler, directory=str(args.static_dir))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.add_init_script(INSTRUMENT)
            install_event_source(page, hosts, announcements)

            def api(route):
                path = route.request.url.split("/api/", 1)[1].split("?", 1)[0]
                if path == "hosts":
                    body = {"now": datetime.now(timezone.utc).isoformat(), "hosts": hosts}
                elif path == "queue":
                    body = {"now": datetime.now(timezone.utc).isoformat(), "queue": queue}
                elif path == "announcements":
                    body = announcements
                elif path == "dashboard":
                    body = {"hosts": hosts} if "hostsOnly=1" in route.request.url else {
                        "hosts": hosts, "queue": queue, "announcements": announcements,
                    }
                else:
                    route.fulfill(status=404, body="{}")
                    return
                encoded = json.dumps(body).encode()
                with lock:
                    network["requests"] += 1
                    network["bytes"] += len(encoded)
                    network["paths"][path] = network["paths"].get(path, 0) + 1
                    network["samples"].append({
                        "at": round(time.monotonic() - measure_start, 3),
                        "path": path,
                        "hostsOnly": "hostsOnly=1" in route.request.url,
                        "bytes": len(encoded),
                    })
                route.fulfill(status=200, content_type="application/json", body=encoded)

            page.route("**/api/**", api)
            page.goto(f"http://127.0.0.1:{server.server_port}/index.html")
            page.wait_for_load_state("networkidle")
            page.evaluate("window.__writes = { badge: 0, status: 0, queue: 0, total: 0, durationMs: 0 }; window.__domMutations = 0")
            page.evaluate("""
              window.__updateCalls = 0;
              window.__updateDurationMs = 0;
              const originalUpdate = window.updateCards;
              window.updateCards = function(...args) {
                const start = performance.now();
                window.__updateCalls += 1;
                try { return originalUpdate.apply(this, args); }
                finally { window.__updateDurationMs += performance.now() - start; }
              };
            """)
            with lock:
                network = {"requests": 0, "bytes": 0, "paths": {}, "samples": []}
                measure_start = time.monotonic()
            page.wait_for_timeout(args.duration * 1000)
            metrics = page.evaluate("({ writes: window.__writes, domMutations: window.__domMutations, updateCalls: window.__updateCalls, updateDurationMs: window.__updateDurationMs })")
            metrics["network"] = network
            metrics["durationSeconds"] = args.duration
            metrics["requestsPerMinute"] = network["requests"] * 60 / args.duration
            metrics["payloadKBPerMinute"] = network["bytes"] * 60 / args.duration / 1024
            if args.screenshot:
                args.screenshot.parent.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(args.screenshot), full_page=False)
            browser.close()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
