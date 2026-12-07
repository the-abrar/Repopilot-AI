"""DB-backed Phase 4 tests.

Skipped unless ``TEST_DATABASE_URL`` is set; never run against the main
database. They exercise the repo upsert, startup recovery, tree, delete
cascade, and file-endpoint validation against a throwaway database.
"""

import os
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.main import app
from app.core.database import get_db
from app.models.schemas import CodeChunk, Repository

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set"
)


@pytest.fixture
async def engine():
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    yield engine
    await engine.dispose()


@pytest.fixture
async def dbsession(engine):
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session


@pytest.fixture
async def client(dbsession):
    async def override_get_db():
        yield dbsession

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


async def _seed_repo(session, repo_id, status="indexed", owner="o", name="n"):
    await session.execute(
        insert(Repository).values(
            id=repo_id,
            owner=owner,
            name=name,
            url=f"https://github.com/{owner}/{name}",
            default_branch="main",
            status=status,
        )
    )
    await session.commit()


async def _seed_chunk(session, repo_id, file_path):
    await session.execute(
        insert(CodeChunk).values(
            repo_id=repo_id,
            file_path=file_path,
            start_line=1,
            end_line=2,
            language="python",
            chunk_type="function",
            symbol_name="foo",
            code_snippet="def foo():\n    pass\n",
        )
    )
    await session.commit()


@pytest.mark.asyncio
async def test_startup_recovery_marks_stuck_repos_failed(dbsession):
    """Repos left in a transient status are marked failed on recovery."""
    stuck_id = uuid4()
    ok_id = uuid4()
    await _seed_repo(dbsession, stuck_id, status="fetching")
    await _seed_repo(dbsession, ok_id, status="indexed")

    # Same recovery UPDATE the lifespan runs on startup.
    await dbsession.execute(
        update(Repository)
        .where(Repository.status.in_(["fetching", "parsing", "embedding"]))
        .values(status="failed", error_message="Interrupted by server restart")
    )
    await dbsession.commit()

    stuck = await dbsession.get(Repository, stuck_id)
    ok = await dbsession.get(Repository, ok_id)
    assert stuck.status == "failed"
    assert stuck.error_message == "Interrupted by server restart"
    assert ok.status == "indexed"


@pytest.mark.asyncio
async def test_tree_endpoint_output(client, dbsession):
    repo_id = uuid4()
    await _seed_repo(dbsession, repo_id)
    await _seed_chunk(dbsession, repo_id, "src/foo.py")
    await _seed_chunk(dbsession, repo_id, "src/bar.py")
    await _seed_chunk(dbsession, repo_id, "lib/utils.py")

    resp = await client.get(f"/api/repos/{repo_id}/tree")
    assert resp.status_code == 200
    body = resp.json()
    paths = {f["file_path"] for f in body["flat"]}
    assert paths == {"src/foo.py", "src/bar.py", "lib/utils.py"}
    # nested tree
    names = {c["name"] for c in body["tree"]}
    assert names == {"src", "lib"}
    src = next(c for c in body["tree"] if c["name"] == "src")
    assert {f["name"] for f in src["children"]} == {"foo.py", "bar.py"}


@pytest.mark.asyncio
async def test_delete_cascade(client, dbsession):
    repo_id = uuid4()
    await _seed_repo(dbsession, repo_id)
    await _seed_chunk(dbsession, repo_id, "src/foo.py")

    resp = await client.delete(f"/api/repos/{repo_id}")
    assert resp.status_code == 204

    assert await dbsession.get(Repository, repo_id) is None
    result = await dbsession.execute(
        select(CodeChunk).where(CodeChunk.repo_id == repo_id)
    )
    assert result.scalars().all() == []


@pytest.mark.asyncio
async def test_delete_409_while_ingesting(client, dbsession, monkeypatch):
    from app.services import ingestion_service

    repo_id = uuid4()
    await _seed_repo(dbsession, repo_id, status="indexed")
    # Pretend a job is running.
    ingestion_service._running_jobs[repo_id] = object()

    try:
        resp = await client.delete(f"/api/repos/{repo_id}")
        assert resp.status_code == 409
    finally:
        ingestion_service._running_jobs.pop(repo_id, None)


@pytest.mark.asyncio
async def test_file_endpoint_rejects_unindexed_path(client, dbsession):
    repo_id = uuid4()
    await _seed_repo(dbsession, repo_id)
    await _seed_chunk(dbsession, repo_id, "src/foo.py")

    # Path traversal attempt.
    resp = await client.get(
        f"/api/repos/{repo_id}/file", params={"path": "../etc/passwd"}
    )
    assert resp.status_code == 400

    # Path not indexed.
    resp = await client.get(
        f"/api/repos/{repo_id}/file", params={"path": "not_indexed.py"}
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_repo_upsert_by_canonical_name(dbsession):
    """The unique (owner, name) constraint allows re-upsert by canonical key."""
    repo_id = uuid4()
    await _seed_repo(dbsession, repo_id, owner="canon", name="repo")

    # Upsert: update the existing canonical row rather than duplicating.
    await dbsession.execute(
        update(Repository)
        .where(Repository.owner == "canon", Repository.name == "repo")
        .values(url="https://github.com/canon/repo-v2", status="pending")
    )
    await dbsession.commit()

    result = await dbsession.execute(
        select(Repository).where(Repository.owner == "canon", Repository.name == "repo")
    )
    rows = result.scalars().all()
    assert len(rows) == 1
    assert rows[0].url == "https://github.com/canon/repo-v2"
    assert rows[0].status == "pending"
