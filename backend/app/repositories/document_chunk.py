"""Document chunk repository: write and vector similarity search."""

from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.chat_file import ChatFile
from app.db.models.document_chunk import DocumentChunk


async def create_many(
    db: AsyncSession,
    *,
    file_id: UUID,
    chunks: list[dict[str, object]],
) -> None:
    """Bulk-insert chunks with embeddings.

    ``chunks`` items: {"content": str, "embedding": list[float]}.
    """
    for index, item in enumerate(chunks):
        db.add(
            DocumentChunk(
                file_id=file_id,
                chunk_index=index,
                content=str(item["content"]),
                embedding=item["embedding"],
            )
        )
    await db.flush()


async def count_by_user_files(db: AsyncSession, user_id: UUID) -> dict[UUID, int]:
    """Map ``file_id`` -> chunk count for every file the user owns."""
    rows = await db.execute(
        select(DocumentChunk.file_id, func.count(DocumentChunk.id))
        .join(ChatFile, ChatFile.id == DocumentChunk.file_id)
        .where(ChatFile.user_id == user_id)
        .group_by(DocumentChunk.file_id)
    )
    return {file_id: int(count) for file_id, count in rows.all()}


async def search_similar(
    db: AsyncSession,
    *,
    query_embedding: list[float],
    user_id: UUID,
    top_k: int = 5,
    kb_ids: list[UUID] | None = None,
) -> list[dict[str, object]]:
    """Return top-k chunks ordered by cosine distance, scoped to one user.

    Uses pgvector cosine operator ``<->`` (smaller = more similar).
    Only chunks whose owning ``chat_files.user_id`` matches are returned.
    """
    vector_str = "[" + ",".join(str(x) for x in query_embedding) + "]"

    # One placeholder per scope id, indexed rather than interpolated: the values
    # never reach the SQL string, only the bind dict does. Without a scope the
    # clause disappears and the query is byte-for-byte what it used to be.
    kb_filter = ""
    kb_params: dict[str, object] = {}
    if kb_ids:
        placeholders = ", ".join(f"CAST(:kb_{i} AS uuid)" for i in range(len(kb_ids)))
        kb_filter = f" AND cf.knowledge_base_id IN ({placeholders})"
        kb_params = {f"kb_{i}": str(kb_id) for i, kb_id in enumerate(kb_ids)}

    sql = f"""
            SELECT dc.content, cf.filename,
                   dc.embedding <-> CAST(:embedding AS vector) AS distance
            FROM document_chunks dc
            JOIN chat_files cf ON cf.id = dc.file_id
            WHERE cf.user_id = CAST(:user_id AS uuid){kb_filter}
            ORDER BY dc.embedding <-> CAST(:embedding AS vector)
            LIMIT :top_k
            """

    rows = await db.execute(
        text(sql).bindparams(
            embedding=vector_str,
            user_id=str(user_id),
            top_k=top_k,
            **kb_params,
        )
    )
    return [
        {"content": row.content, "filename": row.filename, "distance": float(row.distance)}
        for row in rows.all()
    ]
