"""RAG service (Phase 3): embedding generation, storage, hybrid search, reranking.

No API routes, no SSE, no chat generation. Pure async I/O for embedding/storage
and search; CPU-bound FlashRank reranking runs via asyncio.to_thread.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import math
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TypeVar
from uuid import UUID

import httpx
from google.genai import Client, types, errors as genai_errors
from pgvector.sqlalchemy import Vector
from sqlalchemy import Delete, Select, delete, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.schemas import CodeChunk, Repository
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Embedding rate-minimum-interval guard (shared across service instances).
#
# EMBED_MIN_INTERVAL_SECONDS is the minimum wall-clock delay between embedding
# batch requests. Held as module-level state so it applies across concurrent
# batches and across EmbeddingService instances created per ingestion job.
# ---------------------------------------------------------------------------

_embed_lock = asyncio.Lock()
_embed_last_call: float = 0.0

# ---------------------------------------------------------------------------
# Token-per-minute limiter (shared across service instances).
#
# EMBED_TOKENS_PER_MINUTE caps estimated tokens sent to the embedding API
# within any sliding 60s window. Tokens are estimated as len(text) / 4.
# Held as module-level state so the limit applies across batches and across
# EmbeddingService instances created per ingestion job.
# ---------------------------------------------------------------------------

_token_lock = asyncio.Lock()
_token_window: collections.deque[tuple[float, float]] = collections.deque()

_TOKEN_WINDOW_SECONDS = 60.0
_MAX_429_WAIT_SECONDS = 600.0  # give up after 10 minutes of 429 waiting


def _parse_delay(value: object) -> float | None:
    """Parse a retry-delay value like ``"27s"`` or ``27`` into seconds."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if text.endswith("s"):
            text = text[:-1]
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _retry_hint(exc: BaseException) -> float | None:
    """Extract a retry-delay hint (seconds) from a rate-limit response, if present."""
    # GenAI APIError: RetryInfo.retryDelay in details, or "retry in Xs" message.
    if isinstance(exc, genai_errors.APIError):
        details = exc.details if isinstance(exc.details, dict) else {}
        err = (
            details.get("error", {})
            if isinstance(details.get("error"), dict)
            else {}
        )
        for viol in err.get("details", []) or []:
            if isinstance(viol, dict) and "retryDelay" in viol:
                hint = _parse_delay(viol.get("retryDelay"))
                if hint is not None:
                    return hint
        msg = exc.message or ""
        m = re.search(r"retry in ([\d.]+)\s*s", msg)
        if m:
            return float(m.group(1))
        resp = exc.response
        if resp is not None:
            headers = getattr(resp, "headers", {}) or {}
            ra = headers.get("retry-after")
            if ra:
                try:
                    return float(ra)
                except ValueError:
                    return None
        return None

    # httpx.HTTPStatusError.
    if isinstance(exc, httpx.HTTPStatusError):
        headers = exc.response.headers
        retry_after = headers.get("retry-after")
        if retry_after:
            try:
                return float(retry_after)
            except ValueError:
                return None
        reset = headers.get("x-ratelimit-reset")
        if reset and reset.isdigit():
            return max(0.0, int(reset) - time.time())
    return None


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class ConfigError(Exception):
    """Raised when configuration is invalid or missing."""


class EmbeddingError(Exception):
    """Raised when embedding generation fails after retries."""


class EmbeddingDimensionError(EmbeddingError):
    """Raised when an embedding vector has the wrong dimension."""


def _is_retryable_http(exc: BaseException) -> bool:
    """True if *exc* is a retryable HTTP/transport error (httpx or genai)."""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (429, 500, 502, 503, 504)
    if isinstance(exc, httpx.TransportError):
        return True
    if isinstance(exc, genai_errors.APIError):
        code = exc.code
        return code is not None and code in (429, 500, 502, 503, 504)
    return False


# ---------------------------------------------------------------------------
# EmbeddingService
# ---------------------------------------------------------------------------


