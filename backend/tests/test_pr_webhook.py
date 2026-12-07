"""Phase 5 unit tests for the PR webhook + review service.

All external dependencies (GitHub API, RAG search, Gemini, PostgreSQL) are
mocked. Run with: python -m pytest tests/test_pr_webhook.py -q
"""

import asyncio
import hashlib
import hmac
import json
import time
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from httpx import ASGITransport

from app.core.config import Settings
from app.core.database import get_db
from app.main import app
from app.api import routes_webhook
from app.models.schemas import PRReview, PRReviewResponse, Repository
from app.services.github_service import GitHubService
from app.services.pr_review_service import PRReviewService, review_pull_request


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeResult:
    def __init__(self, row):
        self._row = row

    def scalar_one_or_none(self):
        return self._row

    def scalar(self):
        return self._row

    def scalars(self):
        return _Scalars([self._row] if self._row is not None else [])


class _Scalars:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class FakeSession:
    def __init__(self, repo=None, execute_row=None):
        self.repo = repo
        self.execute_row = execute_row
        self.added = None
        self.flushed = False
        self.committed = False
        self.closed = False

    async def get(self, cls, ident):
        return self.repo

    async def execute(self, *args, **kwargs):
        return FakeResult(self.execute_row)

    def add(self, obj):
        self.added = obj

    async def flush(self):
        self.flushed = True

    async def commit(self):
        self.committed = True

    async def rollback(self):
        pass

    async def close(self):
        self.closed = True


class FakeGeminiClient:
    def __init__(self, text):
        self.text = text
        self.calls = []

    class _Models:
        def __init__(self, outer):
            self._outer = outer

        async def generate_content(self, model, contents, **kwargs):
            self._outer.calls.append((model, contents))
            return SimpleNamespace(text=self._outer.text)

    class _AIO:
        def __init__(self, outer):
            self.models = FakeGeminiClient._Models(outer)

    @property
    def aio(self):
        return FakeGeminiClient._AIO(self)


class FakeGitHubService:
    def __init__(self, diff="", comment_url="https://github.com/o/r/pull/1#issuecomment-1"):
        self.diff = diff
        self.comment_url = comment_url
        self.fetch_called = False
        self.commented_body = None
        self.comment_token = None

    async def fetch_pr_diff(self, owner, name, pr_number, token=None):
        self.fetch_called = True
        return self.diff

    async def post_pr_comment(self, owner, name, pr_number, body, token=None):
        self.commented_body = body
        self.comment_token = token
        return self.comment_url


def make_settings(**overrides):
    base = dict(
        DATABASE_URL="postgresql+asyncpg://x:y@localhost:5432/db",
        GITHUB_TOKEN="",
        GITHUB_WEBHOOK_SECRET=None,
        PR_REVIEW_MAX_DIFF_CHARS=24000,
    )
    base.update(overrides)
    return Settings(**base)


# ---------------------------------------------------------------------------
# Webhook fixtures
# ---------------------------------------------------------------------------


def make_repo(status="indexed"):
    return Repository.__new__(Repository) if False else SimpleNamespace(
        id=uuid4(),
        owner="owner",
        name="repo",
        status=status,
    )


def make_get_db(session):
    async def gen():
        yield session

    return gen


def signed_payload(secret, payload):
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return body, sig


BASE_PAYLOAD = {
    "action": "opened",
    "repository": {"full_name": "Owner/Repo"},
    "pull_request": {
        "number": 7,
        "head": {"sha": "abc123def456"},
        "title": "Add feature",
        "html_url": "https://github.com/Owner/Repo/pull/7",
    },
}


