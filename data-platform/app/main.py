import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import stock, ai, watchlist, etl, auth, financial, chips
from app.services.db_service import (
    get_pool, close_pool,
    ensure_stock_history_table, ensure_watchlist_table,
    create_users_table, ensure_user_watchlist_schema,
    ensure_etl_runs_table,
    ensure_financial_statements_table, ensure_month_revenue_table,
    ensure_institutional_investors_table, ensure_margin_purchase_table,
)
from app.services.cache_service import close_redis


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 啟動：連 DB
    try:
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
        print("[OK] 數據中台啟動成功（DB 已連線）")
    except Exception as e:
        print(f"[WARN]  DB 連線失敗，部分功能不可用：{e}")

    # 排程已移到 worker 行程（app/worker.py），API 只負責接受請求與發布事件。

    yield

    # 關閉
    await close_pool()
    await close_redis()
    print("[STOP] 數據中台已關閉")


app = FastAPI(
    title="QuantDashboard 數據中台",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(stock.router)
app.include_router(ai.router)
app.include_router(watchlist.router)
app.include_router(etl.router)
app.include_router(auth.router)
app.include_router(financial.router)
app.include_router(chips.router)


@app.get("/health")
async def health():
    return {"status": "ok", "service": "QuantDashboard 數據中台"}
