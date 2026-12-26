"""#12：後端驗證 Firebase ID token、以 firebase_uid 對應內部使用者。"""
import os
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from firebase_admin import auth as firebase_auth

from app.services import auth_service


def _bearer(token: str = "tok") -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


@pytest.fixture
def project_id(monkeypatch):
    monkeypatch.setattr(auth_service.settings, "firebase_project_id", "demo-project")


# ── verify_firebase_token ──────────────────────────────────────────────────

async def test_verify_returns_claims(project_id):
    claims = {"uid": "u1", "email": "a@example.com", "email_verified": True}
    with patch.object(auth_service.firebase_auth, "verify_id_token", return_value=claims) as m:
        assert await auth_service.verify_firebase_token("tok") == claims
    assert m.call_args.kwargs["app"].project_id == "demo-project"


@pytest.mark.parametrize("error", [
    firebase_auth.InvalidIdTokenError("bad signature"),
    firebase_auth.ExpiredIdTokenError("expired", cause=None),
    ValueError("empty token"),
])
async def test_verify_rejects_invalid_or_expired(project_id, error):
    with patch.object(auth_service.firebase_auth, "verify_id_token", side_effect=error):
        with pytest.raises(auth_service.InvalidFirebaseTokenError):
            await auth_service.verify_firebase_token("tok")


async def test_verify_requires_project_id(monkeypatch):
    monkeypatch.setattr(auth_service.settings, "firebase_project_id", "")
    with pytest.raises(auth_service.FirebaseNotConfiguredError):
        await auth_service.verify_firebase_token("tok")


async def test_real_verifier_rejects_garbage_without_service_account(project_id):
    """不 mock：確認沒有 service account 也能跑到驗證（而不是 DefaultCredentialsError）。"""
    with pytest.raises(auth_service.InvalidFirebaseTokenError):
        await auth_service.verify_firebase_token("not-a-jwt")


# ── get_current_user ───────────────────────────────────────────────────────

async def test_current_user_without_token_is_401():
    from app.routers.auth import get_current_user
    with pytest.raises(HTTPException) as e:
        await get_current_user(None)
    assert e.value.status_code == 401


async def test_current_user_with_invalid_token_is_401():
    from app.routers.auth import get_current_user
    with patch.object(auth_service, "verify_firebase_token",
                      AsyncMock(side_effect=auth_service.InvalidFirebaseTokenError("x"))):
        with pytest.raises(HTTPException) as e:
            await get_current_user(_bearer())
    assert e.value.status_code == 401


async def test_current_user_when_not_configured_is_503():
    from app.routers.auth import get_current_user
    with patch.object(auth_service, "verify_firebase_token",
                      AsyncMock(side_effect=auth_service.FirebaseNotConfiguredError("x"))):
        with pytest.raises(HTTPException) as e:
            await get_current_user(_bearer())
    assert e.value.status_code == 503


async def test_current_user_maps_uid_to_internal_user():
    from app.routers import auth
    claims = {"uid": "u1", "email": "a@example.com", "email_verified": True}
    user = {"id": 7, "email": "a@example.com", "firebase_uid": "u1"}
    with patch.object(auth_service, "verify_firebase_token", AsyncMock(return_value=claims)), \
         patch.object(auth, "get_or_create_user_by_firebase_uid", AsyncMock(return_value=user)) as m:
        assert await auth.get_current_user(_bearer()) == user
    m.assert_awaited_once_with("u1", "a@example.com", True)


async def test_current_user_email_conflict_is_409():
    from app.routers import auth
    claims = {"uid": "u1", "email": "a@example.com"}
    with patch.object(auth_service, "verify_firebase_token", AsyncMock(return_value=claims)), \
         patch.object(auth, "get_or_create_user_by_firebase_uid",
                      AsyncMock(side_effect=auth.EmailConflictError("a@example.com"))):
        with pytest.raises(HTTPException) as e:
            await auth.get_current_user(_bearer())
    assert e.value.status_code == 409


async def test_legacy_login_rejects_firebase_user_without_password():
    from app.routers import auth
    firebase_user = {"id": 7, "username": None, "email": "a@example.com", "password_hash": None}
    with patch.object(auth, "get_user_by_username", AsyncMock(return_value=firebase_user)):
        with pytest.raises(HTTPException) as e:
            await auth.login(auth.LoginRequest(username="x", password="y"))
    assert e.value.status_code == 401


# ── get_or_create_user_by_firebase_uid（需要真的 PostgreSQL）──────────────
# 設定 TEST_DATABASE_DSN（例如 postgresql://postgres:pw@localhost:5432/test）才會執行，
# 會在 app_users 建立測試資料並於結束時刪除。

needs_db = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_DSN"), reason="未設定 TEST_DATABASE_DSN")


@pytest.fixture
async def db(monkeypatch):
    import asyncpg
    from app.services import db_service
    pool = await asyncpg.create_pool(os.environ["TEST_DATABASE_DSN"], min_size=1, max_size=4)
    monkeypatch.setattr(db_service, "_pool", pool)
    await db_service.create_users_table()
    created: list[str] = []
    yield db_service, pool, created
    await pool.execute(
        "DELETE FROM app_users WHERE firebase_uid = ANY($1::text[]) OR email = ANY($2::text[])",
        created, [f"{u}@example.com" for u in created],
    )
    await pool.close()


@needs_db
async def test_same_uid_creates_one_user(db):
    import asyncio
    db_service, pool, created = db
    uid = f"test-{uuid.uuid4().hex[:12]}"
    created.append(uid)
    results = await asyncio.gather(*[
        db_service.get_or_create_user_by_firebase_uid(uid, f"{uid}@example.com", True)
        for _ in range(5)
    ])
    assert len({r["id"] for r in results}) == 1
    assert await pool.fetchval("SELECT count(*) FROM app_users WHERE firebase_uid=$1", uid) == 1


@needs_db
async def test_links_legacy_account_only_when_email_verified(db):
    db_service, pool, created = db
    uid = f"test-{uuid.uuid4().hex[:12]}"
    created.append(uid)
    email = f"{uid}@example.com"
    legacy_id = await pool.fetchval(
        "INSERT INTO app_users (username, email, password_hash) VALUES ($1, $2, 'h') RETURNING id",
        uid, email,
    )
    with pytest.raises(db_service.EmailConflictError):
        await db_service.get_or_create_user_by_firebase_uid(uid, email, email_verified=False)
    linked = await db_service.get_or_create_user_by_firebase_uid(uid, email, email_verified=True)
    assert linked["id"] == legacy_id
