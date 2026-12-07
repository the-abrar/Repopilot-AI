"""Groq OpenAI-compatible LLM client with automatic Gemini fallback support.

Groq exposes an OpenAI-compatible chat completions API at
``https://api.groq.com/openai/v1/chat/completions``. This module wraps both
streaming (chat) and single-shot (diagram / PR review) requests behind a small
async interface. All failures are surfaced as ``GroqError`` so callers can fall
back to Gemini without inspecting httpx exception types.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import json
import logging

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

GROQ_BASE_URL = "https://api.groq.com/openai/v1/chat/completions"


class GroqError(Exception):
    """Raised when a Groq request fails; callers fall back to Gemini."""


def _groq_headers(settings) -> dict[str, str]:
    api_key = settings.GROQ_API_KEY
    if not api_key:
        raise GroqError("GROQ_API_KEY is not configured")
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }


async def stream_groq_chat(
    messages: list[dict],
    *,
    model: str | None = None,
    temperature: float = 0.2,
) -> AsyncIterator[str]:
    """Yield text delta chunks from a streaming Groq chat completion.

    Raises :class:`GroqError` on any transport or HTTP failure.
    """
    settings = get_settings()
    model_name = model or settings.GROQ_CHAT_MODEL
    payload = {
        "model": model_name,
        "messages": messages,
        "stream": True,
        "temperature": temperature,
    }
    timeout = httpx.Timeout(connect=5.0, read=30.0, write=10.0, pool=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            resp = await client.post(GROQ_BASE_URL, headers=_groq_headers(settings), json=payload)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("Groq chat request failed: %s", exc)
            raise GroqError(f"Groq chat request failed: {exc}") from exc

        try:
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line or line == "data: [DONE]":
                    continue
                if not line.startswith("data: "):
                    continue
                payload_str = line[len("data: "):]
                try:
                    data = json.loads(payload_str)
                except json.JSONDecodeError:
                    continue
                choices = data.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                content = delta.get("content")
                if content:
                    yield content
        except httpx.HTTPError as exc:
            logger.warning("Groq chat stream failed mid-stream: %s", exc)
            raise GroqError(f"Groq chat stream failed: {exc}") from exc


async def complete_groq_chat(
    messages: list[dict],
    *,
    model: str | None = None,
    temperature: float = 0.2,
) -> str:
    """Return the full text of a single-shot Groq chat completion.

    Raises :class:`GroqError` on any transport or HTTP failure.
    """
    settings = get_settings()
    model_name = model or settings.GROQ_CHAT_MODEL
    payload = {
        "model": model_name,
        "messages": messages,
        "stream": False,
        "temperature": temperature,
    }
    timeout = httpx.Timeout(connect=5.0, read=60.0, write=10.0, pool=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            resp = await client.post(GROQ_BASE_URL, headers=_groq_headers(settings), json=payload)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("Groq completion request failed: %s", exc)
            raise GroqError(f"Groq completion request failed: {exc}") from exc

    try:
        data = resp.json()
    except ValueError as exc:
        logger.warning("Groq completion returned invalid JSON: %s", exc)
        raise GroqError("Groq completion returned invalid JSON") from exc

    choices = data.get("choices") or []
    if not choices:
        raise GroqError("Groq completion returned no choices")
    message = choices[0].get("message") or {}
    content = message.get("content") or ""
    if not content:
        raise GroqError("Groq completion returned empty content")
    return content