class EmbeddingService:
    """Generates embeddings using the Google GenAI embed-content API."""

    def __init__(self) -> None:
        settings = get_settings()
        if not settings.GEMINI_API_KEY:
            raise ConfigError(
                "GEMINI_API_KEY is not set; required for embedding generation"
            )
        self._settings = settings
        self._client = Client(api_key=settings.GEMINI_API_KEY)

    async def _enforce_min_interval(self) -> None:
        """Wait, if needed, so at least EMBED_MIN_INTERVAL_SECONDS elapses
        between embedding batch requests (shared across instances)."""
        global _embed_last_call
        settings = get_settings()
        min_interval = settings.EMBED_MIN_INTERVAL_SECONDS
        if min_interval <= 0:
            return
        async with _embed_lock:
            now = time.monotonic()
            elapsed = now - _embed_last_call
            if elapsed < min_interval:
                await asyncio.sleep(min_interval - elapsed)
            _embed_last_call = time.monotonic()

    async def _wait_for_token_budget(
        self,
        estimated_tokens: float,
        on_throttle: Callable[[float], None] | None = None,
    ) -> None:
        """Wait until the sliding 60s token window has room for *estimated_tokens*.

        Tokens are tracked as module-level state so the limit applies across
        batches and across EmbeddingService instances. If a single batch
        exceeds the per-minute limit it is sent alone (never deadlocks).
        """
        settings = get_settings()
        limit = settings.EMBED_TOKENS_PER_MINUTE
        if limit <= 0:
            return
        # A single batch larger than the limit can never fit; send it alone.
        if estimated_tokens > limit:
            return
        while True:
            async with _token_lock:
                now = time.monotonic()
                cutoff = now - _TOKEN_WINDOW_SECONDS
                while _token_window and _token_window[0][0] <= cutoff:
                    _token_window.popleft()
                used = sum(tok for _, tok in _token_window)
                if used + estimated_tokens <= limit:
                    _token_window.append((now, estimated_tokens))
                    return
            # Compute how long until the oldest entry expires.
            async with _token_lock:
                if _token_window:
                    oldest = _token_window[0][0]
                    sleep_for = max(0.1, (oldest + _TOKEN_WINDOW_SECONDS) - now + 0.05)
                else:
                    sleep_for = 1.0
            sleep_for = min(sleep_for, 5.0)
            if on_throttle:
                try:
                    on_throttle(round(sleep_for, 1))
                except Exception:  # noqa: BLE001 — never break throttling
                    logger.exception("on_throttle callback raised")
            await asyncio.sleep(sleep_for)

    @staticmethod
    def _estimate_tokens(texts: list[str]) -> float:
        """Estimate token count as len(text) / 4 per text."""
        return sum(len(text) / 4.0 for text in texts)

    def _status_and_hint(
        self, exc: BaseException
    ) -> tuple[int | None, float | None]:
        """Return (http status, retry-delay hint) for httpx or genai errors."""
        if isinstance(exc, genai_errors.APIError):
            return exc.code, _retry_hint(exc)
        if isinstance(exc, httpx.HTTPStatusError):
            return exc.response.status_code, _retry_hint(exc)
        return None, None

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

    def _embed_config(self, task_type: str) -> types.EmbedContentConfig:
        return types.EmbedContentConfig(
            task_type=task_type,
            output_dimensionality=get_settings().EMBEDDING_DIM,
        )

    async def _embed_batch(
        self,
        texts: list[str],
        task_type: str,
        on_retry: Callable[[float], None] | None = None,
        on_throttle: Callable[[float], None] | None = None,
    ) -> list[list[float]]:
        settings = get_settings()
        # Enforce the minimum interval between batch requests (shared across
        # instances) and the sliding per-minute token budget.
        await self._enforce_min_interval()
        await self._wait_for_token_budget(
            self._estimate_tokens(texts), on_throttle=on_throttle
        )

        total_429_wait = 0.0
        non_429_attempts = 0

        while True:
            try:
                resp = await self._client.aio.models.embed_content(
                    model=settings.GEMINI_EMBEDDING_MODEL,
                    contents=texts,
                    config=self._embed_config(task_type),
                )
                break  # success
            except (genai_errors.APIError, httpx.HTTPStatusError) as exc:
                status, hint = self._status_and_hint(exc)
                if hint is not None:
                    last_hint = hint
                # 4xx client errors (except 429) are non-retryable.
                if status in (400, 401, 403):
                    raise EmbeddingError(
                        f"Embedding API error (HTTP {status}): non-retryable"
                    ) from exc
                if status == 429:
                    # 429: sleep hint+1s, then retry the SAME batch. The wait
                    # does NOT count toward EMBED_MAX_RETRIES, but we give up
                    # after 10 minutes of total 429 waiting.
                    delay = (hint if hint is not None else 1.0) + 1.0
                    total_429_wait += delay
                    if total_429_wait > _MAX_429_WAIT_SECONDS:
                        raise EmbeddingError(
                            "Embedding API rate limit/quota exceeded. "
                            "Gave up after 10 minutes of retrying. "
                            "Retry later or index a smaller repository (max_files)."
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
                        f"Embedding API error (HTTP {status}) after retries"
                    ) from exc
                backoff = min(float(2 ** (non_429_attempts - 1)), 60.0)
                if on_retry:
                    try:
                        on_retry(backoff)
                    except Exception:  # noqa: BLE001
                        logger.exception("on_retry callback raised")
                await asyncio.sleep(backoff)
                continue
            except httpx.TransportError:
                non_429_attempts += 1
                if non_429_attempts > settings.EMBED_MAX_RETRIES:
                    raise EmbeddingError(
                        "Embedding API error after retries"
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
                raise EmbeddingError(f"Embedding API error: {exc}") from exc

        embeddings: list[list[float]] = []
        for emb in resp.embeddings or []:
            vec = list(emb.values or [])
            self._validate_dimension(vec)
            embeddings.append(self.l2_normalize(vec))

        if len(embeddings) != len(texts):
            raise EmbeddingError(
                f"Embedding API returned {len(embeddings)} vectors for "
                f"{len(texts)} inputs"
            )
        return embeddings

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
        on_retry(delay) while a batch waits on a retry backoff, and
        on_throttle(delay) while waiting for the per-minute token budget.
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
                    "RETRIEVAL_DOCUMENT",
                    on_retry=on_retry,
                    on_throttle=on_throttle,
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
        vecs = await self._embed_batch([text], "RETRIEVAL_QUERY")
        return vecs[0]


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


async def store_chunks(
    session: AsyncSession,
    repo_id: UUID,
    chunks: Iterable[CodeChunk],
    embeddings: Iterable[list[float]],
) -> int:
    """Store chunks + embeddings for a repo in ONE transaction.

    Deletes existing code_chunks for repo_id, bulk-inserts new rows (batches
    of 500), then updates repositories.chunk_count / file_count. Idempotent
    for re-indexing the same repo.

    Returns the number of chunks stored.
    """
    chunk_list = list(chunks)
    embedding_list = list(embeddings)
    if len(chunk_list) != len(embedding_list):
        raise ValueError(
            f"chunks ({len(chunk_list)}) != embeddings ({len(embedding_list)})"
        )

    async with session.begin():
        # 1. Delete existing chunks for this repo.
        await session.execute(
            delete(CodeChunk).where(CodeChunk.repo_id == repo_id)
        )

        # 2. Bulk insert in batches of 500. Do not insert id (default) or tsv
        #    (generated always).
        batch_size = 500
        for i in range(0, len(chunk_list), batch_size):
            batch = chunk_list[i : i + batch_size]
            batch_embs = embedding_list[i : i + batch_size]
            rows = []
            for ch, emb in zip(batch, batch_embs):
                rows.append(
                    {
                        "repo_id": repo_id,
                        "file_path": ch.file_path,
                        "start_line": ch.start_line,
                        "end_line": ch.end_line,
                        "language": ch.language,
                        "chunk_type": ch.chunk_type,
                        "symbol_name": ch.symbol_name,
                        "code_snippet": ch.code_snippet,
                        "embedding": emb,
                    }
                )
            await session.execute(insert(CodeChunk), rows)

        # 3. Update repository counts.
        if chunk_list:
            file_count = len({ch.file_path for ch in chunk_list})
        else:
            file_count = 0
        await session.execute(
            update(Repository)
            .where(Repository.id == repo_id)
            .values(
                chunk_count=len(chunk_list),
                file_count=file_count,
                status="indexed",
                error_message=None,
            )
        )

    return len(chunk_list)


# ---------------------------------------------------------------------------
# SearchHit
# ---------------------------------------------------------------------------


@dataclass
class SearchHit:
    chunk_id: UUID
    file_path: str
    start_line: int
    end_line: int
    language: str
    chunk_type: str
    symbol_name: str | None
    code_snippet: str
    vector_rank: int | None = None
    keyword_rank: int | None = None
    rrf_score: float = 0.0
    rerank_score: float | None = None


# ---------------------------------------------------------------------------
# Keyword query builder
# ---------------------------------------------------------------------------

_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "a", "is", "are", "how", "what", "does", "do", "where",
        "which", "in", "of", "to", "and", "for", "with", "this", "that",
        "it", "me", "show", "explain", "code", "file",
    }
)

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _split_identifier(ident: str) -> list[str]:
    """Split snake_case and camelCase into sub-tokens, keeping the original."""
    tokens: list[str] = [ident]
    # snake_case
    if "_" in ident:
        for part in ident.split("_"):
            if part:
                tokens.append(part.lower())
    # camelCase: insert boundary before uppercase letters
    parts = re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?=[A-Z]|$)", ident)
    if len(parts) > 1:
        for p in parts:
            if p:
                tokens.append(p.lower())
    # Dedupe preserving order.
    seen: set[str] = set()
    out: list[str] = []
    for t in tokens:
        tl = t.lower()
        if tl not in seen:
            seen.add(tl)
            out.append(tl)
    return out


