"""验收：报文里的知识库范围优先于会话行，并且会写回。

这是 P4 的核心规则——"选完库立刻问"与"切回旧会话再问"必须得到同一个结果。
单元测试能覆盖分支，但覆盖不了"写回真的落库了"，所以这里连真库跑：

  1. 取该用户最近一个会话，记下它原来的范围（结束时复原）；
  2. 准备两个库：默认库（A）与临时库（优先级验证，B）；
  3. 会话行置为 [A]，然后用报文带 [B] 调 ``_bind_active_kb_ids(persist=True)``；
     期望：本轮上下文是 [B]，且库里那一行也变成 [B]；
  4. 再调一次不带报文的（模拟第二句），期望拿到的仍是 [B]；
  5. 复原会话行、删掉临时库。

跑法：

    docker compose -f docker-compose.dev.yml exec -T app \\
        python /app/app/eval_kit/verify_kb_priority.py

全程不改动已有文件与库，失败也会在 finally 里复原。
"""

from __future__ import annotations

import asyncio
import sys
from uuid import UUID

from sqlalchemy import text

from app.db.session import get_db_context
from app.services.agent_session import AgentSession

TEMP_KB_NAME = "优先级验证"


async def _conversation(db):
    row = await db.execute(
        text(
            "SELECT id, user_id, active_knowledge_base_ids "
            "FROM conversations ORDER BY created_at DESC LIMIT 1"
        )
    )
    return row.first()


async def main() -> int:
    async with get_db_context() as db:
        conv = await _conversation(db)
        if conv is None:
            print("SKIP: 库里没有会话，先在界面里发一条消息")
            return 0
        conv_id, user_id, original_scope = conv
        if user_id is None:
            print("SKIP: 最近会话没有 user_id")
            return 0

        await db.execute(
            text(
                "INSERT INTO knowledge_bases (id, user_id, name, is_default) "
                "VALUES (gen_random_uuid(), :u, :n, false)"
            ),
            {"u": user_id, "n": TEMP_KB_NAME},
        )
        await db.commit()

    try:
        async with get_db_context() as db:
            rows = (
                await db.execute(
                    text(
                        "SELECT id, name, is_default FROM knowledge_bases "
                        "WHERE user_id = :u ORDER BY is_default DESC, name"
                    ),
                    {"u": user_id},
                )
            ).all()
        default_kb = next((r for r in rows if r[2]), None)
        temp_kb = next((r for r in rows if r[1] == TEMP_KB_NAME), None)
        if default_kb is None or temp_kb is None:
            print(f"FAIL: 需要至少两个库，实得 {[r[1] for r in rows]}")
            return 1

        print("=== 准备 ===")
        print(f"  会话      {conv_id}")
        print(f"  A（默认）  {default_kb[0]}")
        print(f"  B（临时）  {temp_kb[0]}")

        async with get_db_context() as db:
            await db.execute(
                text("UPDATE conversations SET active_knowledge_base_ids = :v WHERE id = :i"),
                {"v": f'["{default_kb[0]}"]', "i": conv_id},
            )
            await db.commit()
        print("=== 会话行已置为 [A] ===")

        session = object.__new__(AgentSession)
        session.context = {}
        session.current_conversation_id = str(conv_id)
        await session._bind_active_kb_ids(override=[str(temp_kb[0])], persist=True)
        got = session.context.get("active_kb_ids")

        async with get_db_context() as db:
            stored = (
                await db.execute(
                    text("SELECT active_knowledge_base_ids FROM conversations WHERE id = :i"),
                    {"i": conv_id},
                )
            ).scalar_one()

        print("=== 报文带 [B]，persist=True ===")
        print(f"  本轮上下文: {got}")
        print(f"  会话行现在: {stored}")

        session2 = object.__new__(AgentSession)
        session2.context = {}
        session2.current_conversation_id = str(conv_id)
        await session2._bind_active_kb_ids()
        print("=== 第二句不带报文 ===")
        print(f"  本轮上下文: {session2.context.get('active_kb_ids')}")

        ok = (
            got == [str(temp_kb[0])]
            and stored is not None
            and [str(x) for x in stored] == [str(temp_kb[0])]
            and session2.context.get("active_kb_ids") == [str(temp_kb[0])]
        )
        print("结论:", "PASS" if ok else "FAIL")
        return 0 if ok else 1
    finally:
        async with get_db_context() as db:
            await db.execute(
                text("UPDATE conversations SET active_knowledge_base_ids = :v WHERE id = :i"),
                {"v": original_scope, "i": conv_id},
            )
            await db.execute(
                text("DELETE FROM knowledge_bases WHERE user_id = :u AND name = :n"),
                {"u": user_id, "n": TEMP_KB_NAME},
            )
            await db.commit()
        print("=== 复原 ===")
        print("  会话行已还原、临时库已删除")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
