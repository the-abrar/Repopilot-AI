"""Tests for the context builder (pure)."""

from uuid import uuid4

from app.services.chat_service import build_context
from app.services.rag_service import SearchHit


def _hit(file_path, start, end, symbol, language="python", snippet="x", rerank_score=1.0):
    return SearchHit(
        chunk_id=uuid4(),
        file_path=file_path,
        start_line=start,
        end_line=end,
        language=language,
        chunk_type="function",
        symbol_name=symbol,
        code_snippet=snippet,
        rerank_score=rerank_score,
    )


def test_context_budget_respected():
    hits = [
        _hit("a.py", 1, 5, "foo", snippet="def foo():\n    pass\n" * 20),
        _hit("b.py", 1, 3, "bar", snippet="bar = 1\n" * 20),
    ]
    context, sources = build_context(hits, budget=200)
    assert len(context) <= 200


def test_context_order_and_numbering():
    hits = [
        _hit("b.py", 1, 2, "second", rerank_score=0.9),
        _hit("a.py", 1, 2, "first", rerank_score=0.5),
    ]
    context, sources = build_context(hits, budget=10000)
    # Rerank order: b.py first -> source [1], a.py second -> source [2].
    assert sources[0]["id"] == 1 and sources[0]["file_path"] == "b.py"
    assert sources[1]["id"] == 2 and sources[1]["file_path"] == "a.py"
    assert "[1] b.py:1-2 (second)" in context
    assert "[2] a.py:1-2 (first)" in context
    # b.py appears before a.py in the context text.
    assert context.index("b.py") < context.index("a.py")


def test_context_truncates_last_chunk():
    big = "z" * 5000
    hits = [_hit("a.py", 1, 2, "foo", snippet=big)]
    context, sources = build_context(hits, budget=100)
    assert len(context) <= 100
    assert "[1] a.py:1-2 (foo)" in context
    assert "```python" in context


def test_context_empty():
    context, sources = build_context([], budget=1000)
    assert context == ""
    assert sources == []
