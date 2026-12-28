"""手動觸發 ETL 必須登入；未登入或 token 無效時不能把工作排進佇列。"""
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI

from app.routers import auth, etl
from app.services import auth_service

SYNC_ROUTES = [
    ("/api/etl/sync", "stock"),
    ("/api/etl/sync/financial", "financial"),
    ("/api/etl/sync/chips", "chips"),
]


@pytest.fixture
async def client():
    """只掛 etl router，Firebase 驗證、資料庫與事件佇列都換成假的。"""

    async def fake_verify(token):
        if token != "good":
            raise auth_service.InvalidFirebaseTokenError("bad token")
        return {"uid": "uid-1", "email": "alice@example.com", "email_verified": True}

    app = FastAPI()
    app.include_router(etl.router)
    user = {"id": 1, "email": "alice@example.com", "firebase_uid": "uid-1"}
    with patch.object(auth_service, "verify_firebase_token", fake_verify), \
         patch.object(auth, "get_or_create_user_by_firebase_uid", AsyncMock(return_value=user)), \
         patch.object(etl, "is_job_running", AsyncMock(return_value=False)), \
         patch.object(etl, "get_last_etl_run", AsyncMock(return_value=None)), \
         patch.object(etl, "publish_event", AsyncMock(return_value="1-0")) as publish:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c, publish


@pytest.mark.parametrize("path,_job", SYNC_ROUTES)
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer forged"}])
async def test_sync_without_valid_login_is_401_and_not_queued(client, path, _job, headers):
    c, publish = client
    r = await c.post(path, headers=headers)
    assert r.status_code == 401
    publish.assert_not_called()


@pytest.mark.parametrize("path,job", SYNC_ROUTES)
async def test_sync_with_login_is_queued(client, path, job):
    c, publish = client
    r = await c.post(path, headers={"Authorization": "Bearer good"})
    assert r.status_code == 200
    publish.assert_awaited_once()
    assert publish.call_args.args[2] == {"job": job, "manual": True}


async def test_status_stays_public(client):
    c, _ = client
    assert (await c.get("/api/etl/status/chips")).status_code == 200


async def test_scheduler_task_uses_its_own_token_not_login(client, monkeypatch):
    """/tasks/* 給外部排程用，靠 X-Scheduler-Token 驗證，不受登入檢查影響。"""
    monkeypatch.setenv("SCHEDULER_SECRET", "s3cret")
    c, publish = client
    assert (await c.post("/api/etl/tasks/stock")).status_code == 403
    publish.assert_not_called()
    r = await c.post("/api/etl/tasks/stock", headers={"X-Scheduler-Token": "s3cret"})
    assert r.status_code == 200
    publish.assert_awaited_once()
