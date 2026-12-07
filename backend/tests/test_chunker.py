"""Tests for chunker_service.py (pure chunking, no I/O)."""

import pytest

from app.services.chunker_service import (
    CodeChunkData,
    chunk_file,
    chunk_files,
    _split_by_lines,
)

from app.services.github_service import FetchedFile


def _lines(content: str) -> list[str]:
    return content.split("\n")


def _verify_snippet(chunk: CodeChunkData, content: str) -> None:
    lines = _lines(content)
    expected = "\n".join(lines[chunk.start_line - 1 : chunk.end_line])
    assert chunk.code_snippet == expected


def _verify_invariants(chunks: list[CodeChunkData], content: str) -> None:
    lines = _lines(content)
    total = len(lines)
    prev_end = 0
    for c in chunks:
        assert c.start_line >= 1, c
        assert c.end_line >= c.start_line, c
        assert c.end_line <= total, c
        assert c.code_snippet == "\n".join(
            lines[c.start_line - 1 : c.end_line]
        ), c
        assert c.code_snippet.strip(), c
        # non-split chunks should not overlap previous
        if c.start_line <= prev_end:
            # overlap only allowed for split parts (contain "part ")
            assert c.symbol_name is not None and "(part " in c.symbol_name, c
        prev_end = max(prev_end, c.end_line)
    # ordered by start_line
    starts = [c.start_line for c in chunks]
    assert starts == sorted(starts)


PYTHON_FUNC = '''@decorator
def add(a: int, b: int) -> int:
    """Docstring."""
    return a + b


class Calculator:
    VALUE = 0

    def method(self):
        return self.VALUE
'''


def test_python_function_and_class():
    chunks = chunk_file("a.py", PYTHON_FUNC, "python")
    _verify_invariants(chunks, PYTHON_FUNC)
    types = [(c.chunk_type, c.symbol_name, c.start_line, c.end_line) for c in chunks]
    assert ("function", "add", 1, 4) in types  # decorator included
    assert ("class", "Calculator", 7, 11) in types
    for c in chunks:
        _verify_snippet(c, PYTHON_FUNC)


PYTHON_IMPORTS = '''import os
import sys
from typing import List

CONSTANT = 1

def func():
    pass
'''


def test_python_imports_first_block():
    chunks = chunk_file("a.py", PYTHON_IMPORTS, "python")
    _verify_invariants(chunks, PYTHON_IMPORTS)
    # First block should include the import header.
    first = chunks[0]
    assert first.chunk_type == "block"
    assert "import os" in first.code_snippet
    assert first.start_line == 1


TSX = '''export interface Props { name: string; }
export const Button = () => <div>hi</div>;
export function Comp(props: Props) { return <div/>; }
class Greeter {
    greet() { return "hi"; }
}
'''


def test_tsx():
    chunks = chunk_file("a.tsx", TSX, "tsx")
    _verify_invariants(chunks, TSX)
    syms = [(c.symbol_name, c.chunk_type) for c in chunks]
    # interface, arrow function const, function, class
    assert any(s == "Props" and t == "class" for s, t in syms)
    assert any(s == "Button" and t == "function" for s, t in syms)
    assert any(s == "Comp" and t == "function" for s, t in syms)
    assert any(s == "Greeter" and t == "class" for s, t in syms)
    for c in chunks:
        _verify_snippet(c, TSX)


JAVA = '''public class User implements Interface {
    private String name;
    public User(String name) { this.name = name; }
    public String getName() { return name; }
}
'''


def test_java():
    chunks = chunk_file("a.java", JAVA, "java")
    _verify_invariants(chunks, JAVA)
    for c in chunks:
        _verify_snippet(c, JAVA)
    # small class -> single class chunk
    assert any(c.chunk_type == "class" and c.symbol_name == "User" for c in chunks)


PHP = '''<?php
class User {
    public $name;
    public function getName() { return $this->name; }
}
'''


def test_php():
    chunks = chunk_file("a.php", PHP, "php")
    _verify_invariants(chunks, PHP)
    for c in chunks:
        _verify_snippet(c, PHP)


CPP = '''class MyClass {
public:
    int method() { return 1; }
};
'''


def test_cpp():
    chunks = chunk_file("a.cpp", CPP, "cpp")
    _verify_invariants(chunks, CPP)
    for c in chunks:
        _verify_snippet(c, CPP)


SQL = "CREATE TABLE users (id INT);\n\nSELECT * FROM users WHERE id = 1;"


def test_sql_fallback():
    chunks = chunk_file("a.sql", SQL, "sql")
    _verify_invariants(chunks, SQL)
    assert all(c.chunk_type == "block" for c in chunks)
    for c in chunks:
        _verify_snippet(c, SQL)


def test_empty_file():
    assert chunk_file("empty.py", "", "python") == []


def test_unicode_content():
    content = "# comment \u00e9\u00e8\ndef func():\n    return '\u0041'\n"
    chunks = chunk_file("uni.py", content, "python")
    _verify_invariants(chunks, content)
    for c in chunks:
        _verify_snippet(c, content)


def test_syntax_error_falls_back():
    bad = "def : : :\nnot valid python [[[\n"
    # must not raise
    chunks = chunk_file("bad.py", bad, "python")
    _verify_invariants(chunks, bad)
    assert len(chunks) >= 1


def test_oversized_function_split():
    content = "def huge():\n" + "\n".join(f"    x = {i}" for i in range(200))
    chunks = chunk_file("big.py", content, "python")
    _verify_invariants(chunks, content)
    func_chunks = [c for c in chunks if c.chunk_type == "function"]
    assert len(func_chunks) > 1
    assert all("(part " in (c.symbol_name or "") for c in func_chunks)
    for c in chunks:
        _verify_snippet(c, content)


def test_chunk_files_async():
    files = [
        FetchedFile(path="a.py", sha="s1", language="python", content="def f():\n    pass\n", size=0),
        FetchedFile(path="b.sql", sha="s2", language="sql", content="SELECT 1;\n", size=0),
    ]
    import asyncio

    chunks = asyncio.run(chunk_files(files))
    assert len(chunks) >= 2
    paths = {c.file_path for c in chunks}
    assert paths == {"a.py", "b.sql"}


def test_split_by_lines_basic():
    content = "\n".join(f"line {i}" for i in range(1, 25))
    ranges = _split_by_lines(content, size_lines=10, overlap=2)
    assert ranges[0] == (1, 10)
    assert ranges[1] == (9, 18)  # overlap 2
    assert ranges[2] == (17, 24)
