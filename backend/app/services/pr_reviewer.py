"""Automated PR reviewer (Phase 5).

Reviews pull requests using structured JSON LLM output, detecting bugs,
security vulnerabilities, and performance issues with line-specific comments
posted via the GitHub PR Reviews API.

Triggered by pull_request (opened / synchronize) webhook events. The flow:

1. Fetch the PR diff via the GitHub API.
2. Retrieve RAG context from the indexed codebase using rag_service.
3. Ask the LLM for a structured JSON review (bugs / security / performance).
4. Post the result back to GitHub as a PR review with a structured summary
   comment and line-specific review comments.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from google.genai import Client, types

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.services.github_service import (
    GitHubAuthError,
    GitHubError,
    GitHubRateLimitError,
    GitHubService,
    RepoNotFoundError,
    RepoTooLargeError,
)
from app.services.rag_service import search_chunks

logger = logging.getLogger(__name__)

# Max diff characters to send to the LLM.
_MAX_DIFF_CHARS = 24000

# Max RAG context results.
_MAX_RAG_RESULTS = 6

# Schema for the structured JSON review output.
_REVIEW_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "bugs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "line": {"type": "integer"},
                    "description": {"type": "string"},
                },
                "required": ["file_path", "line", "description"],
                "additionalProperties": False,
            },
        },
        "security": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "line": {"type": "integer"},
                    "description": {"type": "string"},
                },
                "required": ["file_path", "line", "description"],
                "additionalProperties": False,
            },
        },
        "performance": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "line": {"type": "integer"},
                    "description": {"type": "string"},
                },
                "required": ["file_path", "line", "description"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "bugs", "security", "performance"],
    "additionalProperties": False,
}

_REVIEW_PROMPT = """You are a Principal Security & Code Review Engineer performing an automated pull request review.

Review the PR diff below against the provided repository context (existing code labeled with [file_path:start-end] citations). Output a structured JSON object with EXACTLY these keys:

{
  "summary": "one-line overall assessment",
  "bugs": [{"file_path": "path/to/file.py", "line": 42, "description": "..."}],
  "security": [{"file_path": "path/to/file.py", "line": 10, "description": "..."}],
  "performance": [{"file_path": "path/to/file.py", "line": 5, "description": "..."}]
}

Rules:
- Only include findings supported by the diff or repository context.
- Use file paths and line numbers that appear in the diff or context.
- If a category has no findings, use an empty array.
- Output ONLY the JSON object, no markdown fences, no preamble.

Pull request title: {pr_title}

Repository context:
{context}

