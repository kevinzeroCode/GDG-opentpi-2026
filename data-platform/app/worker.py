"""ETL worker：排程與 etl.requested 事件消費者。

啟動：python -m app.worker

- 排程（APScheduler）：股價 18:05、籌碼 18:30、財務每月 1 日 09:00（Asia/Taipei）
- 事件：消費 etl.requested，payload 格式 {"job": "stock"|"chips"|"financial", "manual": bool}
- 所有 ETL 執行都先取得 Redis 鎖 lock:etl:{job}，排程與手動觸發共用同一把鎖
"""

from __future__ import annotations

import asyncio
import logging
import signal
import socket
import uuid
from contextlib import suppress
from typing import Any, Awaitable, Callable

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.services.cache_service import close_redis
from app.services.chips_service import run_chips_etl
from app.services.db_service import (
    close_pool,
    create_users_table,
    ensure_etl_runs_table,
    ensure_financial_statements_table,
    ensure_institutional_investors_table,
    ensure_margin_purchase_table,
    ensure_month_revenue_table,
    ensure_stock_history_table,
    ensure_user_watchlist_schema,
    ensure_watchlist_table,
    get_pool,
)
from app.services.etl_service import run_etl
from app.services.events import consume
from app.services.financial_service import run_financial_etl
from app.services.locks import (
    LOCK_TTL_SECONDS,
    acquire_job_lock,
    release_job_lock,
    renew_job_lock,
)

logger = logging.getLogger("worker")

# 續期間隔：TTL 的三分之一，即使錯過一次續期仍有兩次機會在 TTL 內續上
RENEW_INTERVAL_SECONDS = LOCK_TTL_SECONDS // 3

# 排程錯過觸發時刻後，多久以內仍要補跑
MISFIRE_GRACE_SECONDS = 3600

STREAM = "etl.requested"
GROUP = "etl-worker"
TZ = "Asia/Taipei"

RUNNERS: dict[str, Callable[..., Awaitable[Any]]] = {
    "stock": run_etl,
    "chips": run_chips_etl,
    "financial": run_financial_etl,
}


async def _init_db() -> None:
    """與 main.py lifespan 相同的建表清單。"""
    await get_pool()
    await ensure_stock_history_table()
    await ensure_watchlist_table()
    await create_users_table()
    await ensure_user_watchlist_schema()
    await ensure_etl_runs_table()
    await ensure_financial_statements_table()
    await ensure_month_revenue_table()
    await ensure_institutional_investors_table()
    await ensure_margin_purchase_table()


async def _renew_loop(
    job: str,
    token: str,
    interval: float = RENEW_INTERVAL_SECONDS,
    ttl: int = LOCK_TTL_SECONDS,
    lost: asyncio.Event | None = None,
) -> None:
    """ETL 執行期間定期延長鎖的 TTL，避免長時間執行時鎖過期而被別的 worker 拿走。

    - 鎖已不屬於此 token：記錄 error，設定 lost 事件，結束迴圈。由 _run_job 取消 ETL，
      避免與其他取得鎖的 worker 同時執行同一 job。
    - Redis 暫時失敗：記錄 warning，等下一輪再試。
    """
    while True:
        await asyncio.sleep(interval)
        try:
            if not await renew_job_lock(job, token, ttl=ttl):
                logger.error("ETL %s 鎖已遺失（不再屬於本次執行），停止續期並中止 ETL", job)
                if lost is not None:
                    lost.set()
                return
        except Exception:
            logger.warning("ETL %s 續期失敗（Redis 錯誤），下一輪重試", job, exc_info=True)


