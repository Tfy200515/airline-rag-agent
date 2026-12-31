"""Knowledge base schemas: create/update payloads and read models."""

from uuid import UUID

from pydantic import Field

from app.schemas.base import BaseSchema, TimestampSchema


class KnowledgeBaseCreate(BaseSchema):
    """Payload for creating a knowledge base."""

    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)


class KnowledgeBaseUpdate(BaseSchema):
    """Payload for renaming or re-describing a knowledge base."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)


class KnowledgeBaseRead(TimestampSchema):
    """A knowledge base plus how much sits inside it."""

    id: UUID
    name: str
    description: str | None = None
    is_default: bool = False
    file_count: int = 0
    chunk_count: int = 0


class KnowledgeBaseFileRead(BaseSchema):
    """One file inside a knowledge base."""

    id: UUID
    filename: str
    mime_type: str
    size: int
    chunk_count: int = 0
    created_at: str | None = None


class KnowledgeBaseMoveFiles(BaseSchema):
    """Payload for moving existing files into a knowledge base."""

    file_ids: list[UUID] = Field(min_length=1)
