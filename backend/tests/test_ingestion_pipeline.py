"""Tests for the ingestion pipeline with fakes (no network, no DB)."""

import asyncio
import logging
from uuid import uuid4

import httpx
import pytest

from app.services.chunker_service import CodeChunkData
from app.services.github_service import (
    FetchEvent,
    FetchedFile,
    RepoNotFoundError,
)
from app.services.rag_service import EmbeddingError, EmbeddingService
from app.core.config import get_settings
import app.services.ingestion_service as ingestion_service
from app.services.ingestion_service import (
    IngestionEvent,
    run_ingestion,
    start_ingestion,
    is_ingesting,
)


class FakeBus:
    def __init__(self):
        self.published: list[IngestionEvent] = []

    def publish(self, event: IngestionEvent) -> None:
        self.published.append(event)

    async def subscribe(self, repo_id):  # pragma: no cover - not used here
        if False:
            yield


class FakeGitHubService:
    def __init__(self, token=None, client=None):
        self.token = token
        self.files: list[FetchedFile] = []
        self.zero_files = False
        self.raise_on_info: BaseException | None = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def iter_repo_files(
        self, owner, name, branch=None, token=None, max_files=None
    ):
        if self.raise_on_info is not None:
            raise self.raise_on_info
        yield FetchEvent(
            kind="repo_info", message="resolved owner/name", current=0, total=0
        )
        total = 0 if self.zero_files else len(self.files)
        yield FetchEvent(kind="tree", message=f"{total} files", current=0, total=total)
        for i, f in enumerate(self.files, start=1):
            yield FetchEvent(
                kind="file",
                message=f"fetched {f.path}",
                current=i,
                total=total,
                file=f,
            )
        yield FetchEvent(kind="done", message="finished", current=total, total=total)


