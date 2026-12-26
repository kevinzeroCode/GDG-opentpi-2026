"""把 Firestore 的自選股遷移到 PostgreSQL（#15）。

讀 Firestore `users/{uid}/watchlist/{ticker}`，對每個 uid 向 Firebase Auth 查 email 與
email_verified，呼叫 `get_or_create_user_by_firebase_uid` 取得內部 `app_users.id`，再寫入
`watchlist`（`ON CONFLICT (user_id, ticker) DO NOTHING`，可重複執行）。結束時印出每個使用者
Firestore 與 PostgreSQL 的筆數對照；有缺漏或錯誤時 exit code 為 1。

前置條件：#12、#13 已部署到要遷移的資料庫（`app_users.firebase_uid` 存在、`watchlist` 的
主鍵不是 `ticker`）。腳本只檢查、不改表結構；條件不符就中止。

執行（在 data-platform/ 目錄；DB_* 與 JWT_SECRET 等用環境變數或 data-platform/.env 提供）：

    python -m scripts.migrate_firestore_watchlist --credentials C:/keys/sa.json --dry-run
    python -m scripts.migrate_firestore_watchlist --credentials C:/keys/sa.json

service account JSON 只放在執行者本機：不 commit、不上傳正式機。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from app.config import settings
from app.services import db_service

_FIREBASE_APP_NAME = "firestore-watchlist-migration"

# lookup(uid) -> (email, email_verified)；Firebase 已沒有這個使用者時回傳 None
IdentityLookup = Callable[[str], Awaitable["tuple[str | None, bool] | None"]]


@dataclass
class UserResult:
    uid: str
    email: str | None = None
    firestore: set[str] = field(default_factory=set)
    postgres: set[str] = field(default_factory=set)
    status: str = "ok"

    @property
    def missing(self) -> set[str]:
        return self.firestore - self.postgres

    @property
    def failed(self) -> bool:
        return self.status != "ok" or bool(self.missing)


# ── Firestore ──────────────────────────────────────────────────────────────

def read_firestore_watchlists(client) -> dict[str, set[str]]:
    """回傳 {uid: {ticker, ...}}。只讀 users/{uid}/watchlist/{doc}，其他同名子集合略過。

    用 collection group 查詢，因為 users/{uid} 本身常常沒有文件（只有子集合），
    直接列 users 集合會漏掉這些使用者。
    """
    result: dict[str, set[str]] = {}
    for doc in client.collection_group("watchlist").stream():
        parts = doc.reference.path.split("/")
        if len(parts) != 4 or parts[0] != "users" or parts[2] != "watchlist":
            continue
        data = doc.to_dict() or {}
        # 前端寫入時文件 id 就是 ticker；欄位缺漏或空白時退回用文件 id
        ticker = str(data.get("ticker") or "").strip() or doc.id.strip()
        if ticker:
            result.setdefault(parts[1], set()).add(ticker)
    return result


# ── PostgreSQL ─────────────────────────────────────────────────────────────

async def check_schema(pool) -> list[str]:
    """回傳不符合前置條件的原因；空清單代表可以遷移。"""
    problems = []
    if not await pool.fetchval(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name='app_users' AND column_name='firebase_uid'"
    ):
        problems.append("app_users 沒有 firebase_uid 欄位（#12 尚未部署）")
    if not await pool.fetchval("SELECT to_regclass('watchlist')"):
        problems.append("watchlist 資料表不存在")
        return problems
    if not await pool.fetchval(
        "SELECT 1 FROM pg_constraint WHERE conname='watchlist_user_ticker_unique'"
    ):
        problems.append("watchlist 沒有 (user_id, ticker) 唯一鍵")
    if await pool.fetchval(
        """
        SELECT 1 FROM pg_constraint c
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
        WHERE c.conrelid = 'watchlist'::regclass AND c.contype = 'p' AND a.attname = 'ticker'
        """
    ):
        problems.append("watchlist 主鍵仍是 ticker，兩個使用者無法收藏同一檔（#13 尚未部署）")
    return problems


async def _existing_user_id(uid: str) -> int | None:
    pool = await db_service.get_pool()
    return await pool.fetchval("SELECT id FROM app_users WHERE firebase_uid=$1", uid)


async def _postgres_tickers(user_id: int | None) -> set[str]:
    if user_id is None:
        return set()
    return {row["ticker"] for row in await db_service.get_watchlist_for_user(user_id)}


async def migrate(
    watchlists: dict[str, set[str]], lookup: IdentityLookup, *, dry_run: bool = False
) -> list[UserResult]:
    """逐一遷移使用者；單一使用者失敗會記在結果裡，不影響其他人。"""
    results = []
    for uid in sorted(watchlists):
        r = UserResult(uid=uid, firestore=set(watchlists[uid]))
        results.append(r)
        try:
            identity = await lookup(uid)
            if identity is None:
                r.status = "skipped: Firebase 已無此使用者"
                continue
            r.email, email_verified = identity

            if dry_run:
                user_id = await _existing_user_id(uid)
                r.postgres = await _postgres_tickers(user_id)
                continue

            user = await db_service.get_or_create_user_by_firebase_uid(
                uid, r.email, email_verified
            )
            for ticker in sorted(r.firestore):
                await db_service.add_to_watchlist_for_user(user["id"], ticker)
            r.postgres = await _postgres_tickers(user["id"])
        except db_service.EmailConflictError:
            r.status = "error: Email 已被舊帳號使用且未驗證，需人工處理"
        except Exception as e:  # noqa: BLE001 — 單一使用者失敗不中斷整批
            r.status = f"error: {type(e).__name__}: {e}"
    return results


def print_report(results: list[UserResult], *, dry_run: bool) -> None:
    header = f"{'uid':<30} {'email':<32} {'Firestore':>9} {'PostgreSQL':>10}  狀態"
    print(header)
    print("-" * 90)
    for r in results:
        if r.status != "ok":
            status = r.status
        elif dry_run:
            status = f"將新增 {len(r.missing)} 筆" if r.missing else "已一致"
        else:
            status = f"缺 {sorted(r.missing)}" if r.missing else "ok"
        print(f"{r.uid:<30} {(r.email or '-'):<32} {len(r.firestore):>9} {len(r.postgres):>10}  {status}")
    total_fs = sum(len(r.firestore) for r in results)
    total_pg = sum(len(r.postgres) for r in results)
    print(f"\n使用者 {len(results)} 人；Firestore {total_fs} 筆，PostgreSQL {total_pg} 筆"
          + ("（dry run，未寫入）" if dry_run else ""))


# ── Firebase（service account）─────────────────────────────────────────────

def _init_firebase(credentials_path: str):
    import firebase_admin
    from firebase_admin import credentials

    with open(credentials_path, encoding="utf-8") as f:
        sa_project = json.load(f).get("project_id")
    if settings.firebase_project_id and sa_project != settings.firebase_project_id:
        raise SystemExit(
            f"service account 屬於 {sa_project}，但 FIREBASE_PROJECT_ID 是 "
            f"{settings.firebase_project_id}，中止以免遷錯專案"
        )
    return firebase_admin.initialize_app(
        credentials.Certificate(credentials_path), name=_FIREBASE_APP_NAME
    )


def _make_lookup(app) -> IdentityLookup:
    from firebase_admin import auth

    def _get(uid: str):
        try:
            u = auth.get_user(uid, app=app)
        except auth.UserNotFoundError:
            return None
        return u.email, bool(u.email_verified)

    async def lookup(uid: str):
        return await asyncio.to_thread(_get, uid)

    return lookup


async def _run(args) -> int:
    from firebase_admin import firestore

    app = _init_firebase(args.credentials)
    pool = await db_service.get_pool()
    try:
        problems = await check_schema(pool)
        if problems:
            print("資料庫不符合遷移前置條件：", *problems, sep="\n  - ", file=sys.stderr)
            return 2
        watchlists = read_firestore_watchlists(firestore.client(app))
        results = await migrate(watchlists, _make_lookup(app), dry_run=args.dry_run)
        print_report(results, dry_run=args.dry_run)
        if args.dry_run:
            return 1 if any(r.status != "ok" for r in results) else 0
        return 1 if any(r.failed for r in results) else 0
    finally:
        await db_service.close_pool()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--credentials",
        default=os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"),
        help="service account JSON 路徑（預設讀 GOOGLE_APPLICATION_CREDENTIALS）",
    )
    parser.add_argument("--dry-run", action="store_true", help="只讀取與比對，不寫入 PostgreSQL")
    args = parser.parse_args(argv)
    if not args.credentials:
        parser.error("需要 --credentials 或 GOOGLE_APPLICATION_CREDENTIALS")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
