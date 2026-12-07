"""Tests for IngestionEventBus (pure, no I/O)."""

import asyncio
import pytest
from uuid import uuid4

from app.services.ingestion_service import IngestionEventBus, IngestionEvent


def _make_event(repo_id, stage="fetching", progress=0.1, message="msg"):
    return IngestionEvent(
        stage=stage, message=message, progress=progress, repo_id=repo_id
    )


async def _collect_n(bus, repo_id, n):
    out = []
    async for event in bus.subscribe(repo_id):
        out.append(event)
        if len(out) >= n:
            break
    return out


@pytest.mark.asyncio
async def test_replay_buffered_events_to_late_subscriber():
    repo_id = uuid4()
    bus = IngestionEventBus(buffer_size=200)
    events = [_make_event(repo_id, stage="fetching", progress=i * 0.1, message=f"m{i}") for i in range(4)]
    events.append(_make_event(repo_id, stage="indexed", progress=1.0, message="done"))
    for e in events:
        bus.publish(e)

    collected = await _collect_n(bus, repo_id, 5)
    assert [e.message for e in collected] == ["m0", "m1", "m2", "m3", "done"]
    assert collected[-1].stage == "indexed"


@pytest.mark.asyncio
async def test_multiple_subscribers_receive_same_events():
    repo_id = uuid4()
    bus = IngestionEventBus(buffer_size=200)
    # Actually start two subscribers concurrently.
    async def collect(n):
        out = []
        async for e in bus.subscribe(repo_id):
            out.append(e)
            if len(out) >= n:
                break
        return out

    task_a = asyncio.create_task(collect(3))
    task_b = asyncio.create_task(collect(3))
    await asyncio.sleep(0.05)  # let both subscribe
    bus.publish(_make_event(repo_id, stage="fetching", progress=0.2, message="live1"))
    bus.publish(_make_event(repo_id, stage="indexed", progress=1.0, message="done"))
    a, b = await asyncio.gather(task_a, task_b)
    assert [e.message for e in a] == ["live1", "done"]
    assert [e.message for e in b] == ["live1", "done"]


@pytest.mark.asyncio
async def test_terminal_event_ends_iteration():
    repo_id = uuid4()
    bus = IngestionEventBus(buffer_size=200)
    bus.publish(_make_event(repo_id, stage="fetching", progress=0.5, message="half"))
    bus.publish(_make_event(repo_id, stage="failed", progress=1.0, message="boom"))

    collected = []
    async for event in bus.subscribe(repo_id):
        collected.append(event)
    assert [e.stage for e in collected] == ["fetching", "failed"]
    assert collected[-1].message == "boom"


@pytest.mark.asyncio
async def test_buffer_cap():
    repo_id = uuid4()
    bus = IngestionEventBus(buffer_size=3)
    for i in range(6):
        bus.publish(_make_event(repo_id, stage="fetching", progress=i * 0.1, message=f"m{i}"))
    collected = await _collect_n(bus, repo_id, 3)
    assert [e.message for e in collected] == ["m3", "m4", "m5"]


@pytest.mark.asyncio
async def test_cleanup_after_unsubscribe():
    repo_id = uuid4()
    bus = IngestionEventBus(buffer_size=200)
    bus.publish(_make_event(repo_id, stage="fetching", progress=0.1, message="m0"))
    # Subscribe, take the event, then stop (simulates client disconnect).
    it = bus.subscribe(repo_id)
    first = await it.__anext__()
    await it.aclose()
    # Bus should have no live subscribers now (client disconnected).
    assert bus.is_streaming(repo_id) is False
    assert first.message == "m0"
    bus.publish(_make_event(repo_id, stage="fetching", progress=0.1, message="after"))
    # A fresh subscriber replays the buffered events (m0 then after).
    collected = await _collect_n(bus, repo_id, 2)
    assert [e.message for e in collected] == ["m0", "after"]
