"""Ingestion pipeline + in-memory event bus (Phase 4).

The event bus is single-process only: events live in memory and are not
shared across workers. Multi-worker deployment would need a Redis-backed bus
(OUT OF SCOPE).

The pipeline runs as an asyncio background task with its own short-lived DB
sessions (never a request-scoped session). GitHub tokens are held in memory
for the job's lifetime only and are never written to the DB or logged.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import AsyncIterator
from typing import Literal
from uuid import UUID

from sqlalchemy import update

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.schemas import IngestionEvent, Repository
from app.services.chunker_service import CodeChunkData, chunk_files
from app.services.diagram_service import generate_architecture_diagram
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
from google.genai import Client

logger = logging.getLogger(__name__)

_TERMINAL_STAGES: frozenset[Literal["indexed", "failed"]] = frozenset(
    {"indexed", "failed"}
)

# Throttle: at most one ingestion progress event per 250ms while fetching.
_FETCH_THROTTLE_SECONDS = 0.25


# ---------------------------------------------------------------------------
# Event bus
# ---------------------------------------------------------------------------


class IngestionEventBus:
    """In-memory pub/sub bus keyed by repo_id.

    Keeps the last ``buffer_size`` events per repo for late-subscriber replay.
    Each subscriber gets its own asyncio.Queue. ``subscribe`` replays buffered
    events then streams live ones; iteration ends after a terminal event
    (``indexed`` or ``failed``). Unsubscribe removes the queue and stops the
    iterator.
    """

    def __init__(self, buffer_size: int = 200) -> None:
        self._buffer_size = buffer_size
        self._buffer: dict[UUID, deque[IngestionEvent]] = {}
        self._subscribers: dict[UUID, list[asyncio.Queue[IngestionEvent | None]]] = {}
        self._lock = asyncio.Lock()

    # -- publishing (sync, safe to call from any async task context) ------

    def publish(self, event: IngestionEvent) -> None:
        """Publish *event* to its repo's buffer and all live subscribers."""
        repo_id = event.repo_id
        buf = self._buffer.get(repo_id)
        if buf is None:
            buf = deque(maxlen=self._buffer_size)
            self._buffer[repo_id] = buf
        buf.append(event)
        for queue in list(self._subscribers.get(repo_id, [])):
            queue.put_nowait(event)

    # -- subscription ------------------------------------------------------

    async def subscribe(self, repo_id: UUID) -> AsyncIterator[IngestionEvent]:
        """Yield buffered events then live events for *repo_id*.

        Ends after a terminal event or on unsubscribe (client disconnect).
        """
        queue: asyncio.Queue[IngestionEvent | None] = asyncio.Queue()
        async with self._lock:
            self._subscribers.setdefault(repo_id, []).append(queue)
            buffered = list(self._buffer.get(repo_id, deque()))

        try:
            # Replay buffered history first.
            for event in buffered:
                yield event
                if event.stage in _TERMINAL_STAGES:
                    return
            # Stream live events until terminal or close.
            while True:
                event = await queue.get()
                if event is None:  # close sentinel
                    return
                yield event
                if event.stage in _TERMINAL_STAGES:
                    return
        finally:
            await self.unsubscribe(repo_id, queue)

    async def unsubscribe(self, repo_id: UUID, queue: asyncio.Queue) -> None:
        """Remove *queue* from *repo_id*'s subscribers and wake its iterator."""
        async with self._lock:
            subscribers = self._subscribers.get(repo_id)
            if subscribers is not None:
                try:
                    subscribers.remove(queue)
                except ValueError:
                    pass
                if not subscribers:
                    del self._subscribers[repo_id]
        # Sentinel wakes a blocked queue.get() so the iterator exits.
        try:
            queue.put_nowait(None)
        except asyncio.QueueFull:
            pass

    def is_streaming(self, repo_id: UUID) -> bool:
        """True if at least one subscriber is currently attached."""
        return bool(self._subscribers.get(repo_id))


# ---------------------------------------------------------------------------
# Ingestion job tracking
# ---------------------------------------------------------------------------


_running_jobs: dict[UUID, asyncio.Task] = {}
_ingest_semaphore: asyncio.Semaphore | None = None


def _semaphore() -> asyncio.Semaphore:
    global _ingest_semaphore
    if _ingest_semaphore is None:
        _ingest_semaphore = asyncio.Semaphore(
            get_settings().INGEST_MAX_CONCURRENT_JOBS
        )
    return _ingest_semaphore


def is_ingesting(repo_id: UUID) -> bool:
    """True if an ingestion job for *repo_id* is currently running."""
    task = _running_jobs.get(repo_id)
    return task is not None and not task.done()


# ---------------------------------------------------------------------------
# Shared bus
# ---------------------------------------------------------------------------


_SHARED_BUS = IngestionEventBus()


def get_bus() -> IngestionEventBus:
    """Return the shared event bus (monkeypatchable in tests)."""
    return _SHARED_BUS


# ---------------------------------------------------------------------------
# Repository status helpers (own short-lived sessions)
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
# Progress event helper
# ---------------------------------------------------------------------------