PR diff (unified, possibly truncated):
```diff
{diff}
```
"""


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


def _build_summary_markdown(review: dict[str, Any]) -> str:
    """Build a Markdown summary from the structured JSON review."""
    lines: list[str] = []
    lines.append("## 🤖 RepoPilot AI — Automated PR Review")
    lines.append("")
    lines.append(f"### Verdict\n{review.get('summary', 'No summary provided.')}")
    lines.append("")

    for section_title, key, emoji in (
        ("🐛 Potential Bugs & Logic Issues", "bugs", "🐛"),
        ("🔒 Security Risks", "security", "🔒"),
        ("⚡ Performance & Maintainability", "performance", "⚡"),
    ):
        lines.append(f"### {emoji} {section_title}")
        findings = review.get(key, []) or []
        if not findings:
            lines.append("- No critical issues found.")
        else:
            for f in findings:
                fp = f.get("file_path", "unknown")
                ln = f.get("line", 0)
                desc = f.get("description", "")
                lines.append(f"- {desc} [`{fp}:{ln}`]")
        lines.append("")

    return "\n".join(lines)


def _build_review_comments(
    review: dict[str, Any], diff_positions: dict[tuple[str, int], int]
) -> list[dict]:
    """Convert structured findings into GitHub review comment dicts.

    Each dict has ``path``, ``position`` (diff position), and ``body``.
    Findings whose line cannot be mapped to a diff position are skipped.
    """
    comments: list[dict] = []
    seen: set[tuple[str, int]] = set()

    for category in ("bugs", "security", "performance"):
        for f in (review.get(category) or []):
            fp = f.get("file_path")
            ln = f.get("line")
            desc = f.get("description", "")
            if not fp or ln is None:
                continue
            key = (fp, ln)
            if key in seen:
                continue
            seen.add(key)
            position = diff_positions.get(key)
            if position is None:
                continue
            category_label = {
                "bugs": "Bug",
                "security": "Security",
                "performance": "Performance",
            }[category]
            comments.append(
                {
                    "path": fp,
                    "position": position,
                    "body": f"**[{category_label}]** {desc}",
                }
            )
    return comments


class PRReviewer:
    """Service orchestrating a single structured PR review."""

    def __init__(
        self,
        github: GitHubService | None = None,
        search_chunks_fn=None,
        gemini_client_fn=None,
    ) -> None:
        self.settings = get_settings()
        self.github = github or GitHubService()
        self._search_chunks = search_chunks_fn or search_chunks
        self._gemini_client_fn = gemini_client_fn or self._default_gemini_client

    @staticmethod
    def _default_gemini_client() -> Client | None:
        settings = get_settings()
        if not settings.GEMINI_API_KEY:
            return None
        return Client(api_key=settings.GEMINI_API_KEY)

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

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
    ) -> dict[str, Any]:
        """Review a pull request and post results to GitHub.

        Returns a dict with the review outcome:
        ``{"status": "completed"|"skipped"|"failed", ...}``
        """
        settings = self.settings
        effective_token = token or settings.GITHUB_TOKEN

        # 1. Fetch the PR diff.
        try:
            diff = await self.github.fetch_pr_diff(
                owner, name, pr_number, token=effective_token
            )
        except RepoNotFoundError as exc:
            return {"status": "failed", "error": str(exc)}
        except GitHubAuthError as exc:
            return {"status": "failed", "error": str(exc)}
        except GitHubRateLimitError as exc:
            return {"status": "failed", "error": str(exc)}
        except GitHubError as exc:
            return {"status": "failed", "error": str(exc)}

        if not diff or not diff.strip():
            return {"status": "skipped", "error": "Empty PR diff; nothing to review."}

        # Truncate the diff if needed.
        if len(diff) > _MAX_DIFF_CHARS:
            diff = diff[:_MAX_DIFF_CHARS] + "\n... [diff truncated] ..."

        # 2. RAG context from the indexed codebase.
        query = f"{pr_title} {diff[:500]}"
        try:
            hits = await self._search_chunks(
                None, repo_id, query, top_k=_MAX_RAG_RESULTS
            )
        except Exception as exc:  # noqa: BLE001 — RAG failure is non-fatal
            logger.warning("RAG context lookup failed for PR %s: %s", pr_number, exc)
            hits = []
        context = _format_context(hits)

        # 3. Structured LLM review (JSON output).
        prompt = _REVIEW_PROMPT.format(
            pr_title=pr_title, context=context, diff=diff
        )
        review: dict[str, Any] = {}
        client = self._gemini_client_fn()
        if client is None:
            return {
                "status": "failed",
                "error": "GEMINI_API_KEY is not configured",
            }

        try:
            config = types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=_REVIEW_JSON_SCHEMA,
                temperature=0.1,
            )
            response = await client.aio.models.generate_content(
                model=settings.GEMINI_CHAT_MODEL,
                contents=prompt,
                config=config,
            )
            text = (response.text or "").strip()
            if not text:
                raise RuntimeError("LLM returned an empty review")
            review = json.loads(text)
        except json.JSONDecodeError as exc:
            logger.warning(
                "LLM returned non-JSON for PR %s: %s", pr_number, exc
            )
            # Fallback: try to extract JSON from markdown fences.
            m = re.search(r"```json\n(.*?)\n```", text, re.DOTALL)
            if m:
                try:
                    review = json.loads(m.group(1))
                except json.JSONDecodeError:
                    review = {}
            if not review:
                return {"status": "failed", "error": "LLM returned invalid JSON"}
        except Exception as exc:  # noqa: BLE001
            logger.exception("LLM review failed for PR %s", pr_number)
            return {"status": "failed", "error": str(exc)}

        # Normalise the review structure.
        review.setdefault("summary", "No summary provided.")
        review.setdefault("bugs", [])
        review.setdefault("security", [])
        review.setdefault("performance", [])

        # 4. Build summary comment and line-specific review comments.
        summary_markdown = _build_summary_markdown(review)
        diff_positions = GitHubService.map_lines_to_diff_positions(diff)
        comments = _build_review_comments(review, diff_positions)

        # 5. Post the review to GitHub via the PR Reviews API.
        try:
            await self.github.create_pull_request_review(
                owner,
                name,
                pr_number,
                body=summary_markdown,
                event="COMMENT",
                comments=comments if comments else None,
                token=effective_token,
            )
        except GitHubError as exc:
            logger.warning(
                "Failed to post PR review for %s#%s: %s", owner, pr_number, exc
            )
            # Review generation succeeded; posting is best-effort.

        return {
            "status": "completed",
            "summary": review.get("summary", ""),
            "bugs": review.get("bugs", []),
            "security": review.get("security", []),
            "performance": review.get("performance", []),
            "comments_posted": len(comments),
        }


# ---------------------------------------------------------------------------
# Module-level convenience function (for background tasks / webhook use)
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
) -> dict[str, Any]:
    """Convenience wrapper for background-task usage.

    Creates a PRReviewer and runs the review. The *session* parameter is
    accepted for signature compatibility with the existing webhook flow but is
    not required (the reviewer manages its own dependencies).
    """
    reviewer = PRReviewer()
    return await reviewer.review_pull_request(
        repo_id=repo_id,
        owner=owner,
        name=name,
        pr_number=pr_number,
        head_sha=head_sha,
        pr_title=pr_title,
        pr_url=pr_url,
        token=github_token,
    )
