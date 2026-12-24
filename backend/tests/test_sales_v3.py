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
    assert state["warnings"] and state["proposals"] == [{**other, "latest_version": 1}]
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
    if change in ("revoked", "terms", "cutoff"):
        updated = api.get(path(p)).json()
        assert not updated["archived"] and not updated["catalog_match"] and not updated["available"]
    if change in ("expired", "cutoff"):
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
        assert api.get("handoffs/" + h["handoff_id"]).json() == h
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
    assert state["warnings"] and state["proposals"] == [{**second, "latest_version": 1}]


def test_isolated_latest_revision_does_not_promote_readable_revision(api):
    p = plan(api)
    post(api, "proposals", **body(quote(api)), proposal_id=p["proposal_id"], expected_version=1)
    execute(
        "UPDATE v3_proposals SET payload=? WHERE proposal_id=? AND version=2",
        json.dumps({"reason": "isolated-private-note"}),
        p["proposal_id"],
    )
    state = api.get("workspace").json()
    assert state["warnings"] and "isolated-private-note" not in json.dumps(state)
    assert state["proposals"] == [{**p, "latest_version": 2}]
    request = {"customer_ref": "CRM-001", "request_id": uid()}
    assert api.post(path(p) + "/intent", json=request).status_code == 409


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "1e500"])
def test_nonfinite_values_fail_as_input_errors(api, literal):
    response = api.post(
        "compare",
        content='{"settlement_price":' + literal + "}",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert api.get("workspace?mode=redirect").status_code == 422


def test_catalog_clock_and_wall_time_expire_independently(api, monkeypatch):
    from app.platform import sales_clock_v8

    key = uid()
    q = quote(api, request_id=key)
    assert q["issued_at"] == "2026-10-16T18:00:00+08:00"
    assert q["expires_at"] == "2026-10-17T18:00:00+08:00"
    until = datetime.fromisoformat(q["valid_until"])
    assert until - datetime.fromisoformat(q["recorded_at"]) == timedelta(hours=24)
    assert not q["expired"]
    p = post(api, "proposals", **body(q))
    assert q["issued_at"] <= p["created_at"] < q["expires_at"]
    assert p["comparison"]["rows"][1]["valid_until"] == q["valid_until"]
    assert intent(api, p)["intent"]

    class AtDeadline(datetime):
        @classmethod
        def now(cls, tz=None):
            return until.astimezone(tz)

    monkeypatch.setattr(sales_clock_v8, "datetime", AtDeadline)
    assert quote(api, request_id=key) == {**q, "expired": True}
    assert api.get(path(p)).json()["quote"]["expired"]
    assert api.post(path(p) + "/handoff", json={"request_id": uid()}).status_code == 409


def test_business_clock_can_close_a_quote_before_the_real_deadline(api):
    p = intent(api, plan(api))
    execute("UPDATE v8_clock SET business_at='2026-10-17T18:00:00+08:00'")
    assert api.get(path(p)).json()["quote"]["expired"]
    assert api.post(path(p) + "/handoff", json={"request_id": uid()}).status_code == 409
    execute("UPDATE v8_clock SET business_at='2026-10-18T20:00:00+08:00'")
    assert quote(api)["expires_at"] == "2026-10-19T00:00:00+08:00"
    execute("UPDATE v8_bases SET expires_at='2026-10-18T21:00:00+08:00'")
    q = quote(api)
    assert q["expires_at"] == "2026-10-18T21:00:00+08:00"
    assert datetime.fromisoformat(q["valid_until"]) - datetime.fromisoformat(
        q["recorded_at"]
    ) == timedelta(hours=1)


@pytest.mark.parametrize("has_intent", [False, True])
def test_legacy_dates_projected_read_only_without_reactivating(api, has_intent):
    p = plan(api)
    assert p["available"] and p["catalog_match"] and not p["archived"]
    if has_intent:
        intent(api, p)
    raw = json.loads(execute("SELECT payload FROM v3_proposals")[0]["payload"])
    raw.pop("recorded_at")
    raw["created_at"] = "2026-12-21T01:00:05+00:00"
    for row in (raw["quote"], raw["comparison"]["rows"][1]):
        row.pop("recorded_at")
        row.pop("valid_until")
        row.update(issued_at="2026-12-21T01:00:00+00:00", expires_at="2026-12-22T01:00:00+00:00")
    execute("UPDATE v3_proposals SET payload=?", json.dumps(raw))
    result = api.get(path(p)).json()
    assert result["archived"] and result["catalog_match"]
    assert api.get("workspace").json()["proposals"] == [{**result, "latest_version": 1}]
    if has_intent:
        assert api.post(path(p) + "/handoff", json={"request_id": uid()}).status_code == 409
        assert not execute("SELECT * FROM v3_handoffs")
    else:
        request = {"customer_ref": "CRM-001", "request_id": uid()}
        assert api.post(path(p) + "/intent", json=request).status_code == 409
        assert not execute("SELECT * FROM v3_intents")
    assert not result["available"]
    assert result["quote"]["expired"]
    assert result["quote"]["issued_at"] <= result["created_at"] < result["quote"]["expires_at"]
    assert result["quote"]["expires_at"] == "2026-10-17T18:00:00+08:00"
    assert result["comparison"]["rows"][1]["expires_at"] == result["quote"]["expires_at"]
    assert json.loads(execute("SELECT payload FROM v3_proposals")[0]["payload"]) == raw


def test_live_clock_uses_real_utc_only(monkeypatch):
    from app.platform.sales_clock_v8 import issue_times

    monkeypatch.setattr(get_settings(), "app_env", "production")
    before = datetime.now(UTC)
    result = issue_times({"business_at": "2026-10-16T18:00:00+08:00"}, True)
    assert set(result) == {"issued_at", "expires_at"}
    issued = datetime.fromisoformat(result["issued_at"])
    assert before <= issued <= datetime.now(UTC)
    assert datetime.fromisoformat(result["expires_at"]) - issued == timedelta(hours=24)


def test_revision_and_handoff_follow_project_clock(api):
    first = plan(api)
    second = post(
        api, "proposals", **body(quote(api)), proposal_id=first["proposal_id"], expected_version=1
    )
    assert first["created_at"] == second["created_at"] == first["quote"]["issued_at"]
    execute("UPDATE v8_clock SET business_at='2026-10-16T20:00:00+08:00'")
    intent(api, second)
    assert (
        execute("SELECT created_at FROM v3_intents")[0]["created_at"] == "2026-10-16T20:00:00+08:00"
    )
    execute("UPDATE v8_clock SET business_at='2026-10-16T21:00:00+08:00'")
    assert deliver(api, second)["updated_at"] == "2026-10-16T21:00:00+08:00"


@pytest.mark.parametrize("when", ["2026-10-19T00:00:00+08:00", "2026-10-16T18:00:00+08:00"])
def test_early_or_closed_clock_invalidates_all_quote_views(api, when):
    execute("UPDATE v8_clock SET business_at='2026-10-16T19:00:00+08:00'")
    key = uid()
    q = quote(api, request_id=key)
    p = intent(api, post(api, "proposals", **body(q, quote(api, basis=LOW))))
    execute("UPDATE v8_clock SET business_at=?", when)
    assert quote(api, request_id=key)["expired"]
    for row in [api.get(path(p)).json(), api.get("workspace").json()["proposals"][0]]:
        assert row["quote"]["expired"]
        assert all(item["expired"] for item in row["comparison"]["rows"][1:])
    assert api.post("compare", json=comparison(q)).status_code == 409
    assert api.post(path(p) + "/handoff", json={"request_id": uid()}).status_code == 409


def test_lost_legacy_response_replays_original_offer_as_expired(api):
    key = uid()
    old = quote(api, request_id=key)
    old.pop("recorded_at")
    old.pop("valid_until")
    old.update(issued_at="2026-12-21T01:00:00+00:00", expires_at="2026-12-22T01:00:00+00:00")
    execute("UPDATE v8_sales_requests SET response=? WHERE request_id=?", json.dumps(old), key)
    basis = json.loads(execute("SELECT payload FROM v3_quotes")[0]["payload"])["basis"]
    execute("UPDATE v3_quotes SET payload=?", json.dumps({**old, "basis": basis}))
    replay = quote(api, request_id=key)
    assert replay == {
        **old,
        "issued_at": "2026-10-16T18:00:00+08:00",
        "expires_at": "2026-10-17T18:00:00+08:00",
        "expired": True,
    }
    assert len(execute("SELECT * FROM v3_quotes")) == 1
    assert api.post("proposals", json=body(replay)).status_code == 409


def test_legacy_sample_in_sale_window_keeps_dates_but_is_read_only(api):
    key = uid()
    q = quote(api, request_id=key)
    p = post(api, "proposals", **body(q))
    raw = json.loads(execute("SELECT payload FROM v3_proposals")[0]["payload"])
    raw.pop("recorded_at")
    raw["created_at"] = "2026-10-16T10:00:02+00:00"
    for row in [q, raw["quote"], raw["comparison"]["rows"][1]]:
        row.pop("recorded_at")
        row.pop("valid_until")
        row.update(issued_at="2026-10-16T10:00:01+00:00", expires_at="2026-10-17T10:00:01+00:00")
    execute("UPDATE v3_proposals SET payload=?", json.dumps(raw))
    execute("UPDATE v3_quotes SET payload=?", json.dumps({**q, "basis": raw["basis"]}))
    execute("UPDATE v8_sales_requests SET response=? WHERE request_id=?", json.dumps(q), key)
    saved = api.get(path(p)).json()
    assert saved["archived"] and saved["catalog_match"] and not saved["available"]
    assert saved["created_at"] == raw["created_at"]
    assert saved["quote"] == quote(api, request_id=key) == {**q, "expired": True}
    request = {"customer_ref": "CRM-001", "request_id": uid()}
    assert api.post(path(p) + "/intent", json=request).status_code == 409
    assert not execute("SELECT * FROM v3_intents")


@pytest.mark.parametrize("clock", [None, "invalid"])
def test_clock_failure_closes_sales_without_hiding_existing_handoffs(api, clock):
    p = intent(api, plan(api))
    h = deliver(api, p)
    pending = intent(api, plan(api))
    if clock:
        execute("UPDATE v8_clock SET business_at=?", clock)
    else:
        execute("DELETE FROM v8_clock")
    state = api.get("workspace").json()
    assert not state["bases"] and state["handoffs"] == [h]
    assert len(state["proposals"]) == 2
    assert all(not item["available"] and item["quote"]["expired"] for item in state["proposals"])
    assert api.get("handoffs/" + h["handoff_id"]).json() == h
    assert api.post(path(pending) + "/handoff", json={"request_id": uid()}).status_code == 409


def test_trusted_portal_keeps_real_dates_and_rejects_demo_quotes(api, monkeypatch):
    from app.platform import portal_v3

    demo = intent(api, plan(api))
    monkeypatch.setattr(get_settings(), "app_env", "production")
    handle = portal_v3.verified_employee.set("EMP-001")
    try:
        assert api.get("workspace").status_code == 401
        session = post(api, "session/portal")
        api.headers["Authorization"] = "Bearer " + session["token"]
        assert api.post(path(demo) + "/handoff", json={"request_id": uid()}).status_code == 409
        before = datetime.now(UTC)
        p = intent(api, plan(api))
        h = deliver(api, p)
        assert not p["archived"] and "recorded_at" not in p and "valid_until" not in p["quote"]
        for value in (p["quote"]["issued_at"], p["created_at"], h["updated_at"]):
            assert before <= datetime.fromisoformat(value) <= datetime.now(UTC)
    finally:
        portal_v3.verified_employee.reset(handle)
