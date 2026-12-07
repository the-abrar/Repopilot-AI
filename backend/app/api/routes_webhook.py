"""GitHub webhook routes (Phase 5: automated PR review webhook).

Endpoints:
- POST /api/webhooks/github  — GitHub webhook; queues PR reviews in the
  background for indexed repositories.
- GET  /api/repos/{repo_id}/reviews — PR review history for the UI.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.models.schemas import PRReview, PRReviewResponse, Repository
from app.services.pr_review_service import review_pull_request

logger = logging.getLogger(__name__)

# Reviewable pull request actions.
REVIEW_ACTIONS = frozenset({"opened", "synchronize", "reopened"})

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])
reviews_router = APIRouter(prefix="/api/repos", tags=["reviews"])


# ---------------------------------------------------------------------------
# Webhook
# ---------------------------------------------------------------------------


@router.post("/github", status_code=200)
async def github_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_db),
) -> object:
    """GitHub webhook endpoint.

    Verifies X-Hub-Signature-256 when GITHUB_WEBHOOK_SECRET is configured
    (unsigned requests are allowed for local dev when the secret is unset).
    Queues a background PR review for pull_request opened/synchronize/reopened
    events against indexed repositories; returns 202 immediately.
    """
    settings = get_settings()
    body = await request.body()

    # 1. Signature verification (skipped when no secret is configured).
    secret = settings.GITHUB_WEBHOOK_SECRET
    if secret:
        signature = request.headers.get("x-hub-signature-256", "")
        expected = (
            "sha256="
            + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        )
        if not signature or not hmac.compare_digest(signature, expected):
            raise HTTPException(status_code=401, detail="Invalid webhook signature")

    # 2. Event filtering.
    event = request.headers.get("x-github-event", "")
    if event != "pull_request":
        return {"status": "ignored"}

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    action = payload.get("action")
    if action not in REVIEW_ACTIONS:
        return {"status": "ignored"}

    repository = payload.get("repository") or {}
    full_name = repository.get("full_name", "")
    pull_request = payload.get("pull_request") or {}
    pr_number = pull_request.get("number")
    head_sha = (pull_request.get("head") or {}).get("sha")
    pr_title = pull_request.get("title", "") or ""
    pr_url = pull_request.get("html_url", "") or ""

    if not full_name or pr_number is None or not head_sha:
        return {"status": "ignored"}

    # 3. Repository must be indexed (matched case-insensitively on full_name).
    if "/" in full_name:
        owner, name = full_name.split("/", 1)
    else:
        owner, name = full_name, ""

    result = await session.execute(
        select(Repository).where(
            Repository.owner.ilike(owner),
            Repository.name.ilike(name),
            Repository.status == "indexed",
        )
    )
    repo = result.scalar_one_or_none()
    if repo is None:
        logger.info(
            "Webhook ignored: repository %s not indexed", full_name
        )
        return JSONResponse(
            status_code=202,
            content={"status": "ignored", "reason": "repository not indexed"},
        )

    # 4. Queue the background review and answer immediately.
    background_tasks.add_task(
        review_pull_request,
        repo.id,
        repo.owner,
        repo.name,
        int(pr_number),
        head_sha,
        pr_title,
        pr_url,
        github_token=settings.GITHUB_TOKEN,
    )
    logger.info(
        "Webhook queued PR review: repo=%s pr=%s sha=%s",
        repo.id, pr_number, head_sha,
    )
    return JSONResponse(
        status_code=202,
        content={
            "status": "queued",
            "repo_id": str(repo.id),
            "pr_number": int(pr_number),
            "head_sha": head_sha,
        },
    )


# ---------------------------------------------------------------------------
# Review history (UI)
# ---------------------------------------------------------------------------


@reviews_router.get(
    "/{repo_id}/reviews", response_model=list[PRReviewResponse]
)
async def list_pr_reviews(
    repo_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> list[PRReviewResponse]:
    """Return PR reviews for a repository, newest first."""
    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    result = await session.execute(
        select(PRReview)
        .where(PRReview.repo_id == repo_id)
        .order_by(PRReview.created_at.desc())
    )
    reviews = result.scalars().all()
    return [PRReviewResponse.model_validate(review) for review in reviews]
