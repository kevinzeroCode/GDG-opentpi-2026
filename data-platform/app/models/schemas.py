import re
import unicodedata
from datetime import date
from typing import Annotated, Optional
from pydantic import AfterValidator, BaseModel, Field


# --- 股票代號 ---

_TICKER_RE = re.compile(r"[0-9A-Z]{4,6}")


def normalize_ticker(value: str) -> str:
    """全形轉半形、去前後空白、轉大寫，再檢查是否為 4–6 碼英數字。

    台股 4 碼（2330），ETF 5–6 碼且可能含英文字母（00878、00632R）。
    限制字元也避免含 `/` 的代號存得進去卻因為 DELETE 網址對不到路由而刪不掉。
    """
    normalized = unicodedata.normalize("NFKC", value).strip().upper()
    if not _TICKER_RE.fullmatch(normalized):
        raise ValueError("股票代號須為 4–6 碼英數字")
    return normalized


Ticker = Annotated[str, AfterValidator(normalize_ticker)]


# --- Stock ---

class StockBar(BaseModel):
    date: date
    open: float
    high: float
    low: float
    close: float
    volume: int


class StockHistoryResponse(BaseModel):
    ticker: str
    bars: list[StockBar]


class StockLiveResponse(BaseModel):
    ticker: str
    name: Optional[str] = None
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    last: Optional[float] = None
    prev_close: Optional[float] = None
    volume: Optional[int] = None
    time: Optional[str] = None
    date: Optional[str] = None
    cached: bool = False


# --- AI Analysis ---

class AnalyzeRequest(BaseModel):
    query: str
    conversation_id: str | None = None


class AnalyzeResponse(BaseModel):
    ticker: Optional[str] = None
    ticker_code: Optional[str] = None
    raw_text: Optional[str] = None
    commentary: Optional[str] = None
    conversation_id: Optional[str] = None


# --- Watchlist ---

class WatchlistItem(BaseModel):
    """回應用：不做驗證，資料庫裡的舊資料（可能有空白或空字串）也要能回傳，不能讓 GET 變成 500。"""
    ticker: str
    name: Optional[str] = None


class WatchlistAddRequest(BaseModel):
    """新增用：代號先正規化再檢查，不合格回 422。"""
    ticker: Ticker
    name: Optional[str] = Field(default=None, max_length=50)


class WatchlistResponse(BaseModel):
    items: list[WatchlistItem]


# ── Financial ────────────────────────────────────────────────────────────────

class FinancialStatementItem(BaseModel):
    date: date
    type: str
    value: Optional[float] = None


class FinancialStatementsResponse(BaseModel):
    ticker: str
    data: list[FinancialStatementItem]


class MonthRevenueItem(BaseModel):
    date: date
    revenue: int
    revenue_month: int
    revenue_year: int


class MonthRevenueResponse(BaseModel):
    ticker: str
    data: list[MonthRevenueItem]


# ── Chips ─────────────────────────────────────────────────────────────────────

class InstitutionalInvestorItem(BaseModel):
    date: date
    name: str
    buy: int
    sell: int
    net: int  # 注入值：buy - sell，不存 DB


class InstitutionalInvestorsResponse(BaseModel):
    ticker: str
    data: list[InstitutionalInvestorItem]


class MarginPurchaseItem(BaseModel):
    date: date
    margin_purchase_buy: int
    margin_purchase_sell: int
    margin_purchase_cash_repay: int
    margin_purchase_today_balance: int
    short_sale_buy: int
    short_sale_sell: int
    short_sale_today_balance: int
    offset_loan_and_short: int


class MarginPurchaseResponse(BaseModel):
    ticker: str
    data: list[MarginPurchaseItem]