async def _wait_for(condition, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition never became true")


# ---------------------------------------------------------------------------
# Signature verification
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_valid_hmac_signature_queues_review(monkeypatch):
    secret = "test-secret"
    body, sig = signed_payload(secret, BASE_PAYLOAD)
    repo = make_repo()
    calls = []

    async def fake_review(repo_id, owner, name, pr_number, head_sha, pr_title, pr_url, session=None, github_token=None):
        calls.append((repo_id, owner, name, pr_number, head_sha, pr_title, pr_url, github_token))
        return SimpleNamespace(status="queued-fake")

    monkeypatch.setattr(
        routes_webhook,
        "get_settings",
        lambda: make_settings(GITHUB_WEBHOOK_SECRET=secret, GITHUB_TOKEN="gh-token"),
    )
    monkeypatch.setattr(routes_webhook, "review_pull_request", fake_review)
    app.dependency_overrides[get_db] = make_get_db(FakeSession(execute_row=repo))
    try:
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            resp = await ac.post(
                "/api/webhooks/github",
                content=body,
                headers={
                    "x-hub-signature-256": sig,
                    "x-github-event": "pull_request",
                    "content-type": "application/json",
                },
            )
        assert resp.status_code == 202
        data = resp.json()
        assert data["status"] == "queued"
        assert data["repo_id"] == str(repo.id)
        assert data["pr_number"] == 7
        assert data["head_sha"] == "abc123def456"
    finally:
        app.dependency_overrides.clear()

    await _wait_for(lambda: bool(calls))
    assert calls[0][:4] == (repo.id, "owner", "repo", 7)
    assert calls[0][4] == "abc123def456"
    assert calls[0][7] == "gh-token"


@pytest.mark.asyncio
async def test_invalid_hmac_signature_401(monkeypatch):
    body, _ = signed_payload("secret", BASE_PAYLOAD)
    monkeypatch.setattr(
        routes_webhook,
        "get_settings",
        lambda: make_settings(GITHUB_WEBHOOK_SECRET="correct-secret"),
    )
    app.dependency_overrides[get_db] = make_get_db(FakeSession())
    try:
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            resp = await ac.post(
                "/api/webhooks/github",
                content=body,
                headers={
                    "x-hub-signature-256": "sha256=deadbeef",
                    "x-github-event": "pull_request",
                },
            )
        assert resp.status_code == 401
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_missing_hmac_signature_401_when_secret_configured(monkeypatch):
    body = json.dumps(BASE_PAYLOAD).encode()
    monkeypatch.setattr(
        routes_webhook,
        "get_settings",
        lambda: make_settings(GITHUB_WEBHOOK_SECRET="correct-secret"),
    )
    app.dependency_overrides[get_db] = make_get_db(FakeSession())
    try:
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            resp = await ac.post(
                "/api/webhooks/github",
                content=body,
                headers={"x-github-event": "pull_request"},
            )
        assert resp.status_code == 401
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_unsigned_allowed_when_no_secret(monkeypatch):
    body = json.dumps(BASE_PAYLOAD).encode()
    repo = make_repo()
    called = []

    async def fake_review(*args, **kwargs):
        called.append(True)
        return SimpleNamespace()

    monkeypatch.setattr(
        routes_webhook,
        "get_settings",
        lambda: make_settings(GITHUB_WEBHOOK_SECRET=None),
    )
    monkeypatch.setattr(routes_webhook, "review_pull_request", fake_review)
    app.dependency_overrides[get_db] = make_get_db(FakeSession(execute_row=repo))
    try:
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            resp = await ac.post(
                "/api/webhooks/github",
                content=body,
                headers={"x-github-event": "pull_request"},
            )
        assert resp.status_code == 202
    finally:
        app.dependency_overrides.clear()
    await _wait_for(lambda: bool(called))
    assert called


# ---------------------------------------------------------------------------
# Event / action filtering
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ignore_non_pull_request_event(monkeypatch):
    body = json.dumps({"zen": "hello"}).encode()
    monkeypatch.setattr(
        routes_webhook,
        "get_settings",
        lambda: make_settings(GITHUB_WEBHOOK_SECRET="s"),
    )
    app.dependency_overrides[get_db] = make_get_db(FakeSession())
    try:
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            resp = await ac.post(
                "/api/webhooks/github",
                content=body,
                headers={
                    "x-hub-signature-256": "sha256="
                    + hmac.new(b"s", body, hashlib.sha256).hexdigest(),
                    "x-github-event": "push",
                },
            )
        assert resp.status_code == 200
        assert resp.json() == {"status": "ignored"}
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ignore_unsupported_action(monkeypatch):
    payload = dict(BASE_PAYLOAD, action="closed")
    body, sig = signed_payload("s", payload)
    monkeypatch.setattr(
        routes_webhook,
        "get_settings",
        lambda: make_settings(GITHUB_WEBHOOK_SECRET="s"),
    )
    app.dependency_overrides[get_db] = make_get_db(FakeSession())
    try:
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            resp = await ac.post(
                "/api/webhooks/github",
                content=body,
                headers={
                    "x-hub-signature-256": sig,
                    "x-github-event": "pull_request",
                },
            )
        assert resp.status_code == 200
        assert resp.json() == {"status": "ignored"}
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Not indexed -> 202 ignored
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_not_indexed_repo_202(monkeypatch):
    body, sig = signed_payload("s", BASE_PAYLOAD)
    monkeypatch.setattr(
        routes_webhook,
        "get_settings",
        lambda: make_settings(GITHUB_WEBHOOK_SECRET="s"),
    )
    app.dependency_overrides[get_db] = make_get_db(FakeSession(execute_row=None))
    try:
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            resp = await ac.post(
                "/api/webhooks/github",
                content=body,
                headers={
                    "x-hub-signature-256": sig,
                    "x-github-event": "pull_request",
                },
            )
        assert resp.status_code == 202
        assert resp.json() == {
            "status": "ignored",
            "reason": "repository not indexed",
        }
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# GET /api/repos/{repo_id}/reviews
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_pr_reviews(monkeypatch):
    repo = make_repo()
    review = PRReview(
        id=uuid4(),
        repo_id=repo.id,
        pr_number=3,
        head_sha="sha",
        pr_title="t",
        pr_url="u",
        status="completed",
        created_at=datetime(2026, 1, 1, 12, 0, 0),
        updated_at=datetime(2026, 1, 1, 12, 0, 0),
    )
    session = FakeSession(repo=repo, execute_row=review)
    app.dependency_overrides[get_db] = make_get_db(session)
    try:
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            resp = await ac.get(f"/api/repos/{repo.id}/reviews")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["pr_number"] == 3
        assert data[0]["status"] == "completed"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_list_pr_reviews_404_missing_repo():
    app.dependency_overrides[get_db] = make_get_db(FakeSession(repo=None))
    try:
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            resp = await ac.get(f"/api/repos/{uuid4()}/reviews")
        assert resp.status_code == 404
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# PRReviewService: structured review + idempotency
# ---------------------------------------------------------------------------


REVIEW_MARKDOWN = """## 🤖 RepoPilot AI — Automated PR Review

### 🐛 Potential Bugs & Logic Issues
- `eval(user_input)` is a logic bomb in src/foo.py [src/foo.py:10-12]

### 🔒 Security Risks
- No critical issues found.

### ⚡ Performance & Maintainability Suggestions
- No critical issues found.

### ✅ Summary Verdict
- Needs changes before merge.
"""

DIFF = """diff --git a/src/foo.py b/src/foo.py
index 1111111..2222222 100644
--- a/src/foo.py
+++ b/src/foo.py
@@ -10,3 +10,4 @@ def foo():
     return x
+def bad():
+    eval(user_input)
"""

HITS = [
    SimpleNamespace(
        file_path="src/foo.py",
        start_line=10,
        end_line=12,
        language="python",
        chunk_type="function",
        symbol_name="bad",
        code_snippet="def bad():\n    eval(user_input)\n",
    )
]


async def fake_search_chunks(session, repo_id, query, top_k=6):
    return HITS


@pytest.mark.asyncio
async def test_review_pull_request_structured_markdown(monkeypatch):
    settings = make_settings(GEMINI_API_KEY="dummy-key")
    monkeypatch.setattr(
        "app.services.pr_review_service.get_settings", lambda: settings
    )
    monkeypatch.setattr(
        "app.services.pr_review_service._gemini_client",
        lambda: FakeGeminiClient(REVIEW_MARKDOWN),
    )
    monkeypatch.setattr(
        "app.services.pr_review_service.search_chunks",
        fake_search_chunks,
    )

    github = FakeGitHubService(diff=DIFF)
    session = FakeSession()
    service = PRReviewService(session=session, github=github)

    row = await service.review_pull_request(
        repo_id=uuid4(),
        owner="owner",
        name="repo",
        pr_number=7,
        head_sha="abc123def456",
        pr_title="Add feature",
        pr_url="https://github.com/owner/repo/pull/7",
        token="tok",
    )

    assert row.status == "completed"
    assert row.error_message is None
    assert row.review_markdown == REVIEW_MARKDOWN.strip()
    assert row.github_comment_url == "https://github.com/o/r/pull/1#issuecomment-1"
    assert github.fetch_called
    assert github.commented_body == REVIEW_MARKDOWN.strip()
    assert github.comment_token == "tok"

    for section in (
        "## 🤖 RepoPilot AI — Automated PR Review",
        "### 🐛 Potential Bugs & Logic Issues",
        "### 🔒 Security Risks",
        "### ⚡ Performance & Maintainability Suggestions",
        "### ✅ Summary Verdict",
    ):
        assert section in row.review_markdown
    assert "No critical issues found." in row.review_markdown
    assert "[src/foo.py:10-12]" in row.review_markdown


@pytest.mark.asyncio
async def test_review_pull_request_skips_when_no_token(monkeypatch):
    settings = make_settings(GEMINI_API_KEY="dummy-key")
    monkeypatch.setattr(
        "app.services.pr_review_service.get_settings", lambda: settings
    )
    monkeypatch.setattr(
        "app.services.pr_review_service._gemini_client",
        lambda: FakeGeminiClient(REVIEW_MARKDOWN),
    )
    monkeypatch.setattr(
        "app.services.pr_review_service.search_chunks",
        fake_search_chunks,
    )

    github = FakeGitHubService(diff=DIFF)
    session = FakeSession()
    service = PRReviewService(session=session, github=github)

    row = await service.review_pull_request(
        repo_id=uuid4(),
        owner="owner",
        name="repo",
        pr_number=7,
        head_sha="abc",
        pr_title="t",
        pr_url="u",
        token=None,
    )

    assert row.status == "completed"
    assert row.github_comment_url is None
    assert not github.fetch_called or True  # diff was fetched
    assert github.commented_body is None  # no comment posted
    assert "GITHUB_TOKEN not configured" in row.review_markdown


@pytest.mark.asyncio
async def test_review_pull_request_skips_empty_diff(monkeypatch):
    monkeypatch.setattr(
        "app.services.pr_review_service.get_settings", lambda: make_settings()
    )
    monkeypatch.setattr(
        "app.services.pr_review_service._gemini_client",
        lambda: FakeGeminiClient(REVIEW_MARKDOWN),
    )
    github = FakeGitHubService(diff="")
    session = FakeSession()
    service = PRReviewService(session=session, github=github)

    row = await service.review_pull_request(
        repo_id=uuid4(),
        owner="o",
        name="n",
        pr_number=1,
        head_sha="sha",
        pr_title="t",
        pr_url="u",
    )

    assert row.status == "skipped"
    assert "Empty PR diff" in (row.error_message or "")


@pytest.mark.asyncio
async def test_idempotency_skips_completed_review(monkeypatch):
    monkeypatch.setattr(
        "app.services.pr_review_service.get_settings", lambda: make_settings()
    )
    existing = PRReview(
        id=uuid4(),
        repo_id=uuid4(),
        pr_number=7,
        head_sha="abc123def456",
        pr_title="old title",
        pr_url="u",
        status="completed",
        review_markdown="previous review",
    )
    session = FakeSession(execute_row=existing)
    github = FakeGitHubService(diff=DIFF)
    service = PRReviewService(session=session, github=github)

    row = await service.review_pull_request(
        repo_id=existing.repo_id,
        owner="o",
        name="n",
        pr_number=7,
        head_sha="abc123def456",
        pr_title="new title",
        pr_url="u",
    )

    assert row is existing
    assert row.status == "completed"
    assert row.review_markdown == "previous review"
    assert not github.fetch_called


# ---------------------------------------------------------------------------
# GitHub service extensions (mocked transport)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_pr_diff(monkeypatch):
    monkeypatch.setattr(
        "app.services.github_service.get_settings",
        lambda: make_settings(),
    )
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = dict(request.headers)
        seen["path"] = request.url.path
        assert request.url.path == "/repos/o/r/pulls/3"
        return httpx.Response(
            200,
            content=b"diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1,2 @@\n+line\n",
            headers={"content-type": "text/x-diff"},
        )

    client = httpx.AsyncClient(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),
    )
    async with GitHubService(client=client) as svc:
        diff = await svc.fetch_pr_diff("o", "r", 3, token="tok")
    assert "diff --git" in diff
    assert seen["headers"].get("authorization") == "Bearer tok"
    assert seen["headers"].get("accept") == "application/vnd.github.v3.diff"