def build_keyword_query(question: str) -> str | None:
    """Build an OR-joined tsquery string from a natural-language question.

    - Extracts tokens with [A-Za-z_][A-Za-z0-9_]*
    - Splits snake_case and camelCase identifiers into sub-tokens
    - Lowercases, drops stopwords, dedupes preserving order, caps at 12 tokens
    - Returns None if no tokens remain
    - Only [a-z0-9_] characters, safe for to_tsquery('simple', ...)
    """
    raw_tokens = _TOKEN_RE.findall(question)
    tokens: list[str] = []
    for tok in raw_tokens:
        for sub in _split_identifier(tok):
            if sub not in _STOPWORDS:
                tokens.append(sub)
    # Dedupe preserving order.
    seen: set[str] = set()
    deduped: list[str] = []
    for t in tokens:
        if t not in seen:
            seen.add(t)
            deduped.append(t)
    if not deduped:
        return None
    capped = deduped[:12]
    return " | ".join(capped)


# ---------------------------------------------------------------------------
# pgvector version detection (cached)
# ---------------------------------------------------------------------------

_pgvector_version_cache: str | None = None
_pgvector_version_lock = threading.Lock()


async def _detect_pgvector_version(session: AsyncSession) -> str:
    global _pgvector_version_cache
    if _pgvector_version_cache is not None:
        return _pgvector_version_cache
    with _pgvector_version_lock:
        if _pgvector_version_cache is not None:
            return _pgvector_version_cache
        result = await session.execute(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        )
        row = result.first()
        version = row[0] if row else "0.0.0"
        _pgvector_version_cache = version
        return version


