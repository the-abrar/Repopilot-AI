"""AST-aware code chunker (Phase 2).

Splits source files into semantic chunks (function / class / method / block)
using tree-sitter grammars, with a pure line-based fallback. Sync, pure CPU
work — no I/O, no database, no network.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

import asyncio

from tree_sitter import Node
try:
    from tree_sitter_language_pack import get_parser, has_language
except ImportError:  # pragma: no cover
    get_parser = None

    def has_language(_name: str) -> bool:
        return False

from app.core.config import get_settings

logger = logging.getLogger(__name__)

ChunkType = Literal["function", "class", "method", "block"]

_SUPPORTED_LANGUAGES: tuple[str, ...] = (
    "python",
    "javascript",
    "typescript",
    "tsx",
    "dart",
    "cpp",
    "java",
    "go",
    "php",
    "sql",
)


class _Fallback(Exception):
    """Internal control-flow exception: use the line splitter instead of AST."""


# ---------------------------------------------------------------------------
# Per-language AST node-type config (easy to extend)
# ---------------------------------------------------------------------------

_LANGUAGE_CONFIG: dict[str, dict] = {
    "python": {
        "root": "module",
        "function_types": ["function_definition"],
        "class_types": ["class_definition"],
        "wrapper_types": ["decorated_definition"],
        "namespace_types": [],
        "comment_types": ["comment"],
        "decorator_types": ["decorator"],
    },
    "javascript": {
        "root": "program",
        "function_types": ["function_declaration"],
        "class_types": ["class_declaration"],
        "wrapper_types": ["export_statement", "lexical_declaration"],
        "namespace_types": [],
        "comment_types": ["comment"],
        "decorator_types": [],
        "variable_function_value_types": ["arrow_function", "function_expression"],
    },
    "typescript": {
        "root": "program",
        "function_types": ["function_declaration"],
        "class_types": [
            "class_declaration",
            "interface_declaration",
            "enum_declaration",
            "type_alias_declaration",
        ],
        "wrapper_types": ["export_statement", "lexical_declaration"],
        "namespace_types": [],
        "comment_types": ["comment"],
        "decorator_types": [],
        "variable_function_value_types": ["arrow_function", "function_expression"],
        "class_symbol_field": "type_identifier",
    },
    "tsx": {
        "root": "program",
        "function_types": ["function_declaration"],
        "class_types": [
            "class_declaration",
            "interface_declaration",
            "enum_declaration",
            "type_alias_declaration",
        ],
        "wrapper_types": ["export_statement", "lexical_declaration"],
        "namespace_types": [],
        "comment_types": ["comment"],
        "decorator_types": [],
        "variable_function_value_types": ["arrow_function", "function_expression"],
        "class_symbol_field": "type_identifier",
    },
    "dart": {
        "root": "program",
        "function_types": ["method_signature"],
        "class_types": ["class_definition"],
        "wrapper_types": [],
        "namespace_types": [],
        "comment_types": ["comment"],
        "decorator_types": ["annotation"],
        "class_symbol_field": "identifier",
    },
    "cpp": {
        "root": "translation_unit",
        "function_types": ["function_definition"],
        "class_types": ["class_specifier", "struct_specifier"],
        "wrapper_types": ["template_declaration"],
        "namespace_types": ["namespace_definition"],
        "comment_types": ["comment"],
        "decorator_types": [],
    },
    "java": {
        "root": "program",
        "function_types": ["method_declaration", "constructor_declaration"],
        "class_types": ["class_declaration", "interface_declaration", "enum_declaration"],
        "wrapper_types": [],
        "namespace_types": [],
        "comment_types": ["comment"],
        "decorator_types": ["modifiers"],
    },
    "go": {
        "root": "source_file",
        "function_types": ["function_declaration", "method_declaration"],
        "class_types": [],
        "wrapper_types": [],
        "namespace_types": [],
        "comment_types": ["comment"],
        "decorator_types": [],
    },
    "php": {
        "root": "program",
        "function_types": ["method_declaration", "function_definition"],
        "class_types": ["class_declaration", "interface_declaration", "trait_declaration"],
        "wrapper_types": [],
        "namespace_types": [],
        "comment_types": ["comment"],
        "decorator_types": [],
        "class_symbol_field": "name",
        "method_symbol_field": "name",
    },
    "sql": {
        "root": "program",
        "function_types": [],
        "class_types": [],
        "wrapper_types": [],
        "namespace_types": [],
        "comment_types": ["comment"],
        "decorator_types": [],
    },
}

_CONFIG_FOR_LANGUAGE = _LANGUAGE_CONFIG


def _cfg(language: str) -> dict:
    return _LANGUAGE_CONFIG.get(language, {})


# ---------------------------------------------------------------------------
# Parser cache
# ---------------------------------------------------------------------------


@lru_cache(maxsize=None)
def _get_parser_cached(language: str):
    """Return a tree-sitter parser for *language*, cached via lru_cache."""
    if not has_language(language):
        logger.warning("tree-sitter grammar unavailable for %s; using fallback", language)
        return None
    return get_parser(language)


# ---------------------------------------------------------------------------
# Symbol extraction
# ---------------------------------------------------------------------------


def _child_text(node: Node, types: Iterable[str]) -> str | None:
    """Return decoded text of the first named child whose type is in *types*."""
    for child in node.named_children:
        if child.type in types:
            return child.text.decode("utf-8", "replace")
    return None


def _extract_symbol(node: Node, language: str) -> str | None:
    """Extract the symbol name from a function/class-like node."""
    cfg = _cfg(language)
    symbol_field = cfg.get("class_symbol_field")
    if node.type in cfg["class_types"]:
        field = cfg.get("class_symbol_field")
        if field:
            txt = _child_text(node, {field})
            if txt:
                return txt
        return _child_text(node, {"identifier", "type_identifier", "name"})

    if node.type in cfg["function_types"]:
        if language == "dart":
            # method_signature -> function_signature -> identifier
            fsig = _child_text(node, {"function_signature"})
            if fsig:
                # function_signature's text is "void method()"; find identifier child
                for c in node.named_children:
                    if c.type == "function_signature":
                        for gc in c.named_children:
                            if gc.type == "identifier":
                                return gc.text.decode("utf-8", "replace")
            return None
        if language == "cpp":
            # function_definition -> function_declarator -> field_identifier/identifier
            decl = _child_text(node, {"function_declarator"})
            if decl:
                for c in node.named_children:
                    if c.type == "function_declarator":
                        for gc in c.named_children:
                            if gc.type in ("field_identifier", "identifier"):
                                return gc.text.decode("utf-8", "replace")
            return None
        if language == "php":
            return _child_text(node, {"name"}) or _child_text(
                node, {"identifier", "type_identifier"}
            )
        return _child_text(node, {"identifier", "type_identifier", "name"})

    # JavaScript/TypeScript variable declarator holding a function value
    if node.type == "variable_declarator":
        value_types = set(cfg.get("variable_function_value_types", []))
        for c in node.named_children:
            if c.type in value_types:
                return _child_text(node, {"identifier"}) or _child_text(
                    node, {"property_identifier"}
                )
    return None


def _is_js_variable_function(node: Node, language: str) -> bool:
    if language not in ("javascript", "typescript", "tsx"):
        return False
    if node.type != "variable_declarator":
        return False
    value_types = set(_cfg(language).get("variable_function_value_types", []))
    return any(c.type in value_types for c in node.named_children)


# ---------------------------------------------------------------------------
# Line helpers
# ---------------------------------------------------------------------------


def _snippet(lines: list[str], start_line: int, end_line: int) -> str:
    """Return lines[start_line-1:end_line] joined (1-based inclusive)."""
    return "\n".join(lines[start_line - 1 : end_line])


def _char_count(lines: list[str], start_line: int, end_line: int) -> int:
    return sum(len(l) + 1 for l in lines[start_line - 1 : end_line])


def _extend_up_for_comments(
    node: Node, lines: list[str], language: str
) -> int:
    """Return the earliest start row (0-based) including contiguous
    comment/decorator siblings directly above *node*."""
    cfg = _cfg(language)
    protect = set(cfg.get("comment_types", [])) | set(cfg.get("decorator_types", []))
    parent = node.parent
    if parent is None:
        return node.start_point.row
    index = None
    for i, c in enumerate(parent.named_children):
        if (
            c.type == node.type
            and c.start_point == node.start_point
            and c.end_point == node.end_point
        ):
            index = i
            break
    if index is None:
        return node.start_point.row
    start_row = node.start_point.row
    j = index - 1
    while j >= 0:
        sib = parent.named_children[j]
        if sib.type in protect:
            start_row = sib.start_point.row
            j -= 1
        else:
            break
    return start_row


# ---------------------------------------------------------------------------
# Fallback splitter
# ---------------------------------------------------------------------------


def _split_by_lines(
    content: str, size_lines: int = 60, overlap: int = 10
) -> list[tuple[int, int]]:
    """Return 1-based inclusive (start, end) line ranges splitting *content*."""
    lines = content.split("\n")
    total = len(lines)
    if total == 0:
        return []
    ranges: list[tuple[int, int]] = []
    i = 0
    part = 1
    while i < total:
        start = i + 1
        end = min(i + size_lines, total)
        ranges.append((start, end))
        if end >= total:
            break
        i = end - overlap
        if i < start:
            i = start
        part += 1
    return ranges


def _split_sql_statements(content: str) -> list[tuple[int, int]]:
    """Split SQL on blank-line-separated statements, then by lines."""
    lines = content.split("\n")
    ranges: list[tuple[int, int]] = []
    stmt_start = 0
    for idx, line in enumerate(lines):
        if line.strip() == "" and stmt_start < idx:
            ranges.append((stmt_start + 1, idx))  # 1-based, end exclusive-ish
            stmt_start = idx + 1
    if stmt_start < len(lines):
        ranges.append((stmt_start + 1, len(lines)))
    # Further split any statement still > CHUNK_FALLBACK_LINES lines
    settings = get_settings()
    final: list[tuple[int, int]] = []
    for s, e in ranges:
        if (e - s + 1) <= settings.CHUNK_FALLBACK_LINES:
            final.append((s, e))
        else:
            sub = _split_by_lines(content, settings.CHUNK_FALLBACK_LINES, settings.CHUNK_FALLBACK_OVERLAP)
            # remap sub ranges (relative to content) into absolute lines
            # _split_by_lines works on full content; instead split the statement's own lines
            stmt_lines = lines[s - 1 : e]
            stmt_text = "\n".join(stmt_lines)
            sub_ranges = _split_by_lines(
                stmt_text, settings.CHUNK_FALLBACK_LINES, settings.CHUNK_FALLBACK_OVERLAP
            )
            for ss, ee in sub_ranges:
                final.append((s + ss - 1, s + ee - 1))
    return final


# ---------------------------------------------------------------------------
# Oversized node splitting
# ---------------------------------------------------------------------------


def _split_oversized(
    lines: list[str],
    start_line: int,
    end_line: int,
    chunk_type: ChunkType,
    symbol: str | None,
    settings,
) -> list[dict]:
    """Split a single node range into sub-chunks with 10-line overlap."""
    total = end_line - start_line + 1
    max_lines = settings.CHUNK_FALLBACK_LINES
    overlap = settings.CHUNK_FALLBACK_OVERLAP

    # Compute number of parts first (for "part N/M" labels).
    n = 0
    pos = 0
    while pos < total:
        n += 1
        end = min(pos + max_lines, total)
        if end >= total:
            break
        pos = end - overlap

    parts: list[dict] = []
    pos = 0
    part_num = 1
    while pos < total:
        cstart = start_line + pos
        cend = min(start_line + pos + max_lines - 1, end_line)
        sym = f"{symbol} (part {part_num}/{n})" if symbol else None
        parts.append(
            {
                "start_line": cstart,
                "end_line": cend,
                "chunk_type": chunk_type,
                "symbol": sym,
            }
        )
        if cend >= end_line:
            break
        next_pos = (cend - start_line + 1) - overlap
        if next_pos <= (cstart - start_line):
            next_pos = (cstart - start_line) + 1
        pos = next_pos
        part_num += 1
    return parts


# ---------------------------------------------------------------------------
# Chunk construction
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CodeChunkData:
    file_path: str
    start_line: int
    end_line: int
    language: str
    chunk_type: ChunkType
    symbol_name: str | None
    code_snippet: str


def _make_chunk(
    file_path: str,
    lines: list[str],
    language: str,
    chunk_type: ChunkType,
    start_line: int,
    end_line: int,
    symbol: str | None,
) -> CodeChunkData:
    return CodeChunkData(
        file_path=file_path,
        start_line=max(1, start_line),
        end_line=max(start_line, end_line),
        language=language,
        chunk_type=chunk_type,
        symbol_name=symbol,
        code_snippet=_snippet(lines, start_line, end_line),
    )


def _process_function_node(
    node: Node, lines: list[str], language: str, file_path: str, settings
) -> list[CodeChunkData]:
    """Build chunk(s) for a function node (includes leading decorators/comments)."""
    start_row = _extend_up_for_comments(node, lines, language)
    start_line = start_row + 1
    end_line = node.end_point.row + 1
    symbol = _extract_symbol(node, language)
    snippet_lines = lines[start_line - 1 : end_line]
    if _char_count(lines, start_line, end_line) > settings.CHUNK_MAX_CHARS:
        return [
            CodeChunkData(
                file_path=file_path,
                start_line=p["start_line"],
                end_line=p["end_line"],
                language=language,
                chunk_type="function",
                symbol_name=p["symbol"],
                code_snippet=_snippet(lines, p["start_line"], p["end_line"]),
            )
            for p in _split_oversized(
                lines, start_line, end_line, "function", symbol, settings
            )
        ]
    return [
        _make_chunk(
            file_path, lines, language, "function", start_line, end_line, symbol
        )
    ]


def _process_class_node(
    node: Node, lines: list[str], language: str, file_path: str, settings
) -> list[CodeChunkData]:
    """Build chunk(s) for a class-like node."""
    cfg = _cfg(language)
    start_row = _extend_up_for_comments(node, lines, language)
    start_line = start_row + 1
    end_line = node.end_point.row + 1
    symbol = _extract_symbol(node, language)

    # Find method children (direct named children of the class body).
    method_nodes: list[Node] = []
    method_types = {"method_definition", "function_definition", "method_declaration", "constructor_declaration", "method_signature"}
    for c in node.named_children:
        if c.type in ("class_body", "field_declaration_list", "declaration_list"):
            for gc in c.named_children:
                if gc.type in method_types:
                    method_nodes.append(gc)
        elif c.type in method_types:
            method_nodes.append(c)

    if _char_count(lines, start_line, end_line) <= settings.CHUNK_MAX_CHARS:
        return [
            _make_chunk(
                file_path, lines, language, "class", start_line, end_line, symbol
            )
        ]

    # Oversized class: header chunk + per-method chunks.
    chunks: list[CodeChunkData] = []
    if method_nodes:
        first_method_start = min(m.start_point.row + 1 for m in method_nodes)
        header_end = first_method_start - 1
        if header_end >= start_line:
            chunks.append(
                _make_chunk(
                    file_path, lines, language, "class", start_line, header_end, symbol
                )
            )
        for m in method_nodes:
            m_start = m.start_point.row + 1
            m_end = m.end_point.row + 1
            m_sym = _extract_symbol(m, language)
            full_sym = f"{symbol}.{m_sym}" if (symbol and m_sym) else m_sym or symbol
            chunks.append(
                _make_chunk(
                    file_path,
                    lines,
                    language,
                    "method",
                    m_start,
                    m_end,
                    full_sym,
                )
            )
    else:
        # No methods: split whole class by lines.
        chunks.extend(
            CodeChunkData(
                file_path=file_path,
                start_line=p["start_line"],
                end_line=p["end_line"],
                language=language,
                chunk_type="class",
                symbol_name=p["symbol"],
                code_snippet=_snippet(lines, p["start_line"], p["end_line"]),
            )
            for p in _split_oversized(
                lines, start_line, end_line, "class", symbol, settings
            )
        )
    return chunks


def _walk_top_level(
    root: Node, lines: list[str], language: str, file_path: str, settings
) -> list[CodeChunkData]:
    """Walk top-level children and produce chunks in order."""
    cfg = _cfg(language)
    wrapper_types = set(cfg.get("wrapper_types", []))
    namespace_types = set(cfg.get("namespace_types", []))
    function_types = set(cfg.get("function_types", []))
    class_types = set(cfg.get("class_types", []))

    chunks: list[CodeChunkData] = []
    buffer: list[tuple[int, int]] = []  # leftover line ranges (1-based inclusive)

    def flush_buffer() -> None:
        nonlocal buffer
        if not buffer:
            return
        chunks.extend(_ranges_to_blocks(buffer, lines, language, file_path, settings))
        buffer = []

    def process(node: Node) -> None:
        # Comments/decorators are consumed by _extend_up_for_comments when they
        # sit directly above a function/class; never add them as leftovers
        # (that would double-count them).
        if node.type in set(cfg.get("comment_types", [])) | set(
            cfg.get("decorator_types", [])
        ):
            return
        if node.type in wrapper_types:
            for c in node.named_children:
                process(c)
            return
        if node.type in namespace_types:
            for c in node.named_children:
                if c.type in (
                    "declaration_list",
                    "field_declaration_list",
                    "class_body",
                ):
                    for gc in c.named_children:
                        process(gc)
            return
        if node.type in function_types or _is_js_variable_function(node, language):
            flush_buffer()
            chunks.extend(
                _process_function_node(node, lines, language, file_path, settings)
            )
            return
        if node.type in class_types:
            flush_buffer()
            chunks.extend(
                _process_class_node(node, lines, language, file_path, settings)
            )
            return
        # Leftover (import, constant, module code)
        buffer.append((node.start_point.row + 1, node.end_point.row + 1))

    for child in root.named_children:
        process(child)
    flush_buffer()

    chunks.sort(key=lambda c: c.start_line)
    return chunks


def _ranges_to_blocks(
    ranges: list[tuple[int, int]],
    lines: list[str],
    language: str,
    file_path: str,
    settings,
) -> list[CodeChunkData]:
    """Merge consecutive leftover ranges into block chunks <= CHUNK_MAX_CHARS."""
    blocks: list[CodeChunkData] = []
    cur_ranges: list[tuple[int, int]] = []
    cur_chars = 0

    def flush() -> None:
        nonlocal cur_ranges, cur_chars
        if not cur_ranges:
            return
        s = cur_ranges[0][0]
        e = cur_ranges[-1][1]
        blocks.append(
            _make_chunk(file_path, lines, language, "block", s, e, None)
        )
        cur_ranges = []
        cur_chars = 0

    for s, e in ranges:
        rchars = _char_count(lines, s, e)
        if cur_chars + rchars > settings.CHUNK_MAX_CHARS and cur_ranges:
            flush()
        if rchars > settings.CHUNK_MAX_CHARS:
            # Single oversized leftover: split by lines.
            for p in _split_oversized(lines, s, e, "block", None, settings):
                blocks.append(
                    CodeChunkData(
                        file_path=file_path,
                        start_line=p["start_line"],
                        end_line=p["end_line"],
                        language=language,
                        chunk_type="block",
                        symbol_name=None,
                        code_snippet=_snippet(lines, p["start_line"], p["end_line"]),
                    )
                )
        else:
            cur_ranges.append((s, e))
            cur_chars += rchars
    flush()
    return blocks


# ---------------------------------------------------------------------------
# Tiny chunk merge
# ---------------------------------------------------------------------------


def _merge_tiny_chunks(
    chunks: list[CodeChunkData], lines: list[str], settings
) -> list[CodeChunkData]:
    """Merge tiny *block* chunks into an adjacent block chunk.

    Function/class/method chunks are never touched (preserve their identity and
    exact ranges). Tiny standalone blocks that cannot merge are left as-is.
    """
    if len(chunks) <= 1:
        return chunks
    result: list[CodeChunkData] = []
    i = 0
    while i < len(chunks):
        c = chunks[i]
        if (
            c.chunk_type == "block"
            and _char_count(lines, c.start_line, c.end_line) < settings.CHUNK_MIN_CHARS
            and len(chunks) > 1
        ):
            merged = None
            if result and result[-1].chunk_type == "block":
                prev = result[-1]
                merged = CodeChunkData(
                    file_path=prev.file_path,
                    start_line=prev.start_line,
                    end_line=c.end_line,
                    language=prev.language,
                    chunk_type="block",
                    symbol_name=None,
                    code_snippet=_snippet(lines, prev.start_line, c.end_line),
                )
                result[-1] = merged
            elif i + 1 < len(chunks) and chunks[i + 1].chunk_type == "block":
                nxt = chunks[i + 1]
                merged = CodeChunkData(
                    file_path=nxt.file_path,
                    start_line=c.start_line,
                    end_line=nxt.end_line,
                    language=nxt.language,
                    chunk_type="block",
                    symbol_name=None,
                    code_snippet=_snippet(lines, c.start_line, nxt.end_line),
                )
                result.append(merged)
                i += 2
                continue
            if merged is None:
                result.append(c)
        else:
            result.append(c)
        i += 1
    return result


# ---------------------------------------------------------------------------
# Fallback path
# ---------------------------------------------------------------------------


def _fallback_chunks(
    file_path: str,
    content: str,
    language: str,
    lines: list[str],
    total_lines: int,
    settings,
) -> list[CodeChunkData]:
    """Line-based fallback (SQL: statements first, then lines)."""
    chunks: list[CodeChunkData] = []
    if language == "sql":
        ranges = _split_sql_statements(content)
    else:
        ranges = _split_by_lines(
            content, settings.CHUNK_FALLBACK_LINES, settings.CHUNK_FALLBACK_OVERLAP
        )
    for s, e in ranges:
        if e < s:
            continue
        e = min(e, total_lines)
        if s > total_lines:
            continue
        chunks.append(
            _make_chunk(file_path, lines, language, "block", s, e, None)
        )
    chunks = _merge_tiny_chunks(chunks, lines, settings)
    return chunks


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _validate_chunks(
    chunks: list[CodeChunkData], lines: list[str], settings
) -> None:
    """Enforce invariants; log (never raise) on violation."""
    total = len(lines)
    max_allowed = int(settings.CHUNK_MAX_CHARS * 1.5)
    prev_end = 0
    for c in chunks:
        if c.start_line < 1:
            logger.warning("chunk start_line < 1: %s", c)
        if c.end_line < c.start_line:
            logger.warning("chunk end_line < start_line: %s", c)
        if c.end_line > total:
            logger.warning("chunk end_line > total lines: %s", c)
        expected = _snippet(lines, c.start_line, c.end_line)
        if c.code_snippet != expected:
            logger.warning("chunk snippet mismatch: %s", c.file_path)
        if not c.code_snippet.strip():
            logger.warning("empty chunk snippet: %s:%s-%s", c.file_path, c.start_line, c.end_line)
        if _char_count(lines, c.start_line, c.end_line) > max_allowed:
            logger.warning("chunk exceeds 1.5x max: %s", c.file_path)
        prev_end = max(prev_end, c.end_line)

# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def chunk_file(
    file_path: str, content: str, language: str
) -> list[CodeChunkData]:
    """Chunk a single file's content. Sync, pure, never raises on bad input."""
    settings = get_settings()
    lines = content.split("\n")
    total_lines = len(lines)

    if total_lines == 0 or (total_lines == 1 and lines[0] == ""):
        return []

    # SQL and unsupported/missing grammars go straight to fallback.
    if language == "sql" or language not in _SUPPORTED_LANGUAGES:
        return _fallback_chunks(file_path, content, language, lines, total_lines, settings)

    parser = _get_parser_cached(language)
    if parser is None:
        return _fallback_chunks(file_path, content, language, lines, total_lines, settings)

    try:
        tree = parser.parse(bytes(content, "utf-8"))
        if tree.root_node.has_error:
            logger.debug("AST parse had errors for %s; fallback", file_path)
            return _fallback_chunks(
                file_path, content, language, lines, total_lines, settings
            )
        chunks = _walk_top_level(tree.root_node, lines, language, file_path, settings)
    except _Fallback:
        return _fallback_chunks(file_path, content, language, lines, total_lines, settings)
    except Exception:  # noqa: BLE001 — never raise on bad input
        logger.exception("AST chunking failed for %s; fallback", file_path)
        return _fallback_chunks(file_path, content, language, lines, total_lines, settings)

    if not chunks:
        return _fallback_chunks(file_path, content, language, lines, total_lines, settings)

    chunks = _merge_tiny_chunks(chunks, lines, settings)
    _validate_chunks(chunks, lines, settings)
    return chunks


async def chunk_files(
    files: Iterable,
) -> list[CodeChunkData]:
    """Chunk multiple FetchedFile objects via asyncio.to_thread (CPU bound)."""
    settings = get_settings()
    results: list[CodeChunkData] = []

    def _one(f):
        return chunk_file(f.path, f.content, f.language)

    for f in files:
        results.extend(await asyncio.to_thread(_one, f))
    return results
