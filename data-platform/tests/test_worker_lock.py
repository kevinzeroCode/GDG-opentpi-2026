"""locks.py 的行為測試。

使用記憶體假 Redis 取代真實連線（本機無需 Redis）。假物件只模擬 set(nx, ex)、
exists 與 release 腳本的「比對 token 後刪除」語意；腳本本身的 Lua 語法不在測試範圍內。
"""

from unittest.mock import patch

import pytest

from app.services import locks


class FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    async def exists(self, key) -> int:
        return 1 if key in self.store else 0

    async def eval(self, script, numkeys, key, token):
        # 對應 _RELEASE_SCRIPT：只有 token 相符才刪除
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0


@pytest.fixture
def fake_redis():
    fake = FakeRedis()

    async def _get_redis():
        return fake

    with patch.object(locks, "get_redis", _get_redis):
        yield fake


async def test_acquire_returns_token_and_sets_key(fake_redis):
    token = await locks.acquire_job_lock("stock")
    assert token is not None
    assert fake_redis.store[locks.lock_key("stock")] == token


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