# ---------------------------------------------------------------------------
# Vector search
# ---------------------------------------------------------------------------


async def vector_search(
    session: AsyncSession,
    repo_id: UUID,
    query_vec: list[float],
    k: int,
) -> list[object]:
    """Cosine-similarity search over code_chunks for a repo.

    Uses embedding <=> :q (pgvector cosine distance), ordered ascending,
    limited to k. Sets hnsw.ef_search locally; if pgvector >= 0.8.0 also
    sets hnsw.iterative_scan = relaxed_order for repo-filtered queries.
    Returns rows with (id, file_path, start_line, end_line, language,
    chunk_type, symbol_name, code_snippet).
    """
    settings = get_settings()
    version = await _detect_pgvector_version(session)
    try:
        major, minor = version.split(".")[:2]
        version_ge_08 = (int(major), int(minor)) >= (0, 8)
    except (ValueError, AttributeError):
        version_ge_08 = False

    await session.execute(
        text("SELECT set_config('hnsw.ef_search', :ef, true)"), {"ef": str(int(settings.HNSW_EF_SEARCH))}
    )
    if version_ge_08:
        await session.execute(
            text("SET LOCAL hnsw.iterative_scan = relaxed_order")
        )

    stmt: Select = (
        select(
            CodeChunk.id,
            CodeChunk.file_path,
            CodeChunk.start_line,
            CodeChunk.end_line,
            CodeChunk.language,
            CodeChunk.chunk_type,
            CodeChunk.symbol_name,
            CodeChunk.code_snippet,
        )
        .where(CodeChunk.repo_id == repo_id)
        .where(CodeChunk.embedding.is_not(None))
        .order_by(CodeChunk.embedding.op("<=>")(query_vec))
        .limit(k)
    )
    result = await session.execute(stmt)
    return result.all()


# ---------------------------------------------------------------------------
# Keyword search
# ---------------------------------------------------------------------------


