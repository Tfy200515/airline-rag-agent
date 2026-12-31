"""Knowledge base repository: CRUD plus per-base file and chunk counts."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.chat_file import ChatFile
from app.db.models.document_chunk import DocumentChunk
from app.db.models.knowledge_base import KnowledgeBase

_COUNTS_SQL = text(
    """
    SELECT kb.id::text AS id,
           COUNT(DISTINCT cf.id) AS file_count,
           COUNT(DISTINCT dc.id) AS chunk_count
    FROM knowledge_bases kb
    LEFT JOIN chat_files cf ON cf.knowledge_base_id = kb.id
    LEFT JOIN document_chunks dc ON dc.file_id = cf.id
    WHERE kb.user_id = CAST(:user_id AS uuid)
    GROUP BY kb.id
    """
)

_FILES_SQL = text(
    """
    SELECT cf.id::text AS id,
           cf.filename AS filename,
           cf.mime_type AS mime_type,
           cf.size AS size,
           cf.created_at AS created_at,
           COUNT(dc.id) AS chunk_count
    FROM chat_files cf
    LEFT JOIN document_chunks dc ON dc.file_id = cf.id
    WHERE cf.knowledge_base_id = CAST(:kb_id AS uuid)
      AND cf.user_id = CAST(:user_id AS uuid)
    GROUP BY cf.id, cf.filename, cf.mime_type, cf.size, cf.created_at
    ORDER BY cf.created_at DESC
    """
)


async def list_by_user(db: AsyncSession, *, user_id: UUID) -> list[KnowledgeBase]:
    """Every knowledge base owned by one user, default first."""
    stmt = (
        select(KnowledgeBase)
        .where(KnowledgeBase.user_id == user_id)
        .order_by(KnowledgeBase.is_default.desc(), KnowledgeBase.created_at.asc())
    )
    return list((await db.execute(stmt)).scalars().all())


async def get_by_id(db: AsyncSession, *, user_id: UUID, kb_id: UUID) -> KnowledgeBase | None:
    """One knowledge base, only if it belongs to this user."""
    stmt = select(KnowledgeBase).where(KnowledgeBase.id == kb_id, KnowledgeBase.user_id == user_id)
    return (await db.execute(stmt)).scalar_one_or_none()


async def get_by_name(db: AsyncSession, *, user_id: UUID, name: str) -> KnowledgeBase | None:
    """Exact-name lookup, used to reject duplicates instead of creating twins."""
    stmt = select(KnowledgeBase).where(KnowledgeBase.user_id == user_id, KnowledgeBase.name == name)
    return (await db.execute(stmt)).scalar_one_or_none()


async def get_default(db: AsyncSession, *, user_id: UUID) -> KnowledgeBase | None:
    """The base that collects files uploaded without an explicit target."""
    stmt = select(KnowledgeBase).where(
        KnowledgeBase.user_id == user_id, KnowledgeBase.is_default.is_(True)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def create(
    db: AsyncSession,
    *,
    user_id: UUID,
    name: str,
    description: str | None = None,
    is_default: bool = False,
) -> KnowledgeBase:
    """Insert a knowledge base."""
    kb = KnowledgeBase(user_id=user_id, name=name, description=description, is_default=is_default)
    db.add(kb)
    await db.commit()
    await db.refresh(kb)
    return kb


async def update_fields(
    db: AsyncSession, *, kb: KnowledgeBase, name: str | None, description: str | None
) -> KnowledgeBase:
    """Apply a partial rename/re-describe."""
    if name is not None:
        kb.name = name
    if description is not None:
        kb.description = description
    await db.commit()
    await db.refresh(kb)
    return kb


async def delete(db: AsyncSession, *, kb: KnowledgeBase) -> None:
    """Remove a base. Its files survive: the FK is ON DELETE SET NULL."""
    await db.delete(kb)
    await db.commit()


async def counts_by_user(db: AsyncSession, *, user_id: UUID) -> dict[str, dict[str, int]]:
    """file_count / chunk_count keyed by knowledge-base id."""
    rows = (await db.execute(_COUNTS_SQL, {"user_id": str(user_id)})).all()
    return {
        row.id: {"file_count": int(row.file_count), "chunk_count": int(row.chunk_count)}
        for row in rows
    }


async def files_in(db: AsyncSession, *, user_id: UUID, kb_id: UUID) -> list[dict[str, object]]:
    """Files sitting inside one base, newest first, with their chunk counts."""
    rows = (await db.execute(_FILES_SQL, {"kb_id": str(kb_id), "user_id": str(user_id)})).all()
    return [
        {
            "id": row.id,
            "filename": row.filename,
            "mime_type": row.mime_type,
            "size": int(row.size),
            "chunk_count": int(row.chunk_count),
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]


async def move_files(db: AsyncSession, *, user_id: UUID, kb_id: UUID, file_ids: list[UUID]) -> int:
    """Re-point the caller's own files at a base. Returns how many moved."""
    stmt = (
        update(ChatFile)
        .where(ChatFile.id.in_(file_ids), ChatFile.user_id == user_id)
        .values(knowledge_base_id=kb_id)
    )
    result = await db.execute(stmt)
    await db.commit()
    return int(result.rowcount or 0)


async def count_chunks_of_base(db: AsyncSession, *, user_id: UUID, kb_id: UUID) -> int:
    """Chunks reachable inside one base, used by tests and by the caveat path."""
    stmt = (
        select(func.count(DocumentChunk.id))
        .join(ChatFile, ChatFile.id == DocumentChunk.file_id)
        .where(ChatFile.user_id == user_id, ChatFile.knowledge_base_id == kb_id)
    )
    return int((await db.execute(stmt)).scalar() or 0)
