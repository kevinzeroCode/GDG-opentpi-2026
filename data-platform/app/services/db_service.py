import logging
from datetime import date
import asyncpg
from app.config import settings

logger = logging.getLogger(__name__)

_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(settings.db_dsn, min_size=2, max_size=10)
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool:
        await _pool.close()
        _pool = None


async def get_stock_history(ticker: str, days: int = 90) -> list[dict]:
    """從 stock_history 資料表查詢指定股票的歷史資料。"""
    try:
        pool = await get_pool()
        rows = await pool.fetch(
            """
            SELECT date, open, high, low, close, volume
            FROM stock_history
            WHERE stock_id = $1
              AND date >= CURRENT_DATE - $2::int
            ORDER BY date ASC
            """,
            ticker,
            days,
        )
        return [dict(r) for r in rows]
    except Exception:
        logger.exception("Failed to get stock history for %s", ticker)
        raise


async def ensure_stock_history_table() -> None:
    """確保 stock_history 資料表存在（首次啟動時建立）。"""
    pool = await get_pool()
    await pool.execute(
        """
        CREATE TABLE IF NOT EXISTS stock_history (
            stock_id TEXT NOT NULL,
            date     DATE NOT NULL,
            open     NUMERIC,
            high     NUMERIC,
            low      NUMERIC,
            close    NUMERIC,
            volume   BIGINT,
            PRIMARY KEY (stock_id, date)
        );
        """
    )


# 匿名的 get_watchlist／add_to_watchlist／remove_from_watchlist 已移除（#13）：
# 它們讀寫的是所有人共用的資料列（user_id 為 NULL）。一律改用下方的 *_for_user。


async def ensure_watchlist_table() -> None:
    pool = await get_pool()
    await pool.execute(
        """
        CREATE TABLE IF NOT EXISTS watchlist (
            ticker     TEXT PRIMARY KEY,
            name       TEXT,
            created_at TIMESTAMPTZ DEFAULT NOW()
        );
        """
    )


# ── User auth ──────────────────────────────────────────────────────────────

