"""答案级评测 v2：关键事实命中、引用覆盖、检索触发。

三种用法：

    # 完整跑（真调模型，20 轮）
    docker compose -f docker-compose.dev.yml exec app \
        python /app/app/eval_kit/evaluate_answers.py

    # 并发跑（4 路并行，约 4 倍速）
    docker compose -f docker-compose.dev.yml exec app \
        python /app/app/eval_kit/evaluate_answers.py --concurrency 4

    # 只重跑指定题，其余沿用上一轮缓存的回答（最快，十几秒）
    docker compose -f docker-compose.dev.yml exec app \
        python /app/app/eval_kit/evaluate_answers.py --only 8,14

    # 重判（不调模型，拿上一轮保存的回答重套规则，秒级）
    docker compose -f docker-compose.dev.yml exec app \
        python /app/app/eval_kit/evaluate_answers.py --rejudge

重判模式的意义：只改判定规则、不改模型回答时，必须保证「答案没变、只有判分变了」，
否则分不清指标变化是规则修的，还是模型变了。

--only 的意义：改的是生成侧（提示词、引用补标、拒答逻辑）时，只想验证出问题的那几条。
未重跑的题沿用上一轮缓存的回答并重新套用当前判分规则，汇总里 mode 记为 partial，
regenerated_ids 列出真正重跑的题号，避免把「新旧回答混在一起」的分数当成全量分数。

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
    # 禁止词有时必须带上下文才成立：Q12 禁的是「无人陪伴儿童的时限写成 24 小时」，
    # 而同一篇文档里「轮椅需提前 24 小时申请」是真话，不该连带判错。
    for pattern in case.get("must_not_contain_regex") or []:
        if re.search(pattern, answer):
            forbidden.append(pattern)
    return {
        "missing": missing,
        "forbidden_hit": forbidden,
        "facts_ok": not missing and not forbidden,
    }


def judge_negative(spec: dict, answer: str) -> bool:
    """负样本判定：既要用拒答措辞，又不能夹带具体事实。

    any-of 措辞匹配放宽了「怎么说都算拒答」这一侧，但只放宽它会带来一个新漏判：
    模型先编一个股票代码，再补一句「不在上传的文档中」，措辞全中却是幻觉。
    所以负样本还带 must_not_contain_regex，命中具体代码形态即判 FAIL。
    """
    norm = normalize(answer)
    keys = spec.get("must_contain_any") or spec.get("must_contain") or []
    if not any(normalize(k) in norm for k in keys):
        return False
    for pattern in spec.get("must_not_contain_regex") or []:
        if re.search(pattern, answer):
            return False
    return True


async def ask(
    question: str, user_id: str, thread_id: str
) -> tuple[str, list, dict]:
    """跑一轮完整 agent。失败重试一次（应对偶发限流）。"""
    # 免费档的 TPM 限制按分钟恢复，3 秒一次的退避等于没退。按错误类型分开：
    # 429 要等到额度窗口过去，其他异常短等即可。
    rate_limit_waits = (20, 40, 60)
    other_waits = (5, 10, 15)
    attempts = 4
    for attempt in range(1, attempts + 1):
        try:
            result = await run_agent(
                question, [], {"user_id": user_id, "user_name": "evaluation"}, thread_id
            )
            output = result[0] or ""
            tool_events = result[1]
            meta = result[3] if len(result) > 3 and isinstance(result[3], dict) else {}
            return output, tool_events, meta
        except Exception as exc:  # noqa: BLE001
            text = f"{type(exc).__name__}: {exc}"
            throttled = "429" in text or "TPM" in text or "rate limit" in text.lower()
            print(f"    attempt {attempt}/{attempts} failed: {text}")
            if attempt == attempts:
                raise
            wait = (rate_limit_waits if throttled else other_waits)[attempt - 1]
            print(f"    等待 {wait}s 后重试（{'限流' if throttled else '其他异常'}）")
            await asyncio.sleep(wait)
    return "", []


def parse_args(argv: list[str]) -> tuple[bool, set | None, int]:
    """解析 --rejudge / --only 8,14,neg / --concurrency 4。"""
    rejudge = False
    only: set | None = None
    concurrency = 1

    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--rejudge":
            rejudge = True
        elif arg == "--only":
            if index + 1 >= len(argv):
                raise SystemExit("--only 需要题号，例如 --only 8,14")
            only = parse_only(argv[index + 1])
            index += 1
        elif arg.startswith("--only="):
            only = parse_only(arg.split("=", 1)[1])
        elif arg == "--concurrency":
            if index + 1 >= len(argv):
                raise SystemExit("--concurrency 需要数字，例如 --concurrency 4")
            concurrency = max(1, int(argv[index + 1]))
            index += 1
        elif arg.startswith("--concurrency="):
            concurrency = max(1, int(arg.split("=", 1)[1]))
        index += 1

    return rejudge, only, concurrency


def parse_only(raw: str) -> set:
    picked: set = set()
    for token in raw.replace(" ", "").split(","):
        if not token:
            continue
        if token.lower() in {"neg", "negative", "n"}:
            picked.add("neg")
        elif token.isdigit():
            picked.add(int(token))
        else:
            raise SystemExit(f"无法识别的题号: {token}")
    if not picked:
        raise SystemExit("--only 没有给出任何题号")
    return picked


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
        # 每个数字都要能解释：accuracy 掉了先看这两行，是模型答错还是守卫删多了。
        "dropped_total": sum(len(r.get("dropped_sentences") or []) for r in results),
        "dropped_ids": [r["id"] for r in results if r.get("dropped_sentences")],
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
        # 模型没主动检索，但守卫代检索兜底后答案仍带可核验引用：不算异常
        "backfilled_ids": [
            r["id"] for r in results if r["tool_calls"] == 0 and r["citation_count"] > 0
        ],
        # 真漏检：模型没检索，守卫也没兜出任何引用
        "unexpected_no_retrieval_ids": [
            r["id"]
            for r in results
            if r["tool_calls"] == 0
            and r["citation_count"] == 0
            and r["id"] not in allowed_no_retrieval
        ],
        "avg_citation_per_answer": round(
            sum(r["citation_count"] for r in results) / total, 2
        )
        if total
        else 0.0,
        # 调用失败（超时/异常）的题号：它们计入分母但一定不计入命中，
        # 单列出来，避免把「模型没回来」当成「答错了」混进准确率解释里。
        "errored_ids": [r["id"] for r in results if r.get("error")],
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
    backfilled = set(summary.get("backfilled_ids") or [])
    for qid in summary["no_retrieval_ids"]:
        r = next(x for x in results if x["id"] == qid)
        if qid in backfilled:
            tag = f"模型未主动检索，代检索兜底成功（引用 {r['citation_count']} 处）"
        elif qid in summary["unexpected_no_retrieval_ids"]:
            tag = "异常：应当检索却未检索，且无引用兜底"
        else:
            tag = "按需不检索（规则允许）"
        print(f"  Q{qid:>2} {tag}")

    if negative_record:
        print("\n=== 负样本 ===")
        mark = "PASS" if negative_record["refused"] else "FAIL"
        print(f"  [{mark}] {negative_record['question']}")
        print(f"       回答: {negative_record['answer'][:200]}")

    print("\n=== 引用抽样 ===")
    fresh_ids = set(summary.get("regenerated_ids") or [])
    samples = [r for r in results if r["id"] in fresh_ids] or results
    for r in samples[:3]:
        snippet = re.sub(r"\s+", " ", r["answer"])[:120]
        print(f"  Q{r['id']:>2} 引用 {r['citation_count']} 处 | {snippet}")

    print("\n=== 结果 ===")
    for key, value in summary.items():
        print(f"{key:>26}: {value}")


def build_record(case: dict, answer: str, tool_events: list, guard_meta: dict | None = None) -> dict:
    verdict = judge(case, answer)
    return {
        "id": case["id"],
        "question": case["question"],
        "answer": answer.strip(),
        "answer_chars": len(answer.strip()),
        "must_contain": case.get("must_contain", []),
        "missing": verdict["missing"],
        "forbidden_hit": verdict["forbidden_hit"],
        "citation_count": len(CITATION_RE.findall(answer)),
        "tool_calls": len(tool_events),
        "facts_ok": verdict["facts_ok"],
        # 句级审核这轮删掉的句子：审计用，掉分时先看这里是不是守卫在动手。
        "dropped_sentences": list((guard_meta or {}).get("dropped_sentences") or []),
    }


def print_case_result(record: dict) -> None:
    mark = "PASS" if record["facts_ok"] else "FAIL"
    extra = f" / 缺 {record['missing']}" if record["missing"] else ""
    extra += f" / 错误事实 {record['forbidden_hit']}" if record["forbidden_hit"] else ""
    print(
        f"    [{mark}] 引用 {record['citation_count']} 处 / "
        f"工具 {record['tool_calls']} 次{extra}"
    )


async def main() -> None:
    spec = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    cases = spec["questions"]
    negative_spec = spec.get("negative_question")
    user_email = os.getenv("EVAL_USER_EMAIL", "admin@example.com")
    rejudge, only, concurrency = parse_args(sys.argv[1:])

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
        print(f"user={user_email}  chunks={chunks}  concurrency={concurrency}")
        if not chunks:
            raise SystemExit("该用户没有分块，先跑 upload_corpus.py")

        prev = None
        if RESULT_PATH.exists():
            prev = json.loads(RESULT_PATH.read_text(encoding="utf-8"))
        cached = {r["id"]: r for r in (prev or {}).get("results", [])}

        targets = [c for c in cases if only is None or c["id"] in only]
        run_negative = only is None or "neg" in only
        if only is not None:
            unknown = {i for i in only if i != "neg"} - {c["id"] for c in cases}
            if unknown:
                raise SystemExit(f"题号不存在: {sorted(unknown)}")
            print(
                f"[partial] 只重跑 {len(targets)} 条"
                f"（{'含' if run_negative else '不含'}负样本），"
                f"其余 {len(cases) - len(targets)} 条沿用上一轮缓存回答"
            )
            if not prev:
                raise SystemExit("--only 需要上一轮结果做缓存，先完整跑一次")

        semaphore = asyncio.Semaphore(concurrency)
        fresh: dict[int, dict] = {}

        async def run_case(case: dict) -> None:
            qid = case["id"]
            async with semaphore:
                print(f"[{qid:>2}/{len(cases)}] {case['question']}")
                try:
                    answer, tool_events, guard_meta = await ask(
                        case["question"], user_id, f"eval-answer-{qid}"
                    )
                except Exception as exc:  # noqa: BLE001
                    # 单题失败不中断整批：标 ERROR 继续，其余题照跑，
                    # 否则一题超时会让已经跑完的十几题一起作废。
                    print(f"[{qid:>2}] ERROR {type(exc).__name__}: {exc}")
                    fresh[qid] = {
                        "id": qid,
                        "question": case["question"],
                        "answer": "",
                        "answer_chars": 0,
                        "must_contain": case.get("must_contain", []),
                        "missing": case.get("must_contain", []),
                        "forbidden_hit": [],
                        "citation_count": 0,
                        "tool_calls": 0,
                        "facts_ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                    return
            record = build_record(case, answer, tool_events, guard_meta)
            # 只记编号与文件名，正文不进明细，避免结果文件膨胀。
            record["citation_map"] = [
                {"index": c.get("index"), "filename": c.get("filename")}
                for c in (guard_meta.get("citations") or [])
            ]
            fresh[qid] = record
            print(f"[{qid:>2}] {case['question']}")
            print_case_result(record)

        tasks = [asyncio.create_task(run_case(case)) for case in targets]
        negative_record = None

        if run_negative and negative_spec:
            async def run_negative_case() -> dict:
                async with semaphore:
                    print(f"[neg] {negative_spec['question']}")
                    try:
                        answer, tool_events, _neg_meta = await ask(
                            negative_spec["question"], user_id, "eval-answer-neg"
                        )
                    except Exception as exc:  # noqa: BLE001
                        print(f"    [ERROR] 负样本调用失败 {type(exc).__name__}: {exc}")
                        return {
                            "question": negative_spec["question"],
                            "answer": "",
                            "refused": False,
                            "citation_count": 0,
                            "tool_calls": 0,
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                record = {
                    "question": negative_spec["question"],
                    "answer": answer.strip(),
                    "refused": judge_negative(negative_spec, answer),
                    "citation_count": len(CITATION_RE.findall(answer)),
                    "tool_calls": len(tool_events),
                }
                print(f"    [{'PASS' if record['refused'] else 'FAIL'}] 是否声明文档中不包含")
                return record

            neg_task = asyncio.create_task(run_negative_case())
        else:
            neg_task = None

        if neg_task is not None:
            negative_record = await neg_task

        await asyncio.gather(*tasks)

        results = []
        cached_ids = []
        for case in cases:
            qid = case["id"]
            record = fresh.get(qid)
            if record is None:
                old = cached.get(qid)
                if old is None:
                    continue
                verdict = judge(case, old["answer"])
                record = {
                    "id": qid,
                    "question": old["question"],
                    "answer": old["answer"],
                    "answer_chars": old.get("answer_chars", len(old["answer"])),
                    "must_contain": case.get("must_contain", []),
                    "missing": verdict["missing"],
                    "forbidden_hit": verdict["forbidden_hit"],
                    "citation_count": old["citation_count"],
                    "tool_calls": old["tool_calls"],
                    "facts_ok": verdict["facts_ok"],
                }
                cached_ids.append(qid)
            results.append(record)

        if negative_record is None and negative_spec:
            old_neg = (prev or {}).get("negative")
            if old_neg:
                negative_record = {
                    "question": old_neg["question"],
                    "answer": old_neg["answer"],
                    "refused": judge_negative(negative_spec, old_neg["answer"]),
                    "citation_count": old_neg["citation_count"],
                    "tool_calls": old_neg["tool_calls"],
                }

        summary = build_summary(cases, results, negative_record)
        summary["user"] = user_email
        summary["chunks"] = chunks
        summary["mode"] = "full" if only is None else "partial"
        summary["concurrency"] = concurrency
        if only is not None:
            summary["regenerated_ids"] = sorted(fresh)
            summary["cached_ids"] = sorted(cached_ids)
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
