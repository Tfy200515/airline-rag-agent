"""Tests for the knowledge base routes and the service's ownership rules."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.api.deps import get_current_user
from app.api.routes.v1.knowledge_bases import get_knowledge_base_service
from app.core.config import settings
from app.main import app
from app.schemas.knowledge_base import KnowledgeBaseCreate, KnowledgeBaseRead, KnowledgeBaseUpdate
from app.services.knowledge_base import KnowledgeBaseService

pytestmark = pytest.mark.anyio

API = settings.API_V1_STR.rstrip("/") + "/knowledge-bases"


class MockUser:
    """Minimal stand-in for the authenticated user."""

    def __init__(self) -> None:
        self.id = uuid4()
        self.email = "kb@example.com"


def _read(**overrides) -> KnowledgeBaseRead:
    payload = {
        "id": uuid4(),
        "name": "机队手册",
        "description": None,
        "is_default": False,
        "file_count": 2,
        "chunk_count": 7,
        "created_at": datetime.now(UTC),
        "updated_at": datetime.now(UTC),
    }
    payload.update(overrides)
    return KnowledgeBaseRead(**payload)


@pytest.fixture
def mock_user() -> MockUser:
    return MockUser()


@pytest.fixture
def service(client, mock_user):
    """Route the API at a mocked service; the real one is exercised below."""
    svc = AsyncMock(spec=KnowledgeBaseService)
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_knowledge_base_service] = lambda: svc
    yield svc


async def test_list_knowledge_bases(client, service) -> None:
    service.list.return_value = [_read()]
    response = await client.get(API)
    assert response.status_code == 200
    assert response.json()[0]["name"] == "机队手册"
    assert response.json()[0]["chunk_count"] == 7


async def test_create_knowledge_base(client, service) -> None:
    service.create.return_value = (_read(name="新库"), True)
    response = await client.post(API, json={"name": "新库"})
    assert response.status_code == 201
    assert response.json()["name"] == "新库"


async def test_create_duplicate_name_conflicts(client, service) -> None:
    service.create.return_value = (_read(name="重名"), False)
    response = await client.post(API, json={"name": "重名"})
    assert response.status_code == 409


async def test_create_rejects_empty_name(client, service) -> None:
    response = await client.post(API, json={"name": ""})
    assert response.status_code == 422
    service.create.assert_not_awaited()


async def test_update_missing_base_is_404(client, service) -> None:
    service.update.return_value = None
    response = await client.patch(f"{API}/{uuid4()}", json={"name": "改名"})
    assert response.status_code == 404


async def test_update_returns_new_name(client, service) -> None:
    service.update.return_value = _read(name="改名")
    response = await client.patch(f"{API}/{uuid4()}", json={"name": "改名"})
    assert response.status_code == 200
    assert response.json()["name"] == "改名"


async def test_delete_default_base_is_refused(client, service) -> None:
    service.delete.return_value = False
    response = await client.delete(f"{API}/{uuid4()}")
    assert response.status_code == 404


async def test_delete_returns_204(client, service) -> None:
    service.delete.return_value = True
    response = await client.delete(f"{API}/{uuid4()}")
    assert response.status_code == 204


async def test_list_files_of_base(client, service) -> None:
    service.files.return_value = [
        {
            "id": uuid4(),
            "filename": "baggage.txt",
            "mime_type": "text/plain",
            "size": 120,
            "chunk_count": 3,
            "created_at": None,
        }
    ]
    response = await client.get(f"{API}/{uuid4()}/files")
    assert response.status_code == 200
    assert response.json()[0]["filename"] == "baggage.txt"


async def test_list_files_of_foreign_base_is_404(client, service) -> None:
    service.files.return_value = None
    response = await client.get(f"{API}/{uuid4()}/files")
    assert response.status_code == 404


async def test_move_files_reports_count(client, service) -> None:
    service.move_files.return_value = 2
    response = await client.post(f"{API}/{uuid4()}/files", json={"file_ids": [str(uuid4())]})
    assert response.status_code == 200
    assert response.json() == {"moved": 2}


async def test_service_create_returns_existing_on_duplicate(monkeypatch) -> None:
    svc = KnowledgeBaseService(AsyncMock())
    existing = _read(name="机队手册")
    monkeypatch.setattr(
        "app.services.knowledge_base.kb_repo.get_by_name",
        AsyncMock(return_value=existing),
    )
    kb, created = await svc.create(uuid4(), KnowledgeBaseCreate(name="机队手册"))
    assert created is False
    assert kb.name == "机队手册"


async def test_service_update_rejects_taken_name(monkeypatch) -> None:
    svc = KnowledgeBaseService(AsyncMock())
    monkeypatch.setattr(
        "app.services.knowledge_base.kb_repo.get_by_id",
        AsyncMock(return_value=_read(name="旧名")),
    )
    monkeypatch.setattr(
        "app.services.knowledge_base.kb_repo.get_by_name",
        AsyncMock(return_value=_read(name="占用中")),
    )
    assert await svc.update(uuid4(), uuid4(), KnowledgeBaseUpdate(name="占用中")) is None


async def test_service_resolve_target_creates_default_once(monkeypatch) -> None:
    svc = KnowledgeBaseService(AsyncMock())
    created = _read(name="默认知识库", is_default=True)
    monkeypatch.setattr(
        "app.services.knowledge_base.kb_repo.get_default", AsyncMock(return_value=None)
    )
    fake_create = AsyncMock(return_value=created)
    monkeypatch.setattr("app.services.knowledge_base.kb_repo.create", fake_create)

    resolved = await svc.resolve_target(uuid4(), None)

    assert resolved is created
    assert fake_create.await_args.kwargs["is_default"] is True


async def test_service_resolve_target_rejects_foreign_kb(monkeypatch) -> None:
    svc = KnowledgeBaseService(AsyncMock())
    monkeypatch.setattr(
        "app.services.knowledge_base.kb_repo.get_by_id", AsyncMock(return_value=None)
    )
    assert await svc.resolve_target(uuid4(), uuid4()) is None
