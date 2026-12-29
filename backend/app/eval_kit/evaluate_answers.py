"""答案级评测 v2：关键事实命中、引用覆盖、检索触发。

两种模式：

    # 完整跑（真调模型，20 轮，1-3 分钟）
    docker compose -f docker-compose.dev.yml exec app \
        python /app/app/eval_kit/evaluate_answers.py

    # 重判（不调模型，拿上一轮保存的回答重套规则，秒级）
    docker compose -f docker-compose.dev.yml exec app \
        python /app/app/eval_kit/evaluate_answers.py --rejudge

重判模式的意义：只改判定规则、不改模型回答时，必须保证「答案没变、只有判分变了」，
否则分不清指标变化是规则修的，还是模型变了。

指标口径：
  - answer_accuracy         关键事实全中且无错误事实的比例（20 条）
  - citation_rate           全部回答中带 [1] 类编号的比例
  - citation_rate_retrieved 只在「确实触发了检索」的题上算引用率
                            （没检索的回答无从引用，不该拖低这个数）
  - tool_trigger_rate       在「应当检索」的题上实际触发检索的比例
                            （标注 allow_no_retrieval 的题不计入分母）
  - negative_refused        文档里没有的问题是否声明不包含（any-of 措辞匹配）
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

HERE = pathlib.Path(__file__).resolve().parent
CASES_PATH = HERE / "answers_expected.json"
RESULT_PATH = pathlib.Path(os.getenv("EVAL_RESULT_PATH", "/tmp/answer_eval_results.json"))

RAW_DB_URL = os.getenv(
    "DATABASE_URL", "postgresql+asyncpg://postgres:postgres@db:5432/ai_agent_app"
)
DB_DSN = RAW_DB_URL.replace("postgresql+asyncpg://", "postgresql://")

CITATION_RE = re.compile(r"\[\d+\]")
FULLWIDTH = str.maketrans("０１２３４５６７８９％．，　", "0123456789%., ")


def normalize(text: str) -> str:
    """去空白、统一全半角：让「20 公斤」与「20公斤」等价。"""
    return re.sub(r"\s+", "", text.translate(FULLWIDTH))


def judge(case: dict, answer: str) -> dict:
    norm = normalize(answer)
    missing = [f for f in case.get("must_contain", []) if normalize(f) not in norm]
    forbidden = [f for f in case.get("must_not_contain", []) if normalize(f) in norm]
    return {
        "missing": missing,
        "forbidden_hit": forbidden,
        "facts_ok": not missing and not forbidden,
    }


def judge_negative(spec: dict, answer: str) -> bool:
    norm = normalize(answer)
    keys = spec.get("must_contain_any") or spec.get("must_contain") or []
    return any(normalize(k) in norm for k in keys)


async def ask(question: str, user_id: str, thread_id: str) -> tuple[str, list]:
    """跑一轮完整 agent。失败重试一次（应对偶发限流）。"""
    for attempt in (1, 2):
        try:
            output, tool_events, _ = await run_agent(
                question, [], {"user_id": user_id, "user_name": "evaluation"}, thread_id
            )
            return output or "", tool_events
        except Exception as exc:  # noqa: BLE001
            print(f"    attempt {attempt} failed: {type(exc).__name__}: {exc}")
            if attempt == 2:
                raise
            await asyncio.sleep(3)
    return "", []


def build_summary(cases, results, negative_record) -> dict:
    total = len(results)
    allowed_no_retrieval = {c["id"] for c in cases if c.get("allow_no_retrieval")}

    facts_ok = sum(1 for r in results if r["facts_ok"])
    with_citation = [r for r in results if r["citation_count"] > 0]

    retrieved = [r for r in results if r["tool_calls"] > 0]
    retrieved_with_citation = [r for r in retrieved if r["citation_count"] > 0]

    eligible = [r for r in results if r["id"] not in allowed_no_retrieval]
    triggered = [r for r in eligible if r["tool_calls"] > 0]

    return {
        "case_count": total,
        "facts_ok": facts_ok,
        "answer_accuracy": round(facts_ok / total, 4) if total else 0.0,
        "citation_rate": round(len(with_citation) / total, 4) if total else 0.0,
        "citation_rate_retrieved": round(len(retrieved_with_citation) / len(retrieved), 4)
        if retrieved
        else None,
        "retrieved_count": len(retrieved),
        "citation_miss_ids": [r["id"] for r in retrieved if r["citation_count"] == 0],
        "tool_trigger_rate": round(len(triggered) / len(eligible), 4) if eligible else None,
        "eligible_count": len(eligible),
        "no_retrieval_ids": [r["id"] for r in results if r["tool_calls"] == 0],
        "unexpected_no_retrieval_ids": [
            r["id"] for r in results if r["tool_calls"] == 0 and r["id"] not in allowed_no_retrieval
        ],
        "avg_citation_per_answer": round(
            sum(r["citation_count"] for r in results) / total, 2
        )
        if total
        else 0.0,
        "negative_refused": negative_record["refused"] if negative_record else None,
    }


def report(summary: dict, results: list, negative_record: dict | None) -> None:
    print("\n=== 失败明细（关键事实未全中）===")
    fails = [r for r in results if not r["facts_ok"]]
    if not fails:
        print("无：关键事实全部命中")
    for r in fails:
        print(f"  Q{r['id']:>2} {r['question']}")
        if r["missing"]:
            print(f"       缺少: {r['missing']}")
        if r["forbidden_hit"]:
            print(f"       出现错误事实: {r['forbidden_hit']}")
        print(f"       回答: {r['answer'][:220]}")

    print("\n=== 引用缺失（检索了但没编号）===")
    if not summary["citation_miss_ids"]:
        print("无")
    for qid in summary["citation_miss_ids"]:
        r = next(x for x in results if x["id"] == qid)
        print(f"  Q{qid:>2} {r['question']}")

    print("\n=== 未触发检索 ===")
    if not summary["no_retrieval_ids"]:
        print("无：全部触发了检索")
    for qid in summary["no_retrieval_ids"]:
        allowed = qid not in summary["unexpected_no_retrieval_ids"]
        tag = "按需不检索（规则允许）" if allowed else "异常：应当检索却未检索"
        print(f"  Q{qid:>2} {tag}")

    if negative_record:
        print("\n=== 负样本 ===")
        mark = "PASS" if negative_record["refused"] else "FAIL"
        print(f"  [{mark}] {negative_record['question']}")
        print(f"       回答: {negative_record['answer'][:200]}")

    print("\n=== 结果 ===")
    for key, value in summary.items():
        print(f"{key:>26}: {value}")


async def main() -> None:
    spec = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    cases = spec["questions"]
    negative_spec = spec.get("negative_question")
    user_email = os.getenv("EVAL_USER_EMAIL", "admin@example.com")
    rejudge = "--rejudge" in sys.argv

    if rejudge:
        if not RESULT_PATH.exists():
            raise SystemExit(f"没有可重判的历史结果: {RESULT_PATH}")
        prev = json.loads(RESULT_PATH.read_text(encoding="utf-8"))
        print(f"[rejudge] 载入上一轮结果：{len(prev['results'])} 条回答，不调用模型")
        results = []
        for old in prev["results"]:
            case = next((c for c in cases if c["id"] == old["id"]), None)
            if case is None:
                continue
            verdict = judge(case, old["answer"])
            results.append(
                {
                    "id": old["id"],
                    "question": old["question"],
                    "answer": old["answer"],
                    "answer_chars": old["answer_chars"],
                    "must_contain": case.get("must_contain", []),
                    "missing": verdict["missing"],
                    "forbidden_hit": verdict["forbidden_hit"],
                    "citation_count": old["citation_count"],
                    "tool_calls": old["tool_calls"],
                    "facts_ok": verdict["facts_ok"],
                }
            )
        negative_record = None
        if negative_spec and prev.get("negative"):
            old_neg = prev["negative"]
            negative_record = {
                "question": old_neg["question"],
                "answer": old_neg["answer"],
                "refused": judge_negative(negative_spec, old_neg["answer"]),
                "citation_count": old_neg["citation_count"],
                "tool_calls": old_neg["tool_calls"],
            }
        summary = build_summary(cases, results, negative_record)
        prev_summary = prev.get("summary", {})
        summary["user"] = prev_summary.get("user", user_email)
        summary["chunks"] = prev_summary.get("chunks")
        summary["mode"] = "rejudge"
        report(summary, results, negative_record)
        RESULT_PATH.write_text(
            json.dumps(
                {"summary": summary, "results": results, "negative": negative_record},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"\n明细已写入 {RESULT_PATH}")
        return

    conn = await asyncpg.connect(DB_DSN)
    try:
        row = await conn.fetchrow("SELECT id FROM users WHERE email = $1", user_email)
        if not row:
            raise SystemExit(f"user not found: {user_email}")
        user_id = str(row["id"])
        chunks = await conn.fetchval(
            """
            SELECT count(*) FROM document_chunks dc
            JOIN chat_files cf ON cf.id = dc.file_id WHERE cf.user_id = $1::uuid
            """,
            user_id,
        )
        print(f"user={user_email}  chunks={chunks}")
        if not chunks:
            raise SystemExit("该用户没有分块，先跑 upload_corpus.py")

        results = []
        for case in cases:
            qid = case["id"]
            print(f"[{qid:>2}/{len(cases)}] {case['question']}")
            answer, tool_events = await ask(case["question"], user_id, f"eval-answer-{qid}")
            verdict = judge(case, answer)
            record = {
                "id": qid,
                "question": case["question"],
                "answer": answer.strip(),
                "answer_chars": len(answer.strip()),
                "must_contain": case.get("must_contain", []),
                "missing": verdict["missing"],
                "forbidden_hit": verdict["forbidden_hit"],
                "citation_count": len(CITATION_RE.findall(answer)),
                "tool_calls": len(tool_events),
                "facts_ok": verdict["facts_ok"],
            }
            results.append(record)
            mark = "PASS" if record["facts_ok"] else "FAIL"
            extra = f" / 缺 {verdict['missing']}" if verdict["missing"] else ""
            extra += f" / 错误事实 {verdict['forbidden_hit']}" if verdict["forbidden_hit"] else ""
            print(f"    [{mark}] 引用 {record['citation_count']} 处 / 工具 {len(tool_events)} 次{extra}")

        negative_record = None
        if negative_spec:
            print(f"[neg] {negative_spec['question']}")
            answer, tool_events = await ask(
                negative_spec["question"], user_id, "eval-answer-neg"
            )
            negative_record = {
                "question": negative_spec["question"],
                "answer": answer.strip(),
                "refused": judge_negative(negative_spec, answer),
                "citation_count": len(CITATION_RE.findall(answer)),
                "tool_calls": len(tool_events),
            }
            print(f"    [{'PASS' if negative_record['refused'] else 'FAIL'}] 是否声明文档中不包含")

        summary = build_summary(cases, results, negative_record)
        summary["user"] = user_email
        summary["chunks"] = chunks
        summary["mode"] = "full"
        report(summary, results, negative_record)

        RESULT_PATH.write_text(
            json.dumps(
                {"summary": summary, "results": results, "negative": negative_record},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"\n明细已写入 {RESULT_PATH}")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
