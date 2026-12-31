"""验收：多知识库的范围过滤真的生效（在 backend 容器内跑真实 SQL）。

跑法（eval_kit 已挂载进容器，不需要 docker cp）：

    docker compose -f docker-compose.dev.yml exec -T app \
        python /app/app/eval_kit/verify_kb_scope.py

做四件事：
  1. 打印该用户的全部知识库及计数；
  2. 建一个临时库「机队手册验证」，把 flight_mu5121.txt 移进去；
  3. 同一条检索语句跑两次：不带范围 / 只带这个库，比较返回的文件名；
  4. 复原（文件移回默认库、删掉临时库），保证可重复运行。

为什么不写成普通单元测试：这批代码的单测跑在 AsyncMock 上，永远发现不了
「ORM 插入被 NOT NULL 拒绝」这类真实的表/模型不一致（0030 就踩了 updated_at）。
所以这条脚本故意连真库、走真 SQL，作为 `docker compose exec` 级的人工验收。
"""

import asyncio
import random

from sqlalchemy import text

from app.core.config import settings
from app.db.session import get_db_context
from app.repositories import document_chunk as chunk_repo
from app.repositories import knowledge_base as kb_repo

TEST_KB_NAME = "机队手册验证"
TARGET_FILE = "flight_mu5121.txt"


async def main() -> None:
    async with get_db_context() as db:
        row = await db.execute(
            text("SELECT id FROM users WHERE email = :email LIMIT 1"),
            {"email": "admin@example.com"},
        )
        user_id = row.scalar_one()

        bases = await kb_repo.list_by_user(db, user_id=user_id)
        counts = await kb_repo.counts_by_user(db, user_id=user_id)
        print("=== 现有知识库 ===")
        for kb in bases:
            stat = counts.get(str(kb.id), {})
            print(
                f"  {kb.name:<12} default={kb.is_default!s:<5} "
                f"files={stat.get('file_count', 0)} chunks={stat.get('chunk_count', 0)}"
            )

        default_id = next((kb.id for kb in bases if kb.is_default), None)
        if default_id is None:
            raise SystemExit("FAIL: 没有默认知识库，先跑 alembic upgrade head")

        file_row = await db.execute(
            text(
                "SELECT id, knowledge_base_id FROM chat_files "
                "WHERE user_id = CAST(:uid AS uuid) AND filename = :name LIMIT 1"
            ),
            {"uid": str(user_id), "name": TARGET_FILE},
        )
        picked = file_row.first()
        if picked is None:
            raise SystemExit(f"FAIL: 找不到 {TARGET_FILE}，先上传语料")
        file_id, original_kb = picked[0], picked[1]

        existing = await kb_repo.get_by_name(db, user_id=user_id, name=TEST_KB_NAME)
        if existing is not None:
            await kb_repo.delete(db, kb=existing)
        test_kb = await kb_repo.create(db, user_id=user_id, name=TEST_KB_NAME)

        await kb_repo.move_files(db, user_id=user_id, kb_id=test_kb.id, file_ids=[file_id])

        embedding = [random.uniform(-1, 1) for _ in range(settings.EMBEDDING_DIM)]

        wide = await chunk_repo.search_similar(
            db, query_embedding=embedding, user_id=user_id, top_k=5
        )
        narrow = await chunk_repo.search_similar(
            db, query_embedding=embedding, user_id=user_id, top_k=5, kb_ids=[test_kb.id]
        )

        wide_files = sorted({row["filename"] for row in wide})
        narrow_files = sorted({row["filename"] for row in narrow})

        print("\n=== 不限定范围（top-5 命中文件） ===")
        print("  ", wide_files or "(无)")
        print("=== 只搜临时库（top-5 命中文件） ===")
        print("  ", narrow_files or "(无)")

        ok = True
        if not narrow:
            print("FAIL: 限定范围后一条都没查到，范围过滤写错了")
            ok = False
        elif set(narrow_files) != {TARGET_FILE}:
            print(f"FAIL: 限定范围后仍返回了库外文件：{narrow_files}")
            ok = False
        if not wide:
            print("FAIL: 不限定范围时查不到任何片段，说明整体检索坏了")
            ok = False

        await kb_repo.move_files(
            db, user_id=user_id, kb_id=original_kb or default_id, file_ids=[file_id]
        )
        await kb_repo.delete(db, kb=test_kb)

        after = await kb_repo.get_by_name(db, user_id=user_id, name=TEST_KB_NAME)
        print("\n=== 复原 ===")
        print("  临时库已删除:", after is None)
        print("  文件已回到:", await _kb_name(db, user_id, file_id))

        print("\n结论:", "PASS" if ok and after is None else "FAIL")


async def _kb_name(db, user_id, file_id) -> str | None:
    row = await db.execute(
        text(
            "SELECT kb.name FROM chat_files cf "
            "LEFT JOIN knowledge_bases kb ON kb.id = cf.knowledge_base_id "
            "WHERE cf.id = CAST(:fid AS uuid)"
        ),
        {"fid": str(file_id)},
    )
    return row.scalar_one_or_none()


if __name__ == "__main__":
    asyncio.run(main())
