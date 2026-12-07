"""Unit tests for parse_github_url (testable in isolation)."""

import pytest

from app.models.schemas import parse_github_url


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://github.com/owner/repo", ("owner", "repo")),
        ("https://github.com/owner/repo.git", ("owner", "repo")),
        ("https://github.com/owner/repo/", ("owner", "repo")),
        ("https://github.com/owner/repo.git/", ("owner", "repo")),
        ("http://github.com/owner/repo", ("owner", "repo")),
        ("github.com/owner/repo", ("owner", "repo")),
        ("git@github.com:owner/repo", ("owner", "repo")),
    ],
)
def test_parse_github_url_valid(url, expected):
    assert parse_github_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://gitlab.com/owner/repo",
        "https://bitbucket.org/owner/repo",
        "https://example.com/owner/repo",
        "not-a-url",
        "https://github.com/",          # missing owner/repo
        "https://github.com/owner",     # missing repo
        "",
    ],
)
def test_parse_github_url_invalid(url):
    with pytest.raises(ValueError):
        parse_github_url(url)
