"""V8 employee boundary, live authorization and independent carrier inputs."""

import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.core.config import get_settings
from app.platform import catalog_v8 as catalog
from app.platform import portal_v3 as portal
from app.platform import store

PROJECT = "PRJ-001"


def denied(status, fn, *args, **kwargs):
    with pytest.raises(HTTPException) as exc:
        fn(*args, **kwargs)
    assert exc.value.status_code == status


def test_session_is_employee_bound_and_grants_are_live(employee_credentials):
    session = portal.issue(**employee_credentials())
    auth = "Bearer " + session["token"]
    assert set(session) == {"token", "user", "expires_at"}
    assert session["user"]["id"] == "EMP-001"
    with store.transaction() as db:
        db.execute("UPDATE v8_portal SET employee_id='EMP-002'")
        db.execute(
            "UPDATE v8_employees SET actions=? WHERE employee_id='EMP-001'",
            (json.dumps(["read", "research"]),),
        )
    assert portal.issue(**employee_credentials())["user"]["id"] == "EMP-001"
    assert portal.issue(**employee_credentials("EMP-002"))["user"]["id"] == "EMP-002"
    live = portal.session_info(auth)
    user = portal.require_employee(PROJECT, live)
    assert portal.require_research(user)["id"] == "EMP-001"
    denied(403, portal.require_employee, "PRJ-002", live)
    denied(403, portal.require_sales, user)
    denied(403, portal.require_publish, user)
    denied(403, portal.require_handoff, user)
    with store.transaction() as db:
        db.execute("UPDATE v8_employees SET enabled=0 WHERE employee_id='EMP-001'")
    denied(401, portal.session_info, auth)


def test_invalid_grant_object_cannot_grant_sales(employee_credentials):
    with store.transaction() as db:
        db.execute("UPDATE v8_employees SET actions=?", ('{"read":true,"sales":true}',))
    denied(403, portal.issue, **employee_credentials())


def test_expiry_and_logout(employee_credentials):
    auth = "Bearer " + portal.issue(**employee_credentials())["token"]
    portal.revoke(auth)
    denied(401, portal.session_info, auth)
    auth = "Bearer " + portal.issue(**employee_credentials())["token"]
    with store.transaction() as db:
        db.execute("UPDATE v3_sessions SET expires_at='2000-01-01T00:00:00+00:00'")
    denied(401, portal.session_info, auth)


def test_no_local_login_without_explicit_configuration(monkeypatch):
    monkeypatch.setattr(portal, "get_settings", lambda: get_settings().model_construct())
    denied(401, portal.issue)


def test_production_requires_matching_verified_identity(monkeypatch):
    monkeypatch.setattr(get_settings(), "app_env", "production")
    denied(401, portal.issue)
    handle = portal.verified_employee.set("EMP-003")
    try:
        auth = "Bearer " + portal.issue()["token"]
        assert portal.session_info(auth)["user"]["id"] == "EMP-003"
        portal.verified_employee.set("EMP-001")
        denied(401, portal.session_info, auth)
    finally:
        portal.verified_employee.reset(handle)


def test_catalog_rate_clock_and_customer_scope():
    with store.transaction() as db:
        bases = catalog.bases(db, PROJECT)
        assert [b["guarantee_price"] for b in bases] == [2200, 2250, 2300]
        assert all(b["product"]["tons_options"] == [50, 100] for b in bases)
        assert catalog.bases(db, "PRJ-002") == []
        assert {c["customer_ref"] for c in catalog.customers(db, PROJECT)} == {"CRM-001", "CRM-002"}
        denied(409, catalog.channel, db, "PRJ-002")
        assert catalog.channel(db, PROJECT)["channel_id"] == "CH-001"
        db.execute("UPDATE v8_rates SET premium_per_ton=61 WHERE basis_id='BASIS-2250'")
        db.execute("UPDATE v8_rates SET premium_per_ton=NULL WHERE basis_id='BASIS-2200'")
        assert catalog.quote_rate(db, PROJECT, "BASIS-2250") == 61
        assert catalog.quote_rate(db, PROJECT, "BASIS-2200") is None
        assert catalog.resolve(db, PROJECT, "BASIS-2250")["premium_per_ton"] == 60
        db.execute("UPDATE v8_clock SET business_at='2026-10-19T00:00:00+08:00'")
        assert catalog.bases(db, PROJECT) == []
        denied(409, catalog.quote_rate, db, PROJECT, "BASIS-2250")


