"""Pilot chain checks on the suite's private database, with deterministic Go wire data."""

import math
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from pricing_fixtures import api as api
from pricing_fixtures import login, post

from app.platform import pilot, pricing, store, selections_v8

BASE = "pricing/evaluations"
IDS = ["BASIS-2200", "BASIS-2250", "BASIS-2300"]
INPUT = {"quantity": 100, "expense_rate": 0.1, "risk_free_rate": 0.02, "basis_ids": IDS}


def wire(request, prices):
    """One synthetic path, with a different result for daily vs average losses."""
    n = request.observation_days
    x = request.model_dump()
    prices = prices[:n]
    model = {"paths": 1, "seed": 42, "trading_days": 252}
    market = {
        "instrument_id": x["instrument_id"],
        "name": "玉米",
        "symbol": "C2701",
        "unit": "吨",
        "source_label": "历史结算价，波动率为假设",
        "as_of": "2026-10-16",
        "initial_price": 2207,
        "volatility": 0.2,
    }
    discount = math.exp(-x["risk_free_rate"] * n / 252)
    strike = x["strike_price"]
    tons = x["quantity"]
    total = strike * tons
    a = max(0, strike - sum(prices) / n) * tons
    b = sum(max(0, strike - v) for v in prices) / n * tons

    def plan(payout):
        pure = payout * discount
        premium = pure / (1 - x["expense_rate"])
        return {
            "mean_payout": payout,
            "pure_premium": pure,
            "premium": premium,
            "premium_rate": premium / total,
            "payout_probability": int(payout > 0),
        }

    band = []
    for i in range(n + 1):
        sd = 0.2 * math.sqrt(i / 252)
        center = 2207 * math.exp(-sd * sd / 2)
        band.append(
            {
                "day": i,
                "low": center * math.exp(-1.6448536269514722 * sd),
                "median": center,
                "high": center * math.exp(1.6448536269514722 * sd),
            }
        )
    return {
        "input": x,
        "market": market,
        "model": model,
        "elapsed_ms": 1.7,
        "calculated_at": "2026-12-20T06:00:00Z",
        "result": {
            "discount_factor": discount,
            "sum_insured": total,
            "term_years": n / 252,
            "a": plan(a),
            "b": plan(b),
            "band": band,
            "examples": [{"prices": [2207, *prices], "payout_a": a, "payout_b": b}],
        },
    }


@pytest.fixture(autouse=True)
def model(monkeypatch):
    calls = []

    def quote(resource, *, quote):
        assert resource == "quotes"
        calls.append(quote.strike_price)
        return wire(quote, [1940, 2460, 2200, 2200, 2220])

    monkeypatch.setattr(pricing, "fetch", quote)
    return calls


def test_three_tiers_come_from_six_calls_with_idempotent_recovery(api, model):
    url = BASE + "/compare"
    headers = {"Idempotency-Key": "tiers-1"}
    response = api.post(url, json=INPUT, headers=headers)
    assert response.status_code == 200
    items = response.json()["items"]
    assert model == [2200, 1600, 2250, 1650, 2300, 1700]
    assert [e["premium_per_ton"] for e in items] == [25, 60, 80]
    assert all("eligible" not in row for row in items)
    assert api.post(url, json=INPUT, headers=headers).json()["items"] == items
    assert api.post(url, json={**INPUT, "quantity": 50}, headers=headers).status_code == 409
    for e in items:
        first = api.get("pricing/reports/" + e["report_id"]).json()
        second = api.get("pricing/reports/" + e["lower_report_id"]).json()
        assert first["input"]["strike_price"] - second["input"]["strike_price"] == 600
        assert first["market"] == second["market"] and first["model"] == second["model"]
        assert e["reference_premium"] == pytest.approx(
            first["result"]["a"]["premium"] - second["result"]["a"]["premium"]
        )
        assert e["difference_per_ton"] == pytest.approx(
            e["premium_per_ton"] - e["reference_premium"] / 100
        )
        assert "payout_probability" not in e
    assert len(model) == 6
    assert api.get("pricing/selections").json()["items"] == []


