"""market.session.closed 的精度：trade_date 規則與 ingested／skipped／failed 計數。"""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.services import etl_service

TZ = ZoneInfo("Asia/Taipei")


@pytest.mark.parametrize(
    "now, expected",
    [
        (datetime(2026, 12, 21, 10, 0, tzinfo=TZ), "2026-12-21"),  # 週一
        (datetime(2026, 12, 25, 18, 5, tzinfo=TZ), "2026-12-25"),  # 週五
        (datetime(2026, 12, 26, 18, 5, tzinfo=TZ), "2026-12-25"),  # 週六 → 週五
        (datetime(2026, 12, 27, 18, 5, tzinfo=TZ), "2026-12-25"),  # 週日 → 週五
    ],
)
def test_last_trading_day_approximation(now, expected):
    assert etl_service._last_trading_day(now).isoformat() == expected


def test_last_trading_day_converts_from_utc():
    # 2026-12-26 00:30 台北 = 2026-12-25 16:30 UTC（仍是週六）
    now_utc = datetime(2026, 12, 25, 16, 30, tzinfo=ZoneInfo("UTC"))
    assert etl_service._last_trading_day(now_utc).isoformat() == "2026-12-25"


class _FakePool:
    def __init__(self, returned_rows):
        self._returned = returned_rows
        self.calls = []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        return self._returned


async def test_insert_rows_counts_only_actually_inserted(monkeypatch):
    rows = [
        {"stock_id": "2330", "date": "2026-12-01", "open": 1, "max": 2, "min": 1,
         "close": 2, "Trading_Volume": 10},
        {"stock_id": "2330", "date": "2026-12-02", "open": 1, "max": 2, "min": 1,
         "close": 2, "Trading_Volume": 10},
    ]
    # 資料庫只回傳一列 RETURNING，代表另一列因 ON CONFLICT 被跳過
    pool = _FakePool(returned_rows=[{"?column?": 1}])
    assert await etl_service._insert_rows(pool, "2330", rows) == 1
    assert "ON CONFLICT (stock_id, date) DO NOTHING" in pool.calls[0][0]
    assert "RETURNING" in pool.calls[0][0]


async def test_insert_rows_empty_skips_database(monkeypatch):
    pool = _FakePool(returned_rows=[])
    assert await etl_service._insert_rows(pool, "2330", []) == 0
    assert pool.calls == []


async def test_run_etl_market_event_counts_and_skips(monkeypatch):
    published = []

    async def fake_publish(stream, event_type, payload, idempotency_key, trace_id=None):
        published.append((event_type, payload, idempotency_key))
        return "1-0"

    async def fake_get_pool():
        return None

    async def fake_save_run(*args, **kwargs):
        return None

    async def fake_tickers(pool):
        return ["SKIP_UPTODATE", "NO_NEW_ROWS", "INGESTED", "FAILS"]

    async def fake_last_date(pool, ticker):
        return "2099-01-01" if ticker == "SKIP_UPTODATE" else "2020-01-01"

    async def fake_fetch(ticker, start_date):
        if ticker == "FAILS":
            raise RuntimeError("boom")
        return [{"stock_id": ticker}]

    async def fake_insert(pool, ticker, rows):
        return {"NO_NEW_ROWS": 0, "INGESTED": 3}[ticker]

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(etl_service, "get_pool", fake_get_pool)
    monkeypatch.setattr(etl_service, "save_etl_run", fake_save_run)
    monkeypatch.setattr(etl_service, "_get_tickers_to_sync", fake_tickers)
    monkeypatch.setattr(etl_service, "_get_last_date", fake_last_date)
    monkeypatch.setattr(etl_service, "_fetch_finmind", fake_fetch)
    monkeypatch.setattr(etl_service, "_insert_rows", fake_insert)
    monkeypatch.setattr(etl_service, "publish_event", fake_publish)
    monkeypatch.setattr(etl_service.asyncio, "sleep", no_sleep)

    await etl_service.run_etl(manual=True)

    assert len(published) == 1
    event_type, payload, key = published[0]
    assert event_type == "market.session.closed"
    assert payload["symbols_ingested"] == 1  # 只有 INGESTED
    assert payload["symbols_skipped"] == 2  # SKIP_UPTODATE + NO_NEW_ROWS
    assert payload["symbols_failed"] == 1  # FAILS
    assert payload["markets"] == ["TWSE"]
    # trade_date 不會是週末
    trade_day = datetime.fromisoformat(payload["trade_date"])
    assert trade_day.weekday() < 5
    assert key == f"market.session.closed:{payload['trade_date']}"


from datetime import datetime as _dt
from zoneinfo import ZoneInfo as _ZI

from app.services import etl_service as _es

_TPE = _ZI("Asia/Taipei")


async def test_trade_date_uses_calendar_on_holiday(monkeypatch):
    # 週三是國定假日：日曆中沒有今天，應回到前一個交易日（週二）
    async def fake_dates(start):
        return ["2026-12-21", "2026-12-22", "2026-12-23"]  # 不含 12-24 週四（假設為假日）

    monkeypatch.setattr(_es, "fetch_trading_dates", fake_dates)
    now = _dt(2026, 12, 24, 18, 0, tzinfo=_TPE)
    assert await _es._resolve_trade_date(now) == _es.date(2026, 12, 23)


async def test_trade_date_is_today_when_trading_day(monkeypatch):
    async def fake_dates(start):
        return ["2026-12-23", "2026-12-24"]

    monkeypatch.setattr(_es, "fetch_trading_dates", fake_dates)
    now = _dt(2026, 12, 24, 18, 0, tzinfo=_TPE)
    assert await _es._resolve_trade_date(now) == _es.date(2026, 12, 24)


async def test_trade_date_falls_back_to_weekend_rule_on_error(monkeypatch):
    async def boom(start):
        raise RuntimeError("FinMind down")

    monkeypatch.setattr(_es, "fetch_trading_dates", boom)
    # 2026-12-26 為週六，近似規則回推到週五
    now = _dt(2026, 12, 26, 18, 0, tzinfo=_TPE)
    assert await _es._resolve_trade_date(now) == _es.date(2026, 12, 25)
