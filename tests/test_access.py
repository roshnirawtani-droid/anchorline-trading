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
