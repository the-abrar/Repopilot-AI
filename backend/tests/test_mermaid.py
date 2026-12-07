"""Tests for Mermaid sanitization and fallback diagram (pure)."""

import pytest

from app.services.diagram_service import (
    RepoFacts,
    DirFacts,
    build_fallback_diagram,
    sanitize_mermaid,
)


def _good() -> str:
    return (
        "flowchart TD\n"
        '    src["src (3 files)"]\n'
        '    lib["lib (2 files)"]\n'
        '    src --> lib\n'
        '    ext["os"]\n'
    )


def test_sanitize_mermaid_accepts_good_diagram():
    assert sanitize_mermaid(_good()) is not None


def test_sanitize_mermaid_strips_fences():
    text = "```mermaid\n" + _good() + "\n```\n"
    assert sanitize_mermaid(text) is not None


def test_sanitize_mermaid_rejects_no_flowchart():
    assert sanitize_mermaid("graph LR\n    A[\"a\"]\n") is not None
    assert sanitize_mermaid("sequenceDiagram\n    A->>B\n") is None


def test_sanitize_mermaid_rejects_script():
    assert sanitize_mermaid(_good() + "\n<script>alert(1)</script>\n") is None


def test_sanitize_mermaid_rejects_javascript_url():
    assert sanitize_mermaid(_good() + "\n    A[\"javascript:alert(1)\"]\n") is None


def test_sanitize_mermaid_rejects_click_directive():
    assert sanitize_mermaid(_good() + "\n    click src \"http://x\"\n") is None


def test_sanitize_mermaid_rejects_init_directive():
    assert sanitize_mermaid(_good() + "\n%%{init: {'theme': 'base'}}\n") is None


def test_sanitize_mermaid_rejects_raw_html():
    assert sanitize_mermaid(_good() + "\n    <img src=x onerror=alert(1)>\n") is None


def test_sanitize_mermaid_rejects_unsafe_id():
    # Node id starting with a digit is invalid.
    assert sanitize_mermaid("flowchart TD\n    1abc[\"x\"]\n") is None


def test_sanitize_mermaid_rejects_too_many_nodes():
    from app.core.config import get_settings

    max_nodes = get_settings().DIAGRAM_MAX_NODES
    lines = ["flowchart TD"]
    for i in range(max_nodes + 1):
        lines.append(f'    n{i}["n{i}"]')
    assert sanitize_mermaid("\n".join(lines)) is None


def test_sanitize_mermaid_rejects_too_many_edges():
    from app.core.config import get_settings

    max_edges = get_settings().DIAGRAM_MAX_EDGES
    lines = ["flowchart TD", '    a["a"]', '    b["b"]']
    for i in range(max_edges + 1):
        lines.append(f"    a --> b")
    assert sanitize_mermaid("\n".join(lines)) is None


def test_sanitize_mermaid_escapes_labels():
    text = "flowchart TD\n    src[\"a\"b[c\"]\n"
    out = sanitize_mermaid(text)
    assert out is not None
    assert '\\"' in out or '\\[b\\]' in out


def test_fallback_diagram_passes_sanitize():
    facts = RepoFacts(
        directories=[
            DirFacts(name="src", file_count=5, languages=["python"], subdirs={"utils": 2}),
            DirFacts(name="lib", file_count=2, languages=["java"], subdirs={}),
        ],
        root_file_count=1,
        language_counts={"python": 6, "java": 2},
        internal_edges=[("src", "lib")],
        external_packages=[("os", 3), ("json", 1)],
    )
    diagram = build_fallback_diagram(facts)
    assert sanitize_mermaid(diagram) is not None
    assert "flowchart TD" in diagram