def test_cap_is_a_difference_of_two_a_legs_including_nonzero_lower(api, monkeypatch):
    # Mean 1,600: the second leg pays 50 per tonne. Daily-positive averaging
    # gives a different answer, so this test catches accidental use of plan B.
    monkeypatch.setattr(
        pricing, "fetch", lambda resource, *, quote: wire(quote, [1000, 1000, 1000, 2000, 3000])
    )
    e = compare(api, risk_free_rate=0, expense_rate=0, basis_ids=IDS[1:2])["items"][0]
    assert e["upper_premium"] == 65000 and e["lower_premium"] == 5000
    assert e["reference_per_ton"] == e["pure_per_ton"] == 600
    assert e["reference_premium"] == 60000


@pytest.mark.parametrize("field", ["seed", "path", "price", "date", "label", "volume", "outage"])
def test_mismatched_pair_fails_without_partial_batch(api, monkeypatch, field):
    def altered(resource, *, quote):
        if quote.strike_price != 1650:
            return wire(quote, [2200] * 5)
        if field == "outage":
            raise HTTPException(504)
        answer = wire(quote, [2201] * 5 if field == "path" else [2200] * 5)
        if field == "seed":
            answer["model"]["seed"] = 41
        elif field == "price":
            answer["market"]["initial_price"] = 2220
        elif field == "date":
            answer["market"]["as_of"] = "2026-10-23"
        elif field == "label":
            answer["market"]["source_label"] = "收盘价"
        elif field == "volume":
            answer["input"]["quantity"] = 50
        return answer

    monkeypatch.setattr(pricing, "fetch", altered)
    assert api.post(BASE + "/compare", json=INPUT).status_code == (
        504 if field == "outage" else 409
    )
    assert not api.get(BASE).json()["items"]
    assert not api.get("pricing/reports").json()["items"]


def compare(api, **fields):
    return post(api, BASE + "/compare", **{**INPUT, **fields})


def publish_url(doc):
    return f"{BASE}/{doc['evaluation_id']}/publish"


def options(**changes):
    return {
        "basis_ids": IDS[:2],
        "expected_version": 0,
        "reason": "比较两档新增保障",
        "highlight": "结合售粮预算核对两个情景",
        "scope": "绥化市十月售粮",
        "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        **changes,
    }


def test_private_draft_separate_publish_grant_and_sales_projection(api):
    doc = compare(api)
    assert not api.get("pricing/selections").json()["items"]
    login(api, "research")
    assert not api.get(BASE).json()["items"]
    assert not api.get("pricing/reports").json()["items"]
    assert api.get(BASE + "/" + doc["evaluation_id"]).status_code == 404
    private = compare(api)
    assert api.post(publish_url(private), json=options()).status_code == 403
    login(api)
    assert api.post(publish_url(private), json=options()).status_code == 404
    version = post(api, publish_url(doc), **options())
    assert version["version"] == 1
    assert api.post(publish_url(doc), json=options()).status_code == 409
    assert api.get(BASE + "/" + doc["evaluation_id"]).json()["versions"] == [version]
    login(api, "sales")
    assert api.get(BASE).status_code == 403
    assert api.get(BASE + "/" + doc["evaluation_id"]).status_code == 403
    assert api.get("pricing/reports/" + doc["items"][0]["report_id"]).status_code == 403
    assert api.post(publish_url(doc), json=options()).status_code == 403
    (item,) = api.get("pricing/selections").json()["items"]
    assert set(item) == {
        "selection_id",
        "evaluation_id",
        "version",
        "basis_ids",
        "scope",
        "highlight",
        "expires_at",
    }
    assert item["highlight"] == version["highlight"]
    assert item["basis_ids"] == IDS[:2]
    with store.transaction() as conn:
        assert selections_v8.resolve(conn, "PRJ-001", item["selection_id"]) == item
        conn.execute("UPDATE v8_bases SET enabled=0 WHERE basis_id='BASIS-2250'")
        assert selections_v8.resolve(conn, "PRJ-001", item["selection_id"])["basis_ids"] == IDS[:1]
    assert api.get("pricing/selections").json()["items"][0]["basis_ids"] == IDS[:1]
    login(api, "other")
    assert api.get("pricing/selections?project_id=PRJ-002").json()["items"] == []


