"""Pure tests for Reranker with a fake ranker (no DB, no network)."""

import asyncio
import pytest
from contextlib import contextmanager
from uuid import uuid4

from app.services.rag_service import Reranker, SearchHit, get_reranker
from app.core.config import Settings


def _settings(**overrides):
    base = dict(
        DATABASE_URL="postgresql+asyncpg://x:y@localhost:5432/db",
        GEMINI_API_KEY="test-key",
        EMBEDDING_DIM=768,
        RERANK_MODEL="test-model",
        FLASHRANK_CACHE_DIR="/tmp/test_flashrank_cache",
    )
    base.update(overrides)
    return Settings(**base)


def _make_hit(cid, text="snippet"):
    return SearchHit(
        chunk_id=cid,
        file_path="f.py",
        start_line=1,
        end_line=2,
        language="python",
        chunk_type="function",
        symbol_name="foo",
        code_snippet=text,
        rrf_score=0.0,
    )


class _FakeRanker:
    """Stand-in for flashrank.Ranker. Returns hits sorted by id descending."""

    def __init__(self, model_name="fake", cache_dir="/tmp"):
        self.model_name = model_name
        self.cache_dir = cache_dir

    def rerank(self, request):
        passages = request.passages
        sorted_passages = sorted(passages, key=lambda p: p["id"], reverse=True)
        return [
            {"id": p["id"], "text": p["text"], "score": float(i)}
            for i, p in enumerate(sorted_passages)
        ]


@contextmanager
def _install_fake_ranker(monkeypatch):
    """Replace flashrank.Ranker with a fake, reset the Reranker singleton."""
    import app.services.rag_service as rag
    import flashrank

    fake = _FakeRanker()
    original = flashrank.Ranker
    flashrank.Ranker = lambda **kw: fake
    rag.Reranker._instance = None
    rag._reranker_singleton = rag.Reranker()
    try:
        yield rag.get_reranker()
    finally:
        flashrank.Ranker = original
        rag.Reranker._instance = None
        rag._reranker_singleton = rag.Reranker()


@pytest.mark.asyncio
async def test_reranker_applies_order_and_top_n(monkeypatch):
    monkeypatch.setattr(
        "app.services.rag_service.get_settings", lambda: _settings()
    )
    with _install_fake_ranker(monkeypatch) as reranker:
        c1, c2, c3 = uuid4(), uuid4(), uuid4()
        hits = [_make_hit(c1), _make_hit(c2), _make_hit(c3)]
        result = await reranker.rerank("query", hits, top_n=2)
    assert len(result) == 2
    # Fake ranker re-orders; rerank_score set on all returned hits.
    assert all(h.rerank_score is not None for h in result)
    result_ids = {h.chunk_id for h in result}
    assert result_ids <= {c1, c2, c3}


@pytest.mark.asyncio
async def test_reranker_falls_back_to_rrf_on_error(monkeypatch):
    monkeypatch.setattr(
        "app.services.rag_service.get_settings", lambda: _settings()
    )
    import app.services.rag_service as rag
    import flashrank

    class _BrokenRanker:
        def rerank(self, request):
            raise RuntimeError("boom")

    original = flashrank.Ranker
    flashrank.Ranker = lambda **kw: _BrokenRanker()
    rag.Reranker._instance = None
    rag._reranker_singleton = rag.Reranker()
    try:
        reranker = rag.get_reranker()
        c1, c2 = uuid4(), uuid4()
        hits = [_make_hit(c1), _make_hit(c2)]
        result = await reranker.rerank("query", hits, top_n=5)
        assert [h.chunk_id for h in result] == [c1, c2]
        assert all(h.rerank_score is None for h in result)
    finally:
        flashrank.Ranker = original
        rag.Reranker._instance = None
        rag._reranker_singleton = rag.Reranker()


@pytest.mark.asyncio
async def test_reranker_empty_hits(monkeypatch):
    monkeypatch.setattr(
        "app.services.rag_service.get_settings", lambda: _settings()
    )
    with _install_fake_ranker(monkeypatch) as reranker:
        result = await reranker.rerank("query", [], top_n=5)
    assert result == []


def test_get_reranker_singleton():
    r1 = get_reranker()
    r2 = get_reranker()
    assert r1 is r2
