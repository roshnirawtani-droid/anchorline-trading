from datetime import datetime

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(db, monkeypatch):
    from app import config

    monkeypatch.setattr(config.settings, "cron_secret", "s3cret")
    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


def test_tick_requires_secret(client):
    assert client.get("/api/cron/tick?phase=news").status_code == 401
    assert client.get("/api/cron/tick?phase=news", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/cron/tick?phase=bogus", headers={"Authorization": "Bearer s3cret"}).status_code == 400


def test_mail_phase_sends_report_once_in_window(db, monkeypatch):
    from app import scheduler, tick

    calls = []
    monkeypatch.setattr(scheduler, "job_check_inbox", lambda: None)
    monkeypatch.setattr(scheduler, "job_daily_costs", lambda: None)
    monkeypatch.setattr(scheduler, "job_daily_report", lambda: calls.append(1))
    monkeypatch.setattr(tick, "report_sent_today", lambda now: False)
    in_window = datetime(2026, 12, 16, 13, 45)  # 08:45 ET
    out_window = datetime(2026, 12, 16, 18, 0)
    tick.run_tick("mail", in_window)
    tick.run_tick("mail", out_window)
    assert calls == [1]
