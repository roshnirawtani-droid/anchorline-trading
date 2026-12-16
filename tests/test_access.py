"""Family data isolation and role checks, enforced by the server."""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(db):
    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


def login(c, user, pw):
    r = c.post("/login", data={"username": user, "password": pw}, follow_redirects=False)
    assert r.status_code == 303, r.text


def test_requires_login(client):
    assert client.get("/api/overview").status_code == 401
    assert client.get("/dashboard/karthik", follow_redirects=False).headers["location"] == "/login"


def test_wrong_password(client):
    assert client.post("/login", data={"username": "karthik", "password": "nope"}).status_code == 401


def test_family_sees_only_own_family(client):
    login(client, "family03", "f-pass")
    me = client.get("/api/family/me").json()
    assert me["family"]["id"] == 3
    assert client.get("/api/family/3").status_code == 200
    assert client.get("/api/family/4").status_code == 403
    assert client.get("/dashboard/family?family_id=4").status_code == 403
    assert client.get("/dashboard/family").status_code == 200
    assert client.get("/dashboard/karthik").status_code == 403
    assert client.get("/api/trades").status_code == 403
    assert client.get("/api/overview").status_code == 403


def test_anand_summary_only(client):
    login(client, "anand", "a-pass")
    assert client.get("/dashboard/anand").status_code == 200
    assert client.get("/api/overview").status_code == 200
    assert client.get("/dashboard/karthik").status_code == 403
    assert client.get("/api/family/1").status_code == 403


def test_karthik_full_access(client):
    login(client, "karthik", "k-pass")
    assert client.get("/dashboard/karthik").status_code == 200
    assert client.get("/dashboard/family?family_id=7").status_code == 200
    assert client.get("/api/trades").status_code == 200


@pytest.fixture()
def open_client(db, monkeypatch):
    from app import config
    from app.main import create_app

    monkeypatch.setattr(config.settings, "open_access", True)
    with TestClient(create_app()) as c:
        yield c


def test_open_access_off_by_default(client):
    assert client.post("/login/open", data={"username": "karthik"}).status_code == 404


def test_open_access_name_opens_the_right_view(open_client):
    page = open_client.get("/login").text
    assert "Enter your name" in page and "Family 14" in page
    r = open_client.post("/login/open", data={"username": "Mr Anand"}, follow_redirects=False)
    assert r.status_code == 303
    assert open_client.get("/", follow_redirects=False).headers["location"] == "/dashboard/anand"
    assert open_client.get("/dashboard/karthik").status_code == 403


def test_open_access_family_still_isolated(open_client):
    assert open_client.post("/login/open", data={"username": "FAMILY03"}, follow_redirects=False).status_code == 303
    assert open_client.get("/api/family/me").json()["family"]["id"] == 3
    assert open_client.get("/api/family/4").status_code == 403
    assert open_client.get("/api/overview").status_code == 403


def test_open_access_unknown_name_and_no_job_runs(open_client):
    assert open_client.post("/login/open", data={"username": "someone"}).status_code == 404
    open_client.post("/login/open", data={"username": "karthik"})
    assert open_client.get("/dashboard/karthik").status_code == 200
    assert open_client.post("/api/jobs/snapshot/run").status_code == 403


def test_open_access_family_number_forms(open_client):
    for name, fid in [("family 1", 1), ("Family1", 1), ("family 01", 1), ("Family 14", 14)]:
        open_client.cookies.clear()
        assert open_client.post("/login/open", data={"username": name}, follow_redirects=False).status_code == 303, name
        assert open_client.get("/api/family/me").json()["family"]["id"] == fid
    assert open_client.post("/login/open", data={"username": "family 15"}).status_code == 404


def test_unauthorised_mail_content_is_not_kept():
    from app.db import SessionLocal
    from app.services.instructions import process_message
    db = SessionLocal()
    try:
        log = process_message(db, {"message_id": "<private-1@x>", "from_addr": "friend@example.com",
                                   "subject": "Your security code: 123456", "body": "secret", "auth_results": []})
        assert log.status == "ignored"
        assert "123456" not in log.subject and log.body == ""
    finally:
        db.rollback()
        db.close()


def _ctx(conf, **kw):
    from datetime import datetime, timedelta
    from app.risk import RiskContext
    from app.rules import RULE_SPECS
    now = datetime(2026, 12, 17, 16, 0)
    base = dict(rules={k: v.default for k, v in RULE_SPECS.items()}, now=now, ticker="ABC", confidence=conf,
                source_trust=0.5, sector="technology", has_evidence=True, news_published_at=now - timedelta(hours=1),
                price=50.0, move_pct=1.0, asset_tradable=True, market_open=True, equity=100000, cash=90000,
                last_equity=100000, deadline_if_opened=now + timedelta(days=2))
    base.update(kw)
    return RiskContext(**base)


def test_confidence_tiers():
    from app.risk import evaluate_buy
    assert evaluate_buy(_ctx(0.8, move_pct=-2.0)).approved            # high: no extra verification
    assert evaluate_buy(_ctx(0.65)).approved                          # medium + verified
    d = evaluate_buy(_ctx(0.65, move_pct=-1.0))                       # medium, market contradicts
    assert not d.approved and d.retryable and "market does not confirm" in d.reasons
    assert not evaluate_buy(_ctx(0.5)).approved                       # low: no trade


def test_source_priors_by_kind():
    from app.services.learning import prior_for
    assert prior_for("sec/8-k")[0] > prior_for("alpaca/reuters")[0] > prior_for("alpaca/benzinga")[0] > prior_for("alpaca/someblog")[0]
    assert prior_for("alpaca/business wire")[0] == prior_for("alpaca/bloomberg")[0]


def test_learning_judges_the_signal_against_the_market():
    from datetime import datetime
    from app.services.learning import market_return_pct, compute_trust

    class Bench:
        def bars(self, symbol, start, limit=1):
            return [{"c": 100.0 if start.hour == 15 else 108.0}]

    t0, t1 = datetime(2026, 12, 16, 15, 0), datetime(2026, 12, 17, 16, 0)
    assert round(market_return_pct(Bench(), t0, t1), 2) == 8.0
    # a +5% trade while the market rose 8% was not a useful signal: trust goes down, not up
    assert compute_trust(0, 1, 5.0 - 8.0, prior=0.6) < 0.6
    # one result moves trust only a little (smoothed over several trades)
    assert compute_trust(1, 1, 3.0, prior=0.5) - 0.5 < 0.15
