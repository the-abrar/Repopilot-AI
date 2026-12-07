"""ARQ worker for background ingestion jobs.

Runs the GitHub fetching, AST chunking, and embedding pipeline asynchronously
in a separate process, publishing progress updates to Redis Pub/Sub so clients
can stream real-time ingestion progress via SSE (GET /api/repos/{repo_id}/status).
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from arq.connections import RedisSettings
from redis.asyncio import Redis
from sqlalchemy import select, func, update

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.schemas import CodeChunk, Repository
from app.services.chunker_service import CodeChunkData, chunk_files
from app.services.github_service import (
    FetchedFile,
    GitHubAuthError,
    GitHubError,
    GitHubRateLimitError,
    GitHubService,
    RepoNotFoundError,
    RepoTooLargeError,
)
from app.services.rag_service import EmbeddingError, EmbeddingService, store_chunks

logger = logging.getLogger(__name__)

settings = get_settings()

# Redis pub/sub channel pattern for ingestion progress events.
# Each repo gets its own channel: ingestion:progress:{repo_id}


def _channel(repo_id: UUID) -> str:
    return f"ingestion:progress:{repo_id}"


# ---------------------------------------------------------------------------
# Redis pub/sub helper
# ---------------------------------------------------------------------------


async def _publish_progress(
    redis: Redis,
    repo_id: UUID,
    stage: str,
    message: str,
    progress: float,
) -> None:
    """Publish an ingestion progress event to Redis Pub/Sub."""
    payload = {
        "stage": stage,
        "message": message,
        "progress": round(progress, 4),
        "repo_id": str(repo_id),
    }
    await redis.publish(_channel(repo_id), json.dumps(payload))


# ---------------------------------------------------------------------------
# Repository status helpers (own short-lived DB sessions)
# ---------------------------------------------------------------------------


async def _update_repo(
    repo_id: UUID,
    *,
    status: str | None = None,
    error_message: str | None = None,
    file_count: int | None = None,
    chunk_count: int | None = None,
) -> None:
    values: dict[str, object] = {}
    if status is not None:
        values["status"] = status
    if error_message is not None:
        values["error_message"] = error_message
    if file_count is not None:
        values["file_count"] = file_count
    if chunk_count is not None:
        values["chunk_count"] = chunk_count
    if not values:
        return
    async with async_session_factory() as session:
        async with session.begin():
            await session.execute(
                update(Repository).where(Repository.id == repo_id).values(**values)
            )


# ---------------------------------------------------------------------------
# Chunk prioritization (used when over MAX_CHUNKS_PER_REPO)
# ---------------------------------------------------------------------------

_PRIORITY_DIRS: frozenset[str] = frozenset({"src", "app", "lib", "backend", "server"})
_DEPRIORITIZE_DIRS: frozenset[str] = frozenset({"tests", "docs", "examples"})
_CHUNK_TYPE_RANK: dict[str, int] = {"function": 0, "class": 1, "method": 2}


def _chunk_sort_key(chunk: CodeChunkData) -> tuple[int, int, int, str]:
    path = chunk.file_path
    depth = path.count("/")
    first = path.split("/", 1)[0] if "/" in path else path
    if first in _PRIORITY_DIRS:
        group = 0
    elif first in _DEPRIORITIZE_DIRS:
        group = 2
    else:
        group = 1
    type_rank = _CHUNK_TYPE_RANK.get(chunk.chunk_type, 3)
    return (group, depth, type_rank, path)


# ---------------------------------------------------------------------------
# ARQ task: ingest_repo
# ---------------------------------------------------------------------------


async def ingest_repo(
    ctx: dict,
    repo_id: str,
    owner: str,
    name: str,
    token: str | None = None,
    branch: str | None = None,
    max_files: int | None = None,
) -> dict[str, Any]:
    """ARQ job: run the full ingestion pipeline for one repository.

    Pipeline stages:
      1. Fetching  (GitHub tree + blob fetch)
      2. Parsing   (AST chunking)
      3. Embedding (OpenAI embeddings)
      4. Store     (PostgreSQL code_chunks)
      5. Diagram   (best-effort Mermaid architecture diagram)

    Progress events are published to Redis Pub/Sub on channel
    ``ingestion:progress:{repo_id}`` for SSE streaming.
    """
    repo_uuid = UUID(repo_id)
    settings = get_settings()

    redis = Redis.from_url(
        settings.REDIS_URL or f"redis://{settings.REDIS_HOST}:{settings.REDIS_PORT}"
    )

    try:
        # ── Stage 1: Fetching ──────────────────────────────────────────
        await _update_repo(repo_uuid, status="fetching", error_message=None)
        await _publish_progress(redis, repo_uuid, "fetching", "starting repository fetch", 0.0)

        files: list[FetchedFile] = []
        total_files = 0
        current_file = 0

        try:
            async with GitHubService(token=token) as github:
                async for fe in github.iter_repo_files(
                    owner, name, branch=branch, token=token, max_files=max_files
                ):
                    if fe.kind == "repo_info":
                        await _publish_progress(
                            redis, repo_uuid, "fetching", fe.message, 0.02
                        )
                    elif fe.kind == "tree":
                        total_files = fe.total
                        await _publish_progress(
                            redis,
                            repo_uuid,
                            "fetching",
                            fe.message,
                            0.05 if total_files else 0.1,
                        )
                    elif fe.kind == "file" and fe.file is not None:
                        files.append(fe.file)
                        current_file += 1
                        denom = total_files or current_file
                        progress = (
                            min(0.35, (current_file / denom) * 0.35) if denom else 0.1
                        )
                        await _publish_progress(
                            redis,
                            repo_uuid,
                            "fetching",
                            f"fetched {fe.file.path} ({current_file}/{denom})",
                            progress,
                        )
                    elif fe.kind == "skipped":
                        current_file += 1
                        denom = total_files or current_file
                        progress = (
                            min(0.35, (current_file / denom) * 0.35) if denom else 0.1
                        )
                        await _publish_progress(
                            redis,
                            repo_uuid,
                            "fetching",
                            f"skipped {fe.message}",
                            progress,
                        )
                    elif fe.kind == "done":
                        break
        except GitHubError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise GitHubError(f"GitHub fetch failed: {exc}") from exc

        if not files:
            await _update_repo(
                repo_uuid,
                status="failed",
                error_message="No supported source files found in this repository",
            )
            await _publish_progress(
                redis,
                repo_uuid,
                "failed",
                "No supported source files found in this repository",
                1.0,
            )
            return {"status": "failed", "error": "No supported source files found"}

        await _publish_progress(
            redis, repo_uuid, "fetching", f"fetched {len(files)} files", 0.35
        )

        # ── Stage 2: Parsing ───────────────────────────────────────────
        await _update_repo(repo_uuid, status="parsing")
        await _publish_progress(
            redis, repo_uuid, "parsing", "parsing files into chunks", 0.35
        )
        chunks = await chunk_files(files)

        max_chunks = settings.MAX_CHUNKS_PER_REPO
        if len(chunks) > max_chunks:
            chunks.sort(key=_chunk_sort_key)
            dropped = len(chunks) - max_chunks
            chunks = chunks[:max_chunks]
            await _publish_progress(
                redis,
                repo_uuid,
                "parsing",
                f"dropped {dropped} low-priority chunks; kept {max_chunks} "
                f"(MAX_CHUNKS_PER_REPO={max_chunks})",
                0.45,
            )
            logger.warning(
                "Ingestion dropped %d chunks over MAX_CHUNKS_PER_REPO=%d for repo %s",
                dropped,
                max_chunks,
                repo_uuid,
            )

        await _publish_progress(
            redis, repo_uuid, "parsing", f"produced {len(chunks)} chunks", 0.45
        )

        # ── Stage 3: Embedding ─────────────────────────────────────────
        await _update_repo(repo_uuid, status="embedding")
        await _publish_progress(redis, repo_uuid, "embedding", "generating embeddings...", 0.45)

        embedder = EmbeddingService()
        texts = [
            EmbeddingService.build_embedding_text(
                c.file_path, c.language, c.symbol_name, c.code_snippet
            )
            for c in chunks
        ]

        embeddings = await embedder.embed_documents(texts)
        await _publish_progress(redis, repo_uuid, "embedding", "embedding complete", 0.95)

        # ── Stage 4: Store ─────────────────────────────────────────────
        async with async_session_factory() as session:
            stored = await store_chunks(session, repo_uuid, chunks, embeddings)
        file_count = len({c.file_path for c in chunks})
        await _update_repo(
            repo_uuid,
            status="indexed",
            chunk_count=stored,
            file_count=file_count,
        )
        await _publish_progress(
            redis,
            repo_uuid,
            "indexed",
            f"indexed {stored} chunks across {file_count} files",
            1.0,
        )

        # ── Stage 5: Architecture diagram (best-effort) ────────────────
        try:
            from app.services.diagram_service import generate_architecture_diagram
            from google.genai import Client

            llm_client: Client | None = None
            if settings.GEMINI_API_KEY:
                llm_client = Client(api_key=settings.GEMINI_API_KEY)
            async with async_session_factory() as session:
                diagram = await generate_architecture_diagram(session, repo_uuid, llm_client)
                if diagram:
                    await session.execute(
                        update(Repository)
                        .where(Repository.id == repo_uuid)
                        .values(architecture_mermaid=diagram)
                    )
                    await session.commit()
        except Exception:  # noqa: BLE001 — diagram must never fail ingestion
            logger.exception(
                "Architecture diagram generation failed for repo %s", repo_uuid
            )

        return {
            "status": "indexed",
            "chunks": stored,
            "files": file_count,
        }

    except RepoNotFoundError as exc:
        await _update_repo(repo_uuid, status="failed", error_message=str(exc))
        await _publish_progress(
            redis, repo_uuid, "failed", str(exc), 1.0
        )
        return {"status": "failed", "error": str(exc)}
    except GitHubAuthError as exc:
        await _update_repo(repo_uuid, status="failed", error_message="Invalid or missing GitHub token")
        await _publish_progress(
            redis, repo_uuid, "failed", "Invalid or missing GitHub token", 1.0
        )
        return {"status": "failed", "error": "Invalid or missing GitHub token"}
    except GitHubRateLimitError as exc:
        message = "GitHub rate limit exceeded"
        if exc.reset_at is not None:
            message += f", resets at {exc.reset_at}"
        await _update_repo(repo_uuid, status="failed", error_message=message)
        await _publish_progress(redis, repo_uuid, "failed", message, 1.0)
        return {"status": "failed", "error": message}
    except RepoTooLargeError as exc:
        await _update_repo(repo_uuid, status="failed", error_message=str(exc))
        await _publish_progress(redis, repo_uuid, "failed", str(exc), 1.0)
        return {"status": "failed", "error": str(exc)}
    except EmbeddingError as exc:
        await _update_repo(repo_uuid, status="failed", error_message=str(exc))
        await _publish_progress(redis, repo_uuid, "failed", str(exc), 1.0)
        return {"status": "failed", "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ingestion failed for repo %s", repo_uuid)
        await _update_repo(repo_uuid, status="failed", error_message="Unexpected error during ingestion")
        await _publish_progress(
            redis, repo_uuid, "failed", "Unexpected error during ingestion", 1.0
        )
        return {"status": "failed", "error": "Unexpected error during ingestion"}
    finally:
        await redis.close()


# ---------------------------------------------------------------------------
# ARQ WorkerSettings
# ---------------------------------------------------------------------------


class WorkerSettings:
    """ARQ worker configuration.

    Start the worker with: ``arq app.worker.WorkerSettings``
    """

    redis_settings = RedisSettings(
        host=settings.REDIS_HOST,
        port=settings.REDIS_PORT,
    )
    functions = [ingest_repo]
    job_timeout = 3600  # 1 hour max per ingestion job