def test_expense_comparison_and_no_price_gate(api):
    doc = compare(api)
    high = compare(api, basis_ids=IDS[1:2], expense_rate=0.30)
    row = high["items"][0]
    assert row["pure_per_ton"] == doc["items"][1]["pure_per_ton"]
    assert row["difference_per_ton"] < 0 < doc["items"][1]["difference_per_ton"]
    before = api.get("pricing/product").json()
    version = post(api, publish_url(doc), **options(sensitivity_id=high["evaluation_id"]))
    assert version["sensitivity_id"] == high["evaluation_id"]
    assert (
        post(api, publish_url(doc), **options(expected_version=1, basis_ids=IDS[2:]))["version"]
        == 2
    )
    assert api.get("pricing/product").json() == before
    assert (
        api.post(
            publish_url(doc), json=options(expected_version=2, sensitivity_id=doc["evaluation_id"])
        ).status_code
        == 409
    )
    assert api.post(BASE + "/" + doc["evaluation_id"] + "/review", json={}).status_code == 404
    with store.transaction() as conn:
        conn.execute("DELETE FROM research_objects WHERE id=?", (row["lower_report_id"],))
    assert [x["version"] for x in api.get("pricing/selections").json()["items"]] == [2]


def test_original_amounts_are_not_rounded_before_difference():
    def row(strike, amount, rate):
        return {
            "basis_id": str(strike),
            "quantity": 100,
            "upper_premium": amount,
            "lower_premium": 0,
            "premium_per_ton": rate,
            "guarantee_price": strike,
        }

    delta = pilot._increment(row(2200, 1466.032751637336, 25), row(2250, 5142.430769676446, 60))
    assert round(delta["reference_premium"], 2) == 3676.40
    assert delta["catalog_premium"] == 3500
    assert round(delta["excess"], 2) == 176.40


@pytest.mark.parametrize(
    "change",
    [
        {"basis_ids": []},
        {"basis_ids": [IDS[0], IDS[0]]},
        {"reason": " "},
        {"highlight": ""},
        {"scope": " "},
        {"expires_at": "2000-01-01T00:00:00Z"},
        {"expires_at": "2090-01-01"},
        {"premium": 120},
        {"decision": "approve"},
    ],
)
def test_publication_contract(api, change):
    doc = compare(api)
    assert api.post(publish_url(doc), json=options(**change)).status_code == 422
    assert api.get("pricing/selections").json()["items"] == []


@pytest.mark.parametrize("case", ["wrong_ticker", "stale", "calendar", "different_tier"])
def test_invalid_source_and_cross_tier_changes(api, monkeypatch, case):
    if case == "different_tier":

        def switched(resource, *, quote):
            answer = wire(quote, [2200] * 5)
            if quote.strike_price in (2250, 1650):
                answer["model"]["seed"] = 4
            return answer

        monkeypatch.setattr(pricing, "fetch", switched)
    else:
        with store.transaction() as conn:
            conn.execute(
                {
                    "wrong_ticker": "UPDATE v8_market_sources SET ticker='c2501'",
                    "stale": "UPDATE v8_market_sources SET cutoff_at='2026-10-16T16:00:00+08:00'",
                    "calendar": "UPDATE v8_market_sources SET fixing_dates='[\"2026-10-20\"]'",
                }[case]
            )
    assert api.post(BASE + "/compare", json=INPUT).status_code == 409
    assert not api.get("pricing/reports").json()["items"]


def test_publication_serializes_and_original_evidence_is_required(api):
    doc = compare(api)

    def send(_):
        return api.post(publish_url(doc), json=options()).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(send, range(2))) == [200, 409]
    with store.transaction() as conn:
        conn.execute("DELETE FROM research_objects WHERE id=?", (doc["items"][0]["report_id"],))
    assert not api.get("pricing/selections").json()["items"]
    assert api.get(BASE + "/" + doc["evaluation_id"]).status_code == 409


