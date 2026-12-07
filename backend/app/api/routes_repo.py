"""Repository routes (Phase 1: list + get; Phase 4: ingestion, SSE, tree, file)."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, Response
from google.genai import Client
from sse_starlette.sse import EventSourceResponse
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.models.schemas import (
    CodeChunk,
    IngestionEvent,
    RepoCreateRequest,
    RepoResponse,
    Repository,
    parse_github_url,
)
from app.services.diagram_service import (
    DIAGRAM_SOURCE_MARKER,
    generate_architecture_diagram,
)
from app.services.github_service import (
    GitHubAuthError,
    GitHubError,
    GitHubRateLimitError,
    GitHubService,
    RepoNotFoundError,
    RepoTooLargeError,
)
from app.services.ingestion_service import get_bus, is_ingesting, start_ingestion
from arq import create_pool
from arq.connections import RedisSettings
from redis.asyncio import Redis as AsyncRedis

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/repos", tags=["repositories"])

# In-memory file content cache: (repo_id, path) -> (timestamp, {language, content, total_lines})
_FILE_CACHE: dict[tuple[UUID, str], tuple[float, dict]] = {}
_FILE_CACHE_TTL_SECONDS = 300.0
_FILE_CACHE_MAX_ENTRIES = 100


# ---------------------------------------------------------------------------
# ARQ job enqueue helper
# ---------------------------------------------------------------------------


async def _enqueue_ingest_job(
    repo_id: UUID,
    owner: str,
    name: str,
    token: str | None,
    branch: str | None = None,
    max_files: int | None = None,
) -> bool:
    """Enqueue an ``ingest_repo`` ARQ job via Redis.

    Returns True if the job was enqueued, False if Redis/ARQ is unavailable.
    """
    settings = get_settings()
    try:
        pool = await create_pool(
            RedisSettings(host=settings.REDIS_HOST, port=settings.REDIS_PORT)
        )
        await pool.enqueue_job(
            "ingest_repo",
            repo_id=str(repo_id),
            owner=owner,
            name=name,
            token=token,
            branch=branch,
            max_files=max_files,
        )
        await pool.close()
        return True
    except Exception:  # noqa: BLE001 — fall back to in-memory ingestion
        logger.warning("ARQ enqueue failed; falling back to in-memory ingestion")
        return False


# ---------------------------------------------------------------------------
# Redis Pub/Sub status stream (SSE)
# ---------------------------------------------------------------------------


async def _status_event_stream(
    repo_id: UUID,
    session: AsyncSession,
    request: Request,
) -> AsyncIterator[dict]:
    """SSE event stream that subscribes to Redis Pub/Sub for ingestion progress.

    Subscribes to channel ``ingestion:progress:{repo_id}`` and forwards each
    message as an SSE ``progress`` event. If the repo is already in a terminal
    state (indexed/failed), sends the terminal event once and completes.
    """
    settings = get_settings()

    # If already terminal, send the stored status and finish.
    repo = await session.get(Repository, repo_id)
    if repo is None:
        yield {"event": "error", "data": json.dumps({"detail": "Repository not found"})}
        return
    if repo.status in ("indexed", "failed"):
        yield {
            "event": "progress",
            "data": _terminal_event(repo).model_dump_json(),
        }
        return

    redis: AsyncRedis | None = None
    try:
        redis = AsyncRedis.from_url(
            settings.REDIS_URL
            or f"redis://{settings.REDIS_HOST}:{settings.REDIS_PORT}"
        )
        pubsub = redis.pubsub()
        await pubsub.subscribe(f"ingestion:progress:{repo_id}")

        while True:
            if await request.is_disconnected():
                break
            message = await pubsub.get_message(
                ignore_subscribe_messages=True, timeout=1.0
            )
            if message is not None:
                data = message["data"]
                if isinstance(data, bytes):
                    data = data.decode()
                yield {"event": "progress", "data": data}
                try:
                    payload = json.loads(data)
                    if payload.get("stage") in ("indexed", "failed"):
                        return
                except (json.JSONDecodeError, AttributeError):
                    pass
    finally:
        if redis is not None:
            try:
                await redis.close()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# Architecture diagram helper
# ---------------------------------------------------------------------------


async def _get_or_generate_architecture(
    repo_id: UUID,
    session: AsyncSession,
) -> str | None:
    """Return the stored Mermaid diagram, generating it on demand if missing."""
    from google.genai import Client

    repo = await session.get(Repository, repo_id)
    if repo is None:
        return None
    if repo.architecture_mermaid:
        _, _ = _parse_stored_diagram(repo.architecture_mermaid)
        return repo.architecture_mermaid

    # Generate on demand.
    llm_client: Client | None = None
    if get_settings().GEMINI_API_KEY:
        llm_client = Client(api_key=get_settings().GEMINI_API_KEY)
    diagram = await generate_architecture_diagram(session, repo_id, llm_client)
    if diagram:
        await session.commit()
    return diagram


@router.get("", response_model=list[RepoResponse])
async def list_repositories(
    session: AsyncSession = Depends(get_db),
) -> list[RepoResponse]:
    """List repositories, newest first."""
    result = await session.execute(
        select(Repository).order_by(Repository.created_at.desc())
    )
    repos = result.scalars().all()
    return [RepoResponse.model_validate(repo) for repo in repos]


@router.get("/{repo_id}", response_model=RepoResponse)
async def get_repository(
    repo_id: UUID = Path(...),
    session: AsyncSession = Depends(get_db),
) -> RepoResponse:
    """Get a single repository by ID (404 if missing)."""
    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    return RepoResponse.model_validate(repo)


@router.post("", response_model=RepoResponse, status_code=202)
async def create_repository(
    body: RepoCreateRequest,
    session: AsyncSession = Depends(get_db),
) -> object:
    """Register a repo and start ingestion (202), or return 200 if ingesting."""
    # TODO(auth): endpoints are unauthenticated; any visitor can ingest any repo.
    try:
        owner, name = parse_github_url(str(body.url))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid GitHub URL")

    token = body.github_token
    try:
        async with GitHubService(token=token) as github:
            info = await github.get_repo_info(owner, name, token=token)
    except RepoNotFoundError:
        raise HTTPException(
            status_code=404,
            detail="Repository not found or not accessible (private repos require a valid token)",
        )
    except GitHubAuthError:
        raise HTTPException(status_code=401, detail="Invalid or missing GitHub token")
    except GitHubRateLimitError as exc:
        detail = "GitHub rate limit exceeded"
        if exc.reset_at:
            detail += f", resets at {exc.reset_at}"
        raise HTTPException(status_code=429, detail=detail)
    except RepoTooLargeError:
        raise HTTPException(status_code=413, detail="Repository is too large to index")
    except GitHubError:
        raise HTTPException(status_code=502, detail="GitHub API error")

    canonical_owner, canonical_name = info.owner, info.name

    result = await session.execute(
        select(Repository).where(
            Repository.owner == canonical_owner,
            Repository.name == canonical_name,
        )
    )
    repo = result.scalar_one_or_none()
    if repo is None:
        repo = Repository(
            owner=canonical_owner,
            name=canonical_name,
            url=info.html_url or str(body.url),
            default_branch=info.default_branch,
            status="pending",
        )
        session.add(repo)
        await session.flush()
    else:
        repo.url = info.html_url or str(body.url)
        repo.default_branch = info.default_branch
        repo.status = "pending"
        repo.error_message = None
        repo.architecture_mermaid = None
    await session.commit()
    await session.refresh(repo)

    if is_ingesting(repo.id):
        return JSONResponse(
            status_code=200,
            content=RepoResponse.model_validate(repo).model_dump(mode="json"),
        )

    # Try ARQ background job first; fall back to in-memory ingestion.
    enqueued = await _enqueue_ingest_job(
        repo.id,
        canonical_owner,
        canonical_name,
        token,
        branch=info.default_branch,
        max_files=body.max_files,
    )
    if not enqueued:
        started = await start_ingestion(
            repo.id,
            canonical_owner,
            canonical_name,
            token,
            branch=info.default_branch,
            max_files=body.max_files,
        )
        if not started:
            return JSONResponse(
                status_code=200,
                content=RepoResponse.model_validate(repo).model_dump(mode="json"),
            )

    return RepoResponse.model_validate(repo)


def _terminal_event(repo: Repository) -> IngestionEvent:
    stage = cast(Literal["indexed", "failed"], repo.status)
    if repo.status == "failed":
        message = repo.error_message or "Ingestion failed"
    else:
        message = f"Indexed ({repo.file_count} files, {repo.chunk_count} chunks)"
    return IngestionEvent(
        stage=stage, message=message, progress=1.0, repo_id=repo.id
    )


@router.get("/{repo_id}/events")
async def repo_events(
    repo_id: UUID,
    request: Request,
    session: AsyncSession = Depends(get_db),
):
    """SSE stream of ingestion progress events for a repo."""
    # TODO(auth): endpoints are unauthenticated.
    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    settings = get_settings()
    bus = get_bus()
    live = is_ingesting(repo_id)

    if repo.status in ("indexed", "failed") and not live:
        async def terminal() -> AsyncIterator[dict]:
            yield {"event": "progress", "data": _terminal_event(repo).model_dump_json()}

        return EventSourceResponse(
            terminal(), ping=settings.SSE_HEARTBEAT_SECONDS
        )

    async def event_stream() -> AsyncIterator[dict]:
        async for event in bus.subscribe(repo_id):
            yield {"event": "progress", "data": event.model_dump_json()}

    return EventSourceResponse(
        event_stream(), ping=settings.SSE_HEARTBEAT_SECONDS
    )


@router.get("/{repo_id}/tree")
async def repo_tree(
    repo_id: UUID,
    session: AsyncSession = Depends(get_db),
):
    """Flat list of indexed files plus a nested folder/file tree."""
    # TODO(auth): endpoints are unauthenticated.
    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    result = await session.execute(
        select(
            CodeChunk.file_path,
            CodeChunk.language,
            func.count().label("n"),
        )
        .where(CodeChunk.repo_id == repo_id)
        .group_by(CodeChunk.file_path, CodeChunk.language)
        .order_by(CodeChunk.file_path)
    )
    rows = result.all()
    flat = [
        {"file_path": r[0], "language": r[1], "chunk_count": int(r[2])}
        for r in rows
    ]
    return {"flat": flat, "tree": _build_tree(flat)}


def _build_tree(flat: list[dict]) -> list[dict]:
    root: dict = {"name": "", "type": "root", "children": []}
    for entry in flat:
        parts = entry["file_path"].split("/")
        node = root
        for i, part in enumerate(parts):
            is_file = i == len(parts) - 1
            child = next(
                (c for c in node["children"] if c.get("name") == part), None
            )
            if child is None:
                if is_file:
                    child = {
                        "name": part,
                        "type": "file",
                        "path": entry["file_path"],
                        "language": entry["language"],
                        "chunk_count": entry["chunk_count"],
                    }
                else:
                    child = {"name": part, "type": "folder", "children": []}
                node["children"].append(child)
            node = child

    def _sort(node: dict) -> None:
        children = node.get("children")
        if children:
            children.sort(key=lambda c: (c["type"] != "folder", c["name"]))
            for c in children:
                _sort(c)

    _sort(root)
    return root["children"]


@router.get("/{repo_id}/file")
async def repo_file(
    repo_id: UUID,
    path: str = Query(..., description="File path within the repo"),
    start: int = Query(1, ge=1),
    end: int | None = Query(None, ge=1),
    session: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """Return a slice of a file's content fetched from GitHub.

    Only paths that exist in code_chunks for the repo are allowed.
    """
    # TODO(auth): endpoints are unauthenticated.
    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    if ".." in path or path.startswith("/") or path.startswith("\\"):
        raise HTTPException(status_code=400, detail="Invalid file path")

    # Validate the path is indexed for this repo (prevents arbitrary fetches).
    result = await session.execute(
        select(CodeChunk.id)
        .where(CodeChunk.repo_id == repo_id, CodeChunk.file_path == path)
        .limit(1)
    )
    if result.first() is None:
        raise HTTPException(
            status_code=404, detail="File is not indexed in this repository"
        )

    cache_key = (repo_id, path)
    now = time.time()
    cached = _FILE_CACHE.get(cache_key)
    if cached is not None and now - cached[0] < _FILE_CACHE_TTL_SECONDS:
        file_data = cached[1]
    else:
        token = request.headers.get("x-github-token") if request else None
        try:
            async with GitHubService(token=token) as github:
                fetched = await github.fetch_file_content(
                    repo.owner, repo.name, path, repo.default_branch, token=token
                )
        except RepoNotFoundError:
            raise HTTPException(status_code=404, detail="Repository not found on GitHub")
        except GitHubAuthError:
            raise HTTPException(status_code=401, detail="Invalid GitHub token")
        except GitHubRateLimitError as exc:
            detail = "GitHub rate limit exceeded"
            if exc.reset_at:
                detail += f", resets at {exc.reset_at}"
            raise HTTPException(status_code=429, detail=detail)
        except GitHubError:
            raise HTTPException(status_code=502, detail="GitHub API error")

        if fetched is None:
            raise HTTPException(
                status_code=404, detail="File not found or not readable on GitHub"
            )

        file_data = {
            "language": fetched.language,
            "content": fetched.content,
            "total_lines": len(fetched.content.split("\n")),
        }
        _FILE_CACHE[cache_key] = (now, file_data)
        if len(_FILE_CACHE) > _FILE_CACHE_MAX_ENTRIES:
            oldest = min(_FILE_CACHE, key=lambda k: _FILE_CACHE[k][0])
            del _FILE_CACHE[oldest]

    total_lines = file_data["total_lines"]
    s = max(1, min(start, total_lines))
    e = end if end is not None else total_lines
    e = max(s, min(e, total_lines))
    lines = file_data["content"].split("\n")
    content = "\n".join(lines[s - 1 : e])

    return {
        "path": path,
        "language": file_data["language"],
        "content": content,
        "start": s,
        "end": e,
        "total_lines": total_lines,
    }


@router.delete("/{repo_id}", status_code=204)
async def delete_repository(
    repo_id: UUID,
    session: AsyncSession = Depends(get_db),
):
    """Delete a repository and its chunks. 409 if ingestion is running."""
    # TODO(auth): endpoints are unauthenticated.
    if is_ingesting(repo_id):
        raise HTTPException(status_code=409, detail="Ingestion is running")
    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    await session.delete(repo)
    await session.commit()
    return Response(status_code=204)


def _parse_stored_diagram(text: str | None) -> tuple[str | None, str | None]:
    """Split stored ``%% source: llm|fallback`` marker from the Mermaid body."""
    if not text:
        return None, None
    if text.startswith(DIAGRAM_SOURCE_MARKER + " "):
        first_line, _, rest = text.partition("\n")
        source = first_line[len(DIAGRAM_SOURCE_MARKER):].strip()
        return rest, source
    return text, None


@router.get("/{repo_id}/diagram")
async def repo_diagram(
    repo_id: UUID,
    session: AsyncSession = Depends(get_db),
):
    """Return the stored Mermaid diagram and its source (llm/fallback)."""
    # TODO(auth): endpoints are unauthenticated.
    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    if repo.architecture_mermaid is None:
        raise HTTPException(status_code=404, detail="No diagram yet")
    mermaid, source = _parse_stored_diagram(repo.architecture_mermaid)
    return {"mermaid": mermaid, "source": source}


@router.post("/{repo_id}/diagram/regenerate")
async def repo_diagram_regenerate(
    repo_id: UUID,
    session: AsyncSession = Depends(get_db),
):
    """Regenerate the architecture diagram (LLM with deterministic fallback)."""
    # TODO(auth): endpoints are unauthenticated.
    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    llm_client: Client | None = None
    if get_settings().GEMINI_API_KEY:
        llm_client = Client(api_key=get_settings().GEMINI_API_KEY)
    diagram = await generate_architecture_diagram(session, repo_id, llm_client)
    if diagram is None:
        raise HTTPException(
            status_code=404, detail="No diagram could be generated (repository not indexed)"
        )
    await session.commit()
    mermaid, source = _parse_stored_diagram(repo.architecture_mermaid)
    return {"mermaid": mermaid, "source": source}


@router.get("/{repo_id}/status")
async def repo_status(
    repo_id: UUID,
    request: Request,
    session: AsyncSession = Depends(get_db),
):
    """SSE stream of real-time ingestion progress via Redis Pub/Sub.

    Subscribes to channel ``ingestion:progress:{repo_id}`` and forwards each
    progress event as an SSE ``progress`` event. If the repo is already in a
    terminal state (indexed/failed), sends the terminal event once and
    completes.
    """
    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    settings = get_settings()
    return EventSourceResponse(
        _status_event_stream(repo_id, session, request),
        ping=settings.SSE_HEARTBEAT_SECONDS,
    )


@router.get("/{repo_id}/architecture")
async def repo_architecture(
    repo_id: UUID,
    session: AsyncSession = Depends(get_db),
):
    """Return a Mermaid.js system architecture diagram for the repository.

    Analyzes the repository file tree and key files (imports, directories,
    languages) to generate a ``flowchart TD`` diagram. Returns the stored
    diagram if already generated, otherwise generates it on demand (LLM with
    deterministic fallback).
    """
    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    diagram = await _get_or_generate_architecture(repo_id, session)
    if diagram is None:
        raise HTTPException(
            status_code=404,
            detail="No architecture diagram could be generated (repository not indexed)",
        )
    mermaid, source = _parse_stored_diagram(diagram)
    return {"mermaid": mermaid, "source": source}
