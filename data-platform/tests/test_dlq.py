"""app.dlq：死信佇列的 list／replay／purge，使用 fakeredis。"""

import json

import fakeredis
import pytest

from app import dlq

STREAM = "etl.requested"
DLQ = f"{STREAM}.dlq"
GROUP = "etl-worker"


def _envelope(key: str, job: str = "stock") -> str:
    return json.dumps(
        {
            "event_id": "e-" + key,
            "event_type": "etl.requested",
            "event_version": 1,
            "idempotency_key": key,
            "payload": {"job": job, "manual": True, "secret_looking_field": "should-not-print"},
        }
    )


@pytest.fixture
async def r():
    client = fakeredis.FakeAsyncRedis(decode_responses=True)
    yield client
    await client.flushall()
    await client.aclose()


async def _seed(r, key: str, job: str = "stock") -> str:
    return await r.xadd(DLQ, {"data": _envelope(key, job), "original_id": "orig-" + key, "group": GROUP})


async def test_list_shows_summary_without_payload(r):
    await _seed(r, "k1", job="chips")
    rows = await dlq.list_dlq(r, limit=10)
    assert len(rows) == 1
    row = rows[0]
    assert row["original_id"] == "orig-k1"
    assert row["event_type"] == "etl.requested"
    assert row["idempotency_key"] == "k1"
    assert row["job"] == "chips"
    assert "payload" not in row
    assert "should-not-print" not in json.dumps(row)


async def test_list_respects_limit(r):
    for i in range(3):
        await _seed(r, f"k{i}")
    assert len(await dlq.list_dlq(r, limit=2)) == 2


async def test_list_handles_unparseable_entry(r):
    await r.xadd(DLQ, {"data": "not-json", "original_id": "bad"})
    rows = await dlq.list_dlq(r)
    assert rows[0]["original_id"] == "bad"
    assert rows[0]["idempotency_key"] is None
    assert rows[0]["job"] is None


async def test_replay_requeues_and_removes_from_dlq(r):
    entry_id = await _seed(r, "k2")
    code, msg = await dlq.replay(r, entry_id)
    assert code == dlq.EXIT_OK
    assert await r.xlen(DLQ) == 0
    requeued = await r.xrange(STREAM)
    assert len(requeued) == 1
    assert json.loads(requeued[0][1]["data"])["idempotency_key"] == "k2"
    assert "已重送" in msg


async def test_replay_refuses_when_dedupe_key_exists(r):
    entry_id = await _seed(r, "k3")
    await r.set(f"dedupe:{STREAM}:{GROUP}:k3", "1")
    code, msg = await dlq.replay(r, entry_id)
    assert code == dlq.EXIT_ERROR
    assert "--force" in msg
    assert await r.xlen(DLQ) == 1  # 未刪除
    assert await r.xlen(STREAM) == 0  # 未重送


async def test_replay_force_clears_dedupe_and_requeues(r):
    entry_id = await _seed(r, "k4")
    await r.set(f"dedupe:{STREAM}:{GROUP}:k4", "1")
    code, _ = await dlq.replay(r, entry_id, force=True)
    assert code == dlq.EXIT_OK
    assert await r.get(f"dedupe:{STREAM}:{GROUP}:k4") is None
    assert await r.xlen(STREAM) == 1
    assert await r.xlen(DLQ) == 0


async def test_replay_missing_entry_is_error(r):
    code, msg = await dlq.replay(r, "0-0")
    assert code == dlq.EXIT_ERROR
    assert "找不到" in msg


async def test_purge_without_yes_does_not_delete(r):
    entry_id = await _seed(r, "k5")
    code, msg = await dlq.purge(r, entry_id, yes=False)
    assert code == dlq.EXIT_OK
    assert await r.xlen(DLQ) == 1
    assert "未實際刪除" in msg
    assert "should-not-print" not in msg


async def test_purge_with_yes_deletes_only_that_entry(r):
    keep = await _seed(r, "keep")
    drop = await _seed(r, "drop")
    code, _ = await dlq.purge(r, drop, yes=True)
    assert code == dlq.EXIT_OK
    remaining = await r.xrange(DLQ)
    assert [eid for eid, _ in remaining] == [keep]


async def test_purge_missing_entry_is_error(r):
    code, _ = await dlq.purge(r, "0-0", yes=True)
    assert code == dlq.EXIT_ERROR


def test_cli_list_and_purge_dry_run(monkeypatch, capsys):
    """CLI 每次 main() 都會開新的事件迴圈，因此用同一個 FakeServer 共享資料。"""
    import asyncio

    server = fakeredis.FakeServer()

    def _client():
        return fakeredis.FakeAsyncRedis(server=server, decode_responses=True)

    async def _get():
        return _client()

    async def _close():
        return None

    monkeypatch.setattr(dlq, "get_redis", _get)
    monkeypatch.setattr(dlq, "close_redis", _close)

    async def _seed_once():
        client = _client()
        entry_id = await _seed(client, "cli1")
        await client.aclose()
        return entry_id

    entry_id = asyncio.run(_seed_once())

    assert dlq.main(["list", "--limit", "5"]) == dlq.EXIT_OK
    assert "idempotency_key=cli1" in capsys.readouterr().out

    assert dlq.main(["purge", entry_id]) == dlq.EXIT_OK
    assert "未實際刪除" in capsys.readouterr().out

    async def _count():
        client = _client()
        n = await client.xlen(DLQ)
        await client.aclose()
        return n

    assert asyncio.run(_count()) == 1
