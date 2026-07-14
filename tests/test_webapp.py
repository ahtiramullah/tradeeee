"""Phase D tests: auth + routing + API guards (hermetic — no network, tmp DB)."""
from __future__ import annotations

import copy

import pytest
from fastapi.testclient import TestClient

from quant_engine.webapp.auth import AuthError, UserStore


@pytest.fixture
def web_config(config, tmp_path):
    cfg = copy.deepcopy(config)
    cfg["data"] = dict(cfg["data"])
    cfg["data"]["db_path"] = str(tmp_path / "web.sqlite")
    cfg["observability"] = dict(cfg["observability"])
    cfg["observability"]["log_file"] = str(tmp_path / "engine.jsonl")
    return cfg


@pytest.fixture
def client(web_config, monkeypatch):
    # No network from tests: unknown symbols stay unknown.
    monkeypatch.setattr("quant_engine.research.resolve_symbol_chain", lambda *a, **k: None)
    from quant_engine.webapp.app import create_app
    return TestClient(create_app(web_config), follow_redirects=False)


# -- UserStore units ---------------------------------------------------------
def test_user_create_and_verify(web_config):
    us = UserStore(web_config["data"]["db_path"])
    us.create_user("A@Example.com", "hunter22222")
    assert us.verify_user("a@example.com", "hunter22222")  # email normalized
    assert us.verify_user("a@example.com", "wrongpass") is None
    assert us.verify_user("nobody@example.com", "hunter22222") is None


def test_user_duplicate_rejected(web_config):
    us = UserStore(web_config["data"]["db_path"])
    us.create_user("dup@example.com", "password123")
    with pytest.raises(AuthError, match="already exists"):
        us.create_user("dup@example.com", "password456")


def test_user_short_password_rejected(web_config):
    us = UserStore(web_config["data"]["db_path"])
    with pytest.raises(AuthError, match="8 characters"):
        us.create_user("x@example.com", "short")


# -- routing / auth flow ------------------------------------------------------
def test_root_redirects_to_login(client):
    r = client.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_protected_pages_redirect_without_session(client):
    for path in ("/app", "/research"):
        r = client.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/login", path


def test_api_requires_session(client):
    for path in ("/api/chart?symbol=BTC", "/api/coin?base=BTC",
                 "/api/dashboard-news?symbol=BTC", "/api/research?symbol=BTC"):
        assert client.get(path).status_code == 401, path


def test_signup_login_logout_flow(client):
    # signup logs you in
    r = client.post("/signup", data={"email": "u@example.com", "password": "password123"})
    assert r.status_code == 303 and r.headers["location"] == "/app"
    # protected page now renders (unknown symbol -> clean error inside the page)
    r = client.get("/app")
    assert r.status_code == 200
    assert "not a tradable" in r.text
    # research shell renders
    assert client.get("/research").status_code == 200
    # logout kills the session
    r = client.post("/logout")
    assert r.status_code == 303
    r = client.get("/app")
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_login_wrong_password_shows_error(client):
    client.post("/signup", data={"email": "w@example.com", "password": "password123"})
    client.post("/logout")
    r = client.post("/login", data={"email": "w@example.com", "password": "nope-nope"})
    assert r.status_code == 200 and "Incorrect email or password" in r.text


def test_duplicate_signup_shows_error(client):
    client.post("/signup", data={"email": "d@example.com", "password": "password123"})
    r = client.post("/signup", data={"email": "d@example.com", "password": "password123"})
    assert r.status_code == 200 and "already exists" in r.text


def test_unknown_symbol_api_404(client):
    client.post("/signup", data={"email": "s@example.com", "password": "password123"})
    r = client.get("/api/chart?symbol=XYZNOTACOIN")
    assert r.status_code == 404
    assert "not a tradable" in r.json()["error"]


def test_ops_and_health_open(client):
    assert client.get("/ops").status_code == 200
    r = client.get("/api/health")
    assert r.status_code == 200
    assert "components" in r.json()


def test_advisor_redirects_to_research(client):
    r = client.get("/advisor")
    assert r.status_code == 301 and r.headers["location"] == "/research"
