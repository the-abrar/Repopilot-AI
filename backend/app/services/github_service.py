"""GitHub repository fetcher (Phase 2).

Talks to the GitHub REST API to resolve a repo, walk its git tree, filter to
supported source files, and fetch raw blob contents. No database writes, no
embeddings, no routes.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from typing import Literal

import httpx
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from app.core.config import get_settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class GitHubError(Exception):
    """Base error for all GitHub service failures."""


class RepoNotFoundError(GitHubError):
    """Repository not found (404) or private without a valid token."""


class GitHubAuthError(GitHubError):
    """Authentication failure (401/403 bad token)."""


class GitHubRateLimitError(GitHubError):
    """Rate limit exceeded (403 with x-ratelimit-remaining == 0 or 429).

    Attributes:
        reset_at: epoch seconds when the limit resets, or None.
    """

    def __init__(self, message: str, reset_at: int | None = None) -> None:
        super().__init__(message)
        self.reset_at = reset_at


class RepoTooLargeError(GitHubError):
    """Repository exceeds the size limit."""


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RepoInfo:
    owner: str
    name: str
    default_branch: str
    html_url: str
    size_kb: int
    private: bool
    # Canonical owner/name as reported by GitHub (follows renames/redirects).
    full_name: str | None = None


@dataclass(frozen=True)
class TreeEntry:
    path: str
    sha: str
    size: int


@dataclass(frozen=True)
class FetchedFile:
    path: str
    sha: str
    language: str
    content: str
    size: int


@dataclass(frozen=True)
class FetchEvent:
    kind: Literal["repo_info", "tree", "file", "skipped", "done"]
    message: str
    current: int
    total: int
    file: FetchedFile | None = None


# ---------------------------------------------------------------------------
# Filtering constants
# ---------------------------------------------------------------------------

SUPPORTED_EXTENSIONS: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".dart": "dart",
    ".cpp": "cpp",
    ".java": "java",
    ".php": "php",
    ".sql": "sql",
}

IGNORED_DIRS: frozenset[str] = frozenset(
    {
        "node_modules",
        ".git",
        "dist",
        "build",
        "out",
        "vendor",
        "__pycache__",
        ".next",
        ".venv",
        "venv",
        "env",
        "coverage",
        "target",
        ".idea",
        ".vscode",
        ".dart_tool",
        ".gradle",
        "bin",
        "obj",
        "third_party",
    }
)

_IGNORED_FILENAMES: frozenset[str] = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "poetry.lock",
        "composer.lock",
        "Pipfile.lock",
        "pubspec.lock",
    }
)

_IGNORED_SUFFIXES: tuple[str, ...] = (
    ".min.js",
    ".min.css",
    ".map",
    ".d.ts",
)

_IGNORED_PATTERNS: tuple[str, ...] = (
    ".generated.",
    ".g.dart",
    ".freezed.dart",
    ".pb.",
    "_pb2.py",
)

_PRIORITY_DIRS: frozenset[str] = frozenset({"src", "app", "lib", "backend", "server"})
_DEPRIORITIZE_DIRS: frozenset[str] = frozenset({"tests", "fixtures", "docs", "examples"})

_MAX_REPO_SIZE_KB = 500_000


def _path_has_ignored_dir(path: str) -> bool:
    """Return True if any directory segment of *path* is in IGNORED_DIRS."""
    segments = path.replace("\\", "/").split("/")
    # Exclude the final segment if it's a file (only dirs matter).
    for seg in segments[:-1]:
        if seg in IGNORED_DIRS:
            return True
    return False


def _is_ignored_filename(name: str) -> bool:
    if name in _IGNORED_FILENAMES:
        return True
    for suffix in _IGNORED_SUFFIXES:
        if name.endswith(suffix):
            return True
    for pat in _IGNORED_PATTERNS:
        if pat in name:
            return True
    return False


def _ext_and_language(path: str) -> tuple[str, str] | None:
    *_, ext = path.rsplit(".", 1) if "." in path else ([path], "")
    ext = "." + ext if ext else ""
    lang = SUPPORTED_EXTENSIONS.get(ext)
    if lang is None:
        return None
    return ext, lang


def _first_dir(path: str) -> str:
    return path.replace("\\", "/").split("/", 1)[0]


def _score_entry(entry: TreeEntry) -> tuple[int, bool, bool]:
    """Sort key: shallower first, priority dirs first, deprioritized last."""
    depth = entry.path.count("/")
    first = _first_dir(entry.path)
    deprioritized = first in _DEPRIORITIZE_DIRS
    is_priority = first in _PRIORITY_DIRS
    return (depth, deprioritized, not is_priority)


def filter_tree(
    entries: Iterable[TreeEntry], max_files: int | None = None
) -> list[TreeEntry]:
    """Filter raw tree entries down to supported, size-bounded source files.

    Pure function of its input plus Settings (size/file limits).
    *max_files* overrides MAX_FILES_PER_REPO when provided (used by the
    optional max_files request field to index a small slice of a repo).
    """
    settings = get_settings()
    limit = max_files if max_files is not None else settings.MAX_FILES_PER_REPO
    kept: list[TreeEntry] = []
    for entry in entries:
        if _path_has_ignored_dir(entry.path):
            continue
        if _is_ignored_filename(entry.path.split("/")[-1]):
            continue
        resolved = _ext_and_language(entry.path)
        if resolved is None:
            continue
        if entry.size <= 0:
            continue
        if entry.size > settings.MAX_FILE_SIZE_BYTES:
            continue
        kept.append(entry)

    if len(kept) > limit:
        kept.sort(key=_score_entry)
        dropped = len(kept) - limit
        kept = kept[:limit]
        logger.warning(
            "filter_tree: dropped %d files over limit=%d",
            dropped,
            limit,
        )
    return kept


# Module-level alias as required by the spec.
filter_code_entries = filter_tree


# ---------------------------------------------------------------------------
# GitHubService
# ---------------------------------------------------------------------------


class GitHubService:
    """Async client for the GitHub REST API (repos, trees, blobs)."""

    def __init__(
        self,
        token: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._token = token
        self._client = client
        self._owns_client = client is None
        self._base_url = get_settings().GITHUB_API_BASE.rstrip("/")

    async def __aenter__(self) -> "GitHubService":
        if self._client is None:
            # follow_redirects=True so GET /repos/{owner}/{name} 301s (renames)
            # are followed to the canonical repository. httpx strips the
            # Authorization header on cross-host redirects automatically.
            self._client = httpx.AsyncClient(
                base_url=self._base_url, timeout=30.0, follow_redirects=True
            )
            self._owns_client = True
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _resolve_token(self, token: str | None) -> str | None:
        return token or self._token or get_settings().GITHUB_TOKEN or None

    def _headers(self, token: str | None, accept: str) -> dict[str, str]:
        headers = {
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "RepoPilot-AI",
        }
        resolved = self._resolve_token(token)
        if resolved:
            headers["Authorization"] = f"Bearer {resolved}"
        return headers

    def _is_retryable(self, exc: BaseException) -> bool:
        if isinstance(exc, httpx.TransportError):
            return True
        if isinstance(exc, GitHubRateLimitError):
            return True
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            if status in (429, 500, 502, 503, 504):
                return True
            if status == 403 and "retry-after" in exc.response.headers:
                return True
        return False

    def _wait(self, retry_state) -> float:
        exc = retry_state.outcome.exception()
        if isinstance(exc, GitHubRateLimitError) and exc.reset_at:
            delay = max(0.0, exc.reset_at - time.time())
            return min(max(delay, 1.0), 60.0)
        return wait_exponential_jitter(initial=1, max=30)(retry_state)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        accept: str = "application/vnd.github+json",
        params: dict | None = None,
    ) -> dict:
        settings = get_settings()
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url, timeout=30.0, follow_redirects=True
            )
            self._owns_client = True

        headers = self._headers(token, accept)

        @retry(
            stop=stop_after_attempt(4),
            wait=self._wait,
            retry=retry_if_exception(self._is_retryable),
            reraise=True,
        )
        async def _go() -> dict:
            resp = await self._client.request(
                method, path, headers=headers, params=params
            )
            # Rate-limit logging
            remaining = resp.headers.get("x-ratelimit-remaining")
            if remaining is not None:
                try:
                    if int(remaining) < 50:
                        reset_at = resp.headers.get("x-ratelimit-reset", "?")
                        logger.warning(
                            "GitHub rate limit remaining=%s (reset=%s)", remaining, reset_at
                        )
                except ValueError:
                    pass

            if resp.status_code == 404:
                raise RepoNotFoundError(
                    f"GitHub {method} {path} returned 404: repository not found "
                    "(private repos require a valid GITHUB_TOKEN)"
                )
            if resp.status_code == 401:
                raise GitHubAuthError(f"GitHub {method} {path} returned 401: invalid token")
            if resp.status_code == 403:
                remaining = resp.headers.get("x-ratelimit-remaining")
                reset_at = resp.headers.get("x-ratelimit-reset")
                reset_epoch = int(reset_at) if reset_at and reset_at.isdigit() else None
                if remaining is not None and remaining == "0":
                    raise GitHubRateLimitError(
                        f"GitHub {method} {path} returned 403: rate limit exceeded",
                        reset_at=reset_epoch,
                    )
                if "retry-after" in resp.headers:
                    # Secondary rate limit -> retryable via tenacity below.
                    raise httpx.HTTPStatusError(
                        "secondary rate limit",
                        request=resp.request,
                        response=resp,
                    )
                raise GitHubAuthError(
                    f"GitHub {method} {path} returned 403: forbidden"
                )
            if resp.status_code == 429:
                raise httpx.HTTPStatusError(
                    "rate limited", request=resp.request, response=resp
                )
            if 500 <= resp.status_code < 600:
                raise httpx.HTTPStatusError(
                    f"server error {resp.status_code}",
                    request=resp.request,
                    response=resp,
                )
            resp.raise_for_status()
            return resp.json()

        return await _go()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def get_repo_info(
        self, owner: str, name: str, token: str | None = None
    ) -> RepoInfo:
        data = await self._request(
            "GET", f"/repos/{owner}/{name}", token=token
        )
        size_kb = int(data.get("size", 0))
        if size_kb > _MAX_REPO_SIZE_KB:
            raise RepoTooLargeError(
                f"Repository {owner}/{name} is {size_kb} KB, exceeds {_MAX_REPO_SIZE_KB} KB limit"
            )
        # Use the canonical full_name from GitHub so subsequent calls (tree,
        # blobs) target the renamed repository, not the (possibly redirected)
        # original owner/name.
        full_name = data.get("full_name") or f"{owner}/{name}"
        canonical_owner, canonical_name = full_name.split("/", 1)
        return RepoInfo(
            owner=canonical_owner,
            name=canonical_name,
            default_branch=data.get("default_branch", "main"),
            html_url=data.get("html_url", ""),
            size_kb=size_kb,
            private=bool(data.get("private", False)),
            full_name=full_name,
        )

    # ------------------------------------------------------------------
    # Pull request review helpers (Phase 5)
    # ------------------------------------------------------------------

    async def fetch_pr_diff(
        self,
        owner: str,
        name: str,
        pr_number: int,
        token: str | None = None,
    ) -> str:
        """Fetch the unified diff for a pull request.

        GET /repos/{owner}/{name}/pulls/{pr_number} with the
        application/vnd.github.v3.diff media type. Truncates to
        settings.PR_REVIEW_MAX_DIFF_CHARS with a notice when the diff is
        larger.
        """
        settings = get_settings()
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url, timeout=30.0, follow_redirects=True
            )
            self._owns_client = True

        headers = self._headers(token, "application/vnd.github.v3.diff")
        resp = await self._client.get(
            f"/repos/{owner}/{name}/pulls/{pr_number}", headers=headers
        )
        if resp.status_code == 404:
            raise RepoNotFoundError(
                f"Pull request {owner}/{name}#{pr_number} not found"
            )
        if resp.status_code == 401:
            raise GitHubAuthError(
                f"Pull request diff {owner}/{name}#{pr_number} returned 401: invalid token"
            )
        if resp.status_code == 403:
            raise GitHubAuthError(
                f"Pull request diff {owner}/{name}#{pr_number} returned 403: forbidden"
            )
        resp.raise_for_status()

        diff = resp.text or ""
        max_chars = settings.PR_REVIEW_MAX_DIFF_CHARS
        if len(diff) > max_chars:
            notice = (
                "\n\n... [diff truncated by RepoPilot AI: "
                f"exceeds PR_REVIEW_MAX_DIFF_CHARS ({max_chars} chars)] ..."
            )
            cut = max(0, max_chars - len(notice))
            diff = diff[:cut] + notice
        return diff

    async def post_pr_comment(
        self,
        owner: str,
        name: str,
        pr_number: int,
        body: str,
        token: str | None = None,
    ) -> str:
        """Post a comment on a pull request (as an issue comment).

        POST /repos/{owner}/{name}/issues/{pr_number}/comments.
        Returns the created comment's html_url.
        """
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url, timeout=30.0, follow_redirects=True
            )
            self._owns_client = True

        headers = self._headers(token, "application/vnd.github+json")
        headers["Content-Type"] = "application/json"
        resp = await self._client.post(
            f"/repos/{owner}/{name}/issues/{pr_number}/comments",
            headers=headers,
            json={"body": body},
        )
        if resp.status_code == 404:
            raise RepoNotFoundError(
                f"Pull request {owner}/{name}#{pr_number} not found"
            )
        if resp.status_code == 401:
            raise GitHubAuthError(
                f"PR comment {owner}/{name}#{pr_number} returned 401: invalid token"
            )
        if resp.status_code == 403:
            raise GitHubAuthError(
                f"PR comment {owner}/{name}#{pr_number} returned 403: forbidden"
            )
        resp.raise_for_status()

        data = resp.json()
        html_url = data.get("html_url")
        if not html_url:
            raise GitHubError(
                f"PR comment {owner}/{name}#{pr_number}: missing html_url in response"
            )
        return html_url

    async def get_tree(
        self, owner: str, name: str, branch: str, token: str | None = None
    ) -> list[TreeEntry]:
        data = await self._request(
            "GET",
            f"/repos/{owner}/{name}/git/trees/{branch}",
            token=token,
            params={"recursive": "1"},
        )
        tree = data.get("tree", []) or []
        if not data.get("truncated", False):
            return [
                TreeEntry(path=e["path"], sha=e["sha"], size=int(e.get("size", 0)))
                for e in tree
                if e.get("type") == "blob"
            ]

        # Truncated: fall back to walking the tree directory by directory.
        return await self._walk_tree(owner, name, branch, token=token)

    async def _walk_tree(
        self, owner: str, name: str, branch: str, token: str | None = None
    ) -> list[TreeEntry]:
        blobs: list[TreeEntry] = []
        root_data = await self._request(
            "GET", f"/repos/{owner}/{name}/git/trees/{branch}", token=token
        )
        queue: list[tuple[str, str]] = []  # (path, tree_sha)
        for e in root_data.get("tree", []) or []:
            if e.get("type") == "blob":
                blobs.append(
                    TreeEntry(path=e["path"], sha=e["sha"], size=int(e.get("size", 0)))
                )
            elif e.get("type") == "tree":
                seg = e["path"].split("/")[-1]
                if seg not in IGNORED_DIRS:
                    queue.append((e["path"], e["sha"]))

        while queue:
            dir_path, tree_sha = queue.pop(0)
            dir_data = await self._request(
                "GET", f"/repos/{owner}/{name}/git/trees/{tree_sha}", token=token
            )
            for e in dir_data.get("tree", []) or []:
                full_path = f"{dir_path}/{e['path']}"
                if e.get("type") == "blob":
                    blobs.append(
                        TreeEntry(
                            path=full_path,
                            sha=e["sha"],
                            size=int(e.get("size", 0)),
                        )
                    )
                elif e.get("type") == "tree":
                    seg = e["path"]
                    if seg not in IGNORED_DIRS:
                        queue.append((full_path, e["sha"]))

        return blobs

    async def fetch_blob(
        self,
        owner: str,
        name: str,
        entry: TreeEntry,
        token: str | None = None,
    ) -> FetchedFile | None:
        """Fetch raw blob content. Returns None for binary / undecodable files."""
        return await self._fetch_raw_blob(owner, name, entry, token=token)

    async def _fetch_raw_blob(
        self,
        owner: str,
        name: str,
        entry: TreeEntry,
        token: str | None = None,
    ) -> FetchedFile | None:
        settings = get_settings()
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url, timeout=30.0, follow_redirects=True
            )
            self._owns_client = True

        headers = self._headers(token, "application/vnd.github.raw+json")
        # We want raw bytes; do not go through _request (which calls .json()).
        @retry(
            stop=stop_after_attempt(4),
            wait=self._wait,
            retry=retry_if_exception(self._is_retryable),
            reraise=True,
        )
        async def _go() -> httpx.Response:
            return await self._client.get(
                f"/repos/{owner}/{name}/git/blobs/{entry.sha}",
                headers=headers,
            )

        try:
            resp = await _go()
        except RepoNotFoundError:
            logger.debug("fetch_blob: 404 for %s", entry.path)
            return None

        if resp.status_code == 404:
            raise RepoNotFoundError(
                f"Blob {entry.sha} not found in {owner}/{name}"
            )
        if resp.status_code == 401:
            raise GitHubAuthError(f"Blob fetch 401 for {entry.path}")
        if resp.status_code == 403:
            remaining = resp.headers.get("x-ratelimit-remaining")
            if remaining == "0":
                reset_at = resp.headers.get("x-ratelimit-reset")
                reset_epoch = int(reset_at) if reset_at and reset_at.isdigit() else None
                raise GitHubRateLimitError(
                    f"Blob fetch 403 rate limit for {entry.path}", reset_at=reset_epoch
                )
            raise GitHubAuthError(f"Blob fetch 403 for {entry.path}")
        resp.raise_for_status()

        raw: bytes = resp.content
        if b"\x00" in raw:
            logger.debug("fetch_blob: NUL bytes in %s", entry.path)
            return None

        text: str | None = None
        for enc in ("utf-8", "utf-8-sig"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            logger.debug("fetch_blob: not valid UTF-8 %s", entry.path)
            return None

        text = text.replace("\r\n", "\n").replace("\r", "\n")
        resolved = _ext_and_language(entry.path)
        language = resolved[1] if resolved else "text"

        return FetchedFile(
            path=entry.path,
            sha=entry.sha,
            language=language,
            content=text,
            size=len(raw),
        )

    async def fetch_file_content(
        self,
        owner: str,
        name: str,
        path: str,
        branch: str,
        token: str | None = None,
    ) -> FetchedFile | None:
        """Fetch a single file's content at *branch* via the contents API.

        Returns None for non-file entries or undecodable content.
        """
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url, timeout=30.0, follow_redirects=True
            )
            self._owns_client = True

        headers = self._headers(token, "application/vnd.github+json")
        try:
            resp = await self._client.get(
                f"/repos/{owner}/{name}/contents/{path}",
                headers=headers,
                params={"ref": branch},
            )
        except RepoNotFoundError:
            return None

        if resp.status_code == 404:
            return None
        if resp.status_code == 401:
            raise GitHubAuthError(f"File fetch 401 for {path}")
        if resp.status_code == 403:
            remaining = resp.headers.get("x-ratelimit-remaining")
            if remaining == "0":
                reset_at = resp.headers.get("x-ratelimit-reset")
                reset_epoch = int(reset_at) if reset_at and reset_at.isdigit() else None
                raise GitHubRateLimitError(
                    f"File fetch 403 rate limit for {path}", reset_at=reset_epoch
                )
            raise GitHubAuthError(f"File fetch 403 for {path}")
        resp.raise_for_status()

        data = resp.json()
        if data.get("type") != "file":
            return None
        encoding = data.get("encoding")
        content_b64 = data.get("content", "")
        if encoding == "base64":
            raw = base64.b64decode(content_b64)
        else:
            raw = content_b64.encode("utf-8", "replace")

        if b"\x00" in raw:
            return None

        text: str | None = None
        for enc in ("utf-8", "utf-8-sig"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            return None

        text = text.replace("\r\n", "\n").replace("\r", "\n")
        resolved = _ext_and_language(path)
        language = resolved[1] if resolved else "text"

        return FetchedFile(
            path=path,
            sha=data.get("sha", ""),
            language=language,
            content=text,
            size=int(data.get("size", len(raw))),
        )

    async def iter_repo_files(
        self,
        owner: str,
        name: str,
        branch: str | None = None,
        token: str | None = None,
        max_files: int | None = None,
    ) -> AsyncIterator[FetchEvent]:
        """Stream progress events while fetching all files of a repo.

        Order: repo_info -> tree -> one "file"/"skipped" per file -> done.
        """
        settings = get_settings()
        repo = await self.get_repo_info(owner, name, token=token)
        # Use canonical owner/name from GitHub (handles renames/redirects).
        owner, name = repo.owner, repo.name
        yield FetchEvent(
            kind="repo_info",
            message=f"resolved {owner}/{name} (branch={repo.default_branch})",
            current=0,
            total=0,
        )

        branch = branch or repo.default_branch
        entries = await self.get_tree(owner, name, branch, token=token)
        filtered = filter_tree(entries, max_files=max_files)
        total = len(filtered)
        yield FetchEvent(
            kind="tree",
            message=f"{total} files to fetch",
            current=0,
            total=total,
        )

        sem = asyncio.Semaphore(settings.GITHUB_CONCURRENCY)

        async def _fetch_one(e: TreeEntry) -> tuple[str, FetchedFile | None]:
            async with sem:
                result = await self.fetch_blob(owner, name, e, token=token)
                return e.path, result

        tasks = [asyncio.create_task(_fetch_one(e)) for e in filtered]
        current = 0
        for coro in asyncio.as_completed(tasks):
            path, result = await coro
            current += 1
            if result is None:
                yield FetchEvent(
                    kind="skipped",
                    message=path,
                    current=current,
                    total=total,
                )
            else:
                yield FetchEvent(
                    kind="file",
                    message=f"fetched {path}",
                    current=current,
                    total=total,
                    file=result,
                )

        yield FetchEvent(kind="done", message="finished", current=total, total=total)

    # ------------------------------------------------------------------
    # Pull Request Reviews API (Phase 5)
    # ------------------------------------------------------------------

    async def create_pull_request_review(
        self,
        owner: str,
        name: str,
        pr_number: int,
        body: str,
        event: str = "COMMENT",
        comments: list[dict] | None = None,
        token: str | None = None,
    ) -> dict:
        """Create a pull request review via the GitHub PR Reviews API.

        POST /repos/{owner}/{name}/pulls/{pr_number}/reviews.

        Parameters:
            body: Summary comment text for the review.
            event: One of ``COMMENT``, ``APPROVE``, ``REQUEST_CHANGES``.
            comments: Optional list of line-specific review comments, each a
                dict with ``path``, ``position`` (1-indexed diff position), and
                ``body``.
            token: GitHub token for authentication.

        Returns the parsed JSON response from GitHub.
        """
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url, timeout=30.0, follow_redirects=True
            )
            self._owns_client = True

        headers = self._headers(token, "application/vnd.github+json")
        headers["Content-Type"] = "application/json"

        payload: dict = {
            "body": body,
            "event": event,
        }
        if comments:
            payload["comments"] = comments

        resp = await self._client.post(
            f"/repos/{owner}/{name}/pulls/{pr_number}/reviews",
            headers=headers,
            json=payload,
        )
        if resp.status_code == 404:
            raise RepoNotFoundError(
                f"Pull request {owner}/{name}#{pr_number} not found"
            )
        if resp.status_code == 401:
            raise GitHubAuthError(
                f"PR review {owner}/{name}#{pr_number} returned 401: invalid token"
            )
        if resp.status_code == 403:
            remaining = resp.headers.get("x-ratelimit-remaining")
            if remaining == "0":
                reset_at = resp.headers.get("x-ratelimit-reset")
                reset_epoch = int(reset_at) if reset_at and reset_at.isdigit() else None
                raise GitHubRateLimitError(
                    f"PR review {owner}/{name}#{pr_number} returned 403 rate limit",
                    reset_at=reset_epoch,
                )
            raise GitHubAuthError(
                f"PR review {owner}/{name}#{pr_number} returned 403: forbidden"
            )
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def map_lines_to_diff_positions(diff: str) -> dict[tuple[str, int], int]:
        """Map ``(file_path, new_line_number)`` to diff position (1-indexed).

        Parses a unified diff and builds a lookup from each added/modified line
        in the *new* file to its position within the diff hunk. Positions are
        1-indexed across the entire diff (including ``diff --git`` headers and
        ``@@`` hunk headers as GitHub counts them).

        Returns a dict mapping ``(path, new_line)`` -> position.
        """
        lines = diff.split("\n")
        position = 0
        mapping: dict[tuple[str, int], int] = {}
        current_path: str | None = None
        current_new_line: int | None = None

        for line in lines:
            position += 1
            if line.startswith("diff --git "):
                current_path = None
                current_new_line = None
                # Extract b/ path from "diff --git a/... b/..."
                parts = line.split(" ")
                for p in parts:
                    if p.startswith("b/"):
                        current_path = p[2:]
                        break
            elif line.startswith("+++ b/"):
                if current_path is None:
                    current_path = line[len("+++ b/"):]
            elif line.startswith("@@ "):
                # Parse hunk header: @@ -old_start,old_count +new_start,new_count @@
                m = re.search(r"\+(\d+)(?:,\d+)?", line)
                if m:
                    current_new_line = int(m.group(1)) - 1  # will increment below
            elif line.startswith("+") and not line.startswith("+++"):
                if current_path is not None and current_new_line is not None:
                    current_new_line += 1
                    mapping[(current_path, current_new_line)] = position
            elif not line.startswith("-"):
                # Context or unchanged line: advances new line number
                if current_new_line is not None:
                    current_new_line += 1

        return mapping

