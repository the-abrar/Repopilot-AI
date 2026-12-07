"""Async database engine, session factory, and dependency."""

from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings


def get_engine():
    """Build (and cache) the async SQLAlchemy engine from Settings."""
    settings = get_settings()
    connect_args: dict[str, object] = {}
    if settings.DB_USE_PGBOUNCER:
        connect_args = {
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
        }
    return create_async_engine(
        settings.DATABASE_URL,
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
        pool_pre_ping=True,
        connect_args=connect_args,
    )


engine = get_engine()

async_session_factory = async_sessionmaker(
    engine,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding an async session with commit/rollback handling."""
    session: AsyncSession = async_session_factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


_PR_REVIEWS_DDL_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS pr_reviews (
      id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
      repo_id       UUID NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
      pr_number     INTEGER NOT NULL,
      head_sha      TEXT NOT NULL,
      pr_title      TEXT NOT NULL DEFAULT '',
      pr_url        TEXT NOT NULL DEFAULT '',
      status        TEXT NOT NULL DEFAULT 'processing'
                    CHECK (status IN ('processing', 'completed', 'failed', 'skipped')),
      review_markdown TEXT,
      github_comment_url TEXT,
      error_message   TEXT,
      created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
      updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    "ALTER TABLE pr_reviews DROP CONSTRAINT IF EXISTS pr_reviews_status_check",
    "ALTER TABLE pr_reviews ADD CONSTRAINT pr_reviews_status_check "
    "CHECK (status IN ('processing', 'completed', 'failed', 'skipped'))",
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_pr_reviews_repo_pr_sha
      ON pr_reviews (repo_id, pr_number, head_sha)
    """,
    "ALTER TABLE pr_reviews ADD COLUMN IF NOT EXISTS pr_title TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE pr_reviews ADD COLUMN IF NOT EXISTS pr_url TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE pr_reviews ADD COLUMN IF NOT EXISTS review_markdown TEXT",
    "ALTER TABLE pr_reviews ADD COLUMN IF NOT EXISTS github_comment_url TEXT",
    "ALTER TABLE pr_reviews ADD COLUMN IF NOT EXISTS error_message TEXT",
    "ALTER TABLE pr_reviews ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()",
]


async def init_db() -> None:
    """Verify DB connectivity, enable extensions, and ensure Phase 5 tables exist.

    Creates the pr_reviews table (if missing) on startup so no manual SQL
    steps are required. Safe to re-run on every restart.
    """
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto"))
        for statement in _PR_REVIEWS_DDL_STATEMENTS:
            await conn.execute(text(statement))
        await conn.execute(text("SELECT 1"))


async def dispose_engine() -> None:
    """Dispose of the async engine connection pool."""
    await engine.dispose()
