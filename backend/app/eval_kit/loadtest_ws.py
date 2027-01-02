#!/usr/bin/env python3
"""WebSocket 并发压测：测的是"真实用户链路"的首字延迟，不是接口 QPS。

为什么不用 Locust：Locust 压 HTTP 很强，但裸 WebSocket 要靠插件，统计口径也
绕。这里只用后端已有的依赖（httpx + websockets），指标自己算、口径写在输出里，
所以每一行数字都能解释。

压测帧与前端完全一致：
    客户端 → {"message": "...", "conversation_id": "..."}
    服务端 → conversation_created / user_prompt / model_request_start /
             text_delta / final_result / message_saved / complete / error

    所有帧的结构都是 ``{"type": ..., "data": {...}}``——字段在 ``data`` 里取，
    取错层会得到 None，而 None 不会报错，只会让「每题新建一个会话、cleanup 永不执行」。
token 走子协议 ``["access_token.<jwt>", "chat"]``，不进 URL。

用法（backend 目录）：

    # 先单条打通，把收到的帧类型打出来（协议不对一眼就能看见）
    python -m app.eval_kit.loadtest_ws --dry-run

    # 20 并发、每人 3 问
    python -m app.eval_kit.loadtest_ws --users 20 --rounds 3 --cleanup

注意：后端一个连接同时只跑一轮，所以同一用户的问题必须串行发；并发靠
"多个用户各占一个连接"，这也是真实浏览器的行为。

退出码（给 CI / 脚本判活用）：

    0  全部轮次出字且零异常（或异常数在 --allow-errors 内）
    1  失败：一轮都没出字，或一条轮次都没跑起来
    2  参数/账号/行程文件的问题
    4  部分失败：有轮次异常（错误帧 / 登录失败 / 清理失败）且超过 --allow-errors
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import pathlib
import statistics
import sys
import time

import httpx
import websockets

ITINERARIES = pathlib.Path("app/services/flight_data/fixtures/flights_generated.json")


def percentile(values: list[float], p: float) -> float:
    """最近秩百分位。样本少的时候比插值法诚实：不会给出不存在的中间值。"""
    if not values:
        return float("nan")
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(p / 100 * len(ordered)) - 1))
    return ordered[index]


async def login(client: httpx.AsyncClient, email: str, password: str) -> str:
    response = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": password}
    )
    response.raise_for_status()
    return str(response.json()["access_token"])


async def run_turn(
    ws, message: str, conversation_id: str | None, timeout: float, verbose: bool
) -> dict[str, object]:
    """发一问，收到 complete 为止。返回首字延迟、总时长与错误。"""
    payload: dict[str, object] = {"message": message}
    if conversation_id:
        payload["conversation_id"] = conversation_id

    started = time.perf_counter()
    await ws.send(json.dumps(payload))

    first_token_at: float | None = None
    frames: list[str] = []
    error: str | None = None

    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
        frame = json.loads(raw)
        kind = str(frame.get("type", ""))
        frames.append(kind)
        if verbose:
            preview = json.dumps(frame, ensure_ascii=False)[:160]
            print(f"    <- {kind}: {preview}")

        if kind == "conversation_created":
            # 帧解析：所有字段都在 data 里。取顶层会拿到 None，
            # 后果是每题新建一个会话、--cleanup 静默失效。
            created_id = (frame.get("data") or {}).get("conversation_id")
            conversation_id = str(created_id or conversation_id or "")
        elif kind == "text_delta" and first_token_at is None:
            first_token_at = time.perf_counter()
        elif kind == "error":
            detail = frame.get("data") or {}
            code = detail.get("code") or detail.get("error_code")
            message = detail.get("message") or detail.get("detail")
            if code and message:
                error = f"{code}: {message}"
            else:
                error = str(message or detail or "error frame")
            break
        elif kind == "complete":
            break

    finished = time.perf_counter()
    return {
        "ttft": (first_token_at - started) if first_token_at else None,
        "total": finished - started,
        "conversation_id": conversation_id,
        "error": error,
        "frames": frames,
    }


async def run_user(
    index: int, itinerary: dict, cfg: argparse.Namespace, results: list[dict]
) -> None:
    async with httpx.AsyncClient(base_url=cfg.base_url, timeout=30.0) as client:
        try:
            token = await login(client, cfg.email, cfg.password)
        except Exception as e:  # 登录失败是环境问题，不是被测系统的性能问题
            results.append({"user": index, "kind": "login_failed", "error": str(e)})
            return

        # login() 只返回 token，不会挂到 client 上；少这一行，后面的 DELETE 是匿名请求，
        # 会被 401 拒掉，而 httpx 对 4xx 不抛异常——清理就成了静默空转。
        client.headers["Authorization"] = f"Bearer {token}"

        url = f"{cfg.ws_url}/api/v1/ws/agent"
        protocols = [f"access_token.{token}", "chat"]
        conversation_id: str | None = None
        created_ids: list[str] = []

        try:
            async with websockets.connect(url, subprotocols=protocols, open_timeout=30) as ws:
                questions = list(itinerary.get("questions", []))[: cfg.rounds]
                for question in questions:
                    turn = await run_turn(
                        ws, str(question), conversation_id, cfg.timeout, cfg.dry_run
                    )
                    created = turn.get("conversation_id")
                    if isinstance(created, str) and created:
                        conversation_id = created
                        if created not in created_ids:
                            created_ids.append(created)
                    results.append(
                        {
                            "user": index,
                            "kind": "turn",
                            "question": question,
                            "ttft": turn["ttft"],
                            "total": turn["total"],
                            "error": turn["error"],
                            # 会话 id 必须落进结果里：dry-run 靠它自检"帧解析对不对"，
                            # 否则自检读一个不存在的 key，永远报 FAIL。
                            "conversation_id": turn.get("conversation_id"),
                            "frames": turn["frames"] if cfg.dry_run else None,
                        }
                    )
        except Exception as e:
            results.append({"user": index, "kind": "ws_failed", "error": str(e)})
            return

        # 压测产生的会话必须自己删掉；否则库里堆一批 load-xxx 会话，
        # 和数据污染是同一类问题。删的是本轮真实建过的每一个，不是"最后那个"。
        if cfg.cleanup and created_ids:
            for cid in created_ids:
                try:
                    response = await client.delete(f"/api/v1/conversations/{cid}")
                    # 204 才算删掉；404 说明本来就没建成功，也算干净。
                    if response.status_code not in (200, 204, 404):
                        results.append(
                            {
                                "user": index,
                                "kind": "cleanup_failed",
                                "error": f"HTTP {response.status_code}: {response.text[:120]}",
                            }
                        )
                except Exception as e:
                    results.append({"user": index, "kind": "cleanup_failed", "error": str(e)})


def report(results: list[dict], users: int, rounds: int, allow_errors: int = 0) -> int:
    turns = [r for r in results if r["kind"] == "turn"]
    failed = [r for r in results if r["kind"] != "turn"]

    ttfts = [float(r["ttft"]) for r in turns if r["ttft"] is not None]
    totals = [float(r["total"]) for r in turns]
    errors = [r for r in turns if r["error"]]
    # 模型拥塞时后端会按 2/4/8 秒退避重试，表现为"很慢但没报错"。
    # 20 秒是这条链路里"人已经觉得卡住了"的界，单独数出来更有意义。
    slow = [float(r["total"]) for r in turns if float(r["total"]) > 20]

    print("")
    print("=== 压测结果 ===")
    print(f"         并发用户: {users}   每人轮数: {rounds}")
    print(f"           总轮数: {len(turns)}（成功出字 {len(ttfts)}）")
    print(f"      失败/异常数: {len(failed) + len(errors)}")
    if ttfts:
        print(f"  首字延迟 P50: {percentile(ttfts, 50):.2f}s")
        print(f"  首字延迟 P95: {percentile(ttfts, 95):.2f}s")
        print(f"       平均首字: {statistics.fmean(ttfts):.2f}s")
    if totals:
        print(f"  整轮时长 P95: {percentile(totals, 95):.2f}s")
        print(f"   超过 20 秒轮数: {len(slow)}")

    for item in failed[:5]:
        print(f"  [失败] user={item['user']} {item['kind']}: {item['error']}")
    for item in errors[:5]:
        print(f"  [错误帧] user={item['user']} {item['error']}")

    if not ttfts and turns:
        print("")
        print("  提示：一轮都没出字，先跑 --dry-run 看帧。常见原因是 WS 地址不对")
        print("       （前端 3000 端口不代理 WS，必须直连后端 8000）。")
    # 判绿不能只看"有没有一轮出字"：10 并发里丢 1 轮同样是出字，
    # 只看 ttfts 会把"部分失败"报成通过，而这正是压测最该看见的信号。
    bad = len(failed) + len(errors)
    print("")
    if not turns:
        print("  判定: 失败（一条轮次都没跑起来）")
        return 1
    if not ttfts:
        print("  判定: 失败（一轮都没出字）")
        return 1
    if bad == 0:
        print(f"  判定: 通过（{len(ttfts)}/{len(turns)} 轮出字，0 异常）")
        return 0
    if bad <= allow_errors:
        print(
            f"  判定: 通过（{len(ttfts)}/{len(turns)} 轮出字，"
            f"{bad} 异常在允许范围内 ≤{allow_errors}）"
        )
        return 0
    print(f"  判定: 部分失败（{bad} 异常 > 允许 {allow_errors}）")
    return 4


async def main() -> int:
    parser = argparse.ArgumentParser(description="WebSocket 并发压测")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--ws-url", default="ws://localhost:8000")
    parser.add_argument("--email", default=None, help="压测账号；不填则读环境变量")
    parser.add_argument("--password", default=None)
    parser.add_argument("--itineraries", default=str(ITINERARIES))
    parser.add_argument("--users", type=int, default=5)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=180.0, help="单轮超时秒数")
    parser.add_argument("--cleanup", action="store_true", help="跑完删除本轮创建的会话")
    parser.add_argument(
        "--allow-errors",
        type=int,
        default=0,
        help="允许的异常条数（错误帧/登录失败/清理失败），超过则退出码 4",
    )
    parser.add_argument("--dry-run", action="store_true", help="单用户单轮，打印收到的帧")
    args = parser.parse_args()

    args.email = args.email or os.getenv("LOADTEST_EMAIL") or os.getenv("EVAL_USER_EMAIL")
    args.password = (
        args.password or os.getenv("LOADTEST_PASSWORD") or os.getenv("EVAL_USER_PASSWORD")
    )
    if not args.email or not args.password:
        print("[FAIL] 需要账号：--email/--password 或 LOADTEST_EMAIL/LOADTEST_PASSWORD")
        return 2

    path = pathlib.Path(args.itineraries)
    if not path.exists():
        print(f"[FAIL] 找不到 {path}，先跑 gen_itineraries 生成行程")
        return 2
    data = json.loads(path.read_text(encoding="utf-8"))
    itineraries = data.get("itineraries") or []
    if not itineraries:
        print(f"[FAIL] {path} 里没有 itineraries")
        return 2

    if args.dry_run:
        args.users = 1
        args.rounds = min(args.rounds, 1)
        print(f"[dry-run] 文件日期={data.get('_date')} 种子={data.get('_seed')}")

    results: list[dict] = []
    # 并发用户 = 并发连接。这里一次性全部拉起，模拟"同一时刻很多人打开页面提问"。
    await asyncio.gather(
        *[
            run_user(i + 1, itineraries[i % len(itineraries)], args, results)
            for i in range(args.users)
        ]
    )

    code = report(results, args.users, args.rounds, args.allow_errors)
    if args.dry_run:
        captured = [
            r.get("conversation_id")
            for r in results
            if r["kind"] == "turn" and r.get("conversation_id")
        ]
        print("")
        if captured:
            print(f"  dry-run 通过：登录、子协议、提问帧都对得上，会话 id = {captured[0]}。")
        else:
            # 帧能对上但 id 取不到，说明脚本与后端协议已经开始分叉：
            # 此时 --cleanup 会是空转，库里会堆会话。
            print("  [FAIL] 帧序列对得上，但没从 conversation_created 里取到会话 id——")
            print('         检查帧结构是不是 {"type": ..., "data": {...}}，')
            print("         取错层会让每题新建一个会话且 --cleanup 静默失效。")
            return 3
    return code


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
