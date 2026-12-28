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
