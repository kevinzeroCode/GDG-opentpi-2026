"""Redis Streams 事件工具（信封格式、發布、消費、冪等、重試與死信）。

約定（見 docs/distributed-roadmap.md 3.3 節）：
- stream 名稱與 event_type 相同，例如 "etl.requested"、"market.session.closed"
- 信封欄位：event_id, event_type, event_version, occurred_at, producer,
  trace_id, idempotency_key, payload
- 消費者以 idempotency_key 去重；handler 失敗時留在 pending，超過 MAX_DELIVERIES
  次後移入 "<stream>.dlq"
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from app.services.cache_service import get_redis

logger = logging.getLogger(__name__)

TZ = ZoneInfo("Asia/Taipei")
EVENT_VERSION = 1
MAX_DELIVERIES = 5
DEDUPE_TTL_SECONDS = 86400
STREAM_MAXLEN = 10000
PRODUCER = "data-platform"

Handler = Callable[[dict[str, Any]], Awaitable[None]]


def make_envelope(
    event_type: str,
    payload: dict[str, Any],
    idempotency_key: str,
    producer: str = PRODUCER,
    trace_id: str | None = None,
) -> dict[str, Any]:
    return {
        "event_id": uuid.uuid4().hex,
        "event_type": event_type,
        "event_version": EVENT_VERSION,
        "occurred_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "producer": producer,
        "trace_id": trace_id or uuid.uuid4().hex,
        "idempotency_key": idempotency_key,
        "payload": payload,
    }


async def publish_event(
    stream: str,
    event_type: str,
    payload: dict[str, Any],
    idempotency_key: str,
    trace_id: str | None = None,
) -> str:
    """寫入 stream，回傳 Redis entry id。信封以 JSON 字串存放在 field "data"。"""
    envelope = make_envelope(event_type, payload, idempotency_key, trace_id=trace_id)
    r = await get_redis()
    entry_id = await r.xadd(
        stream,
        {"data": json.dumps(envelope, ensure_ascii=False)},
        maxlen=STREAM_MAXLEN,
        approximate=True,
    )
    return entry_id


async def ensure_group(stream: str, group: str) -> None:
    """建立 consumer group；已存在則忽略。"""
    r = await get_redis()
    try:
        await r.xgroup_create(stream, group, id="0", mkstream=True)
    except Exception as e:  # redis.ResponseError: BUSYGROUP
        if "BUSYGROUP" not in str(e):
            raise


async def _claim_idempotency(r, stream: str, group: str, key: str) -> bool:
    """回傳 True 表示這是第一次處理；False 表示已處理過。"""
    dedupe_key = f"dedupe:{stream}:{group}:{key}"
    return bool(await r.set(dedupe_key, "1", nx=True, ex=DEDUPE_TTL_SECONDS))


async def _release_idempotency(r, stream: str, group: str, key: str) -> None:
    # handler 失敗時釋放，讓重試可以再次處理
    await r.delete(f"dedupe:{stream}:{group}:{key}")


async def _move_to_dlq(r, stream: str, group: str, message_id: str, fields: dict) -> None:
    await r.xadd(f"{stream}.dlq", {**fields, "original_id": message_id, "group": group})
    await r.xack(stream, group, message_id)
    logger.error("事件 %s 超過 %d 次重試，已移入 %s.dlq", message_id, MAX_DELIVERIES, stream)


async def _process_one(
    r, stream: str, group: str, message_id: str, fields: dict, handler: Handler
) -> None:
    try:
        envelope = json.loads(fields["data"])
    except (KeyError, json.JSONDecodeError):
        logger.error("無法解析事件 %s，移入 DLQ", message_id)
        await _move_to_dlq(r, stream, group, message_id, fields)
        return

    key = envelope.get("idempotency_key", envelope.get("event_id", message_id))
    if not await _claim_idempotency(r, stream, group, key):
        await r.xack(stream, group, message_id)
        logger.info("事件 %s（%s）已處理過，略過", message_id, key)
        return

    try:
        await handler(envelope)
    except asyncio.CancelledError:
        # worker 關閉（例如重新部署）時處理到一半會被取消。CancelledError 不屬於 Exception，
        # 不另外釋放冪等鍵的話，重啟後會把這個事件當成已處理而略過
        await _release_idempotency(r, stream, group, key)
        logger.warning("事件 %s 處理中被取消，保留在 pending 等待重啟後處理", message_id)
        raise
    except Exception:
        await _release_idempotency(r, stream, group, key)
        logger.exception("事件 %s 處理失敗，保留在 pending 等待重試", message_id)
        return

    await r.xack(stream, group, message_id)


async def _reclaim_stale(r, stream: str, group: str, consumer: str, min_idle_ms: int) -> list:
    """接手閒置過久的 pending 訊息（其他消費者掛掉時）。"""
    try:
        _, claimed, _ = await r.xautoclaim(
            stream, group, consumer, min_idle_time=min_idle_ms, start_id="0-0", count=10
        )
        return claimed
    except Exception:
        return []


async def _delivery_count(r, stream: str, group: str, message_id: str) -> int:
    info = await r.xpending_range(stream, group, min=message_id, max=message_id, count=1)
    return info[0]["times_delivered"] if info else 0


async def consume(
    stream: str,
    group: str,
    consumer: str,
    handler: Handler,
    block_ms: int = 5000,
    count: int = 10,
    stop_event: asyncio.Event | None = None,
) -> None:
    """持續消費 stream，直到 stop_event 被設定。

    每次迴圈：先接手閒置的 pending 訊息，再讀取新訊息。
    """
    r = await get_redis()
    await ensure_group(stream, group)

    while stop_event is None or not stop_event.is_set():
        # 1) 接手閒置訊息，並檢查重試次數
        for item in await _reclaim_stale(r, stream, group, consumer, min_idle_ms=60_000):
            message_id, fields = item[0], item[1]
            if await _delivery_count(r, stream, group, message_id) > MAX_DELIVERIES:
                await _move_to_dlq(r, stream, group, message_id, fields)
            else:
                await _process_one(r, stream, group, message_id, fields, handler)

        # 2) 讀取新訊息
        resp = await r.xreadgroup(group, consumer, {stream: ">"}, count=count, block=block_ms)
        for _stream_name, messages in resp or []:
            for message_id, fields in messages:
                await _process_one(r, stream, group, message_id, fields, handler)
