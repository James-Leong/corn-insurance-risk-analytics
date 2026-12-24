"""Exercise the public employee login boundary with per-test database accounts."""

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app
from app.platform import portal_v3 as portal
from app.platform import store


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(portal, "_attempts", {})
    with TestClient(app, base_url="http://testserver/api/v3/") as client:
        yield client


def bearer(token):
    return {"Authorization": "Bearer " + token}


def test_reject_malformed_login_without_echo(client, account_password):
    body = {"username": "example", "password": account_password}
    for fields in (
        {},
        {"username": "example"},
        {"password": account_password},
        {**body, "employee_id": "EMP-001"},
        {**body, account_password: True},
        {**body, "username": ["example"]},
        {**body, "password": [account_password]},
        {**body, "password": account_password * 10},
        [body],
        account_password,
    ):
        response = client.post("session", json=fields)
        assert response.status_code == 422
        assert account_password not in response.text
        assert response.headers["cache-control"] == "no-store"
    for raw in (json.dumps(body)[:-1], json.dumps(body)[:-1] + ',"username":"again"}'):
        response = client.post("session", content=raw, headers={"Content-Type": "application/json"})
        assert response.status_code == 422
        assert account_password not in response.text
    assert client.get("session/portal").json() == {"available": False}
    assert (
        client.post("session/portal", json={}, headers={"X-Employee": "EMP-001"}).status_code == 401
    )


def test_credentials_roles_and_live_bindings(client, platform_accounts):
    password = platform_accounts

    def login(name, secret=password):
        response = client.post("session", json={"username": "fixture-" + name, "password": secret})
        assert password not in response.text
        return response

    wrong = login("operator", password + " ")
    assert wrong.status_code == 401
    assert login("missing").json() == wrong.json()
    assert login("customer").status_code == 403
    operator = login("operator").json()
    reviewer = login("reviewer").json()
    assert operator["user"]["id"] == "EMP-001"
    assert reviewer["user"]["id"] == "EMP-002"
    assert reviewer["user"]["display_name"] == "临时验证-reviewer"
    assert reviewer["user"]["actions"] == ["read", "research"]
    first = bearer(operator["token"])
    second = bearer(reviewer["token"])
    assert client.get("bases", headers=second).status_code == 403
    assert client.get("session", headers=second).status_code == 200
    assert client.get("bases", headers=first).status_code == 200
    with store.transaction() as conn:
        assert conn.execute("SELECT COUNT(*) FROM platform_sessions").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM v3_sessions").fetchone()[0] == 2
        conn.execute("UPDATE platform_users SET role='operator' WHERE id='USR-REVIEWER'")
    assert login("reviewer").status_code == 403
    assert client.get("session", headers=second).status_code == 401
    assert client.get("session", headers=first).status_code == 200
    with store.transaction() as conn:
        conn.execute("UPDATE platform_users SET id='USR-OTHER' WHERE id='USR-OPERATOR'")
    assert login("operator").status_code == 403
    assert client.get("session", headers=first).status_code == 401


@pytest.mark.parametrize("enabled, actions", [(0, ["read"]), (1, ["sales"])])
def test_loss_of_base_access_revokes_token(client, employee_credentials, enabled, actions):
    credentials = employee_credentials()
    headers = bearer(client.post("session", json=credentials).json()["token"])

    def set_access(enabled, actions):
        with store.transaction() as conn:
            conn.execute(
                "UPDATE v8_employees SET enabled=?, actions=? WHERE employee_id='EMP-001'",
                (enabled, json.dumps(actions)),
            )

    set_access(enabled, actions)
    assert client.get("bases", headers=headers).status_code == 401
    assert client.post("session", json=credentials).status_code == 403
    set_access(1, ["read", "sales"])
    assert client.get("session", headers=headers).status_code == 401
    assert client.post("session", json=credentials).status_code == 200


def test_old_anonymous_and_other_authentication_modes_rejected(
    client, employee_credentials, monkeypatch
):
    old = secrets.token_urlsafe(32)
    expiry = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO v3_sessions VALUES (?,?,?)",
            (hashlib.sha256(old.encode()).hexdigest(), "EMP-001", expiry),
        )
    assert client.get("session", headers=bearer(old)).status_code == 401
    local = client.post("session", json=employee_credentials()).json()
    monkeypatch.setattr(get_settings(), "app_env", "production")
    assert client.post("session", json=employee_credentials()).status_code == 401
    assert client.post("session/portal", json={}).status_code == 401
    handle = portal.verified_employee.set("EMP-001")
    try:
        assert client.get("session/portal").json() == {"available": True}
        assert client.get("session", headers=bearer(local["token"])).status_code == 401
        trusted = client.post("session/portal", json={}).json()
        assert trusted["user"]["id"] == "EMP-001"
        assert client.get("session", headers=bearer(trusted["token"])).status_code == 200
    finally:
        portal.verified_employee.reset(handle)
    assert client.get("session", headers=bearer(trusted["token"])).status_code == 401


def test_login_limit_is_per_account_behind_proxy(client, employee_credentials, monkeypatch):
    monkeypatch.setattr(portal, "monotonic", lambda: 100)
    first = employee_credentials()
    bad = {**first, "password": secrets.token_urlsafe(24)}
    for _ in range(10):
        assert client.post("session", json=bad).status_code == 401
    alias = {**first, "username": " " + first["username"].upper() + " "}
    assert client.post("session", json=alias).status_code == 429
    assert client.post("session", json=employee_credentials("EMP-002")).status_code == 200
    monkeypatch.setattr(portal, "monotonic", lambda: 161)
    assert client.post("session", json=first).status_code == 200