async def create_users_table():
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS app_users (
                id SERIAL PRIMARY KEY,
                username VARCHAR(50) UNIQUE NOT NULL,
                email VARCHAR(200) UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        # Firebase 身分（E1）：以 firebase_uid 對應內部 id；Firebase 使用者沒有
        # 帳號與密碼，所以 username、password_hash 改為可 NULL。皆可重複執行。
        await conn.execute("""
            ALTER TABLE app_users ADD COLUMN IF NOT EXISTS firebase_uid TEXT UNIQUE;
            ALTER TABLE app_users ALTER COLUMN username DROP NOT NULL;
            ALTER TABLE app_users ALTER COLUMN password_hash DROP NOT NULL;
            ALTER TABLE app_users ALTER COLUMN email DROP NOT NULL;
        """)


class EmailConflictError(Exception):
    """Email 已被另一個帳號使用，且無法安全地連結。"""


async def get_or_create_user_by_firebase_uid(
    uid: str, email: str | None, email_verified: bool = False
) -> dict:
    """以 Firebase uid 取得內部使用者，沒有就建立。回傳 {"id", "email", "firebase_uid"}。

    若同 Email 的舊帳密帳號存在（firebase_uid 為 NULL）：
    - Firebase 已驗證該 Email → 連結到這個舊帳號（保留它的自選股）
    - 未驗證 → 拋出 EmailConflictError，避免有人用別人的 Email 註冊 Firebase 來接管舊帳號
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT id, email, firebase_uid FROM app_users WHERE firebase_uid=$1",
                uid,
            )
            if row:
                return dict(row)

            if email:
                legacy = await conn.fetchrow(
                    "SELECT id, firebase_uid FROM app_users WHERE email=$1 FOR UPDATE",
                    email,
                )
                if legacy:
                    if legacy["firebase_uid"] is None and email_verified:
                        row = await conn.fetchrow(
                            "UPDATE app_users SET firebase_uid=$1 WHERE id=$2 "
                            "RETURNING id, email, firebase_uid",
                            uid, legacy["id"],
                        )
                        return dict(row)
                    raise EmailConflictError(email)

            # 同一 uid 的兩個請求同時進來時，後到的會撞 firebase_uid 唯一鍵，
            # 由 ON CONFLICT 回傳先建立的那一筆，確保只有一筆。
            row = await conn.fetchrow(
                """
                INSERT INTO app_users (email, firebase_uid) VALUES ($1, $2)
                ON CONFLICT (firebase_uid) DO UPDATE SET firebase_uid = EXCLUDED.firebase_uid
                RETURNING id, email, firebase_uid
                """,
                email, uid,
            )
            return dict(row)


async def create_user(username: str, email: str, password_hash: str) -> dict:
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "INSERT INTO app_users (username, email, password_hash) VALUES ($1, $2, $3) RETURNING id, username, email, created_at",
                username, email, password_hash
            )
            return dict(row)
    except Exception:
        logger.exception("Failed to create user %s", username)
        raise


async def get_user_by_username(username: str) -> dict | None:
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT id, username, email, password_hash FROM app_users WHERE username=$1",
                username
            )
            return dict(row) if row else None
    except Exception:
        logger.exception("Failed to get user by username %s", username)
        raise


async def get_user_by_id(user_id: int) -> dict | None:
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT id, username, email FROM app_users WHERE id=$1",
                user_id
            )
            return dict(row) if row else None
    except Exception:
        logger.exception("Failed to get user by id %s", user_id)
        raise


# ── Per-user watchlist ──────────────────────────────────────────────────────

async def get_watchlist_for_user(user_id: int) -> list:
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT ticker, name FROM watchlist WHERE user_id=$1 ORDER BY created_at",
                user_id
            )
            return [dict(r) for r in rows]
    except Exception:
        logger.exception("Failed to get watchlist for user %s", user_id)
        raise


async def add_to_watchlist_for_user(user_id: int, ticker: str, name: str | None = None):
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO watchlist (user_id, ticker, name) VALUES ($1, $2, $3) ON CONFLICT (user_id, ticker) DO NOTHING",
                user_id, ticker, name
            )
    except Exception:
        logger.exception("Failed to add %s to watchlist for user %s", ticker, user_id)
        raise


async def remove_from_watchlist_for_user(user_id: int, ticker: str):
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM watchlist WHERE user_id=$1 AND ticker=$2",
                user_id, ticker
            )
    except Exception:
        logger.exception("Failed to remove %s from watchlist for user %s", ticker, user_id)
        raise


async def ensure_user_watchlist_schema():
    """Add user_id column to watchlist if not exists, keep backward compat."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            ALTER TABLE watchlist ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES app_users(id) ON DELETE CASCADE
        """)
        # Add unique constraint per user+ticker if not exists
        await conn.execute("""
            DO $$ BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_constraint WHERE conname = 'watchlist_user_ticker_unique'
                ) THEN
                    ALTER TABLE watchlist ADD CONSTRAINT watchlist_user_ticker_unique UNIQUE (user_id, ticker);
                END IF;
            END $$;
        """)
        # 舊表以 ticker 為主鍵：同一檔股票只能存在一列，兩個使用者收藏同一檔會撞主鍵。
        # 改用流水號 id 當主鍵，唯一性交給 (user_id, ticker)。皆可重複執行。
        async with conn.transaction():
            await conn.execute("""
                DO $$
                DECLARE pk_name TEXT;
                BEGIN
                    SELECT c.conname INTO pk_name
                    FROM pg_constraint c
                    JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
                    WHERE c.conrelid = 'watchlist'::regclass AND c.contype = 'p' AND a.attname = 'ticker';
                    IF pk_name IS NOT NULL THEN
                        EXECUTE format('ALTER TABLE watchlist DROP CONSTRAINT %I', pk_name);
                    END IF;
                END $$;
            """)
            await conn.execute("ALTER TABLE watchlist ADD COLUMN IF NOT EXISTS id BIGSERIAL")
            await conn.execute("""
                DO $$ BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conrelid = 'watchlist'::regclass AND contype = 'p'
                    ) THEN
                        ALTER TABLE watchlist ADD PRIMARY KEY (id);
                    END IF;
                END $$;
            """)


# ── ETL run persistence ────────────────────────────────────────────────────

async def ensure_etl_runs_table():
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS etl_runs (
                id SERIAL PRIMARY KEY,
                started_at TIMESTAMPTZ,
                finished_at TIMESTAMPTZ,
                trigger VARCHAR(20),
                status VARCHAR(20),
                total_rows INTEGER DEFAULT 0,
                errors JSONB DEFAULT '[]',
                tickers JSONB DEFAULT '[]',
                job VARCHAR(20) NOT NULL DEFAULT 'stock'
            )
        """)
        # 舊資料表沒有 job 欄位時補上（既有紀錄視為股價 ETL）
        await conn.execute(
            "ALTER TABLE etl_runs ADD COLUMN IF NOT EXISTS job VARCHAR(20) NOT NULL DEFAULT 'stock'"
        )


