import argparse
import asyncio
import os
from datetime import datetime

import httpx


class MonitorError(RuntimeError):
    pass


def normalize_base_url(value: str) -> str:
    if not value.startswith(("http://", "https://")):
        return f"http://{value}"
    return value


def print_sse_frame(base_url: str, vendor: str, lines: list[str]) -> None:
    timestamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")
    print(
        f"[{timestamp}] {base_url} vendor={vendor} SSE",
        flush=True,
    )
    for line in lines:
        print(f"  {line}", flush=True)


async def issue_token(
    client: httpx.AsyncClient,
    vendor: str,
    password: str,
) -> str:
    response = await client.post(
        "/auth/token",
        json={"vendor": vendor, "passwd": password},
    )
    if response.status_code != 200:
        raise MonitorError(
            f"获取 token 失败: HTTP {response.status_code} {response.text}"
        )

    try:
        return response.json()["access_token"]
    except (KeyError, TypeError, ValueError) as exc:
        raise MonitorError(f"token 响应格式错误: {response.text}") from exc


async def monitor_once(args: argparse.Namespace, remaining: int) -> int:
    timeout = httpx.Timeout(
        connect=10.0,
        read=45.0,
        write=10.0,
        pool=10.0,
    )
    async with httpx.AsyncClient(
        base_url=args.base_url,
        timeout=timeout,
    ) as client:
        token = await issue_token(client, args.vendor, args.password)
        print(
            f"正在监控 SSE: {args.base_url}/items/stream "
            f"vendor={args.vendor}",
            flush=True,
        )

        async with client.stream(
            "GET",
            "/items/stream",
            params={"vendor": args.vendor, "token": token},
            headers={"Accept": "text/event-stream"},
        ) as response:
            if response.status_code != 200:
                body = await response.aread()
                raise MonitorError(
                    "SSE 连接失败: "
                    f"HTTP {response.status_code} {body.decode(errors='replace')}"
                )

            print(
                "SSE 已连接 "
                f"content-type={response.headers.get('content-type')}",
                flush=True,
            )

            count = 0
            frame: list[str] = []
            async for line in response.aiter_lines():
                if line == "":
                    if frame:
                        print_sse_frame(args.base_url, args.vendor, frame)
                        count += 1
                        frame.clear()
                        if remaining and count >= remaining:
                            return count
                    continue

                frame.append(line)

            if frame:
                print_sse_frame(args.base_url, args.vendor, frame)
                count += 1

            return count


async def run(args: argparse.Namespace) -> None:
    total_events = 0
    failed_attempts = 0

    while True:
        remaining = 0
        if args.max_events:
            remaining = args.max_events - total_events
            if remaining <= 0:
                break

        try:
            received = await monitor_once(args, remaining)
            total_events += received
            failed_attempts = 0
            print(
                f"SSE 连接已结束，本次收到 {received} 帧",
                flush=True,
            )
        except asyncio.CancelledError:
            raise
        except (httpx.HTTPError, MonitorError) as exc:
            failed_attempts += 1
            print(f"SSE 监控异常: {exc}", flush=True)
            if args.max_retries and failed_attempts >= args.max_retries:
                raise MonitorError(
                    f"连续失败 {failed_attempts} 次，停止监控"
                ) from exc

        if args.max_events and total_events >= args.max_events:
            break

        print(f"{args.reconnect_delay:g} 秒后重连...", flush=True)
        await asyncio.sleep(args.reconnect_delay)

    print(f"监控结束，共收到 {total_events} 帧", flush=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="持续监控 behaviour 的 /items/stream SSE 并打印每个传输帧",
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("BEHAVIOUR_TEST_BASE_URL", "http://192.168.20.211:8001"),
        help="behaviour 服务地址，可省略 http://",
    )
    parser.add_argument(
        "--vendor",
        default=os.getenv("BEHAVIOUR_TEST_VENDOR", "tj_oct"),
        help="SSE vendor 账号",
    )
    parser.add_argument(
        "--password",
        default=os.getenv("BEHAVIOUR_TEST_PASSWORD"),
        help="vendor 密码，默认读取 BEHAVIOUR_TEST_PASSWORD",
    )
    parser.add_argument(
        "--reconnect-delay",
        type=float,
        default=5.0,
        help="断线后的重连等待秒数，默认 5",
    )
    parser.add_argument(
        "--max-events",
        type=int,
        default=0,
        help="收到指定帧数后退出；0 表示无限监控",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=0,
        help="连续失败达到指定次数后退出；0 表示无限重试",
    )

    args = parser.parse_args()
    args.base_url = normalize_base_url(args.base_url)
    if not args.password:
        parser.error("必须提供 --password 或设置 BEHAVIOUR_TEST_PASSWORD")
    if args.max_events < 0:
        parser.error("--max-events 不能小于 0")
    if args.max_retries < 0:
        parser.error("--max-retries 不能小于 0")
    return args


def main() -> None:
    try:
        asyncio.run(run(parse_args()))
    except KeyboardInterrupt:
        print("\n监控已停止", flush=True)
    except MonitorError as exc:
        print(f"监控终止: {exc}", flush=True)


if __name__ == "__main__":
    main()
