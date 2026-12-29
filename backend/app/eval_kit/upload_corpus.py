"""上传评测语料到知识库。

在 backend 容器内运行（容器里已有 httpx 与配置好的环境变量）：

    docker compose -f docker-compose.dev.yml exec app \
        python /app/eval_kit/upload_corpus.py

脚本会：登录 -> 逐个上传 corpus/*.txt -> 打印每个文件的入库结果。
"""

from __future__ import annotations

import asyncio
import os
import pathlib

import httpx

API_BASE = os.getenv("EVAL_API_BASE", "http://localhost:8000").rstrip("/")
EMAIL = os.getenv("EVAL_USER_EMAIL", "admin@example.com")
PASSWORD = os.getenv("EVAL_USER_PASSWORD", "Admin123!")

HERE = pathlib.Path(__file__).resolve().parent
CORPUS_DIR = HERE / "corpus"


async def login(client: httpx.AsyncClient) -> str:
    """尝试几种常见的登录载荷格式，返回 access_token。"""
    candidates = [
        ("form", {"username": EMAIL, "password": PASSWORD}),
        ("form", {"email": EMAIL, "password": PASSWORD}),
        ("json", {"email": EMAIL, "password": PASSWORD}),
        ("json", {"username": EMAIL, "password": PASSWORD}),
    ]
    for kind, payload in candidates:
        try:
            if kind == "form":
                resp = await client.post(f"{API_BASE}/api/v1/auth/login", data=payload)
            else:
                resp = await client.post(f"{API_BASE}/api/v1/auth/login", json=payload)
        except Exception as exc:  # noqa: BLE001
            print(f"login request failed: {exc}")
            continue
        if resp.status_code == 200:
            body = resp.json()
            token = body.get("access_token")
            if token:
                print(f"login ok ({kind}, {list(payload)[0]})")
                return token
        else:
            print(f"login {kind} -> {resp.status_code} {resp.text[:120]}")
    raise SystemExit("login failed: 请检查 EVAL_USER_EMAIL / EVAL_USER_PASSWORD")


async def main() -> None:
    files = sorted(CORPUS_DIR.glob("*.txt"))
    if not files:
        raise SystemExit(f"no corpus found in {CORPUS_DIR}")

    async with httpx.AsyncClient(timeout=120.0) as client:
        token = await login(client)
        headers = {"Authorization": f"Bearer {token}"}

        ok, failed = 0, []
        for path in files:
            content = path.read_bytes()
            try:
                resp = await client.post(
                    f"{API_BASE}/api/v1/files/upload",
                    headers=headers,
                    files={"file": (path.name, content, "text/plain")},
                )
            except Exception as exc:  # noqa: BLE001
                failed.append((path.name, f"request error: {exc}"))
                print(f"[FAIL] {path.name}: request error {exc}")
                continue

            if resp.status_code in (200, 201):
                ok += 1
                print(f"[ OK ] {path.name}")
            else:
                failed.append((path.name, f"{resp.status_code} {resp.text[:160]}"))
                print(f"[FAIL] {path.name}: {resp.status_code} {resp.text[:160]}")

        print(f"\nuploaded {ok}/{len(files)} files")
        if failed:
            for name, reason in failed:
                print(f"  - {name}: {reason}")
            raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
