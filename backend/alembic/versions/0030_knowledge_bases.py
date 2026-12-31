"""knowledge bases: per-user document collections + per-conversation scope

Revision ID: 0030
Revises: 0029

Before this, "knowledge base" was only a name in the UI: retrieval filtered on
``chat_files.user_id`` alone, so every conversation searched every file the user
ever uploaded, and the KB picker had nothing to point at. This adds the missing
container (``knowledge_bases``), the link from files to it, and the
per-conversation selection. Existing files are backfilled into a default base
created for each user who already has files, so nothing becomes unreachable.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_bases",
        sa.Column("id", PG_UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            PG_UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_knowledge_bases_user_id", "knowledge_bases", ["user_id"])

    op.add_column("chat_files", sa.Column("knowledge_base_id", PG_UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "fk_chat_files_knowledge_base_id",
        "chat_files",
        "knowledge_bases",
        ["knowledge_base_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_chat_files_knowledge_base_id", "chat_files", ["knowledge_base_id"])

    op.add_column("conversations", sa.Column("active_knowledge_base_ids", JSONB(), nullable=True))

    # One default base per user who already uploaded something, then sweep the
    # orphan files into it: without this the KB page opens empty and retrieval
    # (now scoped) would find nothing.
    op.execute(
        """
        INSERT INTO knowledge_bases (id, user_id, name, description, is_default, created_at,
                                     updated_at)
        SELECT gen_random_uuid(), f.user_id, '默认知识库',
               '迁移时自动创建，收纳此前上传的全部文件', true, now(), now()
        FROM (SELECT DISTINCT user_id FROM chat_files WHERE user_id IS NOT NULL) AS f
        """
    )
    op.execute(
        """
        UPDATE chat_files AS cf
        SET knowledge_base_id = kb.id
        FROM knowledge_bases AS kb
        WHERE kb.user_id = cf.user_id
          AND kb.is_default = true
          AND cf.knowledge_base_id IS NULL
        """
    )


def downgrade() -> None:
    op.drop_column("conversations", "active_knowledge_base_ids")
    op.drop_index("ix_chat_files_knowledge_base_id", table_name="chat_files")
    op.drop_constraint("fk_chat_files_knowledge_base_id", "chat_files", type_="foreignkey")
    op.drop_column("chat_files", "knowledge_base_id")
    op.drop_index("ix_knowledge_bases_user_id", table_name="knowledge_bases")
    op.drop_table("knowledge_bases")