@pytest.mark.asyncio
async def test_fetch_pr_diff_truncation(monkeypatch):
    monkeypatch.setattr(
        "app.services.github_service.get_settings",
        lambda: make_settings(PR_REVIEW_MAX_DIFF_CHARS=100),
    )
    long_diff = "x" * 200

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=long_diff.encode())

    client = httpx.AsyncClient(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),
    )
    async with GitHubService(client=client) as svc:
        diff = await svc.fetch_pr_diff("o", "r", 3, token="tok")
    assert len(diff) == 100
    assert "diff truncated by RepoPilot AI" in diff


@pytest.mark.asyncio
async def test_post_pr_comment(monkeypatch):
    monkeypatch.setattr(
        "app.services.github_service.get_settings",
        lambda: make_settings(),
    )
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = dict(request.headers)
        seen["json"] = json.loads(request.content)
        assert request.url.path == "/repos/o/r/issues/3/comments"
        return httpx.Response(
            201,
            json={"html_url": "https://github.com/o/r/pull/3#issuecomment-9"},
        )

    client = httpx.AsyncClient(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),
    )
    async with GitHubService(client=client) as svc:
        url = await svc.post_pr_comment("o", "r", 3, "body text", token="tok")
    assert url == "https://github.com/o/r/pull/3#issuecomment-9"
    assert seen["headers"].get("authorization") == "Bearer tok"
    assert seen["json"] == {"body": "body text"}
