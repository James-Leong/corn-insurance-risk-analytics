"""Only contract terms supported by quotations and client disclosure are saleable."""

import json

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import app
from app.platform import catalog_v8 as catalog
from app.platform import store
from test_sales_v3 import (
    HIGH,
    LOW,
    MID,
    SCOPE,
    body,
    change_product,
    intent,
    login,
    path,
    plan,
    quote,
    uid,
)


@pytest.mark.parametrize(
    "patch",
    [
        {"ticker": "C2501"},
        {"ticker": "M2701", "instrument_id": "corn_m2701"},
        {"ticker": "C2713", "instrument_id": "corn_c2713"},
        {"ticker": "C2801", "instrument_id": "corn_c2801"},
        {"instrument_id": "corn_c2501"},
        {"contract": "c2501"},
        {"price_field": "closePrice"},
        {"price_unit": "元/斤"},
        {"quantity_unit": "公斤"},
        {"currency": "USD"},
        {"unit": "蒲式耳"},
        {"premium_unit": "元/亩"},
        {"formula": "逐日正差的算术平均"},
        {"fixing_method": "last"},
        {"aggregation": "daily_payoff"},
        {"observation_days": 4},
        {"as_of": "2026-10-15"},
        {"fixing_dates": [f"2026-10-{i}" for i in [19, 20, 21, 22]]},
        {"fixing_dates": [f"2026-10-{i}" for i in [19, 20, 21, 22, 22]]},
        {"fixing_dates": [f"2026-10-{i}" for i in [19, 21, 20, 22, 23]]},
        {"fixing_dates": [f"2026-10-{i}" for i in range(20, 25)]},
        {"fixing_dates": [f"2026-10-{i}" for i in [19, 20, 21, 22, 26]]},
        {"sales_cutoff": "2026-10-20T18:00:00+08:00"},
        {"tons_options": [True, 50]},
        {"tons_options": [50, 50]},
        {"tons_options": [50, 1000001]},
        {"tons_options": [0]},
        {"guarantee_price": 0},
        {"deductible_per_ton": 2500},
        {"payout_cap_per_ton": 0},
        {"premium_per_ton": 55.001},
    ],
)
def test_only_unsupported_entry_removed(patch):
    change_product(MID, **patch)
    with store.transaction() as db:
        assert [b["basis_id"] for b in catalog.bases(db, "PRJ-001")] == [LOW, HIGH]
        for lookup in (catalog.resolve, catalog.quote_rate):
            with pytest.raises(HTTPException) as error:
                lookup(db, "PRJ-001", MID)
            assert error.value.status_code == 409


def test_terms_do_not_pin_strike_quantity_or_price_to_seed_values():
    change_product(
        MID,
        guarantee_price=2370,
        premium_per_ton=45.25,
        tons_options=[25, 75],
        price_unit="元/吨",
        quantity_unit="吨",
        currency="CNY",
        fixing_method="arithmetic_mean",
    )
    with store.transaction() as db:
        db.execute("UPDATE v8_rates SET premium_per_ton=46.50 WHERE basis_id=?", (MID,))
        register_calendar(db)
        db.execute("DELETE FROM v8_market_sources")
        product = catalog.resolve(db, "PRJ-001", MID)["product"]
        assert product["guarantee_price"] == 2370
        assert product["premium_per_ton"] == 45.25
        assert product["tons_options"] == [25, 75]
        assert catalog.quote_rate(db, "PRJ-001", MID) == 46.5


