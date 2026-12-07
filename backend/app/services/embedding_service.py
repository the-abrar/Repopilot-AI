"""Embedding service using OpenAI's async client (text-embedding-3-small).

Generates embeddings for code chunks in batches with retry logic. Pure async
I/O — no database, no routes.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable, Iterable
from typing import TypeVar

from openai import (
    APIConnectionError,
    APIError,
    APIStatusError,
    AsyncOpenAI,
    RateLimitError,
)

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class EmbeddingError(Exception):
    """Raised when embedding generation fails after retries."""


class EmbeddingDimensionError(EmbeddingError):
    """Raised when an embedding vector has the wrong dimension."""


class ConfigError(Exception):
    """Raised when configuration is invalid or missing."""


V = TypeVar("V")


class EmbeddingService:
    """Generates embeddings using OpenAI's async client (text-embedding-3-small).

    Embeds texts in batches of EMBED_BATCH_SIZE with up to EMBED_CONCURRENCY
    batches in flight. Retries on 429/5xx/transport errors with exponential
    backoff; 4xx (except 429) are non-retryable.
    """

    def __init__(self) -> None:
        settings = get_settings()
        api_key = settings.OPENAI_API_KEY
        if not api_key:
            raise ConfigError(
                "OPENAI_API_KEY is not set; required for embedding generation"
            )
        self._settings = settings
        self._client = AsyncOpenAI(api_key=api_key)
        self._model = settings.OPENAI_EMBEDDING_MODEL
        self._dimensions = settings.OPENAI_EMBEDDING_DIMENSIONS

    # ------------------------------------------------------------------
    # Text preparation
    # ------------------------------------------------------------------

    @staticmethod
    def build_embedding_text(
        file_path: str, language: str, symbol_name: str | None, code: str
    ) -> str:
        """Build the text to embed for a code chunk.

        Format:
            File: {file_path}
            Language: {language}
            Symbol: {symbol_name}   (omitted if None)

            {code}
        """
        lines: list[str] = [
            f"File: {file_path}",
            f"Language: {language}",
        ]
        if symbol_name:
            lines.append(f"Symbol: {symbol_name}")
        lines.append("")
        lines.append(code)
        text = "\n".join(lines)
        max_chars = get_settings().EMBED_MAX_CHARS
        if len(text) > max_chars:
            text = text[:max_chars]
        return text

    # ------------------------------------------------------------------
    # Vector helpers
    # ------------------------------------------------------------------

    @staticmethod
    def l2_normalize(vec: list[float]) -> list[float]:
        """L2-normalize a vector. Zero vector returns as-is."""
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            return list(vec)
        return [v / norm for v in vec]

    @staticmethod
    def _validate_dimension(vec: list[float]) -> None:
        expected = get_settings().EMBEDDING_DIM
        if len(vec) != expected:
            raise EmbeddingDimensionError(
                f"Embedding dimension {len(vec)} != expected {expected}"
            )

    # ------------------------------------------------------------------
    # Embedding generation
    # ------------------------------------------------------------------

    async def _embed_batch(
        self,
        texts: list[str],
        on_retry: Callable[[float], None] | None = None,
    ) -> list[list[float]]:
        settings = get_settings()

        non_429_attempts = 0
        total_429_wait = 0.0

        while True:
            try:
                kwargs: dict = {
                    "model": self._model,
                    "input": texts,
                }
                if self._dimensions:
                    kwargs["dimensions"] = self._dimensions

                resp = await self._client.embeddings.create(**kwargs)
                break  # success
            except RateLimitError as exc:
                # 429: honor retry-after, then retry the same batch.
                delay = self._retry_delay_from_exc(exc) or 1.0
                total_429_wait += delay
                if total_429_wait > 600.0:
                    raise EmbeddingError(
                        "OpenAI embedding rate limit exceeded. "
                        "Gave up after 10 minutes of retrying."
                    ) from exc
                if on_retry:
                    try:
                        on_retry(delay)
                    except Exception:  # noqa: BLE001
                        logger.exception("on_retry callback raised")
                await asyncio.sleep(delay)
                continue
            except APIStatusError as exc:
                status = exc.status_code
                if status in (400, 401, 403):
                    raise EmbeddingError(
                        f"OpenAI embedding API error (HTTP {status}): non-retryable"
                    ) from exc
                if status == 429:
                    delay = self._retry_delay_from_exc(exc) or 1.0
                    total_429_wait += delay
                    if total_429_wait > 600.0:
                        raise EmbeddingError(
                            "OpenAI embedding rate limit exceeded. "
                            "Gave up after 10 minutes of retrying."
                        ) from exc
                    if on_retry:
                        try:
                            on_retry(delay)
                        except Exception:  # noqa: BLE001
                            logger.exception("on_retry callback raised")
                    await asyncio.sleep(delay)
                    continue
                # 5xx retryable: count toward EMBED_MAX_RETRIES.
                non_429_attempts += 1
                if non_429_attempts > settings.EMBED_MAX_RETRIES:
                    raise EmbeddingError(
                        f"OpenAI embedding API error (HTTP {status}) after retries"
                    ) from exc
                backoff = min(float(2 ** (non_429_attempts - 1)), 60.0)
                if on_retry:
                    try:
                        on_retry(backoff)
                    except Exception:  # noqa: BLE001
                        logger.exception("on_retry callback raised")
                await asyncio.sleep(backoff)
                continue
            except APIConnectionError as exc:
                non_429_attempts += 1
                if non_429_attempts > settings.EMBED_MAX_RETRIES:
                    raise EmbeddingError(
                        "OpenAI embedding API error after retries"
                    ) from exc
                backoff = min(float(2 ** (non_429_attempts - 1)), 60.0)
                if on_retry:
                    try:
                        on_retry(backoff)
                    except Exception:  # noqa: BLE001
                        logger.exception("on_retry callback raised")
                await asyncio.sleep(backoff)
                continue
            except APIError as exc:
                non_429_attempts += 1
                if non_429_attempts > settings.EMBED_MAX_RETRIES:
                    raise EmbeddingError(
                        f"OpenAI embedding API error: {exc}"
                    ) from exc
                backoff = min(float(2 ** (non_429_attempts - 1)), 60.0)
                if on_retry:
                    try:
                        on_retry(backoff)
                    except Exception:  # noqa: BLE001
                        logger.exception("on_retry callback raised")
                await asyncio.sleep(backoff)
                continue
            except Exception as exc:  # noqa: BLE001 — translate to EmbeddingError
                raise EmbeddingError(f"OpenAI embedding API error: {exc}") from exc

        embeddings: list[list[float]] = []
        for item in resp.data or []:
            vec = list(item.embedding or [])
            self._validate_dimension(vec)
            embeddings.append(self.l2_normalize(vec))

        if len(embeddings) != len(texts):
            raise EmbeddingError(
                f"OpenAI returned {len(embeddings)} vectors for "
                f"{len(texts)} inputs"
            )
        return embeddings

    @staticmethod
    def _retry_delay_from_exc(exc: BaseException) -> float | None:
        """Extract a retry-delay hint (seconds) from an OpenAI error."""
        headers = getattr(exc, "headers", None) or {}
        ra = headers.get("retry-after")
        if ra:
            try:
                return float(ra)
            except ValueError:
                return None
        # OpenAI error message may contain "retry after Xs" or similar.
        msg = str(exc)
        import re

        m = re.search(r"retry.?after.?([\d.]+)\s*s?", msg, re.IGNORECASE)
        if m:
            return float(m.group(1))
        return None

    async def embed_documents(
        self,
        texts: list[str],
        on_progress: Callable[[int, int], None] | None = None,
        on_retry: Callable[[float], None] | None = None,
        on_throttle: Callable[[float], None] | None = None,
    ) -> list[list[float]]:
        """Embed a list of texts in batches, preserving input order.

        Batches of EMBED_BATCH_SIZE; at most EMBED_CONCURRENCY batches in
        flight. Calls on_progress(done, total) after each batch completes,
        on_retry(delay) while a batch waits on a retry backoff.
        """
        settings = get_settings()
        batch_size = settings.EMBED_BATCH_SIZE
        concurrency = settings.EMBED_CONCURRENCY

        batches: list[list[str]] = []
        for i in range(0, len(texts), batch_size):
            batches.append(texts[i : i + batch_size])

        if not batches:
            return []

        sem = asyncio.Semaphore(concurrency)
        results: list[list[float] | None] = [None] * len(batches)

        async def _embed_one(batch_index: int, batch: list[str]) -> None:
            async with sem:
                vecs = await self._embed_batch(
                    batch,
                    on_retry=on_retry,
                )
                results[batch_index] = vecs
                if on_progress:
                    done = sum(1 for r in results if r is not None)
                    on_progress(done, len(batches))

        tasks = [
            asyncio.create_task(_embed_one(i, b)) for i, b in enumerate(batches)
        ]
        await asyncio.gather(*tasks)

        flat: list[list[float]] = []
        for batch_vecs in results:
            if batch_vecs is None:
                raise EmbeddingError("Embedding batch returned None")
            flat.extend(batch_vecs)
        return flat

    async def embed_query(self, text: str) -> list[float]:
        """Embed a single query text."""
        vecs = await self._embed_batch([text])
        return vecs[0]