def test_changed_terms_and_expired_publication_do_not_replace_candidates(api, monkeypatch):
    doc = compare(api)
    version = post(api, publish_url(doc), **options())
    with store.transaction() as conn:
        conn.execute(
            "UPDATE v8_bases SET product=json_set(product,'$.terms_version','rev2') WHERE basis_id='BASIS-2200'"
        )
    assert api.get("pricing/selections").json()["items"][0]["basis_ids"] == [IDS[1]]
    assert api.post(publish_url(doc), json=options(expected_version=1)).status_code == 409

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(version["expires_at"])

    monkeypatch.setattr(selections_v8, "datetime", Later)
    assert api.get("pricing/selections").json()["items"] == []
    with store.transaction() as conn, pytest.raises(HTTPException) as exc:
        selections_v8.resolve(conn, "PRJ-001", version["selection_id"])
    assert exc.value.status_code == 409
    assert api.get(BASE + "/" + doc["evaluation_id"]).json()["versions"] == [version]


def test_revoke_action_during_session_and_refuse_unrelated_reference(api):
    doc = compare(api, basis_ids=IDS[:1])
    assert api.post(publish_url(doc), json=options()).status_code == 409
    with store.transaction() as conn:
        conn.execute(
            """UPDATE v8_employees SET actions='["read","research"]' WHERE employee_id='EMP-001'"""
        )
    assert api.post(publish_url(doc), json=options(basis_ids=IDS[:1])).status_code == 403
    assert api.get("pricing/selections").status_code == 403
    assert api.get(BASE).json()["items"] == [doc]


def test_reject_stale_snapshot_on_publication(api):
    doc = compare(api)
    with store.transaction() as conn:
        conn.execute(
            "UPDATE market_daily_bars SET payload=json_set(payload,'$.source_version','changed')"
        )
    assert api.post(publish_url(doc), json=options()).status_code == 409
    assert api.get(BASE + "/" + doc["evaluation_id"]).json()["source_version"] == "contract-1"


def test_selection_is_optional_and_never_changes_or_discloses_quote_inputs(api, forecast):
    scope = {"region": "黑龙江省·绥化市", "sale_period": "2026-10", "planned_tons": 100}
    row = {"basis_id": IDS[1], "insured_tons": 100}
    request = {**scope, **row, "request_id": "first"}
    login(api, "research")
    assert api.post("quotes", json=request).status_code == 403
    login(api)
    quote = post(api, "quotes", **request)
    assert quote["premium"] == 6000
    doc = compare(api)
    report = forecast(judgment_id="J-forecast")
    version = post(api, publish_url(doc), **options(research_report_id=report["id"]))
    login(api, "sales")
    other = post(api, "quotes", **{**request, "request_id": "second"})
    assert other["premium"] == quote["premium"]
    comparison = {
        **scope,
        "settlement_price": 2200,
        "local_price": 2100,
        "rows": [{**row, "quote_id": other["quote_id"]}],
    }
    for invalid in (doc["evaluation_id"], doc["items"][0]["report_id"]):
        assert api.post("compare", json={**comparison, "selection_id": invalid}).status_code == 409
    selected = {
        **scope,
        **row,
        **{k: other[k] for k in ("product_version", "terms_version", "guarantee_price")},
    }
    saved = post(
        api,
        "proposals",
        request_id="proposal",
        selected=selected,
        comparison=comparison,
        selection_id=version["selection_id"],
        quote_id=other["quote_id"],
    )
    assert saved["matched_basis_ids"] == IDS[:2]
    assert saved["selection"] == api.get("pricing/selections").json()["items"][0]
    assert "reason" not in saved["selection"]
    assert saved["selection_id"] == version["selection_id"]
    for internal in (report["id"], report["judgment_id"], "research_report_id", "judgment_id"):
        assert internal not in json.dumps(saved)
    with store.transaction() as conn:
        conn.execute("UPDATE v8_bases SET enabled=0 WHERE basis_id='BASIS-2250'")
    assert api.get("pricing/selections").json()["items"][0]["basis_ids"] == IDS[:1]
    path = f"proposals/{saved['proposal_id']}/1"
    assert api.get(path).json()["matched_basis_ids"] == IDS[:2]
    assert (
        api.post(
            "compare", json={**comparison, "selection_id": version["selection_id"]}
        ).status_code
        == 409
    )


