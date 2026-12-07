"""Pure tests for EmbeddingService (no DB, no network; fake genai client)."""

import asyncio
import pytest

from app.services.rag_service import (
    EmbeddingService,
    ConfigError,
    EmbeddingDimensionError,
    EmbeddingError,
)
from app.core.config import Settings


def _settings(**overrides):
    base = dict(
        DATABASE_URL="postgresql+asyncpg://x:y@localhost:5432/db",
        GEMINI_API_KEY="test-key",
        EMBEDDING_DIM=768,
        EMBED_BATCH_SIZE=2,
        EMBED_CONCURRENCY=2,
        EMBED_MAX_RETRIES=3,
        EMBED_MAX_CHARS=100,
    )
    base.update(overrides)
    return Settings(**base)


# ---------------------------------------------------------------------------
# l2_normalize
# ---------------------------------------------------------------------------

def test_l2_normalize_unit_vector():
    vec = [3.0, 4.0]
    normed = EmbeddingService.l2_normalize(vec)
    assert abs(sum(v * v for v in normed) - 1.0) < 1e-9
    assert normed == [0.6, 0.8]


def test_l2_normalize_zero_vector():
    vec = [0.0, 0.0, 0.0]
    assert EmbeddingService.l2_normalize(vec) == [0.0, 0.0, 0.0]


def test_l2_normalize_preserves_values():
    vec = [1.0, 2.0, 2.0]
    normed = EmbeddingService.l2_normalize(vec)
    # norm = 3
    assert normed == pytest.approx([1 / 3, 2 / 3, 2 / 3])


# ---------------------------------------------------------------------------
# build_embedding_text
# ---------------------------------------------------------------------------

def test_build_embedding_text_format():
    text = EmbeddingService.build_embedding_text(
        "src/foo.py", "python", "my_func", "def my_func():\n    pass\n"
    )
    assert text.startswith("File: src/foo.py\n")
    assert "Language: python\n" in text
    assert "Symbol: my_func\n" in text
    assert "\ndef my_func():\n    pass\n" in text
    # Symbol line present
    assert text.split("\n")[2] == "Symbol: my_func"
    # Blank line after symbol
    assert text.split("\n")[3] == ""


def test_build_embedding_text_no_symbol():
    text = EmbeddingService.build_embedding_text(
        "src/foo.py", "python", None, "x = 1\n"
    )
    assert text.startswith("File: src/foo.py\n")
    assert "Language: python\n" in text
    assert "Symbol:" not in text
    # Blank line after Language (no Symbol line)
    lines = text.split("\n")
    assert lines[2] == ""
    assert "x = 1" in text


def test_build_embedding_text_truncation(monkeypatch):
    monkeypatch.setattr(
        "app.services.rag_service.get_settings",
        lambda: _settings(EMBED_MAX_CHARS=50),
    )
    long_code = "x = 1\n" * 200
    text = EmbeddingService.build_embedding_text(
        "src/foo.py", "python", None, long_code
    )
    max_chars = _settings(EMBED_MAX_CHARS=50).EMBED_MAX_CHARS
    assert len(text) <= max_chars


def _get_settings_for_test():
    return _settings(EMBED_MAX_CHARS=100)


# ---------------------------------------------------------------------------
# Fake genai client for embed_documents
# ---------------------------------------------------------------------------

class _FakeEmbedContent:
    """Stand-in for client.aio.models.embed_content."""

    def __init__(self, dim: int = 768, fail_first_n: int = 0,
                 fail_status: int | None = None,
                 track_concurrency: bool = False):
        self.dim = dim
        self.call_count = 0
        self.last_texts: list[str] | None = None
        self._fail_remaining = fail_first_n
        self.fail_status = fail_status
        self.track_concurrency = track_concurrency
        self._current = 0
        self._max_concurrent = 0

    async def __call__(self, *, model, contents, config):
        self.call_count += 1
        self.last_texts = list(contents)
        if self.track_concurrency:
            self._current += 1
            self._max_concurrent = max(self._max_concurrent, self._current)
            await asyncio.sleep(0.01)
            self._current -= 1

        # Simulate transient failure then success.
        if self._fail_remaining > 0:
            self._fail_remaining -= 1
            import httpx
            request = httpx.Request("POST", "https://test/embed")
            response = httpx.Response(
                self.fail_status or 429,
                request=request,
                text="rate limited",
            )
            raise httpx.HTTPStatusError(
                "rate limited", request=request, response=response
            )

        from google.genai import types
        embeddings = []
        for _ in contents:
            vec = [0.1] * self.dim
            embeddings.append(types.ContentEmbedding(values=vec))
        return types.EmbedContentResponse(embeddings=embeddings)


