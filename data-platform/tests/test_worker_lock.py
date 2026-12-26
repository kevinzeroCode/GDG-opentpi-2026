"""locks.py 與 worker 續期迴圈的行為測試。

使用 fakeredis 取代真實連線（本機無需 Redis）。fakeredis 會實際執行 Lua 腳本，
因此這裡測到的是腳本語意，而不只是 Python 端的分支。
"""

import asyncio
from contextlib import suppress
from unittest.mock import patch

import fakeredis
import pytest

from app import worker
from app.services import locks


@pytest.fixture
async def fake_redis():
    # fakeredis 執行 Lua 需要 lupa（已列於 requirements-dev），因此這裡跑的是 locks.py 的真實腳本。
    fake = fakeredis.FakeAsyncRedis(decode_responses=True)

    async def _get_redis():
        return fake

    with patch.object(locks, "get_redis", _get_redis):
        yield fake
    await fake.aclose()


async def test_acquire_returns_token_and_sets_key(fake_redis):
    token = await locks.acquire_job_lock("stock")
    assert token is not None
    assert await fake_redis.get(locks.lock_key("stock")) == token


async def test_second_acquire_fails_while_held(fake_redis):
    first = await locks.acquire_job_lock("stock")
    second = await locks.acquire_job_lock("stock")
    assert first is not None
    assert second is None


async def test_different_jobs_do_not_block_each_other(fake_redis):
    assert await locks.acquire_job_lock("stock") is not None
    assert await locks.acquire_job_lock("chips") is not None


async def test_only_holder_can_release(fake_redis):
    token = await locks.acquire_job_lock("chips")
    assert await locks.release_job_lock("chips", "wrong-token") is False
    assert await locks.is_job_running("chips") is True
    assert await locks.release_job_lock("chips", token) is True
    assert await locks.is_job_running("chips") is False


async def test_lock_can_be_reacquired_after_release(fake_redis):
    token = await locks.acquire_job_lock("financial")
    await locks.release_job_lock("financial", token)
    assert await locks.acquire_job_lock("financial") is not None


async def test_is_job_running_reflects_state(fake_redis):
    assert await locks.is_job_running("stock") is False
    await locks.acquire_job_lock("stock")
    assert await locks.is_job_running("stock") is True


async def test_holder_can_renew_and_ttl_is_extended(fake_redis):
    token = await locks.acquire_job_lock("stock", ttl=10)
    assert await fake_redis.ttl(locks.lock_key("stock")) <= 10
    assert await locks.renew_job_lock("stock", token, ttl=3600) is True
    assert await fake_redis.ttl(locks.lock_key("stock")) > 10


async def test_non_holder_cannot_renew(fake_redis):
    await locks.acquire_job_lock("stock", ttl=10)
    assert await locks.renew_job_lock("stock", "wrong-token", ttl=3600) is False
    assert await fake_redis.ttl(locks.lock_key("stock")) <= 10


async def test_renew_fails_after_lock_released(fake_redis):
    token = await locks.acquire_job_lock("stock")
    await locks.release_job_lock("stock", token)
    assert await locks.renew_job_lock("stock", token) is False


async def test_renew_loop_keeps_extending_while_held(fake_redis, monkeypatch):
    token = await locks.acquire_job_lock("stock", ttl=10)
    calls = []
    original = locks.renew_job_lock

    async def spy(job, tok, ttl=locks.LOCK_TTL_SECONDS):
        calls.append(tok)
        return await original(job, tok, ttl=ttl)

    monkeypatch.setattr(worker, "renew_job_lock", spy)
    task = asyncio.create_task(worker._renew_loop("stock", token, interval=0.01, ttl=3600))
    await asyncio.sleep(0.1)
    task.cancel()
    assert len(calls) >= 2
    assert await fake_redis.ttl(locks.lock_key("stock")) > 10


async def test_renew_loop_stops_when_lock_lost(fake_redis, monkeypatch):
    token = await locks.acquire_job_lock("stock")
    await fake_redis.delete(locks.lock_key("stock"))  # 模擬鎖被過期或被他人取得
    await locks.acquire_job_lock("stock")  # 另一個持有者
    # 續期迴圈應偵測到 token 不符後自行結束，不會無限重試
    await asyncio.wait_for(
        worker._renew_loop("stock", token, interval=0.01, ttl=3600), timeout=2
    )


async def test_renew_loop_survives_redis_error(fake_redis, monkeypatch):
    token = await locks.acquire_job_lock("stock")
    attempts = {"n": 0}

    async def flaky(job, tok, ttl=locks.LOCK_TTL_SECONDS):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise ConnectionError("redis down")
        return True

    monkeypatch.setattr(worker, "renew_job_lock", flaky)
    task = asyncio.create_task(worker._renew_loop("stock", token, interval=0.01, ttl=3600))
    # 輪詢等待條件成立，而不是固定 sleep，避免在慢速機器上不穩定
    deadline = asyncio.get_running_loop().time() + 2.0
    while attempts["n"] < 2 and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.01)
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    # 第一次失敗後仍會繼續嘗試
    assert attempts["n"] >= 2


async def test_renew_interval_is_one_third_of_ttl():
    assert worker.RENEW_INTERVAL_SECONDS == locks.LOCK_TTL_SECONDS // 3


async def test_run_job_cancels_etl_when_lock_lost(fake_redis, monkeypatch):
    """鎖遺失時，_run_job 必須取消正在執行的 ETL，並回傳 False。"""
    import asyncio as _asyncio

    worker = __import__("app.worker", fromlist=["_run_job"])
    started, cancelled = _asyncio.Event(), []

    async def long_etl(manual=True):
        started.set()
        try:
            await _asyncio.sleep(30)
        except _asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setitem(worker.RUNNERS, "stock", long_etl)

    # 預設間隔在函式定義時已綁定，因此改為包裝 _renew_loop 並傳入短間隔
    original_renew = worker._renew_loop
    monkeypatch.setattr(
        worker, "_renew_loop",
        lambda job, token, lost=None: original_renew(job, token, interval=0.01, lost=lost),
    )

    async def lost_renew(job, tok, ttl=locks.LOCK_TTL_SECONDS):
        return False  # 模擬鎖已被別人拿走

    monkeypatch.setattr(worker, "renew_job_lock", lost_renew)

    result = await _asyncio.wait_for(worker._run_job("stock", manual=True), timeout=5)
    assert result is False
    assert started.is_set()
    assert cancelled == [True]
