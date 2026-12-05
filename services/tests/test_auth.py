"""Access service: login for people and programs, tokens, logout, first users."""
from datetime import datetime, timedelta, timezone

import jwt

from common import storage

from .conftest import KEY, PASSWORD, login


def test_probes(services):
    c = services.auth.test_client()
    assert c.get("/health").get_json() == {"status": "ok"}
    assert c.get("/ready").get_json() == {"status": "ready"}


def test_login_sends_each_role_to_its_panel(services):
    c = services.auth.test_client()
    r = c.post("/login", data={"username": "neuro1", "password": PASSWORD})
    assert r.status_code == 302 and r.headers["Location"] == services.panels.config["PANELS_URL"] + "/neurologist"
    assert c.get("/login").headers["Location"].endswith("/neurologist")      # already logged in


def test_wrong_password(services):
    c = services.auth.test_client()
    assert c.post("/login", data={"username": "neuro1", "password": "wrong"}).status_code == 401
    assert c.post("/login", data={"username": "nobody", "password": "wrong"}).status_code == 401
    assert c.post("/api/login", json={"username": "neuro1", "password": "wrong"}).status_code == 401
    assert c.post("/api/login", json={"username": 5}).status_code == 422
    with services.auth.app_context():
        actions = [a["action"] for a in storage.list_audit(storage.get_db())]
    assert actions.count("login_failed") == 3                                   # every failed login is logged


def test_api_login_gives_a_bearer_token(services):
    body = services.auth.test_client().post("/api/login", json={"username": "neuro1", "password": PASSWORD}).get_json()
    assert body["token_type"] == "Bearer" and body["role"] == "neurologist" and body["expires_in"] == 3600
    claims = jwt.decode(body["access_token"], KEY, algorithms=["HS256"])
    assert claims["role"] == "neurologist" and claims["username"] == "neuro1"


def test_passwords_are_stored_hashed(services):
    with services.auth.app_context():
        row = storage.get_user_by_username(storage.get_db(), "neuro1")
    assert PASSWORD not in row["password_hash"] and row["password_hash"].startswith("scrypt:")


def test_cookie_is_httponly_and_strict(services):
    cookie = services.auth.test_client().post("/login", data={"username": "neuro1", "password": PASSWORD}).headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie


def test_forged_and_expired_tokens_are_rejected(services):
    claims = {"sub": "1", "username": "admin1", "role": "admin", "code": None}
    forged = jwt.encode({**claims, "exp": datetime.now(timezone.utc) + timedelta(hours=1)}, "another-key-another-key-another-key", algorithm="HS256")
    expired = jwt.encode({**claims, "exp": datetime.now(timezone.utc) - timedelta(seconds=5)}, KEY, algorithm="HS256")
    unsigned = jwt.encode({**claims, "exp": datetime.now(timezone.utc) + timedelta(hours=1)}, None, algorithm="none")
    panels = services.panels.test_client()
    for token in (forged, expired, unsigned, "garbage"):
        assert panels.get("/api/metrics", headers={"Authorization": "Bearer " + token}).status_code == 401


def test_logout(services):
    a = services.auth.test_client()
    a.post("/login", data={"username": "neuro1", "password": PASSWORD})
    r = a.post("/logout")
    assert r.status_code == 302 and r.headers["Location"] == "/login"
    assert a.get_cookie("access_token") is None                                # the token is gone from the browser


def test_create_user_command(services):
    runner = services.auth.test_cli_runner()
    r = runner.invoke(args=["create-user", "admin", "admin2", "--password", "long-enough"])
    assert "created admin 'admin2'" in r.output
    assert "already exists" in runner.invoke(args=["create-user", "admin", "admin2", "--password", "long-enough"]).output
    assert "at least 8" in runner.invoke(args=["create-user", "admin", "admin3", "--password", "short"]).output
    assert login(services, "admin2", "long-enough").get("/admin").status_code == 200


def test_security_headers(services):
    h = services.auth.test_client().get("/login").headers
    assert h["X-Content-Type-Options"] == "nosniff" and h["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in h["Content-Security-Policy"] and h["Cache-Control"] == "no-store"
