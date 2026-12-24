"""Alert tools against a real temporary SQLite database."""

import json

import pytest

import core.background_service as service
from core.database import Database
from tools.alert_tools import check_alerts, create_price_alert, mark_alerts_read


@pytest.fixture
async def database(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "alerts.db"))
    monkeypatch.setattr(service, "db", db)
    yield db
    await service.monitor.stop()
    await db.close()


async def test_alert_is_stored_listed_and_marked_read(database):
    assert json.loads(await create_price_alert("BTC", 100_000.0, "ABOVE"))["status"] == "success"

    unread = json.loads(await check_alerts(unread_only=True))
    assert unread["count"] == 1
    assert unread["alerts"][0]["symbol"] == "BTC"

    await mark_alerts_read()
    assert json.loads(await check_alerts(unread_only=True))["count"] == 0
    assert json.loads(await check_alerts(unread_only=False))["count"] == 1


async def test_alerts_survive_a_restart(database):
    await create_price_alert("ETH", 2_000.0, "BELOW")
    await database.close()

    reopened = Database(database.db_path)
    try:
        assert "ETH" in (await reopened.get_alerts())[0]["message"]
    finally:
        await reopened.close()
