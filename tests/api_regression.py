"""Black-box API regression using only synthetic hosts and temporary data."""

import json
import http.client
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def request(port, method, path, body=None, headers=None, expected=200):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        response = urllib.request.urlopen(req, timeout=3)
    except urllib.error.HTTPError as error:
        if error.code == 304 and expected == 304:
            return error.code, dict(error.headers), b""
        payload = error.read()
        assert error.code == expected, (error.code, payload)
        return error.code, dict(error.headers), payload
    payload = response.read()
    assert response.status == expected, (response.status, payload)
    return response.status, dict(response.headers), payload


def read_sse_event(response):
    while True:
        line = response.readline()
        assert line, "SSE stream closed before an event"
        line = line.decode().strip()
        if line.startswith("data: "):
            return json.loads(line[6:])


def start_server(directory, port):
    env = os.environ.copy()
    env["NODE_PATH"] = str(ROOT / "node_modules")
    process = subprocess.Popen(
        ["node", "server.js"], cwd=directory, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    deadline = time.time() + 10
    while time.time() < deadline:
        if process.poll() is not None:
            raise AssertionError(f"Server exited: {process.stdout.read()}")
        try:
            request(port, "GET", "/api/announcements")
            return process
        except OSError:
            time.sleep(0.05)
    process.kill()
    raise AssertionError("Server startup timed out")


def stop_server(process):
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def main():
    with tempfile.TemporaryDirectory(prefix="npu-smi-web-test-") as temp:
        directory = Path(temp)
        shutil.copy2(ROOT / "server.js", directory / "server.js")
        shutil.copy2(ROOT / "schedule-store.js", directory / "schedule-store.js")
        (directory / "config.json").write_text(json.dumps({
            "port": 0,
            "schedule_timezone": "Asia/Shanghai",
            "hosts": [
                {"name": "npu-a", "host": "127.0.0.1", "username": "synthetic", "disabled": True},
                {"name": "npu-b", "host": "127.0.0.1", "username": "synthetic", "disabled": True},
            ],
        }), encoding="utf-8")
        port = free_port()
        config = json.loads((directory / "config.json").read_text(encoding="utf-8"))
        config["port"] = port
        (directory / "config.json").write_text(json.dumps(config), encoding="utf-8")
        process = start_server(directory, port)
        try:
            _, _, payload = request(port, "GET", "/api/dashboard")
            dashboard = json.loads(payload)
            assert set(dashboard["hosts"]) == {"npu-a", "npu-b"}
            assert dashboard["hosts"]["npu-a"]["address"] == "127.0.0.1"
            assert dashboard["queue"] == [] and dashboard["announcements"] == {}

            sse = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            sse.request("GET", "/api/events")
            sse_response = sse.getresponse()
            assert sse_response.status == 200
            assert sse_response.headers["Content-Type"].startswith("text/event-stream")
            initial_event = read_sse_event(sse_response)
            assert set(initial_event) == {"hosts", "announcements"}
            assert set(initial_event["hosts"]) == {"npu-a", "npu-b"}

            _, _, payload = request(port, "GET", "/api/dashboard?hostsOnly=1")
            hosts_only = json.loads(payload)
            assert set(hosts_only) == {"hosts"}

            # Schedule snapshot sync: create, query, idempotency, update/delete, and validation.
            china = timezone(timedelta(hours=8))
            actual_now = datetime.now(china)
            scanned_at = actual_now - timedelta(minutes=10)
            window_start = scanned_at.replace(minute=0, second=0, microsecond=0)
            window_end = window_start + timedelta(days=8)

            def schedule(record_key, user, from_hour, to_hour, machines, note=""):
                return {
                    "record_key": record_key,
                    "user": user,
                    "start_time": (window_start + timedelta(hours=from_hour)).isoformat(),
                    "end_time": (window_start + timedelta(hours=to_hour)).isoformat(),
                    "machines": machines,
                    "note": note,
                }

            first = schedule("sheet-row-1", "张三/A12345", 2, 4, ["61.47.19.71"], "训练")
            second = schedule("sheet-row-2", "lisi", 5, 7, ["61.47.19.72", "90.90.81.179"])
            snapshot = {
                "sync_id": "sync-001",
                "scanned_at": scanned_at.isoformat(),
                "window_start": window_start.isoformat(),
                "window_end": window_end.isoformat(),
                "schedules": [first, second],
            }
            _, _, payload = request(port, "POST", "/api/v1/schedules/sync", snapshot)
            synced = json.loads(payload)
            assert synced["success"] and synced["version"] == 1
            assert synced["changes"] == {"created": 2, "updated": 0, "deleted": 0}

            _, _, payload = request(port, "GET", "/api/v1/schedules")
            current = json.loads(payload)
            assert current["version"] == 1 and len(current["schedules"]) == 2
            assert current["schedule_timezone"] == "Asia/Shanghai"
            midnight = actual_now.replace(hour=0, minute=0, second=0, microsecond=0)
            assert datetime.fromisoformat(current["window"]["start"]) == midnight
            assert datetime.fromisoformat(current["window"]["end"]) == midnight + timedelta(days=8)
            assert abs(datetime.fromisoformat(current["last_scanned_at"]) - scanned_at) < timedelta(milliseconds=1)

            _, _, payload = request(port, "POST", "/api/v1/schedules/sync", snapshot)
            assert json.loads(payload)["version"] == 1, "A repeated sync_id must return the original receipt"
            conflicting_id = dict(snapshot, schedules=[first])
            _, _, payload = request(port, "POST", "/api/v1/schedules/sync", conflicting_id, expected=409)
            assert json.loads(payload)["error"]["code"] == "SYNC_ID_CONFLICT"

            _, _, payload = request(port, "GET", "/api/v1/schedules?machine=61.47.19.72")
            filtered = json.loads(payload)
            assert [item["user"] for item in filtered["schedules"]] == ["lisi"]

            future_clock = dict(snapshot, sync_id="sync-future-clock", scanned_at="9999-01-01T00:00:00Z")
            _, _, payload = request(port, "POST", "/api/v1/schedules/sync", future_clock, expected=400)
            assert json.loads(payload)["error"]["code"] == "INVALID_TIME_RANGE"
            too_wide = dict(snapshot, sync_id="sync-too-wide", window_end=(window_start + timedelta(days=8, hours=1)).isoformat())
            _, _, payload = request(port, "POST", "/api/v1/schedules/sync", too_wide, expected=400)
            assert json.loads(payload)["error"]["code"] == "SYNC_WINDOW_TOO_LARGE"

            updated_first = dict(first, user="张三/A12345（已修改）")
            third = schedule("sheet-row-3", "王五", 8, 9, ["61.47.19.73"])
            second_snapshot = dict(
                snapshot,
                sync_id="constructor",
                scanned_at=(scanned_at + timedelta(minutes=1)).isoformat(),
                schedules=[updated_first, third],
            )
            _, _, payload = request(port, "POST", "/api/v1/schedules/sync", second_snapshot)
            changed = json.loads(payload)
            assert changed["version"] == 2
            assert changed["changes"] == {"created": 1, "updated": 1, "deleted": 1}
            _, _, payload = request(port, "GET", "/api/v1/schedules")
            current = json.loads(payload)
            assert [item["user"] for item in current["schedules"]] == ["张三/A12345（已修改）", "王五"]

            stale = dict(snapshot, sync_id="sync-stale")
            _, _, payload = request(port, "POST", "/api/v1/schedules/sync", stale, expected=409)
            assert json.loads(payload)["error"]["code"] == "STALE_SNAPSHOT"
            invalid_ip = dict(second_snapshot, sync_id="sync-invalid-ip", schedules=[dict(first, machines=["not-an-ip"])])
            _, _, payload = request(port, "POST", "/api/v1/schedules/sync", invalid_ip, expected=400)
            assert json.loads(payload)["error"]["code"] == "INVALID_IP_ADDRESS"
            invalid_hour = dict(second_snapshot, sync_id="sync-invalid-hour", schedules=[
                dict(first, start_time=(window_start + timedelta(hours=2, minutes=30)).isoformat()),
            ])
            _, _, payload = request(port, "POST", "/api/v1/schedules/sync", invalid_hour, expected=400)
            assert json.loads(payload)["error"]["code"] == "INVALID_TIME_RANGE"
            _, _, payload = request(port, "GET", "/api/v1/schedules?end=2030-01-01T00%3A00%3A00Z", expected=400)
            assert json.loads(payload)["error"]["code"] == "QUERY_WINDOW_TOO_LARGE"

            empty_snapshot = dict(
                snapshot,
                sync_id="toString",
                scanned_at=(scanned_at + timedelta(minutes=2)).isoformat(),
                schedules=[],
            )
            _, _, payload = request(port, "POST", "/api/v1/schedules/sync", empty_snapshot)
            assert json.loads(payload)["changes"]["deleted"] == 2
            _, _, payload = request(port, "GET", "/api/v1/schedules")
            assert json.loads(payload)["schedules"] == []

            final_entry = schedule("sheet-row-final", "重启持久化", 10, 12, ["61.47.19.71"])
            final_snapshot = dict(
                snapshot,
                sync_id="__proto__",
                scanned_at=(scanned_at + timedelta(minutes=3)).isoformat(),
                schedules=[final_entry],
            )
            _, _, payload = request(port, "POST", "/api/v1/schedules/sync", final_snapshot)
            assert json.loads(payload)["version"] == 4
            assert (directory / "data" / "schedules.json").is_file()

            # The shipped Agent helper must complete the same HTTP path without third-party packages.
            helper_input = directory / "agent-input.json"
            helper_input.write_text(json.dumps([
                schedule("agent-cli", "命令行Agent", 14, 15, ["61.47.19.74"]),
            ]), encoding="utf-8")
            helper = subprocess.run(
                [sys.executable, str(ROOT / "agent" / "schedule_sync.py"), "--url", f"http://127.0.0.1:{port}",
                 "--input", str(helper_input)],
                text=True, encoding="utf-8", capture_output=True, timeout=10,
            )
            assert helper.returncode == 0, (helper.stdout, helper.stderr)
            assert json.loads(helper.stdout)["version"] == 5

            timezone_script = """
const { ScheduleStore } = require(process.argv[1]);
const store = new ScheduleStore({ dataDir: process.argv[2], timeZone: 'America/New_York' });
console.log(JSON.stringify({
  spring: store.query({}, new Date('2026-03-08T12:00:00Z')).window,
  fall: store.query({}, new Date('2026-11-01T12:00:00Z')).window,
}));
"""
            timezone_check = subprocess.run(
                ["node", "-e", timezone_script, str(ROOT / "schedule-store.js"), str(directory)],
                text=True, encoding="utf-8", capture_output=True, timeout=10,
            )
            assert timezone_check.returncode == 0, timezone_check.stderr
            windows = json.loads(timezone_check.stdout)
            assert windows["spring"] == {"start": "2026-03-08T05:00:00.000Z", "end": "2026-03-16T04:00:00.000Z"}
            assert windows["fall"] == {"start": "2026-11-01T04:00:00.000Z", "end": "2026-11-09T05:00:00.000Z"}

            _, _, payload = request(port, "GET", "/api/queue")
            first_queue_now = json.loads(payload)["now"]
            time.sleep(0.01)
            _, _, payload = request(port, "GET", "/api/queue")
            assert json.loads(payload)["now"] > first_queue_now

            now = datetime.now(timezone.utc)
            start = now + timedelta(hours=2)
            end = start + timedelta(hours=1)
            entry = {
                "host": "npu-a", "cards": "0-3", "owner": "接口测试",
                "start": start.isoformat(), "end": end.isoformat(),
            }
            _, _, payload = request(port, "POST", "/api/queue", entry)
            first = json.loads(payload)
            assert first["overlaps"] == []
            entry_id = first["entry"]["id"]

            second = dict(entry, cards="2-5", owner="重叠测试")
            _, _, payload = request(port, "POST", "/api/queue", second)
            overlap = json.loads(payload)
            assert len(overlap["overlaps"]) == 1
            second_id = overlap["entry"]["id"]

            request(port, "PUT", "/api/announcements/npu-a", {"text": "维护窗口"})
            pushed_event = read_sse_event(sse_response)
            assert pushed_event["announcements"] == {"npu-a": "维护窗口"}
            sse.close()

            # ABA: no-client mutation followed by a new client must not inherit an old global watermark.
            request(port, "PUT", "/api/announcements/npu-a", {"text": "临时状态"})
            sse = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            sse.request("GET", "/api/events")
            sse_response = sse.getresponse()
            assert read_sse_event(sse_response)["announcements"] == {"npu-a": "临时状态"}
            request(port, "PUT", "/api/announcements/npu-a", {"text": "维护窗口"})
            reverted_event = read_sse_event(sse_response)
            assert reverted_event["announcements"] == {"npu-a": "维护窗口"}
            sse.close()

            _, _, payload = request(port, "GET", "/api/announcements")
            assert json.loads(payload) == {"npu-a": "维护窗口"}

            _, headers, _ = request(port, "GET", "/api/dashboard")
            etag = headers["ETag"]
            status, _, payload = request(
                port, "GET", "/api/dashboard", headers={"If-None-Match": etag}, expected=304,
            )
            assert status == 304 and payload == b""
        finally:
            stop_server(process)

        # Both mutations survive a real process restart without any production access.
        process = start_server(directory, port)
        try:
            _, _, payload = request(port, "GET", "/api/dashboard")
            persisted = json.loads(payload)
            assert len(persisted["queue"]) == 2
            assert persisted["announcements"]["npu-a"] == "维护窗口"
            _, _, payload = request(port, "GET", "/api/v1/schedules")
            persisted_schedules = json.loads(payload)
            assert persisted_schedules["version"] == 5
            assert [item["user"] for item in persisted_schedules["schedules"]] == ["命令行Agent"]
            _, _, payload = request(port, "POST", "/api/v1/schedules/sync", final_snapshot)
            assert json.loads(payload)["version"] == 4, "Sync receipts must survive restart"
            request(port, "DELETE", f"/api/queue/{entry_id}")
            request(port, "DELETE", f"/api/queue/{second_id}")
            request(port, "PUT", "/api/announcements/npu-a", {"text": ""})
            _, _, payload = request(port, "GET", "/api/dashboard")
            cleaned = json.loads(payload)
            assert cleaned["queue"] == [] and cleaned["announcements"] == {}
        finally:
            stop_server(process)
    print("API regression passed: schedules sync/query/idempotency/stale/delete/persistence, SSE, ETag, legacy CRUD")


if __name__ == "__main__":
    main()
