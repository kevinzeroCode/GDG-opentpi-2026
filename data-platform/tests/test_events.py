"""events.py：發布、消費、冪等、重試與死信，使用 fakeredis 驗證 Redis Streams 行為。"""

import asyncio
import json

import fakeredis
import pytest

from app.services import events

STREAM = "etl.requested"
GROUP = "etl-worker"


@pytest.fixture
async def redis_client(monkeypatch):
    r = fakeredis.FakeAsyncRedis(decode_responses=True)

    async def _get():
        return r

    monkeypatch.setattr(events, "get_redis", _get)
    yield r
    await r.flushall()
    await r.aclose()


async def test_publish_writes_envelope_to_stream(redis_client):
    entry_id = await events.publish_event(
        STREAM, "etl.requested", {"job": "stock", "manual": True}, idempotency_key="k1"
    )
    assert entry_id
    entries = await redis_client.xrange(STREAM)
    assert len(entries) == 1
    envelope = json.loads(entries[0][1]["data"])
    assert envelope["event_type"] == "etl.requested"
    assert envelope["event_version"] == events.EVENT_VERSION
    assert envelope["idempotency_key"] == "k1"
    assert envelope["payload"] == {"job": "stock", "manual": True}
    assert envelope["event_id"] and envelope["trace_id"]


async def test_consume_handles_event_and_acks(redis_client):
    await events.publish_event(STREAM, "etl.requested", {"job": "chips"}, idempotency_key="k2")
    handled = []

    async def handler(envelope):
        handled.append(envelope["payload"]["job"])

    await events.ensure_group(STREAM, GROUP)
    # 直接處理一輪，不進入無限迴圈
    resp = await redis_client.xreadgroup(GROUP, "c1", {STREAM: ">"}, count=10)
    for _, messages in resp:
        for mid, fields in messages:
            await events._process_one(redis_client, STREAM, GROUP, mid, fields, handler)

    assert handled == ["chips"]
    pending = await redis_client.xpending(STREAM, GROUP)
    assert pending["pending"] == 0


async def test_duplicate_idempotency_key_is_processed_once(redis_client):
    await events.publish_event(STREAM, "etl.requested", {"job": "stock"}, idempotency_key="dup")
    await events.publish_event(STREAM, "etl.requested", {"job": "stock"}, idempotency_key="dup")
    handled = []

    async def handler(envelope):
        handled.append(envelope["idempotency_key"])

    await events.ensure_group(STREAM, GROUP)
    resp = await redis_client.xreadgroup(GROUP, "c1", {STREAM: ">"}, count=10)
    for _, messages in resp:
        for mid, fields in messages:
            await events._process_one(redis_client, STREAM, GROUP, mid, fields, handler)

    assert handled == ["dup"]


async def test_failed_handler_keeps_message_pending_and_releases_key(redis_client):
    await events.publish_event(STREAM, "etl.requested", {"job": "stock"}, idempotency_key="fail1")

    async def bad_handler(envelope):
        raise RuntimeError("boom")

    await events.ensure_group(STREAM, GROUP)
    resp = await redis_client.xreadgroup(GROUP, "c1", {STREAM: ">"}, count=10)
    for _, messages in resp:
        for mid, fields in messages:
            await events._process_one(redis_client, STREAM, GROUP, mid, fields, bad_handler)

    pending = await redis_client.xpending(STREAM, GROUP)
    assert pending["pending"] == 1
    # 失敗後冪等鍵已釋放，重試時才能再次處理
    assert await redis_client.get(f"dedupe:{STREAM}:{GROUP}:fail1") is None


async def test_unparseable_message_goes_to_dlq(redis_client):
    await events.ensure_group(STREAM, GROUP)
    await redis_client.xadd(STREAM, {"data": "not-json"})
    resp = await redis_client.xreadgroup(GROUP, "c1", {STREAM: ">"}, count=10)
    handler_calls = []

    async def handler(envelope):
        handler_calls.append(envelope)

    for _, messages in resp:
        for mid, fields in messages:
            await events._process_one(redis_client, STREAM, GROUP, mid, fields, handler)

    assert handler_calls == []
    assert await redis_client.xlen(f"{STREAM}.dlq") == 1
    assert (await redis_client.xpending(STREAM, GROUP))["pending"] == 0


async def test_ensure_group_is_idempotent(redis_client):
    await events.ensure_group(STREAM, GROUP)
    await events.ensure_group(STREAM, GROUP)  # 第二次應忽略 BUSYGROUP
    groups = await redis_client.xinfo_groups(STREAM)
    assert len(groups) == 1


async def test_cancelled_handler_is_processed_again_after_restart(redis_client):
    """worker 重啟時處理到一半的事件不能遺失：重啟後要能再次處理。"""
    await events.publish_event(STREAM, "etl.requested", {"job": "stock"}, idempotency_key="cut1")
    await events.ensure_group(STREAM, GROUP)
    [(_, [(mid, fields)])] = await redis_client.xreadgroup(GROUP, "old", {STREAM: ">"}, count=1)
    started = asyncio.Event()

    async def slow_handler(envelope):
        started.set()
        await asyncio.sleep(60)

    task = asyncio.create_task(
        events._process_one(redis_client, STREAM, GROUP, mid, fields, slow_handler)
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (await redis_client.xpending(STREAM, GROUP))["pending"] == 1

    handled = []

    async def handler(envelope):
        handled.append(envelope["idempotency_key"])

    for item in await events._reclaim_stale(redis_client, STREAM, GROUP, "new", min_idle_ms=0):
        await events._process_one(redis_client, STREAM, GROUP, item[0], item[1], handler)
    assert handled == ["cut1"]
    assert (await redis_client.xpending(STREAM, GROUP))["pending"] == 0
