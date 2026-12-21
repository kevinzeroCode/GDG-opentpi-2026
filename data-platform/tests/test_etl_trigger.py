"""API 只發布 etl.requested 事件，不直接執行 ETL（issue #10 / #11）。"""

from unittest.mock import AsyncMock, patch


async def test_sync_publishes_event_and_does_not_run_etl():
    from app.routers import etl

    with (
        patch("app.routers.etl.is_job_running", new_callable=AsyncMock, return_value=False),
        patch("app.routers.etl.publish_event", new_callable=AsyncMock, return_value="1-0") as publish,
        patch("app.services.etl_service.run_etl", new_callable=AsyncMock) as run_etl,
    ):
        result = await etl.trigger_sync()

    run_etl.assert_not_called()
    publish.assert_awaited_once()
    args, kwargs = publish.call_args
    assert args[0] == "etl.requested"          # stream
    assert args[1] == "etl.requested"          # event_type
    assert args[2] == {"job": "stock", "manual": True}
    assert kwargs["idempotency_key"].startswith("etl.requested:stock:")
    assert "已排入佇列" in result["message"]
    assert result["check_status"] == "/api/etl/status"


async def test_sync_idempotency_key_is_unique_per_request():
    from app.routers import etl

    with (
        patch("app.routers.etl.is_job_running", new_callable=AsyncMock, return_value=False),
        patch("app.routers.etl.publish_event", new_callable=AsyncMock, return_value="1-0") as publish,
    ):
        await etl.trigger_sync()
        await etl.trigger_sync()

    keys = [c.kwargs["idempotency_key"] for c in publish.call_args_list]
    assert len(keys) == 2 and keys[0] != keys[1]


async def test_sync_returns_running_message_without_publishing():
    from app.routers import etl

    with (
        patch("app.routers.etl.is_job_running", new_callable=AsyncMock, return_value=True),
        patch("app.routers.etl._latest_run", new_callable=AsyncMock, return_value={"status": "running"}),
        patch("app.routers.etl.publish_event", new_callable=AsyncMock) as publish,
    ):
        result = await etl.trigger_sync()

    publish.assert_not_called()
    assert result["message"] == "ETL 已在執行中，請稍後再試"
    assert result["status"] == {"status": "running"}


async def test_financial_and_chips_sync_publish_their_jobs():
    from app.routers import etl

    with (
        patch("app.routers.etl.is_job_running", new_callable=AsyncMock, return_value=False),
        patch("app.routers.etl.publish_event", new_callable=AsyncMock, return_value="1-0") as publish,
    ):
        await etl.trigger_financial_sync()
        await etl.trigger_chips_sync()

    jobs = [c.args[2]["job"] for c in publish.call_args_list]
    assert jobs == ["financial", "chips"]


async def test_status_reads_from_db_not_memory():
    from app.routers import etl

    db_row = {"status": "success", "job": "stock", "total_rows": 12}
    with patch("app.services.etl_service.get_last_etl_run", new_callable=AsyncMock, return_value=db_row) as get_run:
        result = await etl.get_status()

    get_run.assert_awaited_once_with("stock")
    assert result == db_row


async def test_status_returns_none_when_no_rows():
    from app.routers import etl

    with patch("app.routers.etl.get_last_etl_run", new_callable=AsyncMock, return_value=None):
        result = await etl.get_financial_etl_status()

    assert result == {"status": "none"}


async def test_cloud_trigger_rejects_bad_token():
    import pytest
    from fastapi import HTTPException
    from app.routers import etl

    with patch.dict("os.environ", {"SCHEDULER_SECRET": "s3cret"}):
        with pytest.raises(HTTPException) as exc:
            await etl.cloud_trigger_stock(x_scheduler_token="wrong")

    assert exc.value.status_code == 403
