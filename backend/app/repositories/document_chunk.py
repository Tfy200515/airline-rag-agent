"""Document chunk repository: write and vector similarity search."""

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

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


async def search_similar(
    db: AsyncSession,
    *,
    query_embedding: list[float],
    top_k: int = 5,
) -> list[dict[str, object]]:
    """Return top-k chunks ordered by cosine distance.

    Uses pgvector cosine operator ``<->`` (smaller = more similar).
    """
    vector_str = "[" + ",".join(str(x) for x in query_embedding) + "]"

    rows = await db.execute(
        text(
            """
            SELECT dc.content, cf.filename,
                   dc.embedding <-> CAST(:embedding AS vector) AS distance
            FROM document_chunks dc
            LEFT JOIN chat_files cf ON cf.id = dc.file_id
            ORDER BY dc.embedding <-> CAST(:embedding AS vector)
            LIMIT :top_k
            """
        ).bindparams(embedding=vector_str, top_k=top_k)
    )
    return [
        {"content": row.content, "filename": row.filename, "distance": float(row.distance)}
        for row in rows.all()
    ]
