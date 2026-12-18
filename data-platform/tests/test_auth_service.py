import base64
from unittest.mock import AsyncMock, MagicMock, patch
import time

import pytest
from jose import jwt

from app.routers import auth as auth_router
from app.services import auth_service


def _token_response(token: str, status: int = 200):
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = {"access_token": token}
    return resp


def _fake_gateway_token(ttl: int = 1800) -> str:
    return jwt.encode({"exp": int(time.time()) + ttl}, "unused", algorithm="HS256")


@pytest.fixture(autouse=True)
def _reset_token_cache():
    auth_service._dgr_token_cache.update({"token": None, "exp": 0.0})
    yield
    auth_service._dgr_token_cache.update({"token": None, "exp": 0.0})


async def test_digirunner_token_sends_base64_password():
    token = _fake_gateway_token()
    with patch("app.services.auth_service.httpx.AsyncClient") as client_cls:
        post = AsyncMock(return_value=_token_response(token))
        client_cls.return_value.__aenter__.return_value.post = post
        result = await auth_service.get_digirunner_token()

    assert result == token
    files = post.call_args.kwargs["files"]
    assert files["grant_type"][1] == "password"
    # DigiRunner 只接受 base64 密碼；明文會被拒絕（已於本機 DigiRunner 驗證）
    assert files["password"][1] == base64.b64encode(b"test-only-password").decode()


async def test_digirunner_token_is_cached_until_near_expiry():
    token = _fake_gateway_token()
    with patch("app.services.auth_service.httpx.AsyncClient") as client_cls:
        post = AsyncMock(return_value=_token_response(token))
        client_cls.return_value.__aenter__.return_value.post = post
        await auth_service.get_digirunner_token()
        await auth_service.get_digirunner_token()

    assert post.await_count == 1


async def test_digirunner_token_returns_none_on_bad_credentials():
    with patch("app.services.auth_service.httpx.AsyncClient") as client_cls:
        post = AsyncMock(return_value=_token_response("", status=401))
        client_cls.return_value.__aenter__.return_value.post = post
        assert await auth_service.get_digirunner_token() is None


async def test_login_response_never_contains_gateway_token():
    password_hash = auth_service.hash_password("pw123456")
    user = {"id": 1, "username": "alice", "email": "a@example.com", "password_hash": password_hash}

    with (
        patch.object(auth_router, "get_user_by_username", AsyncMock(return_value=user)),
        patch.object(auth_service, "get_digirunner_token", AsyncMock(side_effect=AssertionError("不應在登入時取得 gateway token"))),
    ):
        body = auth_router.LoginRequest(username="alice", password="pw123456")
        result = await auth_router.login(body)

    assert "dgr_token" not in result.model_dump()
    assert result.access_token