async def keyword_search(
    session: AsyncSession,
    repo_id: UUID,
    tsquery: str | None,
    k: int,
) -> list[object]:
    """Full-text keyword search over code_chunks.tsv for a repo.

    Uses to_tsquery('simple', :q) and ts_rank_cd. Returns rows with the same
    columns as vector_search. Skips (returns []) if tsquery is None.
    """
    if tsquery is None:
        return []
    q_expr = text("to_tsquery('simple', :q)")
    stmt: Select = (
        select(
            CodeChunk.id,
            CodeChunk.file_path,
            CodeChunk.start_line,
            CodeChunk.end_line,
            CodeChunk.language,
            CodeChunk.chunk_type,
            CodeChunk.symbol_name,
            CodeChunk.code_snippet,
        )
        .where(CodeChunk.repo_id == repo_id)
        .where(CodeChunk.tsv.op("@@")(q_expr))
        .order_by(func.ts_rank_cd(CodeChunk.tsv, q_expr).desc())
        .limit(k)
    )
    result = await session.execute(stmt, {"q": tsquery})
    return result.all()


# ---------------------------------------------------------------------------
# RRF merge
# ---------------------------------------------------------------------------


def rrf_merge(
    vector_ids: list[UUID],
    keyword_ids: list[UUID],
    k: int | None = None,
) -> list[tuple[UUID, float]]:
    """Reciprocal Rank Fusion merge.

    score = sum over lists of 1/(k + rank) with 1-based ranks.
    Stable ordering on ties (preserves vector-first, then keyword order).
    """
    settings = get_settings()
    if k is None:
        k = settings.SEARCH_RRF_K
    scores: dict[UUID, float] = {}
    order: list[UUID] = []

    for rank, cid in enumerate(vector_ids, start=1):
        if cid not in scores:
            order.append(cid)
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank)

    for rank, cid in enumerate(keyword_ids, start=1):
        if cid not in scores:
            order.append(cid)
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank)

    order_index = {cid: i for i, cid in enumerate(order)}
    sorted_ids = sorted(order, key=lambda cid: (-scores[cid], order_index[cid]))
    return [(cid, scores[cid]) for cid in sorted_ids]


# ---------------------------------------------------------------------------
# Reranker (FlashRank lazy singleton)
# ---------------------------------------------------------------------------

class Reranker:
    """Lazy singleton wrapping flashrank.Ranker.

    Thread-safe creation on first use. Falls back to RRF order if FlashRank
    fails to load or errors at runtime.
    """

    _instance: "Reranker | None" = None
    _lock = threading.Lock()

    def __new__(cls) -> "Reranker":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._ranker = None
                    cls._instance._load_error: Exception | None = None
                    cls._instance._RerankRequest = None
        return cls._instance

    def _ensure_loaded(self) -> None:
        if self._ranker is not None or self._load_error is not None:
            return
        try:
            from flashrank import Ranker, RerankRequest

            self._RerankRequest = RerankRequest
            self._ranker = Ranker(
                model_name=get_settings().RERANK_MODEL,
                cache_dir=get_settings().FLASHRANK_CACHE_DIR,
            )
        except Exception as exc:  # noqa: BLE001 — fall back gracefully
            logger.warning("FlashRank failed to load: %s", exc)
            self._load_error = exc
            self._ranker = None

    async def rerank(
        self, query: str, hits: list[SearchHit], top_n: int
    ) -> list[SearchHit]:
        """Rerank hits using FlashRank. Falls back to RRF order on error."""
        self._ensure_loaded()
        if self._ranker is None or not hits:
            return hits[:top_n]

        passages = []
        for hit in hits:
            symbol = hit.symbol_name or ""
            passage_text = f"{hit.file_path} {symbol}\n{hit.code_snippet}"
            if len(passage_text) > 1500:
                passage_text = passage_text[:1500]
            passages.append({"id": str(hit.chunk_id), "text": passage_text})

        try:
            request = self._RerankRequest(query=query, passages=passages)
            result = await asyncio.to_thread(self._ranker.rerank, request)
        except Exception as exc:  # noqa: BLE001
            logger.warning("FlashRank rerank failed: %s", exc)
            return hits[:top_n]

        score_map: dict[str, float] = {}
        for item in result:
            cid = item.get("id")
            score = item.get("score", 0.0)
            if cid is not None:
                score_map[cid] = float(score)

        scored_hits = [
            (hit, score_map.get(str(hit.chunk_id), 0.0)) for hit in hits
        ]
        scored_hits.sort(key=lambda x: -x[1])
        reranked = []
        for hit, score in scored_hits:
            hit.rerank_score = score
            reranked.append(hit)
        return reranked[:top_n]


