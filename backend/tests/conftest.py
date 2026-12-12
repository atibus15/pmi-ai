# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/tests/conftest.py)
#   Purpose   : Test configuration: env setup, migrated test database, ASGI client with fake
#               MCP/storage/inline Celery, user tokens, indexed samples.
#   Data flow : tests for DF-1..DF-7
#   Input     : TEST_DATABASE_URL
#   Output    : fixtures
#   Used by   : all backend tests
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Test configuration.

Unit tests need no services. Integration tests (marked ``integration``) need PostgreSQL+pgvector and
Redis; they run via ``make test`` inside Docker Compose, where TEST_DATABASE_URL points at the
``pmij_test`` database. External services (MCP server, object storage, Celery) are replaced by
deterministic fakes so results are reproducible.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

# Configure the environment *before* importing the application.
os.environ.setdefault("ENVIRONMENT", "test")
os.environ["ALLOW_MOCK_SERVICES"] = "true"
os.environ["LLM_PROVIDER"] = "mock"
os.environ["EMBEDDING_PROVIDER"] = "hash"
os.environ["EMBEDDING_DIMENSION"] = "1024"
os.environ.setdefault("LOG_JSON", "false")
os.environ.setdefault("LOG_LEVEL", "WARNING")
os.environ.setdefault("RATE_LIMIT_PER_MINUTE", "10000")
os.environ.setdefault("RATE_LIMIT_CHAT_PER_MINUTE", "10000")
if os.environ.get("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]

import httpx
import pytest

from tests.fakes import FakeMcpClient, MemoryStorage

KNOWLEDGE_DIR = Path(os.environ.get("KNOWLEDGE_SAMPLES_DIR", Path(__file__).resolve().parents[2] / "knowledge" / "samples"))
HAS_DB = bool(os.environ.get("TEST_DATABASE_URL"))


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    skip_db = pytest.mark.skip(reason="TEST_DATABASE_URL not set (run `make test`)")
    for item in items:
        if "integration" in item.keywords and not HAS_DB:
            item.add_marker(skip_db)


@pytest.fixture(scope="session")
def fake_mcp() -> FakeMcpClient:
    return FakeMcpClient()


@pytest.fixture(scope="session")
def storage() -> MemoryStorage:
    return MemoryStorage()


@pytest.fixture(scope="session")
async def database() -> AsyncIterator[None]:
    """Migrate the test database once and seed RBAC."""
    if not HAS_DB:
        pytest.skip("no database")
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text

    from app.bootstrap import seed_embedding_model, seed_rbac
    from app.core.db import get_engine

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    async with get_engine().begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    import asyncio

    await asyncio.to_thread(command.upgrade, cfg, "head")
    await seed_rbac()
    await seed_embedding_model()
    yield


@pytest.fixture(scope="session")
async def app_client(database: None, fake_mcp: FakeMcpClient, storage: MemoryStorage) -> AsyncIterator[httpx.AsyncClient]:
    """ASGI client with MCP/storage/Celery replaced by in-process fakes."""
    mp = pytest.MonkeyPatch()
    import app.api.v1.admin as admin_mod
    import app.api.v1.chat as chat_mod
    import app.api.v1.conversations as conv_mod
    import app.api.v1.knowledge as knowledge_mod
    import app.api.v1.reports as reports_mod
    import app.reporting.service as report_service
    from app.core.db import session_scope
    from app.rag.ingestion import index_version

    for mod in (chat_mod, conv_mod, admin_mod):
        mp.setattr(mod, "get_mcp_client", lambda: fake_mcp)
    for mod in (knowledge_mod, reports_mod):
        mp.setattr(mod, "get_storage", lambda: storage)

    pending_index: list[uuid.UUID] = []
    pending_reports: list[tuple[uuid.UUID, uuid.UUID]] = []
    mp.setattr(knowledge_mod, "_enqueue_index", lambda vid: pending_index.append(vid) or True)
    mp.setattr(report_service, "_enqueue", lambda rid, run: pending_reports.append((rid, run)) or "inline-task")

    from app.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def drain() -> None:
            while pending_index:
                vid = pending_index.pop(0)
                async with session_scope() as db:
                    await index_version(db, vid)
            while pending_reports:
                rid, run = pending_reports.pop(0)
                async with session_scope() as db:
                    await report_service.run_report(db, rid, run, fake_mcp, storage)  # type: ignore[arg-type]

        client.drain = drain  # type: ignore[attr-defined]
        yield client
    mp.undo()


async def _token_for(email: str, roles: list[str], sites: list[str] | None) -> str:
    from sqlalchemy import select

    from app.core.db import session_scope
    from app.models import Role, User, UserSiteAccess
    from app.security.tokens import create_access_token

    async with session_scope() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
        role_rows = list((await db.execute(select(Role).where(Role.name.in_(roles)))).scalars())
        if user is None:
            user = User(email=email, display_name=email.split("@")[0], auth_source="local")
            db.add(user)
        user.roles = role_rows
        user.all_sites = sites is None
        user.site_access = [UserSiteAccess(site_id=s) for s in (sites or [])]
        await db.flush()
        return create_access_token(user.id)


@pytest.fixture(scope="session")
async def tokens(database: None) -> dict[str, str]:
    return {
        "admin": await _token_for("t.admin@pmij.test", ["admin"], None),
        "operator": await _token_for("t.operator@pmij.test", ["operator"], None),
        "north": await _token_for("t.north@pmij.test", ["operator"], ["SITE-01"]),
        "viewer": await _token_for("t.viewer@pmij.test", ["viewer"], ["SITE-01"]),
        "support": await _token_for("t.support@pmij.test", ["support"], None),
    }


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
async def indexed_samples(app_client: httpx.AsyncClient, tokens: dict[str, str]) -> dict:
    files = [("files", (p.name, p.read_bytes(), "text/plain")) for p in sorted(KNOWLEDGE_DIR.glob("*.txt"))]
    assert files, f"no sample knowledge files in {KNOWLEDGE_DIR}"
    resp = await app_client.post("/api/v1/knowledge/documents", files=files, headers=auth(tokens["admin"]))
    assert resp.status_code == 202, resp.text
    await app_client.drain()  # type: ignore[attr-defined]
    return resp.json()
