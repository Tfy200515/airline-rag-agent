"""knowledge_bases.updated_at: allow NULL, like every other table

Revision ID: 0031
Revises: 0030

``TimestampMixin.updated_at`` is ``nullable=True`` with ``onupdate=func.now()`` and no
Python-side default, so the ORM sends an explicit NULL on insert. 0030 declared the
column NOT NULL, which made every insert fail with

    null value in column "updated_at" of relation "knowledge_bases"

No unit test caught it because those run on an AsyncMock session; only a real INSERT
does. Align the column with the mixin and with the rest of the schema.
"""

import sqlalchemy as sa

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "knowledge_bases",
        "updated_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "knowledge_bases",
        "updated_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=False,
    )