_reranker_singleton = Reranker()


def get_reranker() -> Reranker:
    """Return the shared Reranker singleton."""
    return _reranker_singleton


# ---------------------------------------------------------------------------
# Hybrid search
# ---------------------------------------------------------------------------


async def hybrid_search(
    session: AsyncSession,
    repo_id: UUID,
    question: str,
    embedder: EmbeddingService,
    reranker: Reranker | None = None,
    top_n: int | None = None,
) -> list[SearchHit]:
    """Hybrid search: vector + keyword + RRF + rerank.

    Returns list of SearchHit sorted by rerank score (or RRF score if no
    reranker). Returns [] if the repo has no chunks.
    """
    settings = get_settings()
    if top_n is None:
        top_n = settings.RERANK_TOP_N
    if reranker is None:
        reranker = get_reranker()

    timings: dict[str, float] = {}

    # Check if repo has any chunks at all.
    count_stmt = select(func.count()).select_from(CodeChunk).where(
        CodeChunk.repo_id == repo_id
    )
    count_result = await session.execute(count_stmt)
    total_chunks = count_result.scalar() or 0
    if total_chunks == 0:
        return []

    t0 = time.perf_counter()

    # 1. Embed the query.
    query_vec = await embedder.embed_query(question)
    timings["embed_query_ms"] = (time.perf_counter() - t0) * 1000

    # 2. Vector search.
    t0 = time.perf_counter()
    vector_rows = await vector_search(
        session, repo_id, query_vec, settings.SEARCH_VECTOR_K
    )
    timings["vector_search_ms"] = (time.perf_counter() - t0) * 1000
    vector_ids = [row[0] for row in vector_rows]

    # 3. Keyword search.
    t0 = time.perf_counter()
    tsquery = build_keyword_query(question)
    keyword_rows = await keyword_search(
        session, repo_id, tsquery, settings.SEARCH_KEYWORD_K
    )
    timings["keyword_search_ms"] = (time.perf_counter() - t0) * 1000
    keyword_ids = [row[0] for row in keyword_rows]

    # 4. RRF merge.
    merged = rrf_merge(vector_ids, keyword_ids)
    candidate_ids = [cid for cid, _ in merged[: settings.RERANK_CANDIDATES]]

    # 5. Build SearchHit objects for candidates, preserving merged order.
    rows_by_id: dict[UUID, object] = {}
    for row in vector_rows + keyword_rows:
        if row[0] not in rows_by_id:
            rows_by_id[row[0]] = row

    merged_dict = dict(merged)
    hits: list[SearchHit] = []
    for cid in candidate_ids:
        row = rows_by_id[cid]
        hit = SearchHit(
            chunk_id=row[0],
            file_path=row[1],
            start_line=row[2],
            end_line=row[3],
            language=row[4],
            chunk_type=row[5],
            symbol_name=row[6],
            code_snippet=row[7],
            vector_rank=(
                vector_ids.index(cid) + 1 if cid in vector_ids else None
            ),
            keyword_rank=(
                keyword_ids.index(cid) + 1 if cid in keyword_ids else None
            ),
            rrf_score=merged_dict[cid],
        )
        hits.append(hit)

    # 6. Rerank.
    t0 = time.perf_counter()
    hits = await reranker.rerank(question, hits, top_n)
    timings["rerank_ms"] = (time.perf_counter() - t0) * 1000

    logger.debug("hybrid_search timings: %s", timings)
    return hits


async def search_chunks(
    session: AsyncSession,
    repo_id: UUID,
    query: str,
    top_k: int = 6,
) -> list[SearchHit]:
    """Convenience hybrid search: embed *query* and return top_k SearchHits."""
    embedder = EmbeddingService()
    return await hybrid_search(session, repo_id, query, embedder, top_n=top_k)


# ---------------------------------------------------------------------------
# Citation
# ---------------------------------------------------------------------------


def format_citation(hit: SearchHit) -> str:
    """Return [file_path:start-end] citation string."""
    return f"[{hit.file_path}:{hit.start_line}-{hit.end_line}]"
