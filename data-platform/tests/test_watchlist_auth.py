"""#13：watchlist API 改用 get_current_user，未登入不能寫入。"""
import os
import uuid
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI

from app.routers import auth, watchlist
from app.services import auth_service, db_service

USERS = {
    "tok-alice": {"id": 1, "email": "alice@example.com", "firebase_uid": "uid-alice"},
    "tok-bob": {"id": 2, "email": "bob@example.com", "firebase_uid": "uid-bob"},
}


@pytest.fixture
async def client():
    """只掛 watchlist router（不跑 main.py 的 lifespan / DB），
    Firebase 驗證與資料庫都換成記憶體版本。"""
    store: dict[int, list[dict]] = {}

    async def fake_verify(token):
        if token not in USERS:
            raise auth_service.InvalidFirebaseTokenError("bad token")
        u = USERS[token]
        return {"uid": u["firebase_uid"], "email": u["email"], "email_verified": True}

    async def fake_get_or_create(uid, email, email_verified):
        return next(u for u in USERS.values() if u["firebase_uid"] == uid)

    async def fake_get(user_id):
        return store.get(user_id, [])

    async def fake_add(user_id, ticker, name=None):
        items = store.setdefault(user_id, [])
        if not any(i["ticker"] == ticker for i in items):
            items.append({"ticker": ticker, "name": name})

    async def fake_remove(user_id, ticker):
        store[user_id] = [i for i in store.get(user_id, []) if i["ticker"] != ticker]

    app = FastAPI()
    app.include_router(watchlist.router)
    with patch.object(auth_service, "verify_firebase_token", fake_verify), \
         patch.object(auth, "get_or_create_user_by_firebase_uid", fake_get_or_create), \
         patch.object(db_service, "get_watchlist_for_user", fake_get), \
         patch.object(db_service, "add_to_watchlist_for_user", fake_add), \
         patch.object(db_service, "remove_from_watchlist_for_user", fake_remove):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c, store


def _h(token):
    return {"Authorization": f"Bearer {token}"}


async def test_post_without_token_is_401_and_writes_nothing(client):
    c, store = client
    r = await c.post("/api/watchlist", json={"ticker": "2330"})
    assert r.status_code == 401
    assert store == {}


async def test_delete_without_token_is_401(client):
    c, _ = client
    assert (await c.delete("/api/watchlist/2330")).status_code == 401


async def test_invalid_token_is_401_even_for_get(client):
    c, _ = client
    assert (await c.get("/api/watchlist", headers=_h("forged"))).status_code == 401
    assert (await c.post("/api/watchlist", json={"ticker": "2330"}, headers=_h("forged"))).status_code == 401


async def test_get_without_token_returns_empty_list(client):
    c, store = client
    store[1] = [{"ticker": "2330", "name": None}]  # 別人的資料不能外流
    r = await c.get("/api/watchlist")
    assert r.status_code == 200
    assert r.json() == {"items": []}


async def test_post_with_token_writes_for_that_user(client):
    c, store = client
    r = await c.post("/api/watchlist", json={"ticker": "2330", "name": "台積電"}, headers=_h("tok-alice"))
    assert r.status_code == 200
    assert store == {1: [{"ticker": "2330", "name": "台積電"}]}


async def test_two_users_are_isolated(client):
    c, _ = client
    await c.post("/api/watchlist", json={"ticker": "2330"}, headers=_h("tok-alice"))
    await c.post("/api/watchlist", json={"ticker": "2330"}, headers=_h("tok-bob"))
    await c.post("/api/watchlist", json={"ticker": "2317"}, headers=_h("tok-bob"))
    await c.delete("/api/watchlist/2330", headers=_h("tok-bob"))

    alice = (await c.get("/api/watchlist", headers=_h("tok-alice"))).json()["items"]
    bob = (await c.get("/api/watchlist", headers=_h("tok-bob"))).json()["items"]
    assert [i["ticker"] for i in alice] == ["2330"]
    assert [i["ticker"] for i in bob] == ["2317"]


# ── 真的 PostgreSQL：舊表 ticker 主鍵移除後，兩人可收藏同一檔 ──────────────
# 設定 TEST_DATABASE_DSN 才會執行；會建立並清除測試資料。

@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_DSN"), reason="未設定 TEST_DATABASE_DSN")
async def test_two_users_can_save_same_ticker_in_db(monkeypatch):
    import asyncpg
    pool = await asyncpg.create_pool(os.environ["TEST_DATABASE_DSN"], min_size=1, max_size=2)
    monkeypatch.setattr(db_service, "_pool", pool)
    tag = uuid.uuid4().hex[:10]
    try:
        await db_service.ensure_watchlist_table()
        await db_service.create_users_table()
        await db_service.ensure_user_watchlist_schema()
        await db_service.ensure_user_watchlist_schema()  # 第二次也不能出錯
        ids = [
            await db_service.get_or_create_user_by_firebase_uid(f"t-{tag}-{n}", f"{tag}-{n}@example.com")
            for n in (1, 2)
        ]
        for u in ids:
            await db_service.add_to_watchlist_for_user(u["id"], "2330")
            await db_service.add_to_watchlist_for_user(u["id"], "2330")  # 重複加入不報錯
        for u in ids:
            assert [i["ticker"] for i in await db_service.get_watchlist_for_user(u["id"])] == ["2330"]
    finally:
        await pool.execute("DELETE FROM app_users WHERE firebase_uid LIKE $1", f"t-{tag}-%")
        await pool.close()
