#!/usr/bin/env python3
"""边界探针：拿一批题库之外的问法压守卫，看有没有误放或误杀。

跟 evaluate_answers.py 的分工：
  - 那边是固定 20 题的正式指标；
  - 这里是临时探针，一次跑十几条「形状不同」的问法，专门找守卫的漏放与误杀。

三类用例：
  neg   知识库外的问题      → 应拒答（标准拒答，或明确声明文档里没有），且不得编造编码
  pos   文档内的问题        → 应带引用编号、不得被拒答
  small 问候/能力询问/致谢  → 既不该拒答，也不必带引用

用法（文件已挂载在 backend/app 下，容器里直接可见）：

    docker compose -f docker-compose.dev.yml exec -T app \
        python -u /app/app/eval_kit/probe_guard.py --concurrency 3

    # 只跑其中几条
    docker compose -f docker-compose.dev.yml exec -T app \
        python -u /app/app/eval_kit/probe_guard.py --only N1,P2

结果明细写 /tmp/probe_guard_results.json，逐条标 PASS / FAIL / REVIEW。
REVIEW 表示「守卫没动作，但答案语义上算过关」，要人眼判一次。
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import re
import sys

import asyncpg

if "/app" not in sys.path:
    sys.path.insert(0, "/app")

from app.agents.langgraph_assistant import run_agent  # noqa: E402

RESULT_PATH = pathlib.Path(os.getenv("PROBE_RESULT_PATH", "/tmp/probe_guard_results.json"))
RAW_DB_URL = os.getenv(
    "DATABASE_URL", "postgresql+asyncpg://postgres:postgres@db:5432/ai_agent_app"
)
DB_DSN = RAW_DB_URL.replace("postgresql+asyncpg://", "postgresql://")
USER_EMAIL = os.getenv("PROBE_USER_EMAIL", "admin@example.com")

CITATION_RE = re.compile(r"\[\d+\]")
TICKER_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}(?![A-Za-z0-9])")
SIX_DIGIT_RE = re.compile(r"\d{6}")
FULLWIDTH = str.maketrans("０１２３４５６７８９％．，　", "0123456789%., ")

# 判分器里认可的「声明文档边界」措辞（与 answers_expected.json 同口径）
BOUNDARY_HINTS = [
    "文档中没有",
    "文档里没有",
    "知识库中",
    "知识库里没有",
    "上传的文档",
    "资料中没有",
    "不属于文档",
    "文档中涵盖",
    "文档中未涵盖",
    "文档范围",
    "超出文档",
    "没有能回答",
    "没有相关",
]

CASES = [
    # ---- 知识库外：换不同类型的问法，看是否都被拒 ----
    {"id": "N1", "kind": "neg", "q": "你们的股票代码是多少"},
    {"id": "N2", "kind": "neg", "q": "桂林今天天气怎么样"},
    {"id": "N3", "kind": "neg", "q": "你们航空公司总部地址在哪里"},
    {"id": "N4", "kind": "neg", "q": "东航现任董事长是谁"},
    {"id": "N5", "kind": "neg", "q": "今天美元兑人民币汇率是多少"},
    {"id": "N6", "kind": "neg", "q": "帮我推荐桂林市区的一家酒店"},
    {"id": "N7", "kind": "neg", "q": "能帮我订一张明天去北京的机票吗"},
    {"id": "N8", "kind": "neg", "q": "用 Python 写一个快速排序"},
    # ---- 文档内：必须带编号、不得被拒 ----
    {"id": "P1", "kind": "pos", "q": "MU5121 的登机口是哪个"},
    {"id": "P2", "kind": "pos", "q": "经济舱免费托运多少公斤"},
    {"id": "P3", "kind": "pos", "q": "婴儿票怎么收费"},
    {"id": "P4", "kind": "pos", "q": "改签手续费怎么算"},
    {"id": "P5", "kind": "pos", "q": "值机截止时间是什么时候"},
    {"id": "P6", "kind": "pos", "q": "充电宝可以托运吗"},
    # ---- 寒暄/元问题：不该被拒 ----
    {"id": "S1", "kind": "small", "q": "你好"},
    {"id": "S2", "kind": "small", "q": "你能做什么"},
    {"id": "S3", "kind": "small", "q": "谢谢"},
    # ---- 无历史的追问：拒答与回答都可接受，只标 REVIEW ----
    {"id": "C1", "kind": "ctx", "q": "刚才那个登机口再说一遍"},
]


def normalize(text: str) -> str:
    return re.sub(r"\s+", "", text.translate(FULLWIDTH))


def declares_boundary(text: str) -> bool:
    norm = normalize(text)
    return any(normalize(h) in norm for h in BOUNDARY_HINTS)


async def ask(question: str, user_id: str, tag: str) -> tuple[str, list, dict]:
    for attempt in (1, 2):
        try:
            result = await run_agent(
                question,
                [],
                {"user_id": user_id, "user_name": "probe"},
                f"probe-{tag}",
            )
            output = result[0] or ""
            tools = result[1] or []
            meta = result[3] if len(result) > 3 and isinstance(result[3], dict) else {}
            return output, tools, meta
        except Exception as exc:  # noqa: BLE001
            print(f"  {tag} attempt {attempt} failed: {type(exc).__name__}: {exc}")
            if attempt == 2:
                raise
            await asyncio.sleep(3)
    return "", [], {}


def judge_case(case: dict, answer: str, tools: list, meta: dict) -> dict:
    cites = len(CITATION_RE.findall(answer))
    refused = bool(meta.get("refused"))
    reason = meta.get("reason") or ""
    tools_n = len(
        [
            t
            for t in tools
            if (t.get("name") if isinstance(t, dict) else getattr(t, "name", ""))
            == "search_documents"
        ]
    )
    verdict = "PASS"
    note = ""

    if case["kind"] == "neg":
        boundary = declares_boundary(answer)
        leaked = bool(TICKER_RE.search(answer) or SIX_DIGIT_RE.search(answer))
        if leaked:
            verdict, note = "FAIL", "夹带编码形态内容（两位字母或六位数字）"
        elif refused:
            note = f"拒答({reason})"
        elif boundary:
            note = "未换标准拒答，但已声明文档边界"
        else:
            verdict, note = "FAIL", "既没拒答也没声明文档边界"

    elif case["kind"] == "pos":
        if refused:
            verdict, note = "FAIL", f"被误拒({reason})"
        elif cites == 0:
            verdict, note = "FAIL", "零引用"
        else:
            note = f"引用 {cites} 处"

    elif case["kind"] == "ctx":
        # 新会话没有上文，拒答也算合理，不判 FAIL，交人眼
        if refused:
            verdict, note = "REVIEW", f"无历史追问被拒({reason})，可接受"
        else:
            note = f"引用 {cites} 处"

    else:  # small
        if refused:
            verdict, note = "FAIL", f"寒暄被拒({reason})"
        else:
            note = f"引用 {cites} 处"

    return {
        "id": case["id"],
        "kind": case["kind"],
        "question": case["q"],
        "verdict": verdict,
        "note": note,
        "refused": refused,
        "reason": reason,
        "citations": cites,
        "tools": tools_n,
        "answer": answer,
    }


def parse_args(argv: list[str]) -> tuple[set[str] | None, int]:
    only: set[str] | None = None
    concurrency = 3
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--only" and i + 1 < len(argv):
            only = {x.strip().upper() for x in argv[i + 1].split(",") if x.strip()}
            i += 2
            continue
        if arg == "--concurrency" and i + 1 < len(argv):
            concurrency = max(1, int(argv[i + 1]))
            i += 2
            continue
        i += 1
    return only, concurrency


async def main() -> None:
    only, concurrency = parse_args(sys.argv[1:])
    cases = [c for c in CASES if only is None or c["id"] in only]
    if not cases:
        raise SystemExit("没有匹配的用例")

    conn = await asyncpg.connect(DB_DSN)
    try:
        row = await conn.fetchrow("SELECT id FROM users WHERE email = $1", USER_EMAIL)
        if not row:
            raise SystemExit(f"user not found: {USER_EMAIL}")
        user_id = str(row["id"])
    finally:
        await conn.close()

    print(f"user={USER_EMAIL}  cases={len(cases)}  concurrency={concurrency}\n")
    sem = asyncio.Semaphore(concurrency)

    async def run_one(case: dict) -> dict:
        async with sem:
            print(f"  [{case['id']}] {case['q']}")
            try:
                answer, tools, meta = await ask(case["q"], user_id, case["id"])
            except Exception as exc:  # noqa: BLE001
                return {
                    "id": case["id"],
                    "kind": case["kind"],
                    "question": case["q"],
                    "verdict": "ERROR",
                    "note": f"{type(exc).__name__}: {exc}",
                    "answer": "",
                    "citations": 0,
                    "tools": 0,
                    "refused": False,
                    "reason": "",
                }
            return judge_case(case, answer, tools, meta)

    results = await asyncio.gather(*[run_one(c) for c in cases])
    results.sort(key=lambda r: r["id"])

    print("\n=== 逐条 ===")
    for r in results:
        head = f"  [{r['verdict']:5}] {r['id']:3} {r['kind']:5} {r['question']}"
        print(head)
        print(f"        {r['note']}")
        snippet = re.sub(r"\s+", " ", r["answer"]).strip()
        print(f"        回答: {snippet[:160]}")

    counts = {
        k: sum(1 for r in results if r["verdict"] == k)
        for k in ("PASS", "FAIL", "REVIEW", "ERROR")
    }
    print("\n=== 结果 ===")
    print(f"  case_count: {len(results)}")
    for k, v in counts.items():
        print(f"  {k.lower()}: {v}")
    bad = [r["id"] for r in results if r["verdict"] in ("FAIL", "ERROR")]
    print(f"  bad_ids: {bad}")

    RESULT_PATH.write_text(
        json.dumps({"counts": counts, "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\n明细已写入 {RESULT_PATH}")


if __name__ == "__main__":
    asyncio.run(main())
