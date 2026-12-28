import os
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException

from app.routers.auth import get_current_user
from app.services.db_service import get_last_etl_run
from app.services.etl_service import get_last_run_status
from app.services.events import publish_event
from app.services.finmind_client import get_quota_status
from app.services.locks import is_job_running

router = APIRouter(prefix="/api/etl", tags=["etl"])

ETL_REQUESTED = "etl.requested"

# 手動觸發會消耗 FinMind 每日額度，必須登入；查詢狀態的 GET 維持公開。
_LOGIN_REQUIRED = [Depends(get_current_user)]


async def _enqueue(job: str, manual: bool) -> dict:
    """發布 etl.requested 事件，由 worker 消費執行。API 進程不直接執行 ETL。"""
    await publish_event(
        ETL_REQUESTED,
        ETL_REQUESTED,
        {"job": job, "manual": manual},
        idempotency_key=f"{ETL_REQUESTED}:{job}:{uuid.uuid4().hex}",
    )
    return {"message": "ETL 已排入佇列，由 worker 執行", "job": job}


async def _trigger(job: str, manual: bool, running_message: str, check_status: str) -> dict:
    if await is_job_running(job):
        return {
            "message": running_message,
            "status": await _latest_run(job),
        }
    result = await _enqueue(job, manual)
    result["check_status"] = check_status
    return result


async def _latest_run(job: str) -> dict:
    try:
        run = await get_last_etl_run(job)
    except Exception:
        return {"status": "unknown"}
    return run or {"status": "none"}


@router.post("/sync", dependencies=_LOGIN_REQUIRED)
async def trigger_sync():
    """手動觸發股價 ETL 同步（需登入；排入佇列，立即回傳）。"""
    return await _trigger(
        "stock",
        manual=True,
        running_message="ETL 已在執行中，請稍後再試",
        check_status="/api/etl/status",
    )


@router.get("/status")
async def get_status():
    """查詢最後一次股價 ETL 執行結果（來自資料庫）。"""
    return await get_last_run_status()


@router.get("/quota")
async def get_finmind_quota():
    """Return today's FinMind API quota usage."""
    return await get_quota_status()


@router.get("/tickers")
async def get_tracked_tickers():
    """查詢下次 ETL 會同步的所有股票（預設 + watchlist + 曾查詢過的）。"""
    from app.services.db_service import get_pool
    from app.services.etl_service import _get_tickers_to_sync
    pool = await get_pool()
    tickers = await _get_tickers_to_sync(pool)
    return {"count": len(tickers), "tickers": sorted(tickers)}


@router.post("/sync/financial", dependencies=_LOGIN_REQUIRED)
async def trigger_financial_sync():
    """手動觸發財務 ETL（需登入；月營收 + 季報，排入佇列）。"""
    return await _trigger(
        "financial",
        manual=True,
        running_message="財務 ETL 已在執行中，請稍後再試",
        check_status="/api/etl/status/financial",
    )


@router.get("/status/financial")
async def get_financial_etl_status():
    """查詢最後一次財務 ETL 執行結果（來自資料庫）。"""
    return await _latest_run("financial")


@router.post("/sync/chips", dependencies=_LOGIN_REQUIRED)
async def trigger_chips_sync():
    """手動觸發籌碼 ETL（需登入；三大法人 + 融資融券，排入佇列）。"""
    return await _trigger(
        "chips",
        manual=True,
        running_message="籌碼 ETL 已在執行中，請稍後再試",
        check_status="/api/etl/status/chips",
    )


@router.get("/status/chips")
async def get_chips_etl_status():
    """查詢最後一次籌碼 ETL 執行結果（來自資料庫）。"""
    return await _latest_run("chips")


# ── Cloud Scheduler HTTP Trigger Endpoints ─────────────────────────────────
# 供 GCP Cloud Scheduler 定時打來觸發，使用 SCHEDULER_SECRET token 驗證
# 設定方式：在 .env 加入 SCHEDULER_SECRET=<隨機字串>
# Cloud Scheduler 在 Header 加入：X-Scheduler-Token: <同一個字串>

def _verify_scheduler_token(token: str | None) -> None:
    secret = os.environ.get("SCHEDULER_SECRET", "")
    if not secret or token != secret:
        raise HTTPException(status_code=403, detail="Forbidden")


@router.post("/tasks/stock", include_in_schema=False)
async def cloud_trigger_stock(x_scheduler_token: str | None = Header(default=None)):
    """Cloud Scheduler 觸發：股價 ETL（每日 18:05）。"""
    _verify_scheduler_token(x_scheduler_token)
    if await is_job_running("stock"):
        return {"message": "already running"}
    await _enqueue("stock", manual=False)
    return {"message": "stock ETL queued"}


@router.post("/tasks/chips", include_in_schema=False)
async def cloud_trigger_chips(x_scheduler_token: str | None = Header(default=None)):
    """Cloud Scheduler 觸發：籌碼 ETL（每日 18:30）。"""
    _verify_scheduler_token(x_scheduler_token)
    if await is_job_running("chips"):
        return {"message": "already running"}
    await _enqueue("chips", manual=False)
    return {"message": "chips ETL queued"}


@router.post("/tasks/financial", include_in_schema=False)
async def cloud_trigger_financial(x_scheduler_token: str | None = Header(default=None)):
    """Cloud Scheduler 觸發：財務 ETL（每月 1 日 09:00）。"""
    _verify_scheduler_token(x_scheduler_token)
    if await is_job_running("financial"):
        return {"message": "already running"}
    await _enqueue("financial", manual=False)
    return {"message": "financial ETL queued"}
