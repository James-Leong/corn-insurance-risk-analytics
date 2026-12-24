"""Isolated pricing routes using the same session and catalog adapters as the app."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import pilot_routes, pricing_routes, sales_v3_routes
from app.core.config import get_settings
from app.platform import portal_v3, store


def login(client, actor="staff"):
    employee = {"staff": "EMP-001", "research": "EMP-002", "sales": "EMP-003", "other": "EMP-004"}[
        actor
    ]
    session = portal_v3.issue(**client.credentials(employee))
    client.headers["Authorization"] = "Bearer " + session["token"]


@pytest.fixture
def api(monkeypatch, employee_credentials):
    monkeypatch.setattr(get_settings(), "app_env", "demo")
    bar = {
        "ticker": "c2701",
        "date": "2026-10-16",
        "trade_date": "2026-10-16",
        "source_version": "contract-1",
        "settle_price": 2207,
        "source_published_at": "2026-10-16T15:00:00+08:00",
        "first_seen_at": "2026-10-16T17:00:00+08:00",
    }
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO market_daily_bars (origin_type,payload,id,ticker,trade_date,settle_price) VALUES ('fixture',?,'bar-1','c2701','2026-10-16',2207)",
            (json.dumps(bar),),
        )
    app = FastAPI()
    app.include_router(pricing_routes.router)
    app.include_router(pilot_routes.router)
    app.include_router(sales_v3_routes.router)
    with TestClient(app, base_url="http://testserver/api/v3/") as client:
        client.credentials = employee_credentials
        login(client)
        yield client


def post(client, path, **data):
    response = client.post(path, json=data)
    assert response.status_code == 200, response.text
    return response.json()
