"""Tests for scoping retrieval to the knowledge bases a conversation selected."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.agents.context import (
    get_current_active_kb_ids,
    reset_current_active_kb_ids,
    reset_current_user_id,
    set_current_active_kb_ids,
    set_current_user_id,
)
from app.agents.langgraph_assistant import _context_active_kb_ids
from app.agents.tools import search_documents as tool_mod
from app.repositories import document_chunk as chunk_repo

pytestmark = pytest.mark.anyio


def test_context_scope_roundtrip() -> None:
    kb_id = uuid4()
    token = set_current_active_kb_ids([kb_id])
    try:
        assert get_current_active_kb_ids() == [kb_id]
    finally:
        reset_current_active_kb_ids(token)
    assert get_current_active_kb_ids() is None


def test_parse_scope_drops_unparsable_ids() -> None:
    good = uuid4()
    assert _context_active_kb_ids({"active_kb_ids": [str(good), "not-a-uuid"]}) == [good]


def test_parse_scope_treats_missing_and_empty_as_unrestricted() -> None:
    assert _context_active_kb_ids({}) is None
    assert _context_active_kb_ids({"active_kb_ids": []}) is None


class _FakeDbContext:
    """Stand-in for ``get_db_context`` so the tool never touches a real DB."""

    async def __aenter__(self):
        return AsyncMock()

    async def __aexit__(self, *exc_info):
        return False


async def test_search_tool_passes_scope_to_repo(monkeypatch) -> None:
    kb_id = uuid4()
    monkeypatch.setattr(tool_mod, "get_db_context", lambda: _FakeDbContext())
    monkeypatch.setattr(
        tool_mod.embedding_service, "embed_query", AsyncMock(return_value=[0.1, 0.2])
    )
    fake_search = AsyncMock(return_value=[])
    monkeypatch.setattr(tool_mod.chunk_repo, "search_similar", fake_search)

    # The tool refuses to run without an acting user, so both vars are bound:
    # user context is the precondition, KB scope is the thing under test.
    user_token = set_current_user_id(uuid4())
    kb_token = set_current_active_kb_ids([kb_id])
    try:
        await tool_mod.search_documents.ainvoke({"query": "行李能带多少"})
    finally:
        reset_current_active_kb_ids(kb_token)
        reset_current_user_id(user_token)

    assert fake_search.await_args.kwargs["kb_ids"] == [kb_id]


async def test_search_tool_sends_no_scope_when_unset(monkeypatch) -> None:
    monkeypatch.setattr(tool_mod, "get_db_context", lambda: _FakeDbContext())
    monkeypatch.setattr(
        tool_mod.embedding_service, "embed_query", AsyncMock(return_value=[0.1, 0.2])
    )
    fake_search = AsyncMock(return_value=[])
    monkeypatch.setattr(tool_mod.chunk_repo, "search_similar", fake_search)

    user_token = set_current_user_id(uuid4())
    try:
        await tool_mod.search_documents.ainvoke({"query": "行李能带多少"})
    finally:
        reset_current_user_id(user_token)

    assert fake_search.await_args.kwargs["kb_ids"] is None


async def test_search_similar_adds_kb_clause() -> None:
    db = AsyncMock()
    outcome = MagicMock()
    outcome.all.return_value = []
    db.execute = AsyncMock(return_value=outcome)

    await chunk_repo.search_similar(
        db,
        query_embedding=[0.1, 0.2],
        user_id=uuid4(),
        kb_ids=[uuid4(), uuid4()],
    )

    sql = str(db.execute.await_args.args[0])
    assert "cf.knowledge_base_id IN" in sql
    assert "CAST(:kb_0 AS uuid)" in sql
    assert "CAST(:kb_1 AS uuid)" in sql


async def test_search_similar_leaves_sql_untouched_without_scope() -> None:
    db = AsyncMock()
    outcome = MagicMock()
    outcome.all.return_value = []
    db.execute = AsyncMock(return_value=outcome)

    await chunk_repo.search_similar(db, query_embedding=[0.1, 0.2], user_id=uuid4())

    sql = str(db.execute.await_args.args[0])
    assert "knowledge_base_id" not in sql
    assert "WHERE cf.user_id = CAST(:user_id AS uuid)\n" in sql


def test_valid_kb_ids_drops_malformed() -> None:
    """Bad ids are dropped, not passed down to CAST(... AS uuid)."""
    from app.services.agent_session import AgentSession

    good = uuid4()
    raw = [str(good), "not-a-uuid", None, 123]
    assert AgentSession._valid_kb_ids(raw) == [str(good)]
    assert AgentSession._valid_kb_ids(None) == []
    assert AgentSession._valid_kb_ids("not-a-list") == []


async def test_first_turn_uses_frame_scope_without_db(monkeypatch) -> None:
    """The very first turn of a new conversation takes the client's choice.

    It must not depend on the conversation row: at that moment the row was just
    created and holds no scope, which is why retrieval used to ignore the picker
    entirely on turn one.
    """
    from app.services.agent_session import AgentSession

    session = object.__new__(AgentSession)
    session.context = {}
    session.current_conversation_id = None

    def _boom(*args, **kwargs):
        raise AssertionError("must not open a DB session when the frame carries a scope")

    monkeypatch.setattr("app.services.agent_session.get_db_context", _boom)

    kb_id = uuid4()
    await session._bind_active_kb_ids(override=[str(kb_id)], persist=False)

    assert session.context["active_kb_ids"] == [str(kb_id)]


async def test_unusable_override_falls_back_to_row(monkeypatch) -> None:
    """A frame with only junk ids is the same as sending nothing: read the row."""
    from app.services.agent_session import AgentSession

    session = object.__new__(AgentSession)
    session.context = {}
    session.current_conversation_id = None
    await session._bind_active_kb_ids(override=["junk"], persist=False)
    assert "active_kb_ids" not in session.context
