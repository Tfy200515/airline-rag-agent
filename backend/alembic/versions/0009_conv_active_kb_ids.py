"""Placeholder in the revision chain — the real work landed in 0030.

Originally meant to add ``conversations.active_knowledge_base_ids``. ``0030_knowledge_bases``
adds that column. This revision is intentionally empty: no feature flag, never ran.

Do not delete this revision: the chain 0006 → 0030 runs through it, so removing it
breaks ``alembic upgrade head`` on databases that are already stamped past it.


Revision ID: 0009_conv_active_kb_ids
"""

revision = "0009_conv_active_kb_ids"
down_revision = "0008_backfill_default_kbs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
