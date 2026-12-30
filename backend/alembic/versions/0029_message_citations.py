"""messages: add citations column for the click-through map

Revision ID: 0029
Revises: 0028_document_chunks

Persists the guard's citation map (``[{"index", "filename", "content"}]``) on
the assistant message so a reloaded conversation can still expand ``[n]``.
Before this, the map only lived in the live WebSocket turn.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0029"
down_revision = "0028_document_chunks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("citations", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "citations")
