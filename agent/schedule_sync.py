#!/usr/bin/env python3
"""将 Agent 已解析好的排期 JSON 作为一次完整快照发送给服务端。"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="面板基础 URL")
    parser.add_argument("--input", required=True, type=Path, help="排期数组或含 schedules 数组的 JSON 文件")
    parser.add_argument("--offset-hours", type=int, default=8, help="本地时区偏移，默认 +8")
    parser.add_argument("--timeout", type=float, default=15, help="单次 HTTP 超时秒数")
    parser.add_argument("--retries", type=int, default=3, help="网络错误或 5xx 的最大尝试次数")
    parser.add_argument(
        "--no-proxy",
        action="store_true",
        help="忽略系统代理，直连面板。内网面板被企业代理拦截时使用",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    source = json.loads(args.input.read_text(encoding="utf-8"))
    schedules = source.get("schedules") if isinstance(source, dict) else source
    if not isinstance(schedules, list):
        raise ValueError("输入必须是排期数组，或包含 schedules 数组的对象")
    if not -12 <= args.offset_hours <= 14:
        raise ValueError("offset-hours 必须在 -12 到 +14 之间")

    local_zone = timezone(timedelta(hours=args.offset_hours))
    scanned_at = datetime.now(local_zone)
    window_start = scanned_at.replace(minute=0, second=0, microsecond=0)
    payload = {
        "sync_id": uuid.uuid4().hex,
        "scanned_at": scanned_at.isoformat(),
        "window_start": window_start.isoformat(),
        "window_end": (window_start + timedelta(days=8)).isoformat(),
        "schedules": schedules,
    }
    request = urllib.request.Request(
        args.url.rstrip("/") + "/api/v1/schedules/sync",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )

    # --no-proxy 时用空 ProxyHandler：urllib 默认会读取 Windows 注册表里的系统代理，
    # 内网面板地址会被企业代理拦下并返回 504，必须显式绕过。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if args.no_proxy \
        else urllib.request.build_opener()

    for attempt in range(1, max(1, args.retries) + 1):
        try:
            with opener.open(request, timeout=args.timeout) as response:
                result = json.loads(response.read())
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", errors="replace")
            # 同一个请求对象和 sync_id 用于所有重试，服务端可安全去重。
            if error.code < 500 or attempt >= args.retries:
                print(f"同步失败 HTTP {error.code}: {body}", file=sys.stderr)
                return 1
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            if attempt >= args.retries:
                print(f"同步失败: {error}", file=sys.stderr)
                return 1
        time.sleep(min(2 ** (attempt - 1), 5))
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"输入错误: {error}", file=sys.stderr)
        sys.exit(2)
