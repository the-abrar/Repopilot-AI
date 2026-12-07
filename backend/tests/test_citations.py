"""Tests for citation validation (pure)."""

import pytest

from app.services.chat_service import validate_citations


@pytest.mark.parametrize(
    "answer,sources,expected_valid,expected_invalid_count",
    [
        (
            "See [src/foo.py:10-20] for details.",
            [{"file_path": "src/foo.py", "start_line": 10, "end_line": 20}],
            [{"file_path": "src/foo.py", "start_line": 10, "end_line": 20}],
            0,
        ),
        # Sub-range inside a source range is valid.
        (
            "Use [src/foo.py:12-15].",
            [{"file_path": "src/foo.py", "start_line": 10, "end_line": 20}],
            [{"file_path": "src/foo.py", "start_line": 12, "end_line": 15}],
            0,
        ),
        # Overlap by at least one line is valid.
        (
            "See [src/foo.py:18-25].",
            [{"file_path": "src/foo.py", "start_line": 10, "end_line": 20}],
            [{"file_path": "src/foo.py", "start_line": 18, "end_line": 25}],
            0,
        ),
        # Out of range -> invalid.
        (
            "See [src/foo.py:30-40].",
            [{"file_path": "src/foo.py", "start_line": 10, "end_line": 20}],
            [],
            1,
        ),
        # Wrong path -> invalid.
        (
            "See [other/bar.py:10-20].",
            [{"file_path": "src/foo.py", "start_line": 10, "end_line": 20}],
            [],
            1,
        ),
        # Malformed (no dash) -> not even matched, ignored.
        (
            "See [src/foo.py:10] nowhere.",
            [{"file_path": "src/foo.py", "start_line": 10, "end_line": 20}],
            [],
            0,
        ),
        # Duplicate valid citation deduped.
        (
            "[src/foo.py:10-20] and [src/foo.py:10-20] again.",
            [{"file_path": "src/foo.py", "start_line": 10, "end_line": 20}],
            [{"file_path": "src/foo.py", "start_line": 10, "end_line": 20}],
            0,
        ),
        # Duplicate invalid raw deduped.
        (
            "[nope/x.py:1-2] and [nope/x.py:1-2].",
            [{"file_path": "src/foo.py", "start_line": 10, "end_line": 20}],
            [],
            1,
        ),
        # Multiple sources, citation matches second source.
        (
            "Use [lib/utils.py:5-8].",
            [
                {"file_path": "src/foo.py", "start_line": 1, "end_line": 5},
                {"file_path": "lib/utils.py", "start_line": 5, "end_line": 8},
            ],
            [{"file_path": "lib/utils.py", "start_line": 5, "end_line": 8}],
            0,
        ),
    ],
)
def test_validate_citations(answer, sources, expected_valid, expected_invalid_count):
    valid, invalid = validate_citations(answer, sources)
    assert valid == expected_valid
    assert len(invalid) == expected_invalid_count
