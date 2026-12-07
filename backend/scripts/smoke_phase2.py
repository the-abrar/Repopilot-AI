"""Phase 2 smoke CLI.

Fetch a GitHub repo's source files and chunk them, printing a summary.
No database is involved. Falls back to local sample files when the network
is unavailable so the script can be run offline.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter, defaultdict

from app.models.schemas import parse_github_url
from app.services.chunker_service import CodeChunkData, chunk_file, chunk_files
from app.services.github_service import (
    FetchedFile,
    GitHubService,
    GitHubError,
)

PROGRESS_EVERY = 25


def _local_samples() -> list[FetchedFile]:
    """Deterministic sample files used when the network is unavailable."""
    return [
        FetchedFile(
            path="src/math.py",
            sha="sha-math",
            language="python",
            content=(
                "def add(a: int, b: int) -> int:\n"
                '    """Return the sum of a and b."""\n'
                "    return a + b\n"
            ),
            size=0,
        ),
        FetchedFile(
            path="src/greeter.ts",
            sha="sha-greeter",
            language="typescript",
            content=(
                "export interface Greeter {\n"
                "    greet(name: string): string;\n"
                "}\n"
                "export class EnglishGreeter implements Greeter {\n"
                "    greet(name: string): string {\n"
                "        return `Hello, ${name}`;\n"
                "    }\n"
                "}\n"
            ),
            size=0,
        ),
        FetchedFile(
            path="db/schema.sql",
            sha="sha-schema",
            language="sql",
            content=(
                "CREATE TABLE users (\n"
                "    id INTEGER PRIMARY KEY,\n"
                "    name TEXT NOT NULL\n"
                ");\n"
                "\n"
                "CREATE TABLE posts (\n"
                "    id INTEGER PRIMARY KEY,\n"
                "    user_id INTEGER REFERENCES users(id)\n"
                ");\n"
            ),
            size=0,
        ),
        FetchedFile(
            path="lib/utils.js",
            sha="sha-utils",
            language="javascript",
            content=(
                "export const sum = (xs: number[]) => xs.reduce((a, b) => a + b, 0);\n"
                "export function greet(who: string) {\n"
                "    return `Hi, ${who}`;\n"
                "}\n"
            ),
            size=0,
        ),
        FetchedFile(
            path="models/User.java",
            sha="sha-user",
            language="java",
            content=(
                "public class User {\n"
                "    private String name;\n"
                "    public User(String name) { this.name = name; }\n"
                "    public String getName() { return name; }\n"
                "}\n"
            ),
            size=0,
        ),
    ]


async def _fetch_real(
    owner: str, repo: str, token: str | None, max_files: int | None
) -> tuple[list[FetchedFile], int]:
    files: list[FetchedFile] = []
    skipped = 0
    async with GitHubService(token=token) as svc:
        async for event in svc.iter_repo_files(owner, repo):
            if event.kind == "file":
                assert event.file is not None
                files.append(event.file)
                if len(files) % PROGRESS_EVERY == 0:
                    print(f"  ... fetched {len(files)} files")
                if max_files is not None and len(files) >= max_files:
                    break
            elif event.kind == "skipped":
                skipped += 1
    return files, skipped


async def _run(url: str, token: str | None, max_files: int | None, allow_offline: bool) -> None:
    owner, repo = parse_github_url(url)

    files: list[FetchedFile] = []
    skipped = 0
    used_live = False
    try:
        files, skipped = await _fetch_real(owner, repo, token, max_files)
        used_live = True
    except GitHubError as exc:
        print(f"GitHub API error: {exc}")
    except Exception as exc:  # noqa: BLE001 — network unavailable offline
        print(f"Network fetch unavailable ({type(exc).__name__}: {exc})")

    if not used_live:
        print(
            "!!! NETWORK FETCH FAILED, RESULTS ARE LOCAL SAMPLES, NOT REAL GITHUB DATA !!!"
        )
        if not allow_offline:
            sys.exit(2)
        files = _local_samples()
        skipped = 0

    if max_files is not None:
        files = files[:max_files]

    print(f"\nSource: {url} ({'live GitHub' if used_live else 'local samples'})")
    print(f"Files fetched: {len(files)}  (skipped: {skipped})")

    chunks = await chunk_files(files)

    # Summary table
    by_lang: Counter[str] = Counter()
    by_type: Counter[str] = Counter()
    total_chars = 0
    for c in chunks:
        by_lang[c.language] += 1
        by_type[c.chunk_type] += 1
        total_chars += len(c.code_snippet)

    print("\nChunk summary:")
    print(f"  chunks total : {len(chunks)}")
    print(f"  avg chars    : {total_chars // len(chunks) if chunks else 0}")
    print(f"  max chars    : {max((len(c.code_snippet) for c in chunks), default=0)}")
    print("  by language  :", dict(sorted(by_lang.items())))
    print("  by type      :", dict(sorted(by_type.items())))

    # 3 sample chunks with citation
    print("\nSample chunks:")
    shown = 0
    for c in chunks:
        if shown >= 3:
            break
        snippet_preview = c.code_snippet.replace("\n", " ")[:70]
        print(
            f"  {c.file_path}:{c.start_line}-{c.end_line} "
            f"[{c.chunk_type} {c.symbol_name}] {snippet_preview!r}"
        )
        shown += 1


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="RepoPilot AI Phase 2 smoke test")
    p.add_argument("url", help="GitHub repository URL")
    p.add_argument("--token", default=None, help="GitHub token (optional)")
    p.add_argument(
        "--allow-offline",
        action="store_true",
        help="Allow offline fallback instead of exiting with code 2",
    )
    p.add_argument(
        "--max-files",
        type=int,
        default=None,
        help="Maximum number of files to fetch/chunk",
    )
    return p


def main() -> None:
    args = _build_parser().parse_args()
    try:
        asyncio.run(
            _run(args.url, args.token, args.max_files, args.allow_offline)
        )
    except KeyboardInterrupt:
        print("\nInterrupted")
        sys.exit(130)


if __name__ == "__main__":
    main()
