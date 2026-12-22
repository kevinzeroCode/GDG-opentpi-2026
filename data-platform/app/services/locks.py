"""ETL 任務的 Redis 鎖。排程（worker）與手動觸發（API）共用同一把鎖。

鍵名：lock:etl:{job}，job 為 "stock" | "chips" | "financial"。
"""

from __future__ import annotations

import uuid

from app.services.cache_service import get_redis

LOCK_TTL_SECONDS = 3600

_RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
else
    return 0
end
"""

# 只有 token 相符才延長 TTL（compare-and-extend）；鎖已被別人拿走則回傳 0
_RENEW_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('expire', KEYS[1], ARGV[2])
else
    return 0
end
"""


def lock_key(job: str) -> str:
    return f"lock:etl:{job}"


async def acquire_job_lock(job: str, ttl: int = LOCK_TTL_SECONDS) -> str | None:
    """取得鎖。成功回傳 token，已被占用則回傳 None。"""
    r = await get_redis()
    token = uuid.uuid4().hex
    ok = await r.set(lock_key(job), token, nx=True, ex=ttl)
    return token if ok else None


async def release_job_lock(job: str, token: str) -> bool:
    """只有持有者能釋放（比對 token 後刪除）。"""
    r = await get_redis()
    result = await r.eval(_RELEASE_SCRIPT, 1, lock_key(job), token)
    return bool(result)


async def renew_job_lock(job: str, token: str, ttl: int = LOCK_TTL_SECONDS) -> bool:
    """只有持有者能續期（比對 token 後延長 TTL）。回傳 False 表示鎖已不屬於此 token。"""
    r = await get_redis()
    result = await r.eval(_RENEW_SCRIPT, 1, lock_key(job), token, ttl)
    return bool(result)


async def is_job_running(job: str) -> bool:
    r = await get_redis()
    return bool(await r.exists(lock_key(job)))
