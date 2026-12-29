"""语义检索评测：recall@k、MRR 与跨文档多跳命中。

在 backend 容器内运行（容器里已有 asyncpg / httpx 与全部环境变量）：

    docker compose -f docker-compose.dev.yml exec app \
        python /app/app/eval_kit/evaluate_retrieval.py

题型：
  - 单文档题：expected_doc 给出唯一正确文档，统计 recall@1/3/5 与 MRR
  - 多跳题：expected_docs 给出需同时命中的多篇文档，统计「全部命中」比例
  - 负样本：expected_doc 为 null，检查 top1 距离是否高于阈值

结果打印到终端，明细写入 /tmp/eval_results.json（backend/app 为只读挂载）。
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

# 负样本判定阈值：top1 余弦距离大于该值，认为「没有硬塞不相关文档」。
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
    items = spec["questions"]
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

        singles: list[dict] = []
        multihops: list[dict] = []
        negatives: list[dict] = []

        async with httpx.AsyncClient(timeout=120.0) as client:
            for item in items:
                qid = item["id"]
                question = item["question"]

                if item.get("expected_docs"):
                    expected = list(item["expected_docs"])
                elif item.get("expected_doc"):
                    expected = [item["expected_doc"]]
                else:
                    expected = []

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

                if not expected:
                    negatives.append(
                        {
                            "id": qid,
                            "question": question,
                            "top1": docs[0] if docs else None,
                            "distance": round(float(best_distance), 4),
                            "passed": bool(best_distance > NEGATIVE_DISTANCE_THRESHOLD),
                        }
                    )
                    continue

                ranks = {doc: (docs.index(doc) + 1 if doc in docs else None) for doc in expected}
                all_hit = all(v is not None for v in ranks.values())
                worst_rank = max(v for v in ranks.values() if v) if all_hit else None

                record = {
                    "id": qid,
                    "question": question,
                    "expected": expected,
                    "top": docs[:top_k],
                    "ranks": ranks,
                    "all_hit": all_hit,
                    "worst_rank": worst_rank,
                    "top1_distance": round(float(best_distance), 4),
                }
                (multihops if len(expected) >= 2 else singles).append(record)

        def recall_at(k: int) -> float:
            if not singles:
                return 0.0
            hit = sum(1 for s in singles if s["worst_rank"] and s["worst_rank"] <= k)
            return hit / len(singles)

        mrr = (
            sum(1.0 / s["worst_rank"] for s in singles if s["worst_rank"]) / len(singles)
            if singles
            else 0.0
        )

        print("\n=== 单文档题：未进 top-k 的失败项 ===")
        misses = [s for s in singles if not s["worst_rank"]]
        if not misses:
            print("无：所有单文档题均在 top-k 内命中")
        for s in misses:
            print(f"  Q{s['id']:>2} {s['question']}  期望={s['expected']}  实际top3={s['top'][:3]}")

        print("\n=== 单文档题：非 top-1 命中 ===")
        shifted = [s for s in singles if s["worst_rank"] and s["worst_rank"] > 1]
        if not shifted:
            print("无")
        for s in shifted:
            print(f"  Q{s['id']:>2} rank={s['worst_rank']}  {s['question']}")

        print("\n=== 多跳题：需要两篇文档同时进 top-k ===")
        all_hit_count = sum(1 for m in multihops if m["all_hit"])
        for m in multihops:
            flag = "OK " if m["all_hit"] else "MISS"
            print(f"  [{flag}] Q{m['id']} {m['question']}")
            for doc, rank in m["ranks"].items():
                shown = f"rank={rank}" if rank else "未命中"
                print(f"          {doc:26s} {shown}")
            if not m["all_hit"]:
                print(f"          实际 top-{top_k}: {m['top']}")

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
            "single_count": len(singles),
            "multi_hop_count": len(multihops),
            "negative_count": len(negatives),
            "recall@1": round(recall_at(1), 4),
            "recall@3": round(recall_at(3), 4),
            "recall@5": round(recall_at(top_k), 4),
            "mrr": round(mrr, 4),
            "multi_hop_all_hit": round(all_hit_count / len(multihops), 4) if multihops else None,
            "negative_pass_rate": round(neg_pass / len(negatives), 4) if negatives else None,
        }

        print("\n=== 结果 ===")
        for key, value in summary.items():
            print(f"{key:>20}: {value}")

        RESULT_PATH.write_text(
            json.dumps(
                {
                    "summary": summary,
                    "singles": singles,
                    "multihops": multihops,
                    "negatives": negatives,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"\n明细已写入 {RESULT_PATH}")

        if not singles:
            sys.exit("没有单文档题，无法计算 recall")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