def test_comparison_rejects_ambiguous_inputs_before_calculation(api, model):
    response = api.post(
        BASE + "/compare",
        content='{"basis_ids":["BASIS-2200"],"quantity":100,"quantity":50,"expense_rate":0.1,"risk_free_rate":0.02}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    for changes in (
        {"basis_ids": []},
        {"basis_ids": IDS[:1] * 2},
        {"expense_rate": 0.3001},
        {"risk_free_rate": 0.12345},
        {"quantity": True},
        {"price": 6000},
    ):
        assert api.post(BASE + "/compare", json={**INPUT, **changes}).status_code == 422
    for changes in ({"quantity": 77}, {"basis_ids": ["C2501"]}):
        assert api.post(BASE + "/compare", json={**INPUT, **changes}).status_code == 409
    assert model == []


@pytest.fixture
def forecast(api):
    from app.platform import research_v3 as research
    from test_research_v3 import market
    from test_research_v8 import bars

    series = market()
    bars(series["rows"][:-6])
    judgment = {
        "id": "J-forecast",
        "project_id": "PRJ-001",
        "owner_id": "EMP-001",
        "ticker": "C2701",
        "as_of": "2026-10-16",
        "reason": "核实采价日期",
        "materials": [{"available_at": "2026-10-16T15:00:00+08:00"}],
    }
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO research_objects (id,kind,payload) VALUES (?,?,?)",
            (
                "CALENDAR-C2701",
                "v8_calendar",
                json.dumps({"ticker": "C2701", "dates": series["dates"]}),
            ),
        )
        conn.execute(
            "INSERT INTO research_objects (id,kind,payload) VALUES (?,?,?)",
            (
                judgment["id"],
                "v8_judgment",
                json.dumps({**judgment, "_hash": research.record_hash(judgment)}),
            ),
        )
        conn.execute(
            "UPDATE market_daily_bars SET close_price=2211,payload=json_set(payload,'$.close_price',2211) WHERE id='bar-1'"
        )

    def create(owner="EMP-001", **kwargs):
        actor = {
            "id": owner,
            "project_id": "PRJ-001",
            "project_ids": ["PRJ-001"],
            "actions": ["read", "research"],
        }
        sample = research.forecast_sample(research.Forecast(**kwargs), actor, True)
        run = research.forecast_run(research.Run(dataset_id=sample["id"], settings={}), actor)
        return research.forecast_report(
            research.ForecastReport(run_id=run["id"], name="五日预测", conclusion="仅内部复核"),
            actor,
        )

    return create


def test_prediction_provenance_is_private_pinned_and_optional(api, forecast):
    doc = compare(api)
    report = forecast(judgment_id="J-forecast")
    version = post(api, publish_url(doc), **options(research_report_id=report["id"]))
    assert version["research_report_version"] == report["version"]
    assert version["judgment_id"] == "J-forecast"
    detail = BASE + "/" + doc["evaluation_id"]
    assert api.get(detail).json()["versions"] == [version]
    login(api, "sales")
    response = api.get("pricing/selections")
    assert response.json()["items"][0]["selection_id"] == version["selection_id"]
    for private in (
        "research_report_id",
        "judgment_id",
        "J-forecast",
        report["id"],
        report["run_id"],
    ):
        assert private not in response.text
    assert api.get(detail).status_code == 403
    with store.transaction() as conn:
        conn.execute(
            "UPDATE research_objects SET payload=json_set(payload,'$.version',2) WHERE id=?",
            (report["id"],),
        )
    assert not api.get("pricing/selections").json()["items"]
    login(api)
    assert api.get(detail).json()["versions"][0]["research_reference_valid"] is False
    unlinked = post(api, publish_url(doc), **options(expected_version=1))
    assert unlinked["research_report_id"] is None and unlinked["judgment_id"] is None


