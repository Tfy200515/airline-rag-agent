"""Per-request context for agent tools."""

from contextvars import ContextVar
from uuid import UUID

current_user_id: ContextVar[UUID | None] = ContextVar("current_user_id", default=None)


def set_current_user_id(user_id: UUID):
    """Bind the acting user to the current async context. Returns a reset token."""
    return current_user_id.set(user_id)


def reset_current_user_id(token) -> None:
    """Restore the previous value using the token from set_current_user_id."""
    current_user_id.reset(token)


def get_current_user_id() -> UUID | None:
    """Read the acting user bound to the current async context."""
    return current_user_id.get()


current_active_kb_ids: ContextVar[list[UUID] | None] = ContextVar(
    "current_active_kb_ids", default=None
)


def set_current_active_kb_ids(kb_ids: list[UUID] | None):
    """Bind the knowledge-base scope of the current turn. Returns a reset token."""
    return current_active_kb_ids.set(kb_ids)


def reset_current_active_kb_ids(token) -> None:
    """Restore the previous scope using the token from set_current_active_kb_ids."""
    current_active_kb_ids.reset(token)


def get_current_active_kb_ids() -> list[UUID] | None:
    """Read the knowledge-base scope of the current turn.

    ``None`` means "no restriction": every file the user owns is searchable.
    """
    return current_active_kb_ids.get()
