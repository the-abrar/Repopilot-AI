"""Automated PR review service (Phase 5).

Reviews a pull request diff with RAG context from the indexed codebase and a
structured Gemini review, then posts the result back to GitHub and records it
in ``pr_reviews``. Idempotent on (repo_id, pr_number, head_sha).
"""

from __future__ import annotations

import logging
import re
from typing import Any
from uuid import UUID

from google.genai import Client, types
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.schemas import PRReview
from app.services.github_service import GitHubError, GitHubService
from app.services.groq_client import complete_groq_chat
from app.services.rag_service import search_chunks

logger = logging.getLogger(__name__)

# Max identifiers/file paths pulled from the diff into the RAG search query.
_MAX_DIFF_FILES_IN_QUERY = 10
_MAX_IDENTIFIERS_IN_QUERY = 25

_REVIEW_PROMPT = """You are a Principal Security & Code Review Engineer performing an automated pull request review.

Review the PR diff below against the provided repository context (existing code
labeled with [file_path:start-end] citations). Produce a clean, actionable
Markdown review with EXACTLY these sections and nothing else:

## 🤖 RepoPilot AI — Automated PR Review

### 🐛 Potential Bugs & Logic Issues
- <finding or "No critical issues found.">

### 🔒 Security Risks
- <finding or "No critical issues found.">

### ⚡ Performance & Maintainability Suggestions
- <finding or "No critical issues found.">

### ✅ Summary Verdict
- <one-line overall assessment>

Rules:
- Cite impacted existing codebase files inline as [path/to/file.ext:START-END]
  using only labels that appear in the repository context.
- Under any section with no findings, state exactly "No critical issues found."
- Be concise, bullet-driven, and avoid inventing files or line numbers.
- Prioritize correctness, security, and maintainability over style.

Pull request title: {pr_title}

Repository context:
{context}

PR diff (unified, possibly truncated):
```diff
{diff}
```
"""


def _gemini_client() -> Client | None:
    """Return a Gemini client, or None when GEMINI_API_KEY is not configured."""
    settings = get_settings()
    if not settings.GEMINI_API_KEY:
        return None
    return Client(api_key=settings.GEMINI_API_KEY)


_FILE_HEADER_RE = re.compile(r"^\+\+\+ b/(.+)$", re.MULTILINE)
_SYMBOL_RE = re.compile(
    r"^\s*[+-]\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w*)", re.MULTILINE
)


def _extract_search_query(pr_title: str, diff: str) -> str:
    """Build a concise RAG search query from PR title + changed files/symbols."""
    files = _FILE_HEADER_RE.findall(diff)
    symbols = _SYMBOL_RE.findall(diff)
    tokens: list[str] = [pr_title]
    tokens.extend(files[:_MAX_DIFF_FILES_IN_QUERY])
    tokens.extend(symbols[:_MAX_IDENTIFIERS_IN_QUERY])
    return " ".join(t for t in tokens if t)


def _format_context(hits: list[Any]) -> str:
    """Format RAG hits as labeled context for the review prompt."""
    if not hits:
        return "(no relevant codebase context found)"
    parts = []
    for h in hits:
        snippet = getattr(h, "code_snippet", "") or ""
        if len(snippet) > 1200:
            snippet = snippet[:1200] + "..."
        parts.append(
            f"[{h.file_path}:{h.start_line}-{h.end_line}]\n{snippet}"
        )
    return "\n\n".join(parts)


