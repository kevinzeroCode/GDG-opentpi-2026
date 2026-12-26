import asyncio
import logging
import threading
from datetime import date, timedelta, datetime as dt
from datetime import datetime, timezone
from typing import Any
import asyncpg
from zoneinfo import ZoneInfo
from app.services.db_service import get_pool, save_etl_run, get_last_etl_run
from app.services.events import publish_event
from app.services.finmind_client import QuotaExceededError

logger = logging.getLogger(__name__)
TAIPEI_TZ = ZoneInfo("Asia/Taipei")
MARKET_CLOSED_EVENT = "market.session.closed"
_last_run_lock = threading.Lock()

# 預設追蹤股票清單（會與 watchlist 合併）
DEFAULT_TICKERS = ["2330", "2317", "2454", "2412", "2308"]

# 最後一次執行的狀態
_last_run: dict[str, Any] = {
    "status": "never",
    "started_at": None,
    "finished_at": None,
    "tickers": [],
    "total_rows": 0,
    "errors": [],
}


async def _get_last_date(pool: asyncpg.Pool, ticker: str) -> str:
    """查詢 DB 中該股票最新的日期，決定增量起始點。"""
    row = await pool.fetchrow(
        "SELECT MAX(date) AS last_date FROM stock_history WHERE stock_id = $1",
        ticker,
    )
    if row and row["last_date"]:
        # 從最新日期的隔天開始抓，避免重複
        next_day = row["last_date"] + timedelta(days=1)
        return next_day.strftime("%Y-%m-%d")
    # 第一次同步：抓近兩年
    two_years_ago = datetime.now(timezone.utc) - timedelta(days=730)
    return two_years_ago.strftime("%Y-%m-%d")


async def _fetch_finmind(ticker: str, start_date: str) -> list[dict]:
    """Fetch stock prices from FinMind through the centralized client."""
    from app.services.finmind_client import fetch

    return await fetch("TaiwanStockPrice", ticker, start_date)

async def _insert_rows(pool: asyncpg.Pool, ticker: str, rows: list[dict]) -> int:
    """批次寫入 stock_history，已存在的資料跳過。"""
    if not rows:
        return 0

    values = [
        (
            row["stock_id"],
            dt.strptime(row["date"], "%Y-%m-%d").date(),  # 字串轉 date 物件
            float(row["open"]),
            float(row["max"]),
            float(row["min"]),
            float(row["close"]),
            int(row["Trading_Volume"]),
        )
        for row in rows
    ]

    await pool.executemany(
        """
        INSERT INTO stock_history (stock_id, date, open, high, low, close, volume)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        ON CONFLICT (stock_id, date) DO NOTHING
        """,
        values,
    )
    return len(values)


async def _get_tickers_to_sync(pool: asyncpg.Pool) -> list[str]:
    """合併預設清單、watchlist、以及所有曾被查詢過的 stock_history 股票。"""
    try:
        rows = await pool.fetch("SELECT ticker FROM watchlist")
        watchlist = [r["ticker"] for r in rows]
    except Exception:
        logger.exception("Failed to fetch watchlist tickers")
        watchlist = []

    try:
        rows = await pool.fetch("SELECT DISTINCT stock_id FROM stock_history")
        cached = [r["stock_id"] for r in rows]
    except Exception:
        logger.exception("Failed to fetch cached tickers")
        cached = []

    combined = list(set(DEFAULT_TICKERS + watchlist + cached))
    return combined


async def run_etl(manual: bool = False) -> dict:
    """
    執行完整 ETL：對所有追蹤的股票做增量同步。
    manual=True 表示手動觸發（API 呼叫），False 表示排程自動觸發。
    """
    global _last_run

    trigger = "manual" if manual else "scheduler"
    from datetime import datetime
    started = datetime.now().isoformat()

    with _last_run_lock:
        _last_run = {
            "status": "running",
            "started_at": started,
            "finished_at": None,
            "trigger": trigger,
            "tickers": [],
            "total_rows": 0,
            "errors": [],
        }

    print(f"[RUN] ETL 開始 ({trigger}) — {started}")

    pool = await get_pool()
    tickers = await _get_tickers_to_sync(pool)
    total_rows = 0
    errors = []

    for ticker in tickers:
        try:
            start_date = await _get_last_date(pool, ticker)
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

            if start_date > today:
                print(f"  [SKIP]  {ticker} 資料已是最新，跳過")
                continue

            rows = await _fetch_finmind(ticker, start_date)
            inserted = await _insert_rows(pool, ticker, rows)
            total_rows += inserted
            print(f"  [OK] {ticker}：新增 {inserted} 筆（從 {start_date}）")

            # 避免打太快被 FinMind 限流
            await asyncio.sleep(0.5)

        except QuotaExceededError as e:
            msg = f"FinMind quota exceeded: {e}"
            errors.append(msg)
            print(f"  !! {msg}")
            break
        except Exception as e:
            msg = f"{ticker}: {e}"
            errors.append(msg)
            print(f"  [ERR] {msg}")

    finished = datetime.now().isoformat()
    status = "error" if errors else "success"
    with _last_run_lock:
        _last_run = {
            "status": status,
            "started_at": started,
            "finished_at": finished,
            "trigger": trigger,
            "tickers": tickers,
            "total_rows": total_rows,
            "errors": errors,
        }

    # 寫入 DB；失敗只記 log，不讓 ETL 本身失敗
    try:
        await save_etl_run(
            dt.fromisoformat(started),
            dt.fromisoformat(finished),
            trigger,
            status,
            total_rows,
            errors,
            tickers,
            job="stock",
        )
    except Exception:
        logger.exception("Failed to persist ETL run to DB")

    # 收盤事件：只在未被配額中斷時發布，讓指標服務拿到完整資料
    quota_hit = any("quota exceeded" in e for e in errors)
    if quota_hit:
        logger.warning("FinMind 配額中斷，不發布 %s", MARKET_CLOSED_EVENT)
    else:
        try:
            trade_date = datetime.now(TAIPEI_TZ).date().isoformat()
            symbols_failed = len(errors)
            await publish_event(
                MARKET_CLOSED_EVENT,
                MARKET_CLOSED_EVENT,
                {
                    "trade_date": trade_date,
                    "markets": ["TWSE"],
                    "symbols_ingested": max(len(tickers) - symbols_failed, 0),
                    "symbols_failed": symbols_failed,
                },
                idempotency_key=f"{MARKET_CLOSED_EVENT}:{trade_date}",
            )
        except Exception:
            logger.warning("發布 %s 失敗，ETL 結果已保存", MARKET_CLOSED_EVENT, exc_info=True)

    print(f"[OK] ETL 完成 — 共新增 {total_rows} 筆，錯誤 {len(errors)} 個")
    return _last_run


async def get_last_run_status() -> dict:
    """回傳股價 ETL 最後一筆紀錄（只讀資料庫，避免跨行程讀到過期的記憶體狀態）。"""
    try:
        db_run = await get_last_etl_run("stock")
    except Exception:
        logger.exception("Failed to fetch last ETL run from DB")
        return {"status": "unknown"}
    return db_run or {"status": "none"}
