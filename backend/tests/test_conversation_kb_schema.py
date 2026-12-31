"""Guard: a conversation's retrieval scope must exist on *both* schemas.

This is a regression test born from a real defect: the ORM column and the
migration were added, `services/conversation.py` even had the conversion logic,
but neither `ConversationUpdate` nor `ConversationRead` declared the field. So
`PATCH /conversations/{id}` silently dropped it (the UPDATE only touched
`updated_at`) and the list endpoint never echoed it, which made the frontend's
picker unable to re-hydrate.

Asserting on `model_fields` is deliberately shallow: it catches "somebody deleted
the field again" in one line, which is exactly the failure mode observed.
"""

from __future__ import annotations

from app.schemas.conversation import ConversationRead, ConversationUpdate


def test_update_declares_scope() -> None:
    assert "active_knowledge_base_ids" in ConversationUpdate.model_fields


def test_read_declares_scope() -> None:
    assert "active_knowledge_base_ids" in ConversationRead.model_fields


def test_update_keeps_empty_list_distinct_from_omitted() -> None:
    """An empty list clears the scope; omitting the field must not touch it."""
    cleared = ConversationUpdate(active_knowledge_base_ids=[]).model_dump(exclude_unset=True)
    assert cleared == {"active_knowledge_base_ids": []}

    untouched = ConversationUpdate(title="hi").model_dump(exclude_unset=True)
    assert "active_knowledge_base_ids" not in untouched
