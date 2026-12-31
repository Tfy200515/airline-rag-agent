"""给界面验收准备一组可判定的状态。

做什么：建一个「机队手册」库，把 flight_mu5121.txt 从默认库移进去，**保持不动**，
让你在 /rag 与聊天页里看到"默认库 11 个文件 / 机队手册 1 个文件"。

为什么用脚本而不是让你点：当前页面只有"上传到本库"和删除，没有"把已有文件移到
另一个库"的入口；如果直接上传同名文件，两个库里各有一份同名的 flight_mu5121.txt，
检索结果无法用文件名区分是哪个库命中的，对照就失效了。

跑法：

    docker compose -f docker-compose.dev.yml exec -T app \\
        python /app/app/eval_kit/prep_kb_demo.py

复原（把文件移回默认库、删掉机队手册）：

    docker compose -f docker-compose.dev.yml exec -T app \\
        python /app/app/eval_kit/prep_kb_demo.py --restore
"""

from __future__ import annotations

import asyncio
import sys

from sqlalchemy import text

from app.db.session import get_db_context

KB_NAME = "机队手册"
FILE_NAME = "flight_mu5121.txt"


async def main(restore: bool) -> int:
    async with get_db_context() as db:
        row = (
            await db.execute(
                text(
                    "SELECT user_id FROM chat_files "
                    "WHERE filename = :f AND user_id IS NOT NULL LIMIT 1"
                ),
                {"f": FILE_NAME},
            )
        ).first()
        if row is None:
            print(f"FAIL: 找不到文件 {FILE_NAME}")
            return 1
        user_id = row[0]

        default_kb = (
            await db.execute(
                text(
                    "SELECT id FROM knowledge_bases "
                    "WHERE user_id = :u AND is_default = true ORDER BY created_at LIMIT 1"
                ),
                {"u": user_id},
            )
        ).scalar_one_or_none()
        if default_kb is None:
            print("FAIL: 没有默认知识库")
            return 1

        if restore:
            await db.execute(
                text(
                    "UPDATE chat_files SET knowledge_base_id = :kb "
                    "WHERE user_id = :u AND filename = :f"
                ),
                {"kb": default_kb, "u": user_id, "f": FILE_NAME},
            )
            await db.execute(
                text(
                    "DELETE FROM knowledge_bases WHERE user_id = :u AND name = :n AND is_default = false"
                ),
                {"u": user_id, "n": KB_NAME},
            )
            await db.commit()
            print(f"=== 复原 === {FILE_NAME} 已回到默认库，{KB_NAME} 已删除")
            return 0

        demo_kb = (
            await db.execute(
                text(
                    "SELECT id FROM knowledge_bases "
                    "WHERE user_id = :u AND name = :n AND is_default = false LIMIT 1"
                ),
                {"u": user_id, "n": KB_NAME},
            )
        ).scalar_one_or_none()
        if demo_kb is None:
            demo_kb = (
                await db.execute(
                    text(
                        "INSERT INTO knowledge_bases (id, user_id, name, description, is_default) "
                        "VALUES (gen_random_uuid(), :u, :n, 'MU5121 相关手册', false) RETURNING id"
                    ),
                    {"u": user_id, "n": KB_NAME},
                )
            ).scalar_one()

        await db.execute(
            text(
                "UPDATE chat_files SET knowledge_base_id = :kb WHERE user_id = :u AND filename = :f"
            ),
            {"kb": demo_kb, "u": user_id, "f": FILE_NAME},
        )
        await db.commit()

        rows = (
            await db.execute(
                text(
                    "SELECT kb.name, kb.is_default, count(cf.id) "
                    "FROM knowledge_bases kb "
                    "LEFT JOIN chat_files cf ON cf.knowledge_base_id = kb.id "
                    "WHERE kb.user_id = :u GROUP BY kb.id, kb.name, kb.is_default "
                    "ORDER BY kb.is_default DESC, kb.name"
                ),
                {"u": user_id},
            )
        ).all()

    print("=== 当前知识库 ===")
    for name, is_default, cnt in rows:
        print(f"  {name:<8} default={is_default}  files={cnt}")
    print(f"=== 就绪 === {FILE_NAME} 只在「{KB_NAME}」里；默认库现在 {len(rows) and ''}少了它")
    print("下一步：/rag 里应看到默认库 11 个、机队手册 1 个；再去聊天页勾选机队手册提问")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main("--restore" in sys.argv)))