class FakeEmbeddingService:
    last_texts: list[str] | None = None

    async def embed_documents(self, texts, on_progress=None, on_retry=None, on_throttle=None):
        FakeEmbeddingService.last_texts = list(texts)
        total = max(1, (len(texts) + 50 - 1) // 50)
        if on_progress:
            for done in range(1, total + 1):
                on_progress(done, total)
        return [[0.1] * 768 for _ in texts]

    @staticmethod
    def build_embedding_text(file_path, language, symbol_name, code):
        return f"{file_path}|{language}|{symbol_name}|{code}"


class FakeStore:
    def __init__(self):
        self.calls: list[tuple] = []

    async def __call__(self, session, repo_id, chunks, embeddings):
        self.calls.append((repo_id, list(chunks), list(embeddings)))
        return len(chunks)


SHARED_BUS = FakeBus()
SHARED_GH = FakeGitHubService()
SHARED_EMBED = FakeEmbeddingService()
SHARED_STORE = FakeStore()


async def _no_update(*a, **k):
    return None


async def _fake_diagram(session, repo_id, llm_client):
    return None


async def _fake_chunk_files(files):
    return [
        CodeChunkData(
            file_path=f.path,
            start_line=1,
            end_line=2,
            language=f.language,
            chunk_type="function",
            symbol_name="fn",
            code_snippet=f.content,
        )
        for f in files
    ]


@pytest.fixture
def bus():
    ingestion_service._SHARED_BUS = SHARED_BUS
    SHARED_BUS.published.clear()
    return SHARED_BUS


@pytest.fixture(autouse=True)
def patch_services(monkeypatch, bus):
    # Recreate the semaphore on each test's event loop (module-level semaphore
    # would bind to a previous loop under pytest-asyncio function scope).
    ingestion_service._ingest_semaphore = None
    SHARED_GH.files = []
    SHARED_GH.zero_files = False
    SHARED_GH.raise_on_info = None
    SHARED_EMBED.last_texts = None
    SHARED_STORE.calls = []

    def make_gh(token=None, client=None):
        gh = FakeGitHubService(token=token)
        gh.files = list(SHARED_GH.files)
        gh.zero_files = SHARED_GH.zero_files
        gh.raise_on_info = SHARED_GH.raise_on_info
        return gh

    monkeypatch.setattr(ingestion_service, "GitHubService", make_gh)
    monkeypatch.setattr(
        ingestion_service, "EmbeddingService", FakeEmbeddingService
    )
    monkeypatch.setattr(ingestion_service, "chunk_files", _fake_chunk_files)
    monkeypatch.setattr(ingestion_service, "store_chunks", SHARED_STORE)
    monkeypatch.setattr(ingestion_service, "_update_repo", _no_update)
    monkeypatch.setattr(
        ingestion_service, "generate_architecture_diagram", _fake_diagram
    )
    yield SHARED_GH, SHARED_EMBED, SHARED_STORE


@pytest.fixture
def repo_id():
    return uuid4()


@pytest.fixture
def files():
    return [
        FetchedFile("a.py", "sha1", "python", "print('a')\n", 10),
        FetchedFile("b.py", "sha2", "python", "print('b')\n", 10),
    ]


@pytest.mark.asyncio
async def test_happy_path_emits_ordered_events(bus, patch_services, files, repo_id):
    fake_gh, fake_embed, fake_store = patch_services
    fake_gh.files = files

    await run_ingestion(repo_id, "owner", "name", "secret-token-123", branch="main")

    stages = [e.stage for e in bus.published]
    assert stages[0] == "fetching"
    assert "parsing" in stages
    assert "embedding" in stages
    assert stages[-1] == "indexed"

    progress = [e.progress for e in bus.published]
    assert progress == sorted(progress)
    assert progress[-1] == 1.0

    assert len(fake_store.calls) == 1
    assert len(fake_store.calls[0][1]) == 2
    assert len(fake_store.calls[0][2]) == 2

    assert FakeEmbeddingService.last_texts is not None
    assert len(FakeEmbeddingService.last_texts) == 2

    token = "secret-token-123"
    for e in bus.published:
        assert token not in e.message


@pytest.mark.asyncio
async def test_repo_not_found_maps_to_safe_failed_event(
    bus, patch_services, files, repo_id, caplog
):
    fake_gh, _, _ = patch_services
    fake_gh.files = files
    fake_gh.raise_on_info = RepoNotFoundError("not found")

    caplog.set_level(logging.DEBUG)
    await run_ingestion(repo_id, "owner", "name", "secret-token-123")

    failed = [e for e in bus.published if e.stage == "failed"]
    assert len(failed) == 1
    assert failed[0].progress == 1.0
    assert "secret-token-123" not in failed[0].message
    assert "not found" in failed[0].message.lower()
    assert "secret-token-123" not in caplog.text


@pytest.mark.asyncio
async def test_zero_files_fails(bus, patch_services, repo_id):
    fake_gh, _, _ = patch_services
    fake_gh.zero_files = True

    await run_ingestion(repo_id, "owner", "name", "tok")

    failed = [e for e in bus.published if e.stage == "failed"]
    assert len(failed) == 1
    assert failed[0].message == "No supported source files found in this repository"


@pytest.mark.asyncio
async def test_duplicate_job_guard(bus, patch_services, files, repo_id):
    fake_gh, _, _ = patch_services
    fake_gh.files = files

    assert await start_ingestion(repo_id, "o", "n", "t") is True
    assert await start_ingestion(repo_id, "o", "n", "t") is False
    assert is_ingesting(repo_id) is True
    for _ in range(200):
        if not is_ingesting(repo_id):
            break
        await asyncio.sleep(0.02)
    assert not is_ingesting(repo_id)


@pytest.mark.asyncio
async def test_embedder_error_maps_to_unexpected(
    bus, patch_services, files, repo_id, monkeypatch
):
    fake_gh, _, _ = patch_services
    fake_gh.files = files

    async def boom(*a, **k):
        raise Exception("kaboom")

    monkeypatch.setattr(FakeEmbeddingService, "embed_documents", boom)

    await run_ingestion(repo_id, "o", "n", "tok")
    failed = [e for e in bus.published if e.stage == "failed"]
    assert len(failed) == 1
    assert failed[0].message == "Unexpected error during ingestion"


@pytest.mark.asyncio
async def test_embedding_rate_limit_maps_to_readable_failed_event(
    bus, patch_services, files, repo_id, monkeypatch
):
    fake_gh, _, _ = patch_services
    fake_gh.files = files

    async def boom(*a, **k):
        raise EmbeddingError(
            "Embedding API rate limit/quota exceeded. Retry after 30s. "
            "Retry later or index a smaller repository (max_files)."
        )

    monkeypatch.setattr(FakeEmbeddingService, "embed_documents", boom)

    await run_ingestion(repo_id, "o", "n", "tok")
    failed = [e for e in bus.published if e.stage == "failed"]
    assert len(failed) == 1
    msg = failed[0].message.lower()
    assert "rate limit" in msg
    assert "retry later" in msg
    assert "smaller repository" in msg


@pytest.mark.asyncio
async def test_chunks_dropped_when_over_max(bus, patch_services, repo_id):
    fake_gh, _, _ = patch_services
    fake_gh.files = [FetchedFile(f"f{i}.py", "s", "python", "x\n", 1) for i in range(5)]

    settings = get_settings()
    old_max = settings.MAX_CHUNKS_PER_REPO
    settings.MAX_CHUNKS_PER_REPO = 3
    try:
        await run_ingestion(repo_id, "o", "n", "tok")
    finally:
        settings.MAX_CHUNKS_PER_REPO = old_max

    drop_events = [e for e in bus.published if "dropped" in e.message]
    assert len(drop_events) == 1
    assert "dropped 2 low-priority chunks; kept 3" in drop_events[0].message
    assert "(MAX_CHUNKS_PER_REPO=3)" in drop_events[0].message
    # store call should have only the kept chunks
    assert len(SHARED_STORE.calls[0][1]) == 3
    assert SHARED_STORE.calls[0][1][0].file_path == "f0.py"


@pytest.mark.asyncio
async def test_embedding_retry_publishes_progress_event(
    bus, patch_services, files, repo_id, monkeypatch
):
    fake_gh, _, _ = patch_services
    fake_gh.files = files

    async def embed_with_retry(self, texts, on_progress=None, on_retry=None, on_throttle=None):
        if on_retry:
            on_retry(5.0)
        return [[0.1] * 768 for _ in texts]

    monkeypatch.setattr(FakeEmbeddingService, "embed_documents", embed_with_retry)

    await run_ingestion(repo_id, "o", "n", "tok")
    retry_events = [e for e in bus.published if "retrying" in e.message.lower()]
    assert len(retry_events) == 1
    assert "5s" in retry_events[0].message


@pytest.mark.asyncio
async def test_real_embed_batch_429_never_recovers_raises_embedding_error(
    monkeypatch,
):
    settings = get_settings()
    old_key = settings.GEMINI_API_KEY
    old_retries = settings.EMBED_MAX_RETRIES
    old_interval = settings.EMBED_MIN_INTERVAL_SECONDS
    settings.GEMINI_API_KEY = "test-key"
    settings.EMBED_MAX_RETRIES = 1  # single attempt: fail fast, no sleep
    settings.EMBED_MIN_INTERVAL_SECONDS = 0.0
    try:
        svc = EmbeddingService()

        class FakeResp:
            status_code = 429
            headers = {"retry-after": "60"}

        class FakeRequest:
            pass

        async def fake_embed_content(model, contents, config):
            raise httpx.HTTPStatusError(
                "429", request=FakeRequest(), response=FakeResp()
            )

        monkeypatch.setattr(
            svc._client.aio.models, "embed_content", fake_embed_content
        )

        with pytest.raises(EmbeddingError) as excinfo:
            await svc._embed_batch(["a"], "RETRIEVAL_DOCUMENT")
        msg = str(excinfo.value).lower()
        assert "rate limit" in msg
        assert "retry later" in msg
        assert "smaller repository" in msg
    finally:
        settings.GEMINI_API_KEY = old_key
        settings.EMBED_MAX_RETRIES = old_retries
        settings.EMBED_MIN_INTERVAL_SECONDS = old_interval
