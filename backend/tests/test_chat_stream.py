"""Tests for the streaming chat endpoint (no network, no real LLM)."""

import json
from typing import Literal
from uuid import uuid4

import httpx
import pytest
from httpx import ASGITransport, TransportError

from app.main import app
from app.core.database import get_db
from app.api import routes_chat
from app.services import chat_service
from app.services.rag_service import SearchHit


class _FakeRepo:
    def __init__(self, status="indexed", repo_id=None):
        self.id = repo_id or uuid4()
        self.owner = "o"
        self.name = "n"
        self.status = status


def _make_repo(status="indexed", repo_id=None):
    return _FakeRepo(status=status, repo_id=repo_id)


class FakeSession:
    def __init__(self, repo):
        self.repo = repo

    async def get(self, cls, ident):
        return self.repo

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakeChunk:
    def __init__(self, text):
        self.text = text


class FakeLLMClient:
    def __init__(self, pieces, fail_once=False, fail_after_first=False):
        self.pieces = list(pieces)
        self.fail_once = fail_once
        self.fail_after_first = fail_after_first
        self.calls = 0
        self.emitted_first = False

    class _Models:
        def __init__(self, outer):
            self._outer = outer

        async def generate_content_stream(self, model, contents, config):
            outer = self._outer
            outer.calls += 1
            if outer.fail_once and outer.calls == 1:
                raise TransportError("boom")
            for i, piece in enumerate(outer.pieces):
                yield FakeChunk(piece)
                if outer.fail_after_first and i == 0:
                    raise TransportError("mid-stream boom")

    class _AIO:
        def __init__(self, outer):
            self.models = FakeLLMClient._Models(outer)

    @property
    def aio(self):
        return FakeLLMClient._AIO(self)


class FakeEmbedder:
    pass


class FakeReranker:
    pass


async def _fake_hybrid_search(session, repo_id, question, embedder, reranker, top_n=None):
    return _fake_hybrid_search.hits


_fake_hybrid_search.hits = []


async def _collect_sse_events(response):
    events = []
    current = {}
    async for line in response.aiter_lines():
        line = line.strip()
        if line.startswith("event:"):
            current["event"] = line[len("event:"):].strip()
        elif line.startswith("data:"):
            current["data"] = json.loads(line[len("data:"):].strip())
        elif line == "":
            if current:
                events.append(dict(current))
                current = {}
    if current:
        events.append(dict(current))
    return events


def make_get_db(repo):
    async def gen():
        yield FakeSession(repo)
    return gen


@pytest.fixture
async def client(monkeypatch):
    repo_id = uuid4()
    repo = _make_repo(status="indexed", repo_id=repo_id)

    llm = FakeLLMClient(["Hello ", "world!"])
    overrides = {
        get_db: make_get_db(repo),
        routes_chat.get_embedder: lambda: FakeEmbedder(),
        routes_chat.get_reranker: lambda: FakeReranker(),
        routes_chat.get_llm_client: lambda: llm,
    }
    for dep, fake in overrides.items():
        app.dependency_overrides[dep] = fake
    monkeypatch.setattr(chat_service, "hybrid_search", _fake_hybrid_search)

    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac, repo_id, llm

    app.dependency_overrides.clear()
    monkeypatch.undo()


@pytest.mark.asyncio
async def test_stream_order_sources_tokens_citations_done(client):
    ac, repo_id, llm = client
    _fake_hybrid_search.hits = [
        SearchHit(
            chunk_id=uuid4(),
            file_path="src/foo.py",
            start_line=10,
            end_line=20,
            language="python",
            chunk_type="function",
            symbol_name="foo",
            code_snippet="def foo():\n    pass\n",
            rerank_score=0.9,
        )
    ]

    resp = await ac.post(
        f"/api/chat/{repo_id}/stream",
        json={"question": "How does foo work?", "history": []},
    )
    assert resp.status_code == 200
    events = await _collect_sse_events(resp)
    kinds = [e["event"] for e in events]
    assert kinds == ["sources", "token", "token", "citations", "done"]
    assert events[0]["data"]["sources"][0]["file_path"] == "src/foo.py"
    assert events[-1]["data"]["finish_reason"] == "stop"
    assert events[-1]["data"]["answer_chars"] == len("Hello world!")


@pytest.mark.asyncio
async def test_no_hits_path(client):
    ac, repo_id, llm = client
    _fake_hybrid_search.hits = []

    resp = await ac.post(
        f"/api/chat/{repo_id}/stream",
        json={"question": "nothing here", "history": []},
    )
    events = await _collect_sse_events(resp)
    kinds = [e["event"] for e in events]
    assert kinds == ["sources", "token", "done"]
    assert events[0]["data"]["sources"] == []
    assert "No relevant code" in events[1]["data"]["text"]
    assert llm.calls == 0  # no LLM call