@pytest.mark.parametrize(
    ("settings", "status"),
    [
        ({"owner": "EMP-002"}, 404),
        ({"price_field": "closePrice"}, 409),
        ({"cutoff": "2026-10-15"}, 409),
        ({"as_of": "2026-10-16T18:30:00+08:00"}, 409),
    ],
)
def test_prediction_requires_author_and_matching_window(api, forecast, settings, status):
    doc = compare(api)
    report = forecast(**settings)
    response = api.post(publish_url(doc), json=options(research_report_id=report["id"]))
    assert response.status_code == status, response.text
    assert not api.get("pricing/selections").json()["items"]


def test_prediction_never_carries_future_fixings_or_direct_judgment(api, forecast):
    doc = compare(api)
    report = forecast()
    assert api.post(publish_url(doc), json=options(judgment_id="J-forecast")).status_code == 422
    with store.transaction() as conn:
        conn.execute(
            "UPDATE research_objects SET payload=json_set(payload,'$.actual',2196.6) WHERE id=?",
            (report["id"],),
        )
    assert (
        api.post(publish_url(doc), json=options(research_report_id=report["id"])).status_code == 409
    )
    assert api.get("pricing/selections").json()["items"] == []


@pytest.mark.parametrize("change", ["new_market", "new_source_version"])
def test_market_roll_between_tiers_rolls_back_all_legs(api, monkeypatch, change):
    calls = []

    def switched(resource, *, quote):
        calls.append(quote.strike_price)
        answer = wire(quote, [2200] * 5)
        if len(calls) == 3 and change == "new_source_version":
            with store.transaction() as conn:
                conn.execute(
                    "UPDATE market_daily_bars SET payload=json_set(payload,'$.source_version','corrected')"
                )
        if len(calls) >= 3 and change == "new_market":
            answer["market"]["as_of"] = "2026-10-19"
        return answer

    monkeypatch.setattr(pricing, "fetch", switched)
    response = api.post(BASE + "/compare", json=INPUT)
    assert response.status_code == 409
    assert calls[:3] == [2200, 1600, 2250]
    assert api.get(BASE).json()["items"] == []
    assert api.get("pricing/reports").json()["items"] == []
    assert api.get("pricing/selections").json()["items"] == []


def test_model_timeout_still_allows_catalog_quote_compare_save_and_transfer(api, monkeypatch):
    previous = compare(api, basis_ids=IDS[:1])
    calls = []

    def offline(resource, *, quote):
        calls.append(quote.strike_price)
        pricing.fail(504, *pricing.UPSTREAM_ERRORS[504])

    monkeypatch.setattr(pricing, "fetch", offline)
    response = api.post(BASE + "/compare", json=INPUT)
    assert response.status_code == 504 and "items" not in response.json()
    assert api.get(BASE).json()["items"] == [previous]
    login(api, "sales")
    assert api.get("pricing/selections").json()["items"] == []
    assert [b["basis_id"] for b in api.get("bases").json()["items"]] == IDS
    scope = {"region": "黑龙江省·绥化市", "sale_period": "2026-10", "planned_tons": 100}
    rows = []
    for key in IDS[:2]:
        row = {"basis_id": key, "insured_tons": 100}
        quote = post(api, "quotes", request_id=key, **scope, **row)
        assert quote["status"] == "quoted"
        rows.append({**row, "quote_id": quote["quote_id"]})
    comparison = {**scope, "settlement_price": 2200, "local_price": 2100, "rows": rows}
    result = post(api, "compare", **comparison)
    assert [(r["premium"], r["payout"]) for r in result["rows"]] == [
        (0, 0),
        (2500, 0),
        (6000, 5000),
    ]
    selected = {
        **scope,
        **{
            k: quote[k]
            for k in (
                "basis_id",
                "insured_tons",
                "product_version",
                "terms_version",
                "guarantee_price",
            )
        },
    }
    saved = post(
        api,
        "proposals",
        request_id="save",
        quote_id=quote["quote_id"],
        selected=selected,
        comparison=comparison,
    )
    assert saved["selection"] is None and saved["quote"]["premium"] == 6000
    path = f"proposals/{saved['proposal_id']}/1"
    post(api, path + "/intent", request_id="intent", customer_ref="CRM-001")
    assert post(api, path + "/handoff", request_id="send")["handoff_id"]
    assert calls == [2200]