@pytest.mark.asyncio
async def test_embed_documents_order_preserved(monkeypatch):
    monkeypatch.setattr(
        "app.services.rag_service.get_settings", lambda: _settings()
    )
    fake = _FakeEmbedContent(dim=768)
    svc = EmbeddingService()
    svc._client.aio.models.embed_content = fake  # type: ignore[assignment]

    texts = ["text one", "text two", "text three", "text four"]
    vecs = await svc.embed_documents(texts)
    assert len(vecs) == 4
    assert fake.call_count == 2  # batch_size=2, 4 texts -> 2 batches
    # Order preserved: batch 1 = texts[0:2], batch 2 = texts[2:4]
    assert fake.last_texts == ["text three", "text four"]


@pytest.mark.asyncio
async def test_embed_query(monkeypatch):
    monkeypatch.setattr(
        "app.services.rag_service.get_settings", lambda: _settings()
    )
    fake = _FakeEmbedContent(dim=768)
    svc = EmbeddingService()
    svc._client.aio.models.embed_content = fake  # type: ignore[assignment]

    vec = await svc.embed_query("hello world")
    assert len(vec) == 768
    assert fake.call_count == 1


@pytest.mark.asyncio
async def test_embed_documents_concurrency_limit(monkeypatch):
    monkeypatch.setattr(
        "app.services.rag_service.get_settings", lambda: _settings(EMBED_CONCURRENCY=2)
    )
    fake = _FakeEmbedContent(dim=768, track_concurrency=True)
    svc = EmbeddingService()
    svc._client.aio.models.embed_content = fake  # type: ignore[assignment]

    texts = [f"text {i}" for i in range(10)]
    await svc.embed_documents(texts)
    assert fake._max_concurrent <= 2


@pytest.mark.asyncio
async def test_embed_documents_retry_on_429(monkeypatch):
    monkeypatch.setattr(
        "app.services.rag_service.get_settings", lambda: _settings(EMBED_MAX_RETRIES=5)
    )
    fake = _FakeEmbedContent(dim=768, fail_first_n=2, fail_status=429)
    svc = EmbeddingService()
    svc._client.aio.models.embed_content = fake  # type: ignore[assignment]

    vecs = await svc.embed_documents(["hello"])
    assert len(vecs) == 1
    assert fake.call_count == 3  # 2 failures + 1 success


@pytest.mark.asyncio
async def test_embed_documents_no_retry_on_400(monkeypatch):
    monkeypatch.setattr(
        "app.services.rag_service.get_settings", lambda: _settings()
    )
    fake = _FakeEmbedContent(dim=768, fail_first_n=1, fail_status=400)
    svc = EmbeddingService()
    svc._client.aio.models.embed_content = fake  # type: ignore[assignment]

    with pytest.raises(EmbeddingError):
        await svc.embed_documents(["hello"])


@pytest.mark.asyncio
async def test_embedding_dimension_mismatch(monkeypatch):
    monkeypatch.setattr(
        "app.services.rag_service.get_settings", lambda: _settings()
    )
    # Fake returns wrong dimension (128 instead of 768).
    fake = _FakeEmbedContent(dim=128)
    svc = EmbeddingService()
    svc._client.aio.models.embed_content = fake  # type: ignore[assignment]

    with pytest.raises(EmbeddingDimensionError):
        await svc.embed_documents(["hello"])


def test_config_error_no_api_key(monkeypatch):
    monkeypatch.setattr(
        "app.services.rag_service.get_settings",
        lambda: _settings(GEMINI_API_KEY=""),
    )
    with pytest.raises(ConfigError):
        EmbeddingService()


def test_embedding_dimension_validator():
    """EMBEDDING_DIM must equal 768."""
    with pytest.raises(Exception):
        _settings(EMBEDDING_DIM=512)