@pytest.mark.asyncio
async def test_404_missing_repo(client):
    ac, repo_id, _ = client
    app.dependency_overrides[get_db] = make_get_db(None)
    try:
        resp = await ac.post(
            f"/api/chat/{uuid4()}/stream",
            json={"question": "q", "history": []},
        )
        assert resp.status_code == 404
    finally:
        app.dependency_overrides[get_db] = make_get_db(_make_repo())


@pytest.mark.asyncio
async def test_409_not_indexed(client):
    ac, repo_id, _ = client
    app.dependency_overrides[get_db] = make_get_db(_make_repo(status="pending"))
    try:
        resp = await ac.post(
            f"/api/chat/{repo_id}/stream",
            json={"question": "q", "history": []},
        )
        assert resp.status_code == 409
    finally:
        app.dependency_overrides[get_db] = make_get_db(_make_repo())


@pytest.mark.asyncio
async def test_question_too_long_422(client):
    ac, repo_id, _ = client
    resp = await ac.post(
        f"/api/chat/{repo_id}/stream",
        json={"question": "x" * 2001, "history": []},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_llm_retry_before_first_token_then_success(client, monkeypatch):
    ac, repo_id, _ = client
    _fake_hybrid_search.hits = [
        SearchHit(
            chunk_id=uuid4(),
            file_path="src/foo.py",
            start_line=10,
            end_line=20,
            language="python",
            chunk_type="function",
            symbol_name="foo",
            code_snippet="def foo():\n    pass\n",
            rerank_score=0.9,
        )
    ]
    llm = FakeLLMClient(["ok"], fail_once=True)
    app.dependency_overrides[routes_chat.get_llm_client] = lambda: llm
    try:
        resp = await ac.post(
            f"/api/chat/{repo_id}/stream",
            json={"question": "q", "history": []},
        )
        events = await _collect_sse_events(resp)
        assert any(e["event"] == "token" for e in events)
        assert llm.calls == 2  # retried once
    finally:
        app.dependency_overrides[routes_chat.get_llm_client] = lambda: FakeLLMClient(
            ["Hello ", "world!"]
        )
        _fake_hybrid_search.hits = []


@pytest.mark.asyncio
async def test_llm_error_after_first_token(client):
    ac, repo_id, _ = client
    _fake_hybrid_search.hits = [
        SearchHit(
            chunk_id=uuid4(),
            file_path="src/foo.py",
            start_line=10,
            end_line=20,
            language="python",
            chunk_type="function",
            symbol_name="foo",
            code_snippet="def foo():\n    pass\n",
            rerank_score=0.9,
        )
    ]
    llm = FakeLLMClient(["partial "], fail_after_first=True)
    app.dependency_overrides[routes_chat.get_llm_client] = lambda: llm
    try:
        resp = await ac.post(
            f"/api/chat/{repo_id}/stream",
            json={"question": "q", "history": []},
        )
        events = await _collect_sse_events(resp)
        kinds = [e["event"] for e in events]
        assert "token" in kinds
        assert "error" in kinds
        assert "done" not in kinds
    finally:
        app.dependency_overrides[routes_chat.get_llm_client] = lambda: FakeLLMClient(
            ["Hello ", "world!"]
        )
        _fake_hybrid_search.hits = []


@pytest.mark.asyncio
async def test_invalid_citation_flagged(client):
    ac, repo_id, llm = client
    # LLM emits an answer citing a wrong path and out-of-range lines.
    llm.pieces = [
        "See [src/foo.py:10-20] but also [other/x.py:1-2] and [src/foo.py:50-60]."
    ]
    _fake_hybrid_search.hits = [
        SearchHit(
            chunk_id=uuid4(),
            file_path="src/foo.py",
            start_line=10,
            end_line=20,
            language="python",
            chunk_type="function",
            symbol_name="foo",
            code_snippet="def foo():\n    pass\n",
            rerank_score=0.9,
        )
    ]

    resp = await ac.post(
        f"/api/chat/{repo_id}/stream",
        json={"question": "q", "history": []},
    )
    events = await _collect_sse_events(resp)
    citations = next(e for e in events if e["event"] == "citations")["data"]
    valid = {(v["file_path"], v["start_line"], v["end_line"]) for v in citations["valid"]}
    assert ("src/foo.py", 10, 20) in valid
    assert "[other/x.py:1-2]" in citations["invalid"]
    assert "[src/foo.py:50-60]" in citations["invalid"]
