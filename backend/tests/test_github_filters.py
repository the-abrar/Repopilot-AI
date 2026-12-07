"""Tests for filter_code_entries (pure filtering logic, no network)."""

import pytest

from app.services.github_service import (
    TreeEntry,
    filter_code_entries,
    filter_tree,
)

from app.core.config import Settings


def _settings(**overrides):
    base = dict(
        MAX_FILE_SIZE_BYTES=200_000,
        MAX_FILES_PER_REPO=1500,
    )
    base.update(overrides)
    return Settings(**base)


def _entries(paths_with_size):
    return [TreeEntry(path=p, sha="sha", size=s) for p, s in paths_with_size]


def _monkeypatch_settings(monkeypatch, settings):
    import app.services.github_service as gs

    monkeypatch.setattr(gs, "get_settings", lambda: settings)


def test_keeps_supported_files(monkeypatch):
    _monkeypatch_settings(monkeypatch, _settings())
    entries = _entries(
        [("src/main.py", 100), ("lib/utils.js", 50), ("app/models/User.java", 80)]
    )
    kept = filter_code_entries(entries)
    assert {e.path for e in kept} == {"src/main.py", "lib/utils.js", "app/models/User.java"}


def test_ignores_unsupported_extension(monkeypatch):
    _monkeypatch_settings(monkeypatch, _settings())
    entries = _entries(
        [("docs/readme.md", 50), ("image.png", 30), ("script.sh", 20)]
    )
    assert filter_code_entries(entries) == []


def test_ignores_ignored_dirs(monkeypatch):
    _monkeypatch_settings(monkeypatch, _settings())
    entries = _entries(
        [
            ("src/main.py", 100),
            ("node_modules/pkg/index.js", 100),
            (".git/config", 50),
            ("dist/bundle.js", 100),
            ("build/output.js", 100),
            ("__pycache__/mod.cpython.pyc", 100),
            (".venv/lib/python.py", 100),
            ("vendor/lib.js", 100),
        ]
    )
    kept = {e.path for e in filter_code_entries(entries)}
    assert kept == {"src/main.py"}


def test_ignores_lockfiles_and_generated(monkeypatch):
    _monkeypatch_settings(monkeypatch, _settings())
    entries = _entries(
        [
            ("src/main.py", 100),
            ("package-lock.json", 50),
            ("yarn.lock", 50),
            ("poetry.lock", 50),
            ("frontend.min.js", 50),
            ("style.min.css", 50),
            ("sourcemap.js.map", 50),
            ("types.d.ts", 50),
            ("widget.g.dart", 50),
            ("foo.freezed.dart", 50),
            ("data.pb.go", 50),
            ("models_pb2.py", 50),
            ("bar.generated.cs", 50),
        ]
    )
    kept = {e.path for e in filter_code_entries(entries)}
    assert kept == {"src/main.py"}


def test_drops_oversized_and_zero_size(monkeypatch):
    _monkeypatch_settings(monkeypatch, _settings(MAX_FILE_SIZE_BYTES=100))
    entries = _entries(
        [("small.py", 50), ("big.py", 500), ("empty.py", 0)]
    )
    kept = {e.path for e in filter_code_entries(entries)}
    assert kept == {"small.py"}


def test_tsx_and_sql_kept(monkeypatch):
    _monkeypatch_settings(monkeypatch, _settings())
    entries = _entries(
        [("component.tsx", 100), ("query.sql", 100), ("image.png", 100)]
    )
    kept = {e.path for e in filter_code_entries(entries)}
    assert kept == {"component.tsx", "query.sql"}


def test_migrations_not_ignored(monkeypatch):
    _monkeypatch_settings(monkeypatch, _settings())
    entries = _entries([("migrations/001_init.sql", 100), ("src/main.py", 100)])
    kept = {e.path for e in filter_code_entries(entries)}
    assert kept == {"migrations/001_init.sql", "src/main.py"}


def test_prioritization_over_max_files(monkeypatch):
    settings = _settings(MAX_FILES_PER_REPO=4)
    _monkeypatch_settings(monkeypatch, settings)
    entries = _entries(
        [
            ("tests/test_foo.py", 10),
            ("examples/ex.py", 10),
            ("src/main.py", 10),
            ("app/ui.py", 10),
            ("lib/math.py", 10),
            ("backend/server.py", 10),
            ("deep/a/b/c/d/e/f.py", 10),
        ]
    )
    kept = filter_code_entries(entries)
    kept_paths = [e.path for e in kept]
    assert len(kept_paths) <= 4
    # The four priority/shallow dirs kept.
    assert "src/main.py" in kept_paths
    assert "app/ui.py" in kept_paths
    assert "lib/math.py" in kept_paths
    assert "backend/server.py" in kept_paths
    # Deprioritized and deep dropped.
    assert "tests/test_foo.py" not in kept_paths
    assert "examples/ex.py" not in kept_paths
    assert "deep/a/b/c/d/e/f.py" not in kept_paths


def test_filter_tree_alias_is_filter_code_entries():
    assert filter_tree is filter_code_entries
