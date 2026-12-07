"""Tests for import graph extraction (pure)."""

from app.services.diagram_service import ChunkEntry, build_facts, extract_imports


def test_extract_python_imports():
    code = "import os\nfrom foo.bar import baz\nimport a.b as c\n"
    assert extract_imports(code, "python") == ["os", "a.b", "foo.bar"]


def test_extract_ts_imports():
    code = "import { foo } from './bar'\nimport * as ns from 'pkg'\nrequire('req')\n"
    found = extract_imports(code, "typescript")
    assert "./bar" in found
    assert "pkg" in found
    assert "req" in found


def test_extract_java_imports():
    code = "import java.util.List;\nimport a.b.C;\n"
    assert extract_imports(code, "java") == ["java.util.List", "a.b.C"]


def test_extract_php_imports():
    code = "use App\\Models\\User;\nuse Foo\\Bar;\n"
    assert extract_imports(code, "php") == ["App\\Models\\User", "Foo\\Bar"]


def test_extract_dart_imports():
    code = "import 'package:my_app/foo.dart'\nimport 'bar.dart'\n"
    found = extract_imports(code, "dart")
    assert "package:my_app/foo.dart" in found
    assert "bar.dart" in found


def test_build_facts_internal_vs_external():
    entries = [
        ChunkEntry("src/main.py", "python", "block", "import os\nfrom src.utils import helper\nimport requests\n"),
        ChunkEntry("src/utils.py", "python", "block", "import json\n"),
        ChunkEntry("src/x.py", "python", "block", "import lib.helper\n"),
        ChunkEntry("lib/run.java", "java", "block", "import lib.helper;\nimport java.util.List;\n"),
    ]
    facts = build_facts(entries)
    # Real internal edge: src imports lib.
    assert ("src", "lib") in facts.internal_edges
    # Self-loops and same-dir imports are skipped.
    assert ("src", "src") not in facts.internal_edges
    assert ("lib", "lib") not in facts.internal_edges
    # os, requests, json, java -> external
    external = {pkg for pkg, _ in facts.external_packages}
    assert "os" in external
    assert "requests" in external
    assert "json" in external
    assert "java" in external


def test_build_facts_languages_and_counts():
    entries = [
        ChunkEntry("src/a.py", "python", "block", "x = 1"),
        ChunkEntry("src/b.py", "python", "block", "x = 2"),
        ChunkEntry("lib/c.java", "java", "block", "class C {}"),
    ]
    facts = build_facts(entries)
    assert facts.language_counts == {"java": 1, "python": 2}
    dir_names = {d.name for d in facts.directories}
    assert dir_names == {"src", "lib"}
    src_dir = next(d for d in facts.directories if d.name == "src")
    assert src_dir.file_count == 2
