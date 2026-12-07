"""Pure tests for build_keyword_query and rrf_merge (no DB, no network)."""

import pytest

from app.services.rag_service import build_keyword_query, rrf_merge
from uuid import uuid4


# ---------------------------------------------------------------------------
# build_keyword_query
# ---------------------------------------------------------------------------

def test_build_keyword_query_basic():
    q = build_keyword_query("how does dependency injection work")
    assert q is not None
    tokens = q.split(" | ")
    # All tokens lowercase, only [a-z0-9_]
    assert all(t.islower() and all(c.islower() or c.isdigit() or c == "_" for c in t) for t in tokens)
    assert "dependency" in tokens
    assert "injection" in tokens
    assert "work" in tokens
    # Stopwords removed
    assert "how" not in tokens
    assert "does" not in tokens


def test_build_keyword_query_camel_case():
    q = build_keyword_query("StripeWebhook handler")
    tokens = q.split(" | ")
    assert "stripewebhook" in tokens
    assert "stripe" in tokens
    assert "webhook" in tokens
    assert "handler" in tokens


def test_build_keyword_query_snake_case():
    q = build_keyword_query("verify_signature function")
    tokens = q.split(" | ")
    assert "verify_signature" in tokens
    assert "verify" in tokens
    assert "signature" in tokens


def test_build_keyword_query_dedupe():
    q = build_keyword_query("foo foo bar foo")
    tokens = q.split(" | ")
    assert tokens.count("foo") == 1
    assert tokens.count("bar") == 1


def test_build_keyword_query_cap_at_12():
    many = " ".join(f"word{i}" for i in range(20))
    q = build_keyword_query(many)
    tokens = q.split(" | ")
    assert len(tokens) <= 12


def test_build_keyword_query_empty():
    assert build_keyword_query("the a is are how what") is None
    assert build_keyword_query("") is None


def test_build_keyword_query_safe_chars():
    """Injection-looking input yields only safe tokens."""
    q = build_keyword_query("'); DROP TABLE users;--")
    assert q is not None
    tokens = q.split(" | ")
    for t in tokens:
        assert all(c.islower() or c.isdigit() or c == "_" for c in t)
    assert "drop" in tokens
    assert "table" in tokens
    assert "users" in tokens


# ---------------------------------------------------------------------------
# rrf_merge
# ---------------------------------------------------------------------------

def test_rrf_merge_basic():
    a1, a2, a3 = uuid4(), uuid4(), uuid4()
    b2, b3, b4 = a2, a3, uuid4()  # overlap
    merged = rrf_merge([a1, a2, a3], [b2, b3, b4], k=60)
    scores = dict(merged)
    assert scores[a2] == pytest.approx(1 / 62 + 1 / 61)
    assert scores[a3] == pytest.approx(1 / 63 + 1 / 62)
    assert scores[a1] == pytest.approx(1 / 61)
    assert scores[b4] == pytest.approx(1 / 63)
    # Sorted by score desc
    score_values = [s for _, s in merged]
    assert score_values == sorted(score_values, reverse=True)


def test_rrf_merge_item_in_one_list_only():
    a1 = uuid4()
    b2 = uuid4()
    merged = rrf_merge([a1], [b2], k=60)
    scores = dict(merged)
    assert scores[a1] == pytest.approx(1 / 61)
    assert scores[b2] == pytest.approx(1 / 61)


def test_rrf_merge_tie_stability():
    a1, a2 = uuid4(), uuid4()
    merged = rrf_merge([a1, a2], [a2, a1], k=60)
    # Both have same score: 1/61 + 1/62. Tie -> vector order preserved.
    assert merged[0][0] == a1
    assert merged[1][0] == a2


def test_rrf_merge_empty():
    assert rrf_merge([], []) == []
    u1 = uuid4()
    merged = rrf_merge([u1], [])
    assert merged == [(u1, 1 / 61)]  # k=60, rank=1 -> 1/(60+1)