async def save_etl_run(started_at, finished_at, trigger: str, status: str, total_rows: int, errors: list, tickers: list, job: str = "stock"):
    pool = await get_pool()
    import json
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO etl_runs (started_at, finished_at, trigger, status, total_rows, errors, tickers, job)
            VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7::jsonb, $8)
        """, started_at, finished_at, trigger, status, total_rows, json.dumps(errors), json.dumps(tickers), job)


async def get_last_etl_run(job: str = "stock") -> dict | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM etl_runs WHERE job = $1 ORDER BY id DESC LIMIT 1",
            job,
        )
        if not row:
            return None
        d = dict(row)
        import json
        d["errors"] = json.loads(d["errors"]) if d["errors"] else []
        d["tickers"] = json.loads(d["tickers"]) if d["tickers"] else []
        return d


# ── Financial tables ────────────────────────────────────────────────────────

async def ensure_financial_statements_table() -> None:
    pool = await get_pool()
    await pool.execute("""
        CREATE TABLE IF NOT EXISTS stock_financial_statements (
            stock_id TEXT    NOT NULL,
            date     DATE    NOT NULL,
            type     TEXT    NOT NULL,
            value    NUMERIC,
            PRIMARY KEY (stock_id, date, type)
        );
        CREATE INDEX IF NOT EXISTS idx_fin_stmt_stock_date
            ON stock_financial_statements (stock_id, date DESC);
    """)


async def ensure_month_revenue_table() -> None:
    pool = await get_pool()
    await pool.execute("""
        CREATE TABLE IF NOT EXISTS stock_month_revenue (
            stock_id      TEXT    NOT NULL,
            date          DATE    NOT NULL,
            revenue       BIGINT,
            revenue_month INTEGER,
            revenue_year  INTEGER,
            PRIMARY KEY (stock_id, date)
        );
        CREATE INDEX IF NOT EXISTS idx_month_rev_stock_date
            ON stock_month_revenue (stock_id, date DESC);
    """)


async def get_financial_statements(ticker: str, limit: int = 12) -> list[dict]:
    try:
        pool = await get_pool()
        rows = await pool.fetch("""
            SELECT date, type, value
            FROM stock_financial_statements
            WHERE stock_id = $1
            ORDER BY date DESC
            LIMIT $2
        """, ticker, limit)
        return [dict(r) for r in rows]
    except Exception:
        logger.exception("Failed to get financial statements for %s", ticker)
        raise


async def get_month_revenue(ticker: str, months: int = 24) -> list[dict]:
    try:
        pool = await get_pool()
        rows = await pool.fetch("""
            SELECT date, revenue, revenue_month, revenue_year
            FROM stock_month_revenue
            WHERE stock_id = $1
            ORDER BY date DESC
            LIMIT $2
        """, ticker, months)
        return [dict(r) for r in rows]
    except Exception:
        logger.exception("Failed to get month revenue for %s", ticker)
        raise


# ── Chips tables ─────────────────────────────────────────────────────────────

async def ensure_institutional_investors_table() -> None:
    pool = await get_pool()
    await pool.execute("""
        CREATE TABLE IF NOT EXISTS stock_institutional_investors (
            stock_id TEXT   NOT NULL,
            date     DATE   NOT NULL,
            name     TEXT   NOT NULL,
            buy      BIGINT DEFAULT 0,
            sell     BIGINT DEFAULT 0,
            PRIMARY KEY (stock_id, date, name)
        );
        CREATE INDEX IF NOT EXISTS idx_inst_inv_stock_date
            ON stock_institutional_investors (stock_id, date DESC);
    """)


async def ensure_margin_purchase_table() -> None:
    pool = await get_pool()
    await pool.execute("""
        CREATE TABLE IF NOT EXISTS stock_margin_purchase (
            stock_id                      TEXT   NOT NULL,
            date                          DATE   NOT NULL,
            margin_purchase_buy           BIGINT DEFAULT 0,
            margin_purchase_sell          BIGINT DEFAULT 0,
            margin_purchase_cash_repay    BIGINT DEFAULT 0,
            margin_purchase_today_balance BIGINT DEFAULT 0,
            short_sale_buy                BIGINT DEFAULT 0,
            short_sale_sell               BIGINT DEFAULT 0,
            short_sale_today_balance      BIGINT DEFAULT 0,
            offset_loan_and_short         BIGINT DEFAULT 0,
            PRIMARY KEY (stock_id, date)
        );
        CREATE INDEX IF NOT EXISTS idx_margin_stock_date
            ON stock_margin_purchase (stock_id, date DESC);
    """)


async def get_institutional_investors(ticker: str, days: int = 60) -> list[dict]:
    try:
        pool = await get_pool()
        rows = await pool.fetch("""
            SELECT date, name, buy, sell
            FROM stock_institutional_investors
            WHERE stock_id = $1
              AND date >= CURRENT_DATE - $2::int
            ORDER BY date DESC, name
        """, ticker, days)
        return [dict(r) for r in rows]
    except Exception:
        logger.exception("Failed to get institutional investors for %s", ticker)
        raise


async def get_margin_purchase(ticker: str, days: int = 60) -> list[dict]:
    try:
        pool = await get_pool()
        rows = await pool.fetch("""
            SELECT date,
                   margin_purchase_buy, margin_purchase_sell,
                   margin_purchase_cash_repay, margin_purchase_today_balance,
                   short_sale_buy, short_sale_sell,
                   short_sale_today_balance, offset_loan_and_short
            FROM stock_margin_purchase
            WHERE stock_id = $1
              AND date >= CURRENT_DATE - $2::int
            ORDER BY date DESC
        """, ticker, days)
        return [dict(r) for r in rows]
    except Exception:
        logger.exception("Failed to get margin purchase for %s", ticker)
        raise


async def get_candles_from_db(ticker: str, start_date: str) -> list[dict]:
    """從 stock_history 查詢 K 線（start_date 之後）。"""
    pool = await get_pool()
    rows = await pool.fetch(
        """
        SELECT date, open, high, low, close, volume
        FROM stock_history
        WHERE stock_id = $1 AND date >= $2::date
        ORDER BY date ASC
        """,
        ticker, start_date,
    )
    return [dict(r) for r in rows]


async def save_candles_to_db(ticker: str, candles: list[dict]) -> None:
    """批次 upsert FinMind K 線資料到 stock_history。"""
    if not candles:
        return
    pool = await get_pool()
    records = [
        (
            ticker,
            date.fromisoformat(c["date"]) if isinstance(c["date"], str) else c["date"],
            float(c["open"]) if c.get("open") is not None else None,
            float(c["max"]) if c.get("max") is not None else None,
            float(c["min"]) if c.get("min") is not None else None,
            float(c["close"]) if c.get("close") is not None else None,
            int(c["Trading_Volume"]) if c.get("Trading_Volume") is not None else None,
        )
        for c in candles
    ]
    await pool.executemany(
        """
        INSERT INTO stock_history (stock_id, date, open, high, low, close, volume)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        ON CONFLICT (stock_id, date) DO UPDATE SET
            open   = EXCLUDED.open,
            high   = EXCLUDED.high,
            low    = EXCLUDED.low,
            close  = EXCLUDED.close,
            volume = EXCLUDED.volume
        """,
        records,
    )


async def insert_count(pool, table: str, columns: list[str], pg_types: list[str],
                       rows: list[tuple], conflict: str) -> int:
    """以 unnest 批次寫入，回傳真正寫入（新增或實際更新）的列數。

    ON CONFLICT 跳過或 WHERE 條件不成立的列不會被計入，RETURNING 只回傳寫入的列。
    """
    if not rows:
        return 0
    arrays = [list(col) for col in zip(*rows)]
    placeholders = ", ".join(f"${i + 1}::{t}[]" for i, t in enumerate(pg_types))
    sql = (
        f"INSERT INTO {table} ({', '.join(columns)}) "
        f"SELECT * FROM unnest({placeholders}) {conflict} RETURNING 1"
    )
    return len(await pool.fetch(sql, *arrays))
