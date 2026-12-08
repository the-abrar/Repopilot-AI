"""RepoPilot AI FastAPI application â€” Phase 4 (ingestion, chat, diagrams)."""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse  # noqa: F401  (Phase 4 SSE)
from sqlalchemy import update

from app.api import routes_chat, routes_repo, routes_webhook
from app.core.config import get_settings
from app.core.database import async_session_factory, dispose_engine, init_db
from app.models.schemas import HealthResponse, Repository
from app.services.ingestion_service import _running_jobs

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Application lifespan: init DB, recover interrupted repos, cancel jobs on shutdown."""
    logging.basicConfig(level=get_settings().LOG_LEVEL.upper())
    try:
        try:
        await init_db()
    except Exception as exc:
        logger.warning("Database startup check skipped/deferred: %s", exc)
        # Startup recovery: repos left in a transient status after a restart
        # can never complete, so mark them failed.
        async with async_session_factory() as session:
            async with session.begin():
                await session.execute(
                    update(Repository)
                    .where(
                        Repository.status.in_(
                            ["fetching", "parsing", "embedding"]
                        )
                    )
                    .values(
                        status="failed",
                        error_message="Interrupted by server restart",
                    )
                )
        logger.info("Database initialized and pgvector extension enabled")
    except Exception as exc:  # noqa: BLE001 â€” fail fast on DB unreachable
        logger.error("Database initialization failed: %s", exc)
        raise
    yield
    # Shutdown: cancel running ingestion tasks gracefully.
    for task in list(_running_jobs.values()):
        task.cancel()
    if _running_jobs:
        await asyncio.gather(*_running_jobs.values(), return_exceptions=True)
    await dispose_engine()
    logger.info("Database engine disposed")


app = FastAPI(
    title="RepoPilot AI",
    version="0.1.0",
    lifespan=lifespan,
)

settings = get_settings()

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def request_id_middleware(
    request: Request, call_next
) -> object:
    """Attach an X-Request-ID header to every response."""
    request_id = str(uuid.uuid4())
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response


@app.exception_handler(Exception)
async def global_exception_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    """Return a JSON error response with the request ID."""
    request_id = request.headers.get("x-request-id", str(uuid.uuid4()))
    logger.exception("Unhandled exception: %s", exc)
    return JSONResponse(
        status_code=500,
        content={"detail": str(exc) or "Internal server error", "request_id": request_id},
    )


app.include_router(routes_repo.router)
app.include_router(routes_chat.router)
app.include_router(routes_webhook.router)
app.include_router(routes_webhook.reviews_router)


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """Health check with database connectivity and embedding dimension."""
    from sqlalchemy import text

    database_ok = False
    async with async_session_factory() as session:
        try:
            await session.execute(text("SELECT 1"))
            database_ok = True
        except Exception:  # noqa: BLE001
            database_ok = False

    return HealthResponse(
        status="ok" if database_ok else "degraded",
        environment=settings.ENVIRONMENT,
        database=database_ok,
        embedding_dim=settings.EMBEDDING_DIM,
    )