def test_withdrawn_or_malformed_tiers_are_isolated():
    with store.transaction() as db:
        db.execute("UPDATE v8_bases SET enabled=0 WHERE basis_id='BASIS-2250'")
        db.execute("UPDATE v8_bases SET product='{}' WHERE basis_id='BASIS-2200'")
        assert [b["basis_id"] for b in catalog.bases(db, PROJECT)] == ["BASIS-2300"]
        denied(409, catalog.resolve, db, PROJECT, "BASIS-2250")


def test_repeated_seed_preserves_changed_grants_and_sessions(employee_credentials):
    auth = "Bearer " + portal.issue(**employee_credentials())["token"]
    with store.transaction() as db:
        db.execute("UPDATE v8_employees SET actions='[\"read\"]'")
    with store.transaction() as db:
        db.raw.executescript(Path(__file__).with_name("v8_fixture.sql").read_text("utf-8"))
    assert portal.session_info(auth)["user"]["actions"] == ["read"]


def test_employee_api_rejects_identity_selection_and_rechecks_grants(employee_credentials):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app, base_url="http://testserver/api/v3/") as client:
        assert client.post("session?persona=staff", json={}).status_code == 422
        assert client.post("session", json={"persona": "staff"}).status_code == 422
        login = client.post("session", json=employee_credentials())
        assert login.status_code == 200
        assert login.headers["cache-control"] == "no-store"
        client.headers["Authorization"] = "Bearer " + login.json()["token"]
        assert client.get("bases?project_id=PRJ-002&project_id=PRJ-001").status_code == 422
        assert client.get("bases?project_id=PRJ-002").status_code == 403
        assert len(client.get("bases").json()["items"]) == 3
        with store.transaction() as db:
            db.execute('UPDATE v8_employees SET actions=\'["read","research"]\'')
        assert client.get("bases").status_code == 403
        assert client.get("pricing/product").status_code == 200
        assert client.delete("session").status_code == 204
        assert client.get("session").status_code == 401


def test_legacy_availability_is_bound_to_the_unmodified_batch():
    from app.platform.market_clock_v8 import apply_times

    bar = {
        "id": "c2701-2026-10-16",
        "ticker": "c2701",
        "trade_date": "2026-10-16",
        "settle_price": 2207,
        "close_price": 2206,
        "source_version": "source-a",
        "seed_batch": "batch-a",
        "source_published_at": None,
        "first_seen_at": "2026-10-23T16:28:20+00:00",
    }
    times = {
        **bar,
        "published_at": "2026-10-16T15:00:00+08:00",
        "available_at": "2026-10-16T17:00:00+08:00",
    }
    with store.transaction() as db:
        assert apply_times(db, [bar]) == [bar]
        db.execute(
            "INSERT INTO research_objects(id,kind,payload) VALUES(?,?,?)",
            (
                "AVAILABILITY-CORN-20261029",
                "v8_availability",
                json.dumps({"basis": "历史研究假设", "entries": {bar["id"]: times}}),
            ),
        )
        mapped = apply_times(db, [bar])[0]
        assert mapped["source_published_at"] == times["published_at"]
        assert mapped["first_seen_at"] == times["available_at"]
        assert bar["source_published_at"] is None
        for key, value in (
            ("source_version", "source-b"),
            ("seed_batch", "batch-b"),
            ("source_published_at", "2026-10-17T12:00:00+08:00"),
            ("first_seen_at", "2026-10-17T09:00:00+08:00"),
            ("settle_price", 2208),
            ("publication_time_precision", "unverified"),
        ):
            changed = {**bar, key: value}
            assert apply_times(db, [changed]) == [changed]