@pytest.mark.parametrize("patch", [{"price_field": "closePrice"}, {"formula": "逐日正差平均"}])
def test_single_tier_rechecked_at_save_and_on_reopening(patch, employee_credentials):
    with TestClient(app, base_url="http://testserver/api/v3/") as client:
        client.credentials = employee_credentials
        login(client)
        saved = plan(client)
        intent(client, saved)
        pending = body(quote(client))
        change_product(MID, **patch)
        assert client.post("proposals", json=pending).status_code == 409
        assert client.post("compare", json=pending["comparison"]).status_code == 409
        for endpoint in ("quotes", "quotes/trial"):
            request = {**SCOPE, "request_id": uid(), "insured_tons": 50, "basis_id": MID}
            assert client.post(endpoint, json=request).status_code == 409
        assert quote(client, basis=HIGH)["status"] == "quoted"
        assert client.post(path(saved) + "/handoff", json={"request_id": uid()}).status_code == 409
        with store.transaction() as db:
            db.execute(
                "UPDATE v3_quotes SET payload=json_set(payload,'$.expires_at',?) WHERE quote_id=?",
                ("2020-01-01T00:00:00+00:00", saved["quote"]["quote_id"]),
            )
            assert db.execute("SELECT COUNT(*) FROM v3_proposals").fetchone()[0] == 1
        reopened = client.get(path(saved)).json()
        assert reopened["available"] is False
        assert reopened["quote"]["expired"] is True
        assert reopened["product"] == saved["product"]
        assert client.post(path(saved) + "/handoff", json={"request_id": uid()}).status_code == 409


def register_calendar(db):
    days = [f"2026-10-{day}" for day in (16, 19, 20, 21, 22, 23, 26, 27, 28, 29, 30)]
    db.execute(
        "INSERT INTO research_objects (id,kind,payload) VALUES (?,?,?)",
        ("CALENDAR-C2701", "v8_calendar", json.dumps({"ticker": "C2701", "dates": days[::-1]})),
    )


def test_authorized_new_window_without_prices_or_pricing_service(employee_credentials):
    dates = [f"2026-10-{day}" for day in range(26, 31)]
    change_product(
        MID,
        as_of="2026-10-23",
        fixing_dates=dates,
        sales_cutoff="2026-10-26T00:00:00+08:00",
        terms_version="C2701-2026.2",
    )
    with store.transaction() as db:
        register_calendar(db)
        db.execute("DELETE FROM v8_market_sources")
        db.execute("UPDATE v8_clock SET business_at='2026-10-23T18:00:00+08:00'")
        db.execute(
            "UPDATE v8_bases SET adopted_at='2026-10-23T18:00:00+08:00',expires_at='2026-10-26T00:00:00+08:00' WHERE basis_id=?",
            (MID,),
        )
        assert [b["basis_id"] for b in catalog.bases(db, "PRJ-001")] == [MID]
    with TestClient(app, base_url="http://testserver/api/v3/") as client:
        client.credentials = employee_credentials
        login(client)
        saved = plan(client)
        assert saved["product"]["fixing_dates"] == dates
        assert saved["quote"]["status"] == "quoted"


def test_new_corn_contract_and_year_use_registered_calendar_only(employee_credentials):
    dates = [f"2027-10-{day}" for day in (18, 19, 20, 21, 22)]
    change_product(
        MID,
        ticker="C2801",
        instrument_id="corn_c2801",
        contract="c2801",
        version="C2801-1",
        product_version="C2801-1",
        terms_version="C2801-1",
        as_of="2027-10-15",
        fixing_dates=dates,
        sale_periods=["2027-10"],
        sales_cutoff="2027-10-18T00:00:00+08:00",
    )
    with store.transaction() as db:
        db.execute("UPDATE v8_clock SET business_at='2027-10-15T18:00:00+08:00'")
        db.execute(
            "UPDATE v8_bases SET adopted_at='2027-10-15T18:00:00+08:00',expires_at='2027-10-18T00:00:00+08:00' WHERE basis_id=?",
            (MID,),
        )
        db.execute(
            "INSERT INTO research_objects (id,kind,payload) VALUES (?,?,?)",
            (
                "CALENDAR-C2801",
                "v8_calendar",
                json.dumps({"ticker": "C2801", "dates": ["2027-10-15", *dates]}),
            ),
        )
        assert catalog.resolve(db, "PRJ-001", MID)["product"]["ticker"] == "C2801"
    with TestClient(app, base_url="http://testserver/api/v3/") as client:
        client.credentials = employee_credentials
        login(client)
        assert quote(client, sale_period="2027-10")["status"] == "quoted"