async def _run_job(job: str, manual: bool) -> bool:
    """取得鎖後執行指定 ETL。取不到鎖回傳 False（略過）。

    執行期間若鎖遺失，會取消 ETL 並回傳 False。ETL 寫入皆為冪等 upsert，且下次執行會從資料庫
    最後日期續跑，因此中途取消不會造成重複或缺漏。
    """
    token = await acquire_job_lock(job)
    if token is None:
        logger.warning("ETL %s 已在執行中（鎖被占用），本次略過 manual=%s", job, manual)
        return False

    lost = asyncio.Event()
    renew_task = asyncio.create_task(_renew_loop(job, token, lost=lost))
    lost_waiter = asyncio.create_task(lost.wait())
    etl_task = asyncio.create_task(RUNNERS[job](manual=manual))
    try:
        logger.info("ETL %s 開始 manual=%s", job, manual)
        done, _ = await asyncio.wait({etl_task, lost_waiter}, return_when=asyncio.FIRST_COMPLETED)
        if etl_task in done:
            etl_task.result()  # 若 ETL 失敗，在這裡拋出，交由上層處理
            logger.info("ETL %s 結束", job)
            return True

        etl_task.cancel()
        with suppress(asyncio.CancelledError):
            await etl_task
        logger.error("ETL %s 因鎖遺失而中止；下次執行會從資料庫最後日期續跑", job)
        return False
    finally:
        for t in (etl_task, lost_waiter, renew_task):
            if not t.done():
                t.cancel()
        for t in (etl_task, lost_waiter, renew_task):
            with suppress(asyncio.CancelledError, Exception):
                await t
        try:
            await release_job_lock(job, token)
        except Exception:
            logger.exception("釋放 ETL %s 鎖失敗（鎖會在 TTL 到期後自動釋放）", job)


async def _scheduled(job: str) -> None:
    """APScheduler 觸發入口（manual=False）。"""
    try:
        await _run_job(job, manual=False)
    except Exception:
        logger.exception("排程 ETL %s 失敗", job)


async def _handle_etl_requested(envelope: dict[str, Any]) -> None:
    """etl.requested 事件處理器。未知 job 只記錄並視為成功，避免無限重試。"""
    payload = envelope.get("payload") or {}
    job = payload.get("job")
    manual = bool(payload.get("manual", True))
    if job not in RUNNERS:
        logger.error("未知的 ETL job：%r，略過（event_id=%s）", job, envelope.get("event_id"))
        return
    await _run_job(job, manual=manual)


def _build_scheduler() -> AsyncIOScheduler:
    # APScheduler 預設只容許延遲 1 秒：觸發時刻若剛好忙碌或主機暫停，當天的 ETL 會被略過
    scheduler = AsyncIOScheduler(
        timezone=TZ,
        job_defaults={"misfire_grace_time": MISFIRE_GRACE_SECONDS, "coalesce": True},
    )
    # 股價 — 每日 18:05（與 main.py 原設定相同）
    scheduler.add_job(
        _scheduled, CronTrigger(hour=18, minute=5, timezone=TZ),
        args=["stock"], id="daily_etl", replace_existing=True,
    )
    # 籌碼（三大法人 + 融資融券）— 每日 18:30
    scheduler.add_job(
        _scheduled, CronTrigger(hour=18, minute=30, timezone=TZ),
        args=["chips"], id="daily_chips_etl", replace_existing=True,
    )
    # 財務（月營收 + 季報）— 每月 1 日 09:00
    scheduler.add_job(
        _scheduled, CronTrigger(day=1, hour=9, minute=0, timezone=TZ),
        args=["financial"], id="monthly_financial_etl", replace_existing=True,
    )
    return scheduler


def _install_signal_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()

    def _request_stop() -> None:
        logger.info("收到關閉訊號，準備優雅關閉 worker")
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _request_stop)
        except (NotImplementedError, RuntimeError):
            # Windows 不支援 loop.add_signal_handler，改用 signal.signal 並跨執行緒通知
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(_request_stop))


async def _async_main() -> None:
    stop = asyncio.Event()
    _install_signal_handlers(stop)

    try:
        await _init_db()
        logger.info("worker DB 初始化完成")
    except Exception:
        logger.exception("worker DB 初始化失敗，worker 結束")
        await close_pool()
        await close_redis()
        raise

    scheduler = _build_scheduler()
    scheduler.start()
    logger.info("ETL 排程已註冊（股價 18:05 / 籌碼 18:30 / 財務每月 1 日 09:00）")

    consumer_name = f"{socket.gethostname()}-{uuid.uuid4().hex[:6]}"
    consume_task = asyncio.create_task(
        consume(STREAM, GROUP, consumer_name, _handle_etl_requested, stop_event=stop)
    )
    logger.info("開始消費 %s（group=%s, consumer=%s）", STREAM, GROUP, consumer_name)

    try:
        await stop.wait()
    finally:
        scheduler.shutdown(wait=False)
        consume_task.cancel()
        with suppress(asyncio.CancelledError):
            await consume_task
        await close_pool()
        await close_redis()
        logger.info("worker 已關閉")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    asyncio.run(_async_main())


if __name__ == "__main__":
    main()
