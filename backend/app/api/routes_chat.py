"""Chat routes (Phase 4: streaming RAG chat with validated citations)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from google.genai import Client
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.models.schemas import ChatMessage, ChatStreamRequest, Repository
from app.services.chat_service import stream_chat_response
from app.services.rag_service import EmbeddingService, get_reranker
from sse_starlette.sse import EventSourceResponse

router = APIRouter(prefix="/api/chat", tags=["chat"])

# TODO(auth): these endpoints are unauthenticated; any visitor can query any repo.


def get_embedder() -> EmbeddingService:
    """Dependency providing an embedding service (monkeypatchable in tests)."""
    return EmbeddingService()


def get_llm_client() -> Client:
    """Dependency providing a Gemini client (monkeypatchable in tests)."""
    return Client(api_key=get_settings().GEMINI_API_KEY)


@router.post("/{repo_id}/stream")
async def stream_chat(
    repo_id: UUID,
    body: ChatStreamRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
    embedder: EmbeddingService = Depends(get_embedder),
    reranker=Depends(get_reranker),
    llm_client: Client = Depends(get_llm_client),
):
    """Stream a cited answer about a repository as SSE events.

    Events: sources -> token* -> citations -> done, or error.
    """
    # TODO(auth): endpoints are unauthenticated.
    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    if repo.status != "indexed":
        raise HTTPException(
            status_code=409, detail="Repository is not indexed yet"
        )

    generator = stream_chat_response(
        repo_id=repo_id,
        question=body.question,
        history=body.history,
        session=session,
        embedder=embedder,
        reranker=reranker,
        llm_client=llm_client,
        request=request,
    )
    return EventSourceResponse(generator)
