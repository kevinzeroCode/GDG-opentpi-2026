"""worker 排程：錯過觸發時刻時仍要補跑，且只補一次。"""

import asyncio
from datetime import datetime, timedelta

from app import worker


async def _run_with_delay(monkeypatch, delay: timedelta) -> list[str]:
    """讓 daily_etl 的觸發時刻落在 delay 之前，回傳實際執行的 job。"""
    ran: list[str] = []

    async def fake_scheduled(job: str) -> None:
        ran.append(job)

    monkeypatch.setattr(worker, "_scheduled", fake_scheduled)
    scheduler = worker._build_scheduler()
    scheduler.start(paused=True)
    try:
        now = datetime.now(scheduler.timezone)
        scheduler.get_job("daily_etl").modify(next_run_time=now - delay)
        scheduler.resume()
        await asyncio.sleep(0.2)
    finally:
        scheduler.shutdown(wait=False)
    return ran


async def test_late_run_is_still_executed_once(monkeypatch):
    assert await _run_with_delay(monkeypatch, timedelta(minutes=10)) == ["stock"]


async def test_run_missed_beyond_grace_period_is_skipped(monkeypatch):
    late = timedelta(seconds=worker.MISFIRE_GRACE_SECONDS + 60)
    assert await _run_with_delay(monkeypatch, late) == []
