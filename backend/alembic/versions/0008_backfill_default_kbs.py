"""Placeholder in the revision chain — the real work landed in 0030.

Originally meant to give every user a default knowledge base. ``0030_knowledge_bases``
does that with its INSERT into ``knowledge_bases``. This revision is intentionally empty:
no feature flag, no backfill, never ran.

Do not delete this revision: the chain 0006 → 0030 runs through it, so removing it
breaks ``alembic upgrade head`` on databases that are already stamped past it.


Revision ID: 0008_backfill_default_kbs
"""

revision = "0008_backfill_default_kbs"
down_revision = "0007_knowledge_bases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
