"""create document_chunks with pgvector embeddings for RAG

Revision ID: 0028_document_chunks
Revises: 0027_user_magic_link_epoch
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

from app.core.config import settings

revision = "0028_document_chunks"
down_revision = "0027_user_magic_link_epoch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "document_chunks",
        sa.Column("id", sa.dialects.postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "file_id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_files.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(settings.EMBEDDING_DIM), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_document_chunks_file_id",
        "document_chunks",
        ["file_id"],
    )
    op.create_index(
        "document_chunks_embedding_hnsw",
        "document_chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    op.drop_index("document_chunks_embedding_hnsw", table_name="document_chunks")
    op.drop_index("ix_document_chunks_file_id", table_name="document_chunks")
    op.drop_table("document_chunks")
