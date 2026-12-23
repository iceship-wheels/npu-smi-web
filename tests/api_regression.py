"""Black-box API regression using only synthetic hosts and temporary data."""

import json
import http.client
import os
import shutil
import socket
import subprocess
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
        raise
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
        (directory / "config.json").write_text(json.dumps({
            "port": 0,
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
            request(port, "DELETE", f"/api/queue/{entry_id}")
            request(port, "DELETE", f"/api/queue/{second_id}")
            request(port, "PUT", "/api/announcements/npu-a", {"text": ""})
            _, _, payload = request(port, "GET", "/api/dashboard")
            cleaned = json.loads(payload)
            assert cleaned["queue"] == [] and cleaned["announcements"] == {}
        finally:
            stop_server(process)
    print("API regression passed: SSE initial/broadcast, dashboard, hosts-only, ETag 304, overlap, CRUD, persistence")


if __name__ == "__main__":
    main()
