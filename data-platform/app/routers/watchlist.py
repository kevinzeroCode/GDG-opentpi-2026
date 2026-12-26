from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from app.models.schemas import (
    WatchlistItem, WatchlistAddRequest, WatchlistResponse, normalize_ticker,
)
from app.services import db_service
from app.routers.auth import get_current_user, security

router = APIRouter(prefix="/api/watchlist", tags=["watchlist"])


async def optional_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> dict | None:
    """沒帶 token → None（未登入）；有帶 token 就照 get_current_user 驗證，
    無效或過期一樣回 401，讓前端知道要重新登入，而不是默默當成未登入。"""
    if not credentials:
        return None
    return await get_current_user(credentials)


@router.get("", response_model=WatchlistResponse)
async def get_watchlist(user: dict | None = Depends(optional_current_user)):
    # 未登入回空清單：不再回傳所有人共用的自選股（見 CLAUDE.md「認證」）
    if user is None:
        return WatchlistResponse(items=[])
    items = await db_service.get_watchlist_for_user(user["id"])
    return WatchlistResponse(items=[WatchlistItem(**i) for i in items])


@router.post("")
async def add_watchlist(item: WatchlistAddRequest, user: dict = Depends(get_current_user)):
    await db_service.add_to_watchlist_for_user(user["id"], item.ticker, item.name)
    return {"ok": True}


@router.delete("/{ticker}")
async def remove_watchlist(ticker: str, user: dict = Depends(get_current_user)):
    # 與新增用同一套正規化，`2330 `、全形都能刪到 `2330`
    try:
        ticker = normalize_ticker(ticker)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    await db_service.remove_from_watchlist_for_user(user["id"], ticker)
    return {"ok": True}