class PRReviewService:
    """Service orchestrating a single PR review."""

    def __init__(
        self,
        session: AsyncSession,
        github: GitHubService | None = None,
        search_chunks_fn=None,
        gemini_client_fn=None,
    ) -> None:
        self.session = session
        self.github = github or GitHubService()
        self._search_chunks = search_chunks_fn or search_chunks
        self._gemini_client_fn = gemini_client_fn or _gemini_client

    # ------------------------------------------------------------------ #
    # Entry point
    # ------------------------------------------------------------------ #
    async def review_pull_request(
        self,
        repo_id: UUID,
        owner: str,
        name: str,
        pr_number: int,
        head_sha: str,
        pr_title: str,
        pr_url: str,
        token: str | None = None,
    ) -> PRReview:
        """Review a pull request, idempotently.

        Returns the persisted PRReview row. On any failure the row is marked
        ``failed`` with the error message stored in ``error_message``.
        """
        settings = get_settings()

        # 1. Idempotency: skip duplicates that already completed.
        result = await self.session.execute(
            select(PRReview).where(
                PRReview.repo_id == repo_id,
                PRReview.pr_number == pr_number,
                PRReview.head_sha == head_sha,
            )
        )
        row = result.scalar_one_or_none()
        if row is not None and row.status == "completed":
            logger.info(
                "PR review already completed: repo=%s pr=%s sha=%s",
                repo_id, pr_number, head_sha,
            )
            return row

        if row is None:
            row = PRReview(
                repo_id=repo_id,
                pr_number=pr_number,
                head_sha=head_sha,
                pr_title=pr_title,
                pr_url=pr_url,
                status="processing",
            )
            self.session.add(row)
        else:
            row.status = "processing"
            row.review_markdown = None
            row.github_comment_url = None
            row.error_message = None
            row.pr_title = pr_title
            row.pr_url = pr_url
        await self.session.flush()

        try:
            # 2. Fetch the PR diff.
            diff = await self.github.fetch_pr_diff(
                owner, name, pr_number, token=token
            )
            if not diff or not diff.strip():
                row.status = "skipped"
                row.error_message = "Empty PR diff; nothing to review."
                return row

            # 3. RAG context from the indexed codebase.
            query = _extract_search_query(pr_title, diff)
            hits = await self._search_chunks(
                self.session, repo_id, query, top_k=6
            )
            context = _format_context(hits)

            # 4. Structured LLM review.
            prompt = _REVIEW_PROMPT.format(
                pr_title=pr_title, context=context, diff=diff
            )
            review_messages = [
                {
                    "role": "system",
                    "content": (
                        "You are a Principal Security & Code Review Engineer "
                        "performing an automated pull request review. Produce a "
                        "clean, actionable Markdown review. Output only the review "
                        "Markdown, no extra preamble."
                    ),
                },
                {"role": "user", "content": prompt},
            ]
            try:
                if settings.GROQ_API_KEY:
                    review_markdown = await complete_groq_chat(
                        review_messages,
                        model=settings.GROQ_CHAT_MODEL,
                        temperature=0.1,
                    )
                else:
                    raise RuntimeError("GROQ_API_KEY is not configured")
            except Exception as exc:  # noqa: BLE001 — fall back to Gemini
                logger.warning("Groq PR review unavailable (%s); falling back to Gemini", exc)
                client = self._gemini_client_fn()
                if client is None:
                    raise RuntimeError("GEMINI_API_KEY is not configured")
                response = await client.aio.models.generate_content(
                    model=settings.GEMINI_CHAT_MODEL,
                    contents=prompt,
                )
                review_markdown = (response.text or "").strip()
            if not review_markdown:
                raise RuntimeError("LLM returned an empty review")

            # 5. Post comment to GitHub (if a token is available).
            comment_url: str | None = None
            effective_token = token or settings.GITHUB_TOKEN
            if effective_token:
                try:
                    comment_url = await self.github.post_pr_comment(
                        owner, name, pr_number, review_markdown,
                        token=effective_token,
                    )
                except GitHubError as exc:  # review still completes
                    logger.warning(
                        "Failed to post PR comment: %s", exc
                    )
                    review_markdown += (
                        "\n\n_RepoPilot AI note: GitHub comment posting failed: "
                        f"{exc}_"
                    )
            else:
                review_markdown += (
                    "\n\n_RepoPilot AI note: GitHub comment posting skipped — "
                    "GITHUB_TOKEN not configured._"
                )

            row.review_markdown = review_markdown
            row.github_comment_url = comment_url
            row.status = "completed"
            return row
        except Exception as exc:  # noqa: BLE001 — record failure, don't raise
            logger.exception("PR review failed: repo=%s pr=%s", repo_id, pr_number)
            row.status = "failed"
            row.error_message = str(exc)
            return row


# ---------------------------------------------------------------------------
# Module-level entry point used by FastAPI BackgroundTasks.
# ---------------------------------------------------------------------------


async def review_pull_request(
    repo_id: UUID,
    owner: str,
    name: str,
    pr_number: int,
    head_sha: str,
    pr_title: str,
    pr_url: str,
    session: AsyncSession | None = None,
    github_token: str | None = None,
) -> PRReview:
    """Background-task friendly wrapper around PRReviewService.review_pull_request.

    When *session* is None (the usual BackgroundTasks case) a short-lived
    session is created and owned here; otherwise the caller's session is used
    as-is (used by tests).
    """
    owns_session = session is None
    if owns_session:
        session = async_session_factory()
    try:
        service = PRReviewService(session)
        row = await service.review_pull_request(
            repo_id=repo_id,
            owner=owner,
            name=name,
            pr_number=pr_number,
            head_sha=head_sha,
            pr_title=pr_title,
            pr_url=pr_url,
            token=github_token,
        )
        if owns_session:
            await session.commit()
        return row
    except Exception:
        if owns_session:
            await session.rollback()
        raise
    finally:
        if owns_session:
            await session.close()
