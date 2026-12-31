"""Knowledge base service: create/rename/delete, and the default-base guarantee."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.knowledge_base import KnowledgeBase
from app.repositories import knowledge_base as kb_repo
from app.schemas.knowledge_base import KnowledgeBaseCreate, KnowledgeBaseRead, KnowledgeBaseUpdate

DEFAULT_KB_NAME = "默认知识库"
DEFAULT_KB_DESCRIPTION = "未指定知识库时上传的文件都会收进这里"


def _to_read(kb: KnowledgeBase, counts: dict[str, int] | None) -> KnowledgeBaseRead:
    payload = counts or {}
    return KnowledgeBaseRead(
        id=kb.id,
        name=kb.name,
        description=kb.description,
        is_default=kb.is_default,
        file_count=payload.get("file_count", 0),
        chunk_count=payload.get("chunk_count", 0),
        created_at=kb.created_at,
        updated_at=kb.updated_at,
    )


class KnowledgeBaseService:
    """All reads and writes are scoped to the acting user; no cross-user access path."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def list(self, user_id: UUID) -> list[KnowledgeBaseRead]:
        bases = await kb_repo.list_by_user(self.db, user_id=user_id)
        counts = await kb_repo.counts_by_user(self.db, user_id=user_id)
        return [_to_read(kb, counts.get(str(kb.id))) for kb in bases]

    async def create(
        self, user_id: UUID, payload: KnowledgeBaseCreate
    ) -> tuple[KnowledgeBaseRead, bool]:
        """Returns (base, created). ``created=False`` means the name is taken."""
        name = payload.name.strip()
        existing = await kb_repo.get_by_name(self.db, user_id=user_id, name=name)
        if existing is not None:
            return _to_read(existing, None), False
        kb = await kb_repo.create(
            self.db, user_id=user_id, name=name, description=payload.description
        )
        return _to_read(kb, None), True

    async def update(
        self, user_id: UUID, kb_id: UUID, payload: KnowledgeBaseUpdate
    ) -> KnowledgeBaseRead | None:
        """``None`` means the base does not exist or is not the caller's."""
        kb = await kb_repo.get_by_id(self.db, user_id=user_id, kb_id=kb_id)
        if kb is None:
            return None
        name = payload.name.strip() if payload.name is not None else None
        if name is not None and name != kb.name:
            twin = await kb_repo.get_by_name(self.db, user_id=user_id, name=name)
            if twin is not None:
                return None
        kb = await kb_repo.update_fields(self.db, kb=kb, name=name, description=payload.description)
        counts = await kb_repo.counts_by_user(self.db, user_id=user_id)
        return _to_read(kb, counts.get(str(kb.id)))

    async def delete(self, user_id: UUID, kb_id: UUID) -> bool:
        """The default base is not deletable: files would lose their home.

        Deleting any other base moves its files back to the default one first, so a
        stray file never ends up in no collection at all (searchable but invisible).
        """
        kb = await kb_repo.get_by_id(self.db, user_id=user_id, kb_id=kb_id)
        if kb is None or kb.is_default:
            return False
        default = await kb_repo.get_default(self.db, user_id=user_id)
        if default is not None:
            files = await kb_repo.files_in(self.db, user_id=user_id, kb_id=kb_id)
            if files:
                await kb_repo.move_files(
                    self.db,
                    user_id=user_id,
                    kb_id=default.id,
                    file_ids=[UUID(str(row["id"])) for row in files],
                )
        await kb_repo.delete(self.db, kb=kb)
        return True

    async def files(self, user_id: UUID, kb_id: UUID) -> list[dict[str, object]] | None:
        """``None`` means the base is not the caller's."""
        kb = await kb_repo.get_by_id(self.db, user_id=user_id, kb_id=kb_id)
        if kb is None:
            return None
        return await kb_repo.files_in(self.db, user_id=user_id, kb_id=kb_id)

    async def move_files(self, user_id: UUID, kb_id: UUID, file_ids: list[UUID]) -> int | None:
        """``None`` means the base is not the caller's; otherwise files moved."""
        kb = await kb_repo.get_by_id(self.db, user_id=user_id, kb_id=kb_id)
        if kb is None:
            return None
        return await kb_repo.move_files(self.db, user_id=user_id, kb_id=kb_id, file_ids=file_ids)

    async def resolve_target(self, user_id: UUID, kb_id: UUID | None) -> KnowledgeBase | None:
        """Which base an upload should land in.

        An explicit ``kb_id`` must be the caller's own base; ``None`` falls back to
        the default base, creating one on first use so a fresh user still works.
        """
        if kb_id is not None:
            return await kb_repo.get_by_id(self.db, user_id=user_id, kb_id=kb_id)
        default = await kb_repo.get_default(self.db, user_id=user_id)
        if default is not None:
            return default
        return await kb_repo.create(
            self.db,
            user_id=user_id,
            name=DEFAULT_KB_NAME,
            description=DEFAULT_KB_DESCRIPTION,
            is_default=True,
        )