def _event(
    repo_id: UUID,
    stage: Literal["fetching", "parsing", "embedding", "indexed", "failed"],
    message: str,
    progress: float,
) -> IngestionEvent:
    return IngestionEvent(
        stage=stage, message=message, progress=progress, repo_id=repo_id
    )


# ---------------------------------------------------------------------------
# Chunk prioritization (used when over MAX_CHUNKS_PER_REPO)
# ---------------------------------------------------------------------------

_PRIORITY_DIRS: frozenset[str] = frozenset({"src", "app", "lib", "backend", "server"})
_DEPRIORITIZE_DIRS: frozenset[str] = frozenset({"tests", "docs", "examples"})
_CHUNK_TYPE_RANK: dict[str, int] = {"function": 0, "class": 1, "method": 2}


def _chunk_sort_key(chunk: CodeChunkData) -> tuple[int, int, int, str]:
    """Sort key: priority dirs first, shallower paths first, symbol chunks
    before block chunks, deprioritized dirs last. Stable tie-break by path."""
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
# Failure handling
# ---------------------------------------------------------------------------


async def _fail(repo_id: UUID, message: str, exc: BaseException | None) -> None:
    """Mark the repo failed, publish a terminal failed event, log traceback."""
    if exc is not None:
        logger.exception("Ingestion failed for repo %s: %s", repo_id, message)
    else:
        logger.warning("Ingestion failed for repo %s: %s", repo_id, message)
    await _update_repo(repo_id, status="failed", error_message=message)
    get_bus().publish(_event(repo_id, "failed", message, 1.0))


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------


async def run_ingestion(
    repo_id: UUID,
    owner: str,
    name: str,
    token: str | None,
    branch: str | None = None,
    max_files: int | None = None,
) -> None:
    """Run the full ingestion pipeline for one repository.

    Executed as an asyncio background task. Guards against duplicate runs for
    the same repo via ``_running_jobs``.
    """
    current = asyncio.current_task()
    existing = _running_jobs.get(repo_id)
    if existing is not None and existing is not current and not existing.done():
        return  # already ingesting this repo
    _running_jobs[repo_id] = current
    bus = get_bus()
    try:
        async with _semaphore():
            await _pipeline(repo_id, owner, name, token, branch, bus, max_files)
    except RepoNotFoundError as exc:
        await _fail(
            repo_id, "Repository not found or not accessible on GitHub", exc
        )
    except GitHubAuthError as exc:
        await _fail(repo_id, "Invalid or missing GitHub token", exc)
    except GitHubRateLimitError as exc:
        message = "GitHub rate limit exceeded"
        if exc.reset_at is not None:
            message += f", resets at {exc.reset_at}"
        await _fail(repo_id, message, exc)
    except RepoTooLargeError as exc:
        await _fail(repo_id, "Repository is too large to index", exc)
    except EmbeddingError as exc:
        # Embedding API rate limit/quota failures get a readable message.
        await _fail(repo_id, str(exc), exc)
    except Exception as exc:  # noqa: BLE001 — any other error -> safe message
        logger.exception("Ingestion failed for repo %s", repo_id)
        await _fail(repo_id, "Unexpected error during ingestion", exc)
    finally:
        if _running_jobs.get(repo_id) is current:
            _running_jobs.pop(repo_id, None)


