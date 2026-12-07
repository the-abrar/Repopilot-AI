"""Architecture diagram generation (Phase 4).

Builds deterministic repository facts from the DB, asks Gemini for a single
Mermaid ``flowchart TD``, sanitizes it, and falls back to a deterministic
diagram when the LLM output is unavailable or unsafe. All fact extraction and
sanitization are pure functions so they can be unit-tested without the LLM.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from google.genai import Client, types
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.schemas import CodeChunk, Repository
from app.services.groq_client import complete_groq_chat

logger = logging.getLogger(__name__)

DIAGRAM_SOURCE_MARKER = "%% source:"

_NODE_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_HTML_TAG_RE = re.compile(r"<[A-Za-z][\s\S]*?>")
_CLICK_DIRECTIVE_RE = re.compile(r"(^|\s)click\s")


@dataclass(frozen=True)
class ChunkEntry:
    file_path: str
    language: str
    chunk_type: str
    code_snippet: str


@dataclass
class DirFacts:
    name: str
    file_count: int
    languages: list[str] = field(default_factory=list)
    subdirs: dict[str, int] = field(default_factory=dict)


@dataclass
class RepoFacts:
    directories: list[DirFacts]
    root_file_count: int
    language_counts: dict[str, int]
    internal_edges: list[tuple[str, str]]
    external_packages: list[tuple[str, int]]
    sample_files: list[str] = field(default_factory=list)
    key_code_chunks: list[dict[str, str]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Import extraction (pure)
# ---------------------------------------------------------------------------

_IMPORT_PATTERNS: dict[str, list[re.Pattern[str]]] = {
    "python": [
        re.compile(r"^\s*import\s+([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)", re.M),
        re.compile(r"^\s*from\s+([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s+import\b", re.M),
    ],
    "javascript": [
        re.compile(r"^\s*import\s+(?:[^;]*?\s+from\s+)?['\"]([^'\"]+)['\"]", re.M),
        re.compile(r"require\(\s*['\"]([^'\"]+)['\"]\s*\)", re.M),
    ],
    "typescript": [
        re.compile(r"^\s*import\s+(?:[^;]*?\s+from\s+)?['\"]([^'\"]+)['\"]", re.M),
        re.compile(r"require\(\s*['\"]([^'\"]+)['\"]\s*\)", re.M),
    ],
    "tsx": [
        re.compile(r"^\s*import\s+(?:[^;]*?\s+from\s+)?['\"]([^'\"]+)['\"]", re.M),
        re.compile(r"require\(\s*['\"]([^'\"]+)['\"]\s*\)", re.M),
    ],
    "java": [
        re.compile(r"^\s*import\s+([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s*;", re.M),
    ],
    "php": [
        re.compile(r"^\s*use\s+([A-Za-z_][A-Za-z0-9_]*(?:\\[A-Za-z_][A-Za-z0-9_]*)*)\s*;", re.M),
    ],
    "dart": [
        re.compile(r"^\s*import\s+['\"]([^'\"]+)['\"]", re.M),
    ],
    "cpp": [],
    "sql": [],
}


def extract_imports(code: str, language: str) -> list[str]:
    """Return module paths imported by *code* for *language*."""
    patterns = _IMPORT_PATTERNS.get(language, [])
    found: list[str] = []
    for pat in patterns:
        for m in pat.finditer(code):
            found.append(m.group(1))
    return found


def _normalize_module(module_path: str) -> str:
    """Strip wrapper prefixes and take the top-level segment."""
    path = module_path.strip()
    if path.startswith("package:"):
        path = path[len("package:"):]
    path = path.replace("\\", ".")
    return path.split(".")[0]


# ---------------------------------------------------------------------------
# Fact building (pure)
# ---------------------------------------------------------------------------


def _path_segments(file_path: str) -> list[str]:
    return file_path.replace("\\", "/").split("/")


def build_facts(entries: list[ChunkEntry]) -> RepoFacts:
    """Build deterministic repository facts from chunk entries.

    Pure function of its input. No database, no LLM.
    """
    # Distinct files with their language.
    file_language: dict[str, str] = {}
    block_entries: list[ChunkEntry] = []
    for e in entries:
        if e.file_path not in file_language:
            file_language[e.file_path] = e.language
        if e.chunk_type == "block":
            block_entries.append(e)

    top_dirs: dict[str, DirFacts] = {}
    root_files: list[str] = []
    language_files: dict[str, set[str]] = {}

    for fp, lang in file_language.items():
        language_files.setdefault(lang, set()).add(fp)
        segs = _path_segments(fp)
        if len(segs) == 1:
            root_files.append(fp)
            continue
        top = segs[0]
        df = top_dirs.setdefault(
            top, DirFacts(name=top, file_count=0, languages=[], subdirs={})
        )
        df.file_count += 1
        if lang not in df.languages:
            df.languages.append(lang)
        if len(segs) >= 3:
            second = segs[1]
            df.subdirs[second] = df.subdirs.get(second, 0) + 1

    directories = sorted(top_dirs.values(), key=lambda d: (-d.file_count, d.name))
    for d in directories:
        d.languages.sort()
    language_counts = {k: len(v) for k, v in sorted(language_files.items())}

    # Import graph.
    known_internal = set(top_dirs.keys())
    root_stems = {fp.rsplit(".", 1)[0] if "." in fp else fp for fp in root_files}
    known_internal |= root_stems

    internal_edges: set[tuple[str, str]] = set()
    external_counts: dict[str, int] = {}

    for e in block_entries:
        segs = _path_segments(e.file_path)
        source_top = segs[0] if len(segs) > 1 else "__root__"
        for module_path in extract_imports(e.code_snippet, e.language):
            candidate = _normalize_module(module_path)
            if not candidate or candidate in ("__init__",):
                continue
            if candidate == source_top:
                continue  # skip self-loops
            if candidate in known_internal:
                internal_edges.add((source_top, candidate))
            else:
                external_counts[candidate] = external_counts.get(candidate, 0) + 1

    external_packages = sorted(
        external_counts.items(), key=lambda kv: (-kv[1], kv[0])
    )[:10]

    # Sample some file paths and key code chunks (e.g., classes/functions)
    sample_files = sorted(list(file_language.keys()))[:20]
    key_chunks = []
    for e in entries:
        if e.chunk_type in ("class", "function", "module") and len(key_chunks) < 5:
            key_chunks.append({
                "path": e.file_path,
                "type": e.chunk_type,
                "snippet": e.code_snippet[:300] + "..." if len(e.code_snippet) > 300 else e.code_snippet
            })

    return RepoFacts(
        directories=directories,
        root_file_count=len(root_files),
        language_counts=language_counts,
        internal_edges=sorted(internal_edges),
        external_packages=external_packages,
        sample_files=sample_files,
        key_code_chunks=key_chunks,
    )


# ---------------------------------------------------------------------------
# Mermaid sanitization (pure)
# ---------------------------------------------------------------------------


def _strip_fences(text: str) -> str:
    """Remove surrounding markdown code fences if present."""
    stripped = text.strip()
    if stripped.startswith("```"):
        # Find the closing fence after the opening one.
        first_newline = stripped.find("\n")
        if first_newline == -1:
            return ""
        rest = stripped[first_newline + 1:]
        close = rest.rfind("```")
        if close != -1:
            rest = rest[:close]
        return rest
    return stripped


def _escape_label(label: str) -> str:
    """Escape characters that could break out of a quoted Mermaid label."""
    return (
        label.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def sanitize_mermaid(text: str) -> str | None:
    """Return sanitized Mermaid source, or ``None`` if unsafe or invalid.

    Rules:
      * first non-empty line must start with ``flowchart`` or ``graph``
      * no ``<script``, ``javascript:``, ``click`` directives, ``%%{`` init
        directives, or raw HTML
      * node ids match ``[A-Za-z][A-Za-z0-9_]*``
      * labels must be quoted ``["..."]`` with inner quotes/brackets escaped
      * node/edge limits are enforced (reject, never truncate silently)
    """
    text = _strip_fences(text)
    lines = text.split("\n")

    first_non_empty: str | None = None
    for line in lines:
        if line.strip():
            first_non_empty = line.strip()
            break
    if first_non_empty is None:
        return None
    if not (
        first_non_empty.startswith("flowchart") or first_non_empty.startswith("graph")
    ):
        return None

    lowered = text.lower()
    if "<script" in lowered:
        return None
    if "javascript:" in lowered:
        return None
    if _CLICK_DIRECTIVE_RE.search(text):
        return None
    if "%%{" in text:
        return None
    if _HTML_TAG_RE.search(text):
        return None

    settings = get_settings()
    max_nodes = settings.DIAGRAM_MAX_NODES
    max_edges = settings.DIAGRAM_MAX_EDGES

    node_def_re = re.compile(
        r'^(\s*)([A-Za-z][A-Za-z0-9_]*)\s*\["(.*)"\]\s*$'
    )
    edge_re = re.compile(
        r"^(\s*)([A-Za-z][A-Za-z0-9_]*)\s*-->\s*(?:\|[^|]*\|\s*)?([A-Za-z][A-Za-z0-9_]*)\s*$"
    )

    nodes: set[str] = set()
    edges = 0
    out: list[str] = []

    for raw in lines:
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("%%"):
            out.append(raw)
            continue
        if stripped.startswith(("flowchart", "graph", "subgraph")) or stripped == "end":
            out.append(raw)
            continue
        m = node_def_re.match(line)
        if m:
            indent, nid, label = m.group(1), m.group(2), m.group(3)
            nodes.add(nid)
            out.append(f'{indent}{nid}["{_escape_label(label)}"]')
            continue
        m = edge_re.match(line)
        if m:
            nodes.add(m.group(2))
            nodes.add(m.group(3))
            edges += 1
            out.append(raw)
            continue
        # Unrecognized line -> reject.
        return None

    if len(nodes) > max_nodes:
        return None
    if edges > max_edges:
        return None

    return "\n".join(out)


# ---------------------------------------------------------------------------
# Fallback diagram (deterministic)
# ---------------------------------------------------------------------------


def _node_id(name: str, used: set[str]) -> str:
    nid = re.sub(r"[^A-Za-z0-9_]", "_", name) or "node"
    if not nid[0].isalpha():
        nid = "n_" + nid
    while nid in used:
        nid += "_"
    used.add(nid)
    return nid


def build_fallback_diagram(facts: RepoFacts) -> str:
    """Build a deterministic Mermaid diagram straight from the facts."""
    settings = get_settings()
    used: set[str] = set()
    lines: list[str] = ["flowchart TD"]

    # Directories as nodes, grouped by subgraph layers where useful.
    dir_nodes: dict[str, str] = {}
    for d in facts.directories:
        nid = _node_id(d.name, used)
        dir_nodes[d.name] = nid
        label = f"{d.name} ({d.file_count} files)"
        lines.append(f'    {nid}["{label}"]')

    if facts.root_file_count:
        root_id = _node_id("root", used)
        lines.append(f'    {root_id}["Root ({facts.root_file_count} files)"]')

    # Internal import edges between included directories.
    included = set(dir_nodes.keys())
    edge_count = 0
    for src, dst in facts.internal_edges:
        if src in included and dst in included:
            lines.append(f'    {dir_nodes[src]} --> {dir_nodes[dst]}')
            edge_count += 1
            if edge_count >= settings.DIAGRAM_MAX_EDGES:
                break

    # Top external packages in a separate subgraph.
    if facts.external_packages:
        lines.append("    subgraph External[External packages]")
        for pkg, _count in facts.external_packages[:5]:
            nid = _node_id(f"ext_{pkg}", used)
            lines.append(f'        {nid}["{pkg}"]')
        lines.append("    end")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def generate_architecture_diagram(
    session: AsyncSession, repo_id: UUID, llm_client: Client | None
) -> str | None:
    """Return a Mermaid diagram for *repo_id*, storing it with a source marker.

    Returns ``None`` when the repo has no chunks. Never raises: LLM failures
    fall back to a deterministic diagram. The stored value is prefixed with
    ``%% source: llm|fallback`` as its first line; the caller is responsible
    for committing the session.
    """
    repo = await session.get(Repository, repo_id)
    if repo is None:
        return None

    result = await session.execute(
        select(
            CodeChunk.file_path,
            CodeChunk.language,
            CodeChunk.chunk_type,
            CodeChunk.code_snippet,
        ).where(CodeChunk.repo_id == repo_id)
    )
    entries = [
        ChunkEntry(fp, lang, ctype, snippet)
        for fp, lang, ctype, snippet in result.all()
    ]
    if not entries:
        return None

    facts = build_facts(entries)

    mermaid: str | None = None
    source: Literal["llm", "fallback"] = "fallback"

    if llm_client is not None:
        settings = get_settings()

        # 1. Primary: Groq (OpenAI-compatible, single-shot, stream=False).
        if settings.GROQ_API_KEY:
            try:
                prompt = _build_llm_prompt(facts)
                text = await complete_groq_chat(
                    [
                        {
                            "role": "system",
                            "content": (
                                "Output only Mermaid flowchart code. No prose, no "
                                "markdown fences, no directives."
                            ),
                        },
                        {"role": "user", "content": prompt},
                    ],
                    model=settings.GROQ_CHAT_MODEL,
                    temperature=0.1,
                )
                candidate = sanitize_mermaid(text or "")
                if candidate is not None:
                    mermaid = candidate
                    source = "llm"
            except Exception:  # noqa: BLE001 — fall back to Gemini
                logger.warning("Groq diagram generation failed for repo %s", repo_id)

        # 2. Fallback: Gemini (configured model, then lite).
        if mermaid is None:
            models_to_try = [settings.GEMINI_CHAT_MODEL]
            if settings.GEMINI_CHAT_MODEL != "gemini-3.5-flash-lite":
                models_to_try.append("gemini-3.5-flash-lite")

            for model_name in models_to_try:
                try:
                    prompt = _build_llm_prompt(facts)
                    resp = await llm_client.aio.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            system_instruction=(
                                "Output only Mermaid flowchart code. No prose, no "
                                "markdown fences, no directives."
                            ),
                            temperature=0.1,
                        ),
                    )
                    text = resp.text or ""
                    candidate = sanitize_mermaid(text)
                    if candidate is not None:
                        mermaid = candidate
                        source = "llm"
                        break
                except Exception:  # noqa: BLE001 — fall back on any LLM failure
                    logger.warning("LLM diagram generation failed for model %s, repo %s", model_name, repo_id)
                    continue

    if mermaid is None:
        mermaid = build_fallback_diagram(facts)
        # Sanitize the fallback too; it should always pass.
        if sanitize_mermaid(mermaid) is None:
            logger.error("Fallback diagram failed sanitization for repo %s", repo_id)
            return None
        source = "fallback"

    repo.architecture_mermaid = f"{DIAGRAM_SOURCE_MARKER} {source}\n{mermaid}"
    await session.flush()
    return mermaid


def _build_llm_prompt(facts: RepoFacts) -> str:
    parts: list[str] = []
    parts.append("You are a senior software architect.")
    parts.append("")
    parts.append("Repository facts (derived from the codebase):")
    parts.append(f"- Top-level directories: {len(facts.directories)}")
    for d in facts.directories:
        subs = ", ".join(f"{k}({v})" for k, v in d.subdirs.items()) or "(none)"
        parts.append(
            f"  * {d.name}: {d.file_count} files, languages={','.join(d.languages)}, subdirs={subs}"
        )
    if facts.root_file_count:
        parts.append(f"- Root files: {facts.root_file_count}")

    parts.append("")
    parts.append("Sample File Paths:")
    for f in facts.sample_files:
        parts.append(f"  - {f}")

    if facts.key_code_chunks:
        parts.append("")
        parts.append("Key Code Snippets:")
        for chunk in facts.key_code_chunks:
            parts.append(f"  - File: {chunk['path']} ({chunk['type']})")
            parts.append("    ```")
            parts.append(f"    {chunk['snippet']}")
            parts.append("    ```")

    parts.append("")
    parts.append(f"- Languages: {dict(sorted(facts.language_counts.items()))}")
    parts.append(f"- Internal import edges: {len(facts.internal_edges)}")
    for src, dst in facts.internal_edges:
        parts.append(f"  * {src} -> {dst}")
    parts.append(f"- External packages: {facts.external_packages}")
    parts.append("")
    parts.append(
        "Produce ONE Mermaid `flowchart TD` diagram using ONLY the components "
        "and edges above. Ensure the diagram accurately represents the real directory structure and relationships."
    )
    parts.append(f"- At most {get_settings().DIAGRAM_MAX_NODES} nodes.")
    parts.append(f"- At most {get_settings().DIAGRAM_MAX_EDGES} edges.")
    parts.append("- Use short quoted labels like `src[\"src\"]`.")
    parts.append("- Subgraphs are allowed to group layers.")
    parts.append(
        "- Output only the Mermaid code, starting with `flowchart TD`. "
        "No prose, no markdown fences."
    )
    return "\n".join(parts)
