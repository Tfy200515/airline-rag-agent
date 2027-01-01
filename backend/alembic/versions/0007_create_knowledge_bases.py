"""Placeholder in the revision chain — the real work landed in 0030.

Originally meant to create the ``knowledge_bases`` table. The feature shipped later,
in ``0030_knowledge_bases``, which creates the table and its indexes. This revision is
intentionally empty: there is no feature flag behind it, it has never run any DDL.

Do not delete this revision: the chain 0006 → 0030 runs through it, so removing it
breaks ``alembic upgrade head`` on databases that are already stamped past it.


Revision ID: 0007_knowledge_bases
"""

revision = "0007_knowledge_bases"
down_revision = "0006_backfill_conv_org"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
