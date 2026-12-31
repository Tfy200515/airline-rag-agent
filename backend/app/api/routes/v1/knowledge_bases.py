"""Knowledge base routes: list, create, rename, delete, and inspect the contents."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import DBSession, get_current_user
from app.db.models.user import User
from app.schemas.knowledge_base import (
    KnowledgeBaseCreate,
    KnowledgeBaseFileRead,
    KnowledgeBaseMoveFiles,
    KnowledgeBaseRead,
    KnowledgeBaseUpdate,
)
from app.services.knowledge_base import KnowledgeBaseService

router = APIRouter()


def get_knowledge_base_service(db: DBSession) -> KnowledgeBaseService:
    """Per-request service bound to the request's DB session."""
    return KnowledgeBaseService(db)


KBSvc = Annotated[KnowledgeBaseService, Depends(get_knowledge_base_service)]
CurrentUser = Annotated[User, Depends(get_current_user)]


@router.get("", response_model=list[KnowledgeBaseRead])
async def list_knowledge_bases(service: KBSvc, user: CurrentUser) -> list[KnowledgeBaseRead]:
    """Every base the caller owns, default one first."""
    return await service.list(user.id)


@router.post("", response_model=KnowledgeBaseRead, status_code=status.HTTP_201_CREATED)
async def create_knowledge_base(
    payload: KnowledgeBaseCreate, service: KBSvc, user: CurrentUser
) -> KnowledgeBaseRead:
    """Create a base. Names are unique per user."""
    kb, created = await service.create(user.id, payload)
    if not created:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Knowledge base named {payload.name!r} already exists",
        )
    return kb


@router.patch("/{kb_id}", response_model=KnowledgeBaseRead)
async def update_knowledge_base(
    kb_id: UUID, payload: KnowledgeBaseUpdate, service: KBSvc, user: CurrentUser
) -> KnowledgeBaseRead:
    """Rename or re-describe a base."""
    kb = await service.update(user.id, kb_id, payload)
    if kb is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Knowledge base not found, or the new name is already taken",
        )
    return kb


@router.delete("/{kb_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_knowledge_base(kb_id: UUID, service: KBSvc, user: CurrentUser) -> None:
    """Delete a base. Its files stay in the account; the default base is protected."""
    if not await service.delete(user.id, kb_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Knowledge base not found, or it is the default one",
        )


@router.get("/{kb_id}/files", response_model=list[KnowledgeBaseFileRead])
async def list_knowledge_base_files(
    kb_id: UUID, service: KBSvc, user: CurrentUser
) -> list[KnowledgeBaseFileRead]:
    """Files inside one base, newest first."""
    files = await service.files(user.id, kb_id)
    if files is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Knowledge base not found"
        )
    return [KnowledgeBaseFileRead(**row) for row in files]


@router.post("/{kb_id}/files", response_model=dict)
async def move_files_into_knowledge_base(
    kb_id: UUID, payload: KnowledgeBaseMoveFiles, service: KBSvc, user: CurrentUser
) -> dict[str, int]:
    """Re-point the caller's own files into this base; unknown ids are skipped."""
    moved = await service.move_files(user.id, kb_id, payload.file_ids)
    if moved is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Knowledge base not found"
        )
    return {"moved": moved}
