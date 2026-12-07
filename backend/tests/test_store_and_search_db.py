"""DB-backed tests for store_chunks and hybrid_search (marker `db`).

Skipped unless TEST_DATABASE_URL is set.
"""

import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL not set",
)


@pytest.fixture
async def test_engine():
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    yield engine
    await engine.dispose()


@pytest.fixture
async def db_session(test_engine):
    session_factory = async_sessionmaker(test_engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session


@pytest.fixture
async def seeded_repo(db_session):
    """Insert a repo and return its id."""
    from app.models.schemas import CodeChunk, Repository

    repo_id = uuid4()
    await db_session.execute(
        insert(Repository).values(
            id=repo_id,
            owner="test",
            name="repo",
            url="https://github.com/test/repo",
            default_branch="main",
            status="indexed",
        )
    )
    await db_session.commit()
    return repo_id


@pytest.mark.asyncio
async def test_store_chunks_idempotent(db_session, seeded_repo):
    from app.models.schemas import CodeChunk, Repository
    from app.services.rag_service import store_chunks

    repo_id = seeded_repo
    chunks = [
        CodeChunk(
            repo_id=repo_id,
            file_path="a.py",
            start_line=1,
            end_line=3,
            language="python",
            chunk_type="function",
            symbol_name="foo",
            code_snippet="def foo():\n    pass\n",
            embedding=[0.1] * 768,
        ),
        CodeChunk(
            repo_id=repo_id,
            file_path="b.py",
            start_line=1,
            end_line=2,
            language="python",
            chunk_type="block",
            symbol_name=None,
            code_snippet="x = 1\n",
            embedding=[0.2] * 768,
        ),
    ]
    embeddings = [[0.1] * 768, [0.2] * 768]

    n1 = await store_chunks(db_session, repo_id, chunks, embeddings)
    assert n1 == 2

    n2 = await store_chunks(db_session, repo_id, chunks, embeddings)
    assert n2 == 2

    result = await db_session.execute(
        select(CodeChunk).where(CodeChunk.repo_id == repo_id)
    )
    rows = result.scalars().all()
    assert len(rows) == 2

    result = await db_session.execute(
        select(Repository).where(Repository.id == repo_id)
    )
    repo = result.scalar_one()
    assert repo.chunk_count == 2
    assert repo.file_count == 2


@pytest.mark.asyncio
async def test_store_chunks_cascade_delete(db_session, seeded_repo):
    from app.models.schemas import CodeChunk, Repository
    from app.services.rag_service import store_chunks

    repo_id = seeded_repo
    chunks = [
        CodeChunk(
            repo_id=repo_id,
            file_path="a.py",
            start_line=1,
            end_line=1,
            language="python",
            chunk_type="block",
            symbol_name=None,
            code_snippet="x = 1\n",
            embedding=[0.1] * 768,
        ),
    ]
    await store_chunks(db_session, repo_id, chunks, [[0.1] * 768])

    await db_session.execute(
        delete(Repository).where(Repository.id == repo_id)
    )
    await db_session.commit()

    result = await db_session.execute(
        select(CodeChunk).where(CodeChunk.repo_id == repo_id)
    )
    assert result.scalars().all() == []


@pytest.mark.asyncio
async def test_vector_search_nearest(db_session, seeded_repo):
    from app.models.schemas import CodeChunk
    from app.services.rag_service import store_chunks, vector_search

    repo_id = seeded_repo
    chunks = [
        CodeChunk(
            repo_id=repo_id,
            file_path="a.py",
            start_line=1,
            end_line=1,
            language="python",
            chunk_type="block",
            symbol_name=None,
            code_snippet="chunk a\n",
            embedding=[1.0, 0.0] + [0.0] * 766,
        ),
        CodeChunk(
            repo_id=repo_id,
            file_path="b.py",
            start_line=1,
            end_line=1,
            language="python",
            chunk_type="block",
            symbol_name=None,
            code_snippet="chunk b\n",
            embedding=[0.0, 1.0] + [0.0] * 766,
        ),
        CodeChunk(
            repo_id=repo_id,
            file_path="c.py",
            start_line=1,
            end_line=1,
            language="python",
            chunk_type="block",
            symbol_name=None,
            code_snippet="chunk c\n",
            embedding=[0.0, 0.0] + [0.0] * 766,
        ),
    ]
    await store_chunks(db_session, repo_id, chunks, [c.embedding for c in chunks])

    results = await vector_search(db_session, repo_id, [1.0, 0.0] + [0.0] * 766, k=3)
    assert len(results) == 3
    assert results[0][1] == "a.py"


@pytest.mark.asyncio
async def test_keyword_search_finds_identifier(db_session, seeded_repo):
    from app.models.schemas import CodeChunk
    from app.services.rag_service import (
        build_keyword_query,
        keyword_search,
        store_chunks,
    )

    repo_id = seeded_repo
    chunks = [
        CodeChunk(
            repo_id=repo_id,
            file_path="a.py",
            start_line=1,
            end_line=1,
            language="python",
            chunk_type="function",
            symbol_name="stripe_webhook_handler",
            code_snippet="def stripe_webhook_handler():\n    pass\n",
            embedding=[0.1] * 768,
        ),
    ]
    await store_chunks(db_session, repo_id, chunks, [[0.1] * 768])

    tsquery = build_keyword_query("stripe webhook")
    assert tsquery is not None
    results = await keyword_search(db_session, repo_id, tsquery, k=5)
    assert len(results) >= 1
    assert results[0][1] == "a.py"


@pytest.mark.asyncio
async def test_vector_search_repo_isolation(db_session, seeded_repo):
    from app.models.schemas import CodeChunk, Repository
    from app.services.rag_service import store_chunks, vector_search

    repo_id = seeded_repo
    repo_b_id = uuid4()
    await db_session.execute(
        insert(Repository).values(
            id=repo_b_id,
            owner="test",
            name="repo_b",
            url="https://github.com/test/repo_b",
            default_branch="main",
            status="indexed",
        )
    )
    await db_session.commit()

    chunks_a = [
        CodeChunk(
            repo_id=repo_id,
            file_path="a.py",
            start_line=1,
            end_line=1,
            language="python",
            chunk_type="function",
            symbol_name="unique_func_a",
            code_snippet="def unique_func_a():\n    pass\n",
            embedding=[0.1] * 768,
        ),
    ]
    await store_chunks(db_session, repo_id, chunks_a, [[0.1] * 768])

    chunks_b = [
        CodeChunk(
            repo_id=repo_b_id,
            file_path="b.py",
            start_line=1,
            end_line=1,
            language="python",
            chunk_type="function",
            symbol_name="unique_func_b",
            code_snippet="def unique_func_b():\n    pass\n",
            embedding=[0.2] * 768,
        ),
    ]
    await store_chunks(db_session, repo_b_id, chunks_b, [[0.2] * 768])

    results = await vector_search(db_session, repo_id, [0.1] * 768, k=5)
    file_paths = {r[1] for r in results}
    assert "a.py" in file_paths
    assert "b.py" not in file_paths


@pytest.mark.asyncio
async def test_hybrid_search_empty_repo(db_session, seeded_repo):
    from app.services.rag_service import hybrid_search

    class _StubEmbedder:
        async def embed_query(self, text):
            return [0.1] * 768

    hits = await hybrid_search(db_session, seeded_repo, "anything", _StubEmbedder())
    assert hits == []
