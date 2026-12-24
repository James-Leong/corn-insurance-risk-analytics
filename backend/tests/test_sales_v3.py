"""Catalog-to-channel acceptance tests, using only the private SQL fixture."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.core.config import get_settings
from app.main import app
from app.platform import mock_core_v3, pricing, receipts_v8, selections_v8, store


SCOPE = {"region": "黑龙江省·绥化市", "sale_period": "2026-10", "planned_tons": 100}
LOW, MID, HIGH = "BASIS-2200", "BASIS-2250", "BASIS-2300"


def uid():
    return uuid4().hex


def execute(sql, *params):
    with store.transaction() as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def login(client, employee="EMP-001"):
    session = post(client, "session", **client.credentials(employee))
    client.headers["Authorization"] = "Bearer " + session["token"]
    return session


@pytest.fixture
def api(monkeypatch, employee_credentials):
    monkeypatch.setattr(get_settings(), "app_env", "demo")
    with TestClient(app, base_url="http://testserver/api/v3/") as client:
        client.credentials = employee_credentials
        login(client)
        yield client


def post(api, path, **body):
    response = api.post(path, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def quote(api, tons=50, basis=MID, trial=False, **options):
    body = {**SCOPE, "basis_id": basis, "insured_tons": tons, "request_id": uid(), **options}
    return post(api, "quotes/trial" if trial else "quotes", **body)


def comparison(*rows, selected=MID):
    return {
        **SCOPE,
        "settlement_price": 2100,
        "local_price": 2000,
        "selected_basis_id": selected,
        "rows": [
            {k: r[k] for k in ("basis_id", "insured_tons", "quote_id") if k in r} for r in rows
        ],
    }


def body(q, *others):
    selected = {
        k: q[k]
        for k in (
            *SCOPE,
            "basis_id",
            "product_version",
            "terms_version",
            "guarantee_price",
            "insured_tons",
        )
    }
    return {
        "request_id": uid(),
        "quote_id": q["quote_id"],
        "selected": selected,
        "comparison": comparison(q, *others, selected=q["basis_id"]),
    }


def path(p):
    return f"proposals/{p['proposal_id']}/{p['version']}"


def plan(api, **opts):
    return post(api, "proposals", **body(quote(api, **opts)))


def intent(api, p):
    return post(api, path(p) + "/intent", customer_ref="CRM-001", request_id=uid())


def deliver(api, p):
    return post(api, path(p) + "/handoff", request_id=uid())


def test_grants_and_retired_routes(api):
    assert api.get("workspace?project_id=PRJ-002").status_code == 403
    assert api.post("session", json={"persona": "staff"}).status_code == 422
    assert api.get("http://testserver/api/v2/workspace").status_code == 404
    assert api.post("http://testserver/api/v2/session", json={}).status_code == 404
    assert api.get("http://testserver/api/v1/workspace").status_code == 404
    assert (
        api.post(
            "quotes",
            json={
                **SCOPE,
                "basis_id": MID,
                "insured_tons": 50,
                "request_id": uid(),
                "mode": "expired",
            },
        ).status_code
        == 422
    )
    execute("UPDATE v8_employees SET actions=? WHERE employee_id='EMP-001'", '["read","research"]')
    assert api.post("quotes", json={}).status_code == 403
    assert api.get("workspace").status_code == 403
    assert api.delete("session").status_code == 204
    assert api.get("session").status_code == 401


def test_comparison_and_replay(api):
    a, b, c = quote(api, 50), quote(api, 100), quote(api, 100, LOW)
    comp = comparison(a, b, c)
    result = post(api, "compare", **comp)
    assert [r["payout"] for r in result["rows"]] == [0, 7500, 15000, 10000]
    assert [r["premium"] for r in result["rows"]] == [0, 3000, 6000, 2500]
    assert [r["total"] for r in result["rows"]] == [200000, 204500, 209000, 207500]
    assert result["rows"][-1]["premium_difference"] == -3500
    assert result["rows"][-1]["payout_difference"] == -5000
    p = post(api, "proposals", **body(a, b, c))
    ref = {"proposal_id": p["proposal_id"], "version": 1}
    changed = post(api, "compare", **ref, settlement_price=2100, local_price=2100)
    assert changed["rows"][1]["total"] == 214500
    assert changed["rows"][1]["payout"] == 7500
    assert api.get("replay", params={**ref, "local_price": 2100}).status_code == 409
    for day, price in zip(
        p["product"]["fixing_dates"], (2189, 2189, 2190, 2203, 2212), strict=True
    ):
        execute(
            "INSERT INTO market_daily_bars(id,ticker,trade_date,settle_price,payload,origin_type) VALUES(?,'c2701',?,?,'{}','fixture')",
            day,
            day,
            price,
        )
    replay = api.get("replay", params={**ref, "local_price": 2100}).json()
    assert replay["mean_price"] == 2196.6 and replay["rows"][1]["payout"] == 2670
    assert api.get(path(p)).json()["comparison"] == result


def change_product(key, **values):
    product = json.loads(
        execute("SELECT product FROM v8_bases WHERE basis_id=?", key)[0]["product"]
    )
    execute(
        "UPDATE v8_bases SET product=? WHERE basis_id=?", json.dumps({**product, **values}), key
    )


def test_partial_and_missing_rate(api):
    execute("DELETE FROM v8_rates WHERE basis_id=?", LOW)
    execute("UPDATE v8_rates SET premium_per_ton=61 WHERE basis_id=?", MID)
    a, b = quote(api, 100, LOW), quote(api, 100)
    assert a["status"] == "trial" and a["premium"] == 2500
    assert b["status"] == "quoted" and b["premium"] == 6100 and b["trial_premium"] == 6000
    rows = post(api, "compare", **comparison(a, b))["rows"]
    assert rows[1]["premium_difference"] is None
    change_product(LOW, premium_per_ton=None)
    pending = quote(api, 100, LOW)
    assert pending["quote_id"] is None and pending["status"] == "pending"
    assert quote(api, 100, LOW, trial=True) == pending
    assert len(execute("SELECT quote_id FROM v3_quotes")) == 2
    assert api.post("proposals", json=body(pending)).status_code == 422
    assert api.post("proposals", json=body(a)).status_code == 409
    assert not execute("SELECT * FROM v3_proposals")
    preview = post(api, "compare", **comparison(b, pending))
    saved = post(api, "proposals", **body(b, pending))
    assert saved["comparison"] == preview
    row = saved["comparison"]["rows"][2]
    assert all(
        row[k] is None
        for k in (
            "net",
            "premium",
            "total",
            "premium_difference",
            "trial_premium",
            "premium_per_ton",
            "official_quote_id",
            "source_id",
            "issued_at",
            "expires_at",
        )
    )
    assert row["payout"] == 10000 and row["payout_difference"] == -5000
    assert deliver(api, intent(api, saved))["original_premium"] == 6100


@pytest.mark.parametrize("failure,code", [(TimeoutError, 504), (ConnectionError, 502)])
def test_model_outage_does_not_block_catalog(api, monkeypatch, failure, code):
    attempts = []

    def offline(timeout):
        attempts.append(timeout)
        raise failure

    monkeypatch.setattr(pricing, "_connection", offline)
    assert api.get("pricing/health").status_code == code
    assert len(api.get("workspace").json()["bases"]) == 3
    q = quote(api)
    other = quote(api, basis=LOW)
    rows = post(api, "compare", **comparison(q, other))["rows"]
    assert rows[1]["premium"] == 3000 and rows[2]["premium_difference"] == -1750
    p = post(api, "proposals", **body(q, other))
    assert p["selection"] is None
    assert deliver(api, intent(api, p))["quote_id"] == q["quote_id"]
    assert len(attempts) == 1


@pytest.mark.parametrize("invalid", ["price_field", "formula"])
def test_unsupported_price_field_isolated_from_live_and_frozen_contracts(api, invalid):
    a, b = quote(api), quote(api, basis=LOW)
    p = post(api, "proposals", **body(a, b))
    change_product(LOW, price_field="closePrice")
    assert LOW not in {x["basis_id"] for x in api.get("bases").json()["items"]}
    bad = {**SCOPE, "basis_id": LOW, "insured_tons": 50, "request_id": uid()}
    assert api.post("quotes", json=bad).status_code == 409
    assert api.get(path(p)).json() == p
    h = deliver(api, intent(api, p))
    other = plan(api)
    payload = json.loads(
        execute("SELECT payload FROM v3_proposals WHERE proposal_id=?", p["proposal_id"])[0][
            "payload"
        ]
    )
    if invalid == "price_field":
        payload["comparison"]["rows"][2]["product"]["price_field"] = "closePrice"
    else:
        payload["product"]["formula"] = "unknown"
        payload["basis"]["product"]["formula"] = "unknown"
    execute(
        "UPDATE v3_proposals SET payload=? WHERE proposal_id=?",
        json.dumps(payload),
        p["proposal_id"],
    )
    assert api.get(path(p)).status_code == 409
    assert (
        api.post(
            "compare",
            json={
                "proposal_id": p["proposal_id"],
                "version": 1,
                "local_price": 2100,
                "settlement_price": 2200,
            },
        ).status_code
        == 409
    )
    state = api.get("workspace").json()
    assert state["warnings"] and state["proposals"] == [other]
    assert state["handoffs"] == [h]
    assert post(api, "handoffs/" + h["handoff_id"] + "/query") == h
    assert (
        api.get(
            "replay", params={"proposal_id": p["proposal_id"], "version": 1, "local_price": 2100}
        ).status_code
        == 409
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("basis_id", HIGH),
        ("product_version", "x"),
        ("terms_version", "x"),
        ("guarantee_price", 2400),
        ("region", "x"),
        ("sale_period", "2026-09"),
        ("insured_tons", 100),
        ("planned_tons", 120),
    ],
)
def test_intention_must_match_original_record(api, field, value):
    request = body(quote(api))
    request["selected"][field] = value
    assert api.post("proposals", json=request).status_code == 409
    assert not execute("SELECT * FROM v3_proposals")


def test_same_fee_different_liability_and_invalid_input(api):
    change_product(HIGH, guarantee_price=2400, premium_per_ton=60)
    execute("UPDATE v8_rates SET premium_per_ton=60 WHERE basis_id=?", HIGH)
    a, b = quote(api), quote(api, basis=HIGH)
    assert a["premium"] == b["premium"] == 3000
    request = body(a, b)
    request["quote_id"] = b["quote_id"]
    assert api.post("proposals", json=request).status_code == 409
    request["comparison"]["rows"][0]["quote_id"] = b["quote_id"]
    assert api.post("proposals", json=request).status_code == 409
    assert (
        api.post(
            "quotes",
            json={**SCOPE, "request_id": uid(), "insured_tons": 50, "basis_id": MID, "premium": 0},
        ).status_code
        == 422
    )
    assert (
        api.post(
            "quotes",
            content='{"basis_id":"a","basis_id":"b"}',
            headers={"Content-Type": "application/json"},
        ).status_code
        == 422
    )
    assert (
        api.post(
            "quotes",
            json={
                **SCOPE,
                "request_id": uid(),
                "insured_tons": 100,
                "basis_id": MID,
                "planned_tons": 50,
            },
        ).status_code
        == 409
    )
    assert not execute("SELECT * FROM v3_proposals")


def test_selection_is_optional_and_snapshot_is_authorized(api, monkeypatch):
    request = body(quote(api))
    request["selection_id"] = "R1"
    assert api.post("proposals", json=request).status_code == 409
    summary = {
        "selection_id": "R1",
        "version": 2,
        "basis_ids": [LOW],
        "scope": "当前可售",
        "highlight": "比较限额",
    }
    monkeypatch.setattr(selections_v8, "resolve", lambda *args: summary)
    assert api.post("proposals", json=request).status_code == 409
    summary["basis_ids"].append(MID)
    p = post(api, "proposals", **request)
    assert p["selection"] == summary and p["matched_basis_ids"] == [LOW, MID]
    summary["basis_ids"].clear()
    assert api.get(path(p)).json() == p
    assert deliver(api, intent(api, p))["status"] == "transferred"


def test_revisions_and_retries(api):
    q = quote(api, 100)
    request = body(q)
    p = post(api, "proposals", **request)
    assert post(api, "proposals", **request) == p
    assert api.post("proposals", json={**request, "reason": "修改"}).status_code == 409
    assert api.post("proposals", json={**request, "request_id": uid()}).status_code == 409
    nxt = {**body(quote(api)), "proposal_id": p["proposal_id"], "expected_version": 1}
    v2 = post(api, "proposals", **nxt)
    assert v2["version"] == 2 and v2["quote"]["premium"] == 3000
    assert (
        api.post(
            path(p) + "/intent", json={"request_id": uid(), "customer_ref": "CRM-001"}
        ).status_code
        == 409
    )
    assert api.post(path(v2) + "/handoff", json={"request_id": uid()}).status_code == 409
    h = deliver(api, intent(api, v2))
    assert h["quote_id"] == v2["quote"]["quote_id"]
    envelope = json.loads(execute("SELECT payload FROM v8_channel_dispatch")[0]["payload"])
    assert (
        envelope["official_quote_id"] == v2["quote"]["official_quote_id"]
        and envelope["insured_tons"] == 50
    )
    assert "selection" not in envelope and "comparison" not in envelope
    assert (
        api.post(
            "proposals",
            json={**body(quote(api)), "proposal_id": p["proposal_id"], "expected_version": 2},
        ).status_code
        == 409
    )


@pytest.mark.parametrize("change", ["trial", "revoked", "expired", "terms", "customer", "cutoff"])
def test_handoff_requires_current_authority(api, change):
    p = intent(api, plan(api, trial=change == "trial"))
    if change == "revoked":
        execute("UPDATE v8_bases SET enabled=0 WHERE basis_id=?", MID)
    if change == "expired":
        q = json.loads(execute("SELECT payload FROM v3_quotes")[0]["payload"])
        q["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        execute("UPDATE v3_quotes SET payload=?", json.dumps(q))
    if change == "terms":
        change_product(MID, payout_cap_per_ton=500)
    if change == "customer":
        execute("UPDATE v8_customers SET enabled=0")
    if change == "cutoff":
        execute("UPDATE v8_clock SET business_at='2026-11-01T00:00:00+08:00'")
    assert api.post(path(p) + "/handoff", json={"request_id": uid()}).status_code == (
        403 if change == "customer" else 409
    )
    assert not execute("SELECT * FROM v3_handoffs")
    if change == "expired":
        p["comparison"]["rows"][1]["expired"] = True
        assert api.get(path(p)).json()["quote"]["expired"]
    assert api.get(path(p)).json()["comparison"] == p["comparison"]


@pytest.mark.parametrize(
    "delivery,status",
    [("redirect", "transferred"), ("timeout", "pending"), ("accepted", "accepted")],
)
def test_no_false_acceptance_or_poll_progress(api, delivery, status):
    execute("UPDATE v8_channels SET delivery=?", delivery)
    p = intent(api, plan(api))
    h = deliver(api, p)
    assert h["status"] == status
    assert bool(h["acceptance_no"]) == (delivery == "accepted")
    for _ in range(3):
        assert post(api, "handoffs/" + h["handoff_id"] + "/query") == h
    assert deliver(api, p) == h and len(execute("SELECT * FROM v8_channel_dispatch")) == 1
    assert api.get("workspace").json()["handoffs"] == [h]


def test_concurrent_idempotency(api):
    key = uid()
    with ThreadPoolExecutor(4) as pool:
        quotes = list(pool.map(lambda _: quote(api, request_id=key), range(4)))
        assert len({q["quote_id"] for q in quotes}) == 1
        req = body(quotes[0])
        plans = list(pool.map(lambda _: post(api, "proposals", **req), range(4)))
        assert len({p["proposal_id"] for p in plans}) == 1
        p = intent(api, plans[0])
        results = list(pool.map(lambda _: deliver(api, p), range(4)))
        assert len({r["handoff_id"] for r in results}) == 1
    for table in ("v3_quotes", "v3_proposals", "v3_handoffs", "v8_channel_dispatch"):
        assert len(execute("SELECT * FROM " + table)) == 1


def test_timeout_after_acceptance_recovers_without_resubmission(api, monkeypatch):
    execute("UPDATE v8_channels SET delivery='accepted'")
    p = intent(api, plan(api))
    original = mock_core_v3.dispatch
    sent = []

    def lost(*args):
        sent.append(1)
        original(*args)
        raise TimeoutError

    monkeypatch.setattr(mock_core_v3, "dispatch", lost)
    h = deliver(api, p)
    assert deliver(api, p) == h and h["status"] == "accepted" and sent == [1]


def test_scope_isolation(api):
    login(api, "EMP-003")
    p = intent(api, plan(api))
    h = deliver(api, p)
    q = quote(api)
    assert api.get("workspace?scope=team").status_code == 403
    login(api)
    assert not api.get("workspace").json()["proposals"]
    assert api.get("workspace?scope=team").json()["handoffs"] == [h]
    assert api.post(path(p) + "/handoff", json={"request_id": uid()}).status_code == 404
    assert api.post("proposals", json=body(q)).status_code == 404
    login(api, "EMP-004")
    assert api.get(path(p) + "?project_id=PRJ-002").status_code == 404
    assert api.get("handoffs/" + h["handoff_id"] + "?project_id=PRJ-002").status_code == 404


def test_handoff_action_and_event_dedup(api):
    p = intent(api, plan(api))
    execute("UPDATE v8_employees SET actions=? WHERE employee_id='EMP-001'", '["read","sales"]')
    assert api.post(path(p) + "/handoff", json={"request_id": uid()}).status_code == 403
    execute(
        "UPDATE v8_employees SET actions=? WHERE employee_id='EMP-001'",
        '["read","sales","handoff"]',
    )
    h = deliver(api, p)
    event = {k: h[k] for k in ("proposal_id", "version", "customer_ref", "quote_id", "handoff_id")}
    event.update(
        project_id="PRJ-001",
        status="supplement",
        reason="缺少资料",
        occurred_at=datetime.now(UTC).isoformat(),
    )
    with store.transaction() as db:
        for i in (1, 2):
            e = {**event, "event_id": uid(), "step_no": i}
            assert receipts_v8.ingest(db, "CH-001", e)["accepted"]
            assert receipts_v8.ingest(db, "CH-001", deepcopy(e))["duplicate"]
        assert not receipts_v8.ingest(db, "CH-001", {**e, "reason": "另一项"})["accepted"]
        assert not receipts_v8.ingest(db, "CH-002", e)["accepted"]
    h = post(api, "handoffs/" + h["handoff_id"] + "/query")
    assert len(h["receipts"]) == 2 and h["status"] == "supplement" and h["evidence"] is None


def test_unselected_rate_changes_do_not_replace_snapshot(api):
    a, b = quote(api), quote(api, basis=LOW)
    p = post(api, "proposals", **body(a, b))
    change_product(LOW, premium_per_ton=40)
    item = json.loads(
        execute("SELECT payload FROM v3_quotes WHERE quote_id=?", b["quote_id"])[0]["payload"]
    )
    item["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    execute("UPDATE v3_quotes SET payload=? WHERE quote_id=?", json.dumps(item), b["quote_id"])
    restored = api.get("workspace").json()["proposals"][0]
    old = p["comparison"]["rows"][2]
    assert restored["comparison"]["rows"][2] == {**old, "expired": True}
    assert not restored["quote"]["expired"]
    assert deliver(api, intent(api, p))["original_premium"] == 3000


def test_failed_version_commit_rolls_back_request_and_proposal(api):
    request = body(quote(api))
    execute(
        "CREATE TRIGGER reject_write BEFORE INSERT ON v8_sales_requests BEGIN SELECT RAISE(ABORT, 'receipt failure'); END"
    )
    import sqlite3

    with pytest.raises(sqlite3.IntegrityError):
        post(api, "proposals", **request)
    assert not execute("SELECT * FROM v3_proposals")
    execute("DROP TRIGGER reject_write")
    assert post(api, "proposals", **request)["version"] == 1


def test_corrupt_proposal_isolated_from_other_records(api):
    first = plan(api)
    second = plan(api)
    execute("UPDATE v3_proposals SET payload='{}' WHERE proposal_id=?", first["proposal_id"])
    state = api.get("workspace").json()
    assert state["warnings"] and state["proposals"] == [second]


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "1e500"])
def test_nonfinite_values_fail_as_input_errors(api, literal):
    response = api.post(
        "compare",
        content='{"settlement_price":' + literal + "}",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert api.get("workspace?mode=redirect").status_code == 422