async def _pipeline(
    repo_id: UUID,
    owner: str,
    name: str,
    token: str | None,
    branch: str | None,
    bus: IngestionEventBus,
    max_files: int | None = None,
) -> None:
    settings = get_settings()

    # 1. Fetching (0.0 - 0.35)
    await _update_repo(repo_id, status="fetching", error_message=None)
    bus.publish(_event(repo_id, "fetching", "starting repository fetch", 0.0))

    files: list[FetchedFile] = []
    total_files = 0
    current_file = 0
    last_publish = 0.0

    def _throttled_publish(event: IngestionEvent) -> None:
        nonlocal last_publish
        now = time.monotonic()
        if now - last_publish >= _FETCH_THROTTLE_SECONDS:
            bus.publish(event)
            last_publish = now

    try:
        async with GitHubService(token=token) as github:
            async for fe in github.iter_repo_files(
                owner, name, branch=branch, token=token, max_files=max_files
            ):
                if fe.kind == "repo_info":
                    _throttled_publish(_event(repo_id, "fetching", fe.message, 0.02))
                elif fe.kind == "tree":
                    total_files = fe.total
                    _throttled_publish(
                        _event(
                            repo_id,
                            "fetching",
                            fe.message,
                            0.05 if total_files else 0.1,
                        )
                    )
                elif fe.kind == "file" and fe.file is not None:
                    files.append(fe.file)
                    current_file += 1
                    denom = total_files or current_file
                    progress = min(0.35, (current_file / denom) * 0.35) if denom else 0.1
                    _throttled_publish(
                        _event(
                            repo_id,
                            "fetching",
                            f"fetched {fe.file.path} ({current_file}/{denom})",
                            progress,
                        )
                    )
                elif fe.kind == "skipped":
                    current_file += 1
                    denom = total_files or current_file
                    progress = min(0.35, (current_file / denom) * 0.35) if denom else 0.1
                    _throttled_publish(
                        _event(
                            repo_id,
                            "fetching",
                            f"skipped {fe.message}",
                            progress,
                        )
                    )
                elif fe.kind == "done":
                    break
    except GitHubError:
        raise  # mapped by caller
    except Exception as exc:  # noqa: BLE001 — wrap unexpected fetch errors
        raise GitHubError(f"GitHub fetch failed: {exc}") from exc

    if not files:
        await _fail(
            repo_id, "No supported source files found in this repository", None
        )
        return

    bus.publish(
        _event(repo_id, "fetching", f"fetched {len(files)} files", 0.35)
    )

    # 2. Parsing (0.35 - 0.45)
    await _update_repo(repo_id, status="parsing")
    bus.publish(
        _event(repo_id, "parsing", "parsing files into chunks", 0.35)
    )
    chunks = await chunk_files(files)

    # Drop low-priority chunks when over MAX_CHUNKS_PER_REPO so large repos
    # don't exhaust the embedding quota. Keep high-priority chunks first.
    max_chunks = settings.MAX_CHUNKS_PER_REPO
    if len(chunks) > max_chunks:
        chunks.sort(key=_chunk_sort_key)
        dropped = len(chunks) - max_chunks
        chunks = chunks[:max_chunks]
        bus.publish(
            _event(
                repo_id,
                "parsing",
                f"dropped {dropped} low-priority chunks; kept {max_chunks} "
                f"(MAX_CHUNKS_PER_REPO={max_chunks})",
                0.45,
            )
        )
        logger.warning(
            "Ingestion dropped %d chunks over MAX_CHUNKS_PER_REPO=%d for repo %s",
            dropped,
            max_chunks,
            repo_id,
        )

    bus.publish(
        _event(repo_id, "parsing", f"produced {len(chunks)} chunks", 0.45)
    )

    # 3. Embedding (0.45 - 0.95)
    await _update_repo(repo_id, status="embedding")
    embedder = EmbeddingService()
    texts = [
        EmbeddingService.build_embedding_text(
            c.file_path, c.language, c.symbol_name, c.code_snippet
        )
        for c in chunks
    ]

    batch_size = settings.EMBED_BATCH_SIZE
    embedding_total = max(1, (len(texts) + batch_size - 1) // batch_size)

    def _on_embed_progress(done: int, total: int) -> None:
        progress = 0.45 + (done / total) * 0.50
        bus.publish(
            _event(
                repo_id,
                "embedding",
                f"embedding chunks ({done}/{total})",
                min(0.95, progress),
            )
        )

    def _on_embed_retry(delay: float) -> None:
        bus.publish(
            _event(
                repo_id,
                "embedding",
                f"Rate limited by Gemini, retrying in {delay:.0f}s",
                min(0.95, 0.45 + 0.01),
            )
        )

    def _on_embed_throttle(delay: float) -> None:
        bus.publish(
            _event(
                repo_id,
                "embedding",
                f"Throttling to stay under Gemini limits, ~{delay:.0f}s",
                min(0.95, 0.45 + 0.01),
            )
        )

    embeddings = await embedder.embed_documents(
        texts,
        on_progress=_on_embed_progress,
        on_retry=_on_embed_retry,
        on_throttle=_on_embed_throttle,
    )
    bus.publish(_event(repo_id, "embedding", "embedding complete", 0.95))

    # 4. Store (0.95 - 1.0) -> indexed
    async with async_session_factory() as session:
        stored = await store_chunks(session, repo_id, chunks, embeddings)
    bus.publish(
        _event(
            repo_id,
            "indexed",
            f"indexed {stored} chunks across {len({c.file_path for c in chunks})} files",
            1.0,
        )
    )

    # 5. Best-effort architecture diagram (never fails ingestion).
    try:
        await _generate_and_store_diagram(repo_id, chunks)
    except Exception:  # noqa: BLE001 — diagram must never fail ingestion
        logger.exception(
            "Architecture diagram generation failed for repo %s", repo_id
        )


async def _generate_and_store_diagram(repo_id: UUID, chunks: list[CodeChunkData]) -> None:
    settings = get_settings()
    llm_client: Client | None = None
    if settings.GEMINI_API_KEY:
        llm_client = Client(api_key=settings.GEMINI_API_KEY)
    async with async_session_factory() as session:
        diagram = await generate_architecture_diagram(session, repo_id, llm_client)
        if diagram:
            await session.execute(
                update(Repository)
                .where(Repository.id == repo_id)
                .values(architecture_mermaid=diagram)
            )
            await session.commit()


async def start_ingestion(
    repo_id: UUID,
    owner: str,
    name: str,
    token: str | None,
    branch: str | None = None,
    max_files: int | None = None,
) -> bool:
    """Start a background ingestion job for *repo_id*.

    Returns True if a job was started, False if one is already running.
    """
    if is_ingesting(repo_id):
        return False
    task = asyncio.create_task(
        run_ingestion(repo_id, owner, name, token, branch, max_files)
    )
    _running_jobs[repo_id] = task
    return True
