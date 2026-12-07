"""Phase 3 smoke CLI.

Fetch a GitHub repo, chunk it, embed the chunks, store them in pgvector, then
run hybrid search for one or more queries.

CLI: python -m scripts.smoke_phase3 https://github.com/owner/repo
    [--max-files 60] [--query "how does X work?"] [--query ...] [--token T]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections import Counter
from uuid import uuid4

from sqlalchemy import insert, select, update

from app.core.database import async_session_factory
from app.core.config import get_settings
from app.models.schemas import CodeChunk, Repository, parse_github_url
from app.services.chunker_service import chunk_files
from app.services.github_service import (
    FetchedFile,
    GitHubService,
    GitHubError,
)
from app.services.rag_service import (
    EmbeddingService,
    SearchHit,
    format_citation,
    hybrid_search,
    store_chunks,
)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="RepoPilot AI Phase 3 smoke test")
    p.add_argument("url", help="GitHub repository URL")
    p.add_argument(
        "--token", default=None, help="GitHub token (optional)"
    )
    p.add_argument(
        "--max-files",
        type=int,
        default=None,
        help="Maximum number of files to fetch/chunk",
    )
    p.add_argument(
        "--query",
        action="append",
        default=[],
        help="Search query (can be repeated)",
    )
    return p


async def _upsert_repo(
    session, owner: str, name: str, url: str, status: str, error_message: str | None = None
) -> UUID:
    """Insert or update a repositories row, return its id."""
    result = await session.execute(
        select(Repository.id).where(
            Repository.owner == owner, Repository.name == name
        )
    )
    row = result.first()
    now = None  # server_default handles timestamps
    if row is None:
        repo_id = uuid4()
        await session.execute(
            insert(Repository).values(
                id=repo_id,
                owner=owner,
                name=name,
                url=url,
                default_branch="main",
                status=status,
                error_message=error_message,
            )
        )
    else:
        repo_id = row[0]
        await session.execute(
            update(Repository)
            .where(Repository.id == repo_id)
            .values(status=status, error_message=error_message)
        )
    await session.commit()
    return repo_id


async def _run(url: str, token: str | None, max_files: int | None, queries: list[str]) -> None:
    settings = get_settings()
    owner, repo_name = parse_github_url(url)
    repo_url = f"https://github.com/{owner}/{repo_name}"

    total_t0 = time.perf_counter()
    timings: dict[str, float] = {}

    async with async_session_factory() as session:
        # 1. Upsert repo row: fetching
        repo_id = await _upsert_repo(
            session, owner, repo_name, repo_url, "fetching"
        )
        print(f"Repo: {owner}/{repo_name} (id={repo_id})")

        # 2. Fetch files
        t0 = time.perf_counter()
        files: list[FetchedFile] = []
        skipped = 0
        try:
            async with GitHubService(token=token) as svc:
                async for ev in svc.iter_repo_files(owner, repo_name):
                    if ev.kind == "file":
                        assert ev.file is not None
                        files.append(ev.file)
                    elif ev.kind == "skipped":
                        skipped += 1
            if max_files is not None:
                files = files[:max_files]
        except GitHubError as exc:
            await _upsert_repo(session, owner, repo_name, repo_url, "failed", str(exc))
            print(f"GitHub error: {exc}")
            sys.exit(1)
        timings["fetch_ms"] = (time.perf_counter() - t0) * 1000
        print(f"Fetched {len(files)} files (skipped {skipped}) in {timings['fetch_ms']:.0f}ms")

        # 3. Chunk files
        await _upsert_repo(session, owner, repo_name, repo_url, "parsing")
        t0 = time.perf_counter()
        chunk_objs = await chunk_files(files)
        timings["chunk_ms"] = (time.perf_counter() - t0) * 1000
        print(f"Chunked into {len(chunk_objs)} chunks in {timings['chunk_ms']:.0f}ms")

        # 4. Embed chunks
        await _upsert_repo(session, owner, repo_name, repo_url, "embedding")
        embed_texts = [
            EmbeddingService.build_embedding_text(
                c.file_path, c.language, c.symbol_name, c.code_snippet
            )
            for c in chunk_objs
        ]
        t0 = time.perf_counter()
        embed_calls = 0

        def on_progress(done: int, total: int) -> None:
            nonlocal embed_calls
            embed_calls = done
            print(f"  embedding progress: {done}/{total} batches")

        embeddings = await EmbeddingService().embed_documents(
            embed_texts, on_progress=on_progress
        )
        timings["embed_ms"] = (time.perf_counter() - t0) * 1000
        print(f"Embedded {len(embeddings)} vectors ({embed_calls} batches) in {timings['embed_ms']:.0f}ms")

        # 5. Store chunks
        stored = await store_chunks(session, repo_id, chunk_objs, embeddings)
        await _upsert_repo(session, owner, repo_name, repo_url, "indexed")
        timings["store_ms"] = 0.0  # included in embedding transaction
        print(f"Stored {stored} chunks")

    total_elapsed = (time.perf_counter() - total_t0) * 1000
    print(f"\nTotal pipeline: {total_elapsed:.0f}ms")
    print(f"Timings: { {k: round(v, 0) for k, v in timings.items()} }")

    # 6. Search
    if not queries:
        print("\nNo queries provided; skipping search.")
        return

    async with async_session_factory() as session:
        embedder = EmbeddingService()
        for query in queries:
            print(f"\n=== Query: {query} ===")
            t0 = time.perf_counter()
            hits = await hybrid_search(
                session, repo_id, query, embedder
            )
            search_ms = (time.perf_counter() - t0) * 1000
            print(f"Search ({len(hits)} results) in {search_ms:.0f}ms")
            for i, hit in enumerate(hits, start=1):
                snippet_first3 = " | ".join(
                    hit.code_snippet.split("\n")[:3]
                )[:100]
                print(
                    f"  {i}. {format_citation(hit)} "
                    f"symbol={hit.symbol_name} "
                    f"v_rank={hit.vector_rank} k_rank={hit.keyword_rank} "
                    f"rrf={hit.rrf_score:.4f} rerank={hit.rerank_score} "
                    f"snippet={snippet_first3!r}"
                )


def main() -> None:
    args = _build_parser().parse_args()
    try:
        asyncio.run(
            _run(args.url, args.token, args.max_files, args.query)
        )
    except KeyboardInterrupt:
        print("\nInterrupted")
        sys.exit(130)


if __name__ == "__main__":
    main()
