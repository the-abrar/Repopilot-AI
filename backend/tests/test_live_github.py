"""Optional live GitHub test — skipped unless RUN_LIVE_GITHUB=1."""

import os

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LIVE_GITHUB") != "1",
    reason="set RUN_LIVE_GITHUB=1 to run live GitHub test",
)


@pytest.mark.asyncio
async def test_live_tiny_public_repo():
    from app.services.github_service import GitHubService

    async with GitHubService() as svc:
        info = await svc.get_repo_info("octocat", "Hello-World")
    assert info.name == "Hello-World"
    files = []
    async for ev in svc.iter_repo_files("octocat", "Hello-World"):
        if ev.kind == "file":
            files.append(ev.file)
    assert len(files) >= 1
