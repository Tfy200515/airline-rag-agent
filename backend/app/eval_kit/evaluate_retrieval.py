"""语义检索评测：recall@k 与 MRR。

在 backend 容器内运行（容器里已有 asyncpg / httpx 与全部环境变量）：

    docker compose -f docker-compose.dev.yml exec app \
        python /app/eval_kit/evaluate_retrieval.py

流程：读 questions.json -> 逐题生成 query 向量 -> 按 user_id 做向量检索
     -> 比对 top-k 里是否命中 expected_doc -> 输出 recall@1/3/5 与 MRR。

不经过对话模型，纯粹评测「检索」这一层，所以跑得很快、结果可复现。
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys

import asyncpg
import httpx

HERE = pathlib.Path(__file__).resolve().parent
QUESTIONS_PATH = HERE / "questions.json"
RESULT_PATH = pathlib.Path(os.getenv("EVAL_RESULT_PATH", "/tmp/eval_results.json"))

BASE = os.getenv("OPENAI_BASE_URL", "https://api.siliconflow.cn/v1").rstrip("/")
KEY = os.getenv("OPENAI_API_KEY", "")
EMB_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-m3")

RAW_DB_URL = os.getenv(
    "DATABASE_URL", "postgresql+asyncpg://postgres:postgres@db:5432/ai_agent_app"
)
DB_DSN = RAW_DB_URL.replace("postgresql+asyncpg://", "postgresql://")

# 负样本判定阈值：top1 的余弦距离大于该值，认为「没有硬塞不相关文档」。
NEGATIVE_DISTANCE_THRESHOLD = 0.45


def to_pg_vector(values: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in values) + "]"


async def embed(client: httpx.AsyncClient, text: str) -> list[float]:
    resp = await client.post(
        f"{BASE}/embeddings",
        headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"},
        json={"model": EMB_MODEL, "input": text},
    )
    resp.raise_for_status()
    return resp.json()["data"][0]["embedding"]


async def main() -> None:
    spec = json.loads(QUESTIONS_PATH.read_text(encoding="utf-8"))
    questions = spec["questions"]
    top_k = int(spec.get("top_k", 5))
    email = spec.get("user_email", "admin@example.com")

    conn = await asyncpg.connect(DB_DSN)
    try:
        user_row = await conn.fetchrow("SELECT id FROM users WHERE email = $1", email)
        if not user_row:
            raise SystemExit(f"user not found: {email}")
        user_id = str(user_row["id"])

        total_rows = await conn.fetchval(
            """
            SELECT count(*) FROM document_chunks dc
            JOIN chat_files cf ON cf.id = dc.file_id
            WHERE cf.user_id = $1::uuid
            """,
            user_id,
        )
        print(f"user={email}  chunks={total_rows}")
        if not total_rows:
            raise SystemExit("该用户没有分块，请先运行 upload_corpus.py")
        if total_rows < len({q["expected_doc"] for q in questions if q["expected_doc"]}):
            print("警告：分块数少于预期文档数，可能语料没有全部入库。\n")

        positives, negatives = [], []
        async with httpx.AsyncClient(timeout=120.0) as client:
            for item in questions:
                qid = item["id"]
                question = item["question"]
                expected = item.get("expected_doc")

                emb = await embed(client, question)
                rows = await conn.fetch(
                    """
                    SELECT cf.filename AS filename,
                           1 - (dc.embedding <=> $1::vector) AS score,
                           dc.embedding <=> $1::vector AS distance
                    FROM document_chunks dc
                    JOIN chat_files cf ON cf.id = dc.file_id
                    WHERE cf.user_id = $2::uuid
                    ORDER BY dc.embedding <=> $1::vector
                    LIMIT $3
                    """,
                    to_pg_vector(emb),
                    user_id,
                    top_k,
                )
                docs = [r["filename"] for r in rows]
                best_distance = rows[0]["distance"] if rows else 1.0

                if expected is None:
                    passed = best_distance > NEGATIVE_DISTANCE_THRESHOLD
                    negatives.append(
                        {
                            "id": qid,
                            "question": question,
                            "top1": docs[0] if docs else None,
                            "distance": round(float(best_distance), 4),
                            "passed": passed,
                        }
                    )
                    continue

                rank = docs.index(expected) + 1 if expected in docs else None
                positives.append(
                    {
                        "id": qid,
                        "question": question,
                        "expected": expected,
                        "top": docs[:top_k],
                        "rank": rank,
                    }
                )

        def recall_at(k: int) -> float:
            if not positives:
                return 0.0
            hit = sum(1 for p in positives if p["rank"] and p["rank"] <= k)
            return hit / len(positives)

        mrr = (
            sum(1.0 / p["rank"] for p in positives if p["rank"]) / len(positives)
            if positives
            else 0.0
        )

        print("\n=== 检索失败明细（未进 top-k）===")
        misses = [p for p in positives if not p["rank"]]
        if not misses:
            print("无：所有正样本均在 top-k 内命中")
        for p in misses:
            print(f"  Q{p['id']:>2} {p['question']}  期望={p['expected']}  实际top1={p['top'][:1]}")

        print("\n=== 召回率不在 top1 的样本 ===")
        for p in positives:
            if p["rank"] and p["rank"] > 1:
                print(f"  Q{p['id']:>2} rank={p['rank']}  {p['question']}")

        print("\n=== 负样本（文档里没有的问题）===")
        for n in negatives:
            mark = "OK " if n["passed"] else "HIT"
            print(
                f"  [{mark}] Q{n['id']:>2} {n['question']}  top1={n['top1']}  dist={n['distance']}"
            )

        neg_pass = sum(1 for n in negatives if n["passed"])
        summary = {
            "user": email,
            "chunks": total_rows,
            "positive_count": len(positives),
            "negative_count": len(negatives),
            "recall@1": round(recall_at(1), 4),
            "recall@3": round(recall_at(3), 4),
            "recall@5": round(recall_at(top_k), 4),
            "mrr": round(mrr, 4),
            "negative_pass_rate": round(neg_pass / len(negatives), 4) if negatives else None,
        }

        print("\n=== 结果 ===")
        for key, value in summary.items():
            print(f"{key:>20}: {value}")

        RESULT_PATH.write_text(
            json.dumps(
                {
                    "summary": summary,
                    "positives": positives,
                    "negatives": negatives,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"\n明细已写入 {RESULT_PATH}")

        if not positives:
            sys.exit("没有正样本，无法计算 recall")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
