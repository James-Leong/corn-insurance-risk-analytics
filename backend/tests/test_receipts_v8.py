"""Independent channel delivery against the isolated sales API and SQL test fixture."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.sales_v3_routes import router
from app.core.config import Settings
from app.platform import portal_v3, store
from app.platform import receipts_v8 as receipts
from tools import seed_cases
from tools.apply_receipts import sample_event


@pytest.fixture
def tools(monkeypatch):
    monkeypatch.setattr(portal_v3, "get_settings", lambda: Settings(_env_file=None, app_env="demo"))
    monkeypatch.setenv("APP_ENV", "demo")
    monkeypatch.setenv("V8_ISOLATED", "1")
    monkeypatch.setenv("V8_PURPOSE", "qa")
    monkeypatch.setenv("PLATFORM_DATABASE_URL", "mysql://127.0.0.1:34567/grain_guard")
    return seed_cases


@pytest.fixture
def api(tools):
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:

        def call(method, path, data=None, token=None):
            headers = {"Authorization": "Bearer " + token} if token else {}
            r = client.request(method, "/api/v3" + path, json=data, headers=headers)
            assert r.status_code in (200, 204), r.text
            return r.json() if r.status_code == 200 else None

        yield call


@pytest.fixture
def case(tools, api, employee_credentials):
    session = api("POST", "/session", employee_credentials())
    token = session["token"]

    def post(path, data):
        return api("POST", path, data, token)

    workspace = api("GET", "/workspace", None, token)
    tools.CASES["completed-test"] = ("BASIS-2250", 50, "CRM-001", ())
    try:
        summary = tools.create_case(post, "completed-test", workspace)
    finally:
        tools.CASES.pop("completed-test")
    key = summary["handoff_id"]

    def read():
        return post("/handoffs/" + key + "/query", {})

    def send(stage, **changes):
        with store.transaction() as conn:
            row = receipts.original(conn, key)
            event = sample_event(row, stage)
            channel = changes.pop("channel", row["channel_id"])
            return receipts.ingest(conn, channel, {**event, **changes})

    return read, send


def test_replay_seed_uses_existing_requests_and_no_extra_business(
    tools, api, employee_credentials, monkeypatch
):
    credentials = employee_credentials()
    monkeypatch.setenv("V8_USERNAME", credentials["username"])
    monkeypatch.setenv("V8_PASSWORD", credentials["password"])
    first = tools.seed(api)
    assert tools.seed(api) == first
    with store.transaction() as conn:
        for table, n in {
            "v3_proposals": 6,
            "v3_handoffs": 5,
            "v3_sessions": 0,
            "v3_core_funds": 2,
            "v3_core_fixings": 5,
            "v8_channel_conflicts": 0,
        }.items():
            assert conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"] == n


def test_channel_identity_and_order(case):
    read, send = case
    assert read()["status"] == "transferred"
    assert send("supplement1")["accepted"]
    assert send("supplement2")["accepted"]
    assert send("supplement1")["duplicate"]
    for stage in ("wrong", "conflict", "late"):
        assert not send(stage)["accepted"]
    assert read() == read()
    assert len(read()["receipts"]) == 2
    assert send("accepted")["accepted"]
    assert send("issued")["accepted"]
    assert not send(
        "supplement2", event_id="EV-back", step_no=100, occurred_at="2099-01-01T00:00:00Z"
    )["accepted"]
    assert read()["status"] == "issued"


@pytest.mark.parametrize(
    "changes",
    [
        {"project_id": "PRJ-002"},
        {"version": 2},
        {"quote_id": "other"},
        {"customer_ref": "CRM-002"},
        {"proposal_id": "other"},
        {"channel": "other"},
        {"handoff_id": "no-match"},
        {"occurred_at": "2026-10-10T12:00:00"},
        {"step_no": True},
        {"acceptance_no": ""},
    ],
)
def test_reject_wrong_or_unverifiable_event(case, changes):
    read, send = case
    assert not send("accepted", **changes)["accepted"]
    assert read()["receipts"] == []


def test_missing_prices_projections_and_fund_deduplication(case):
    read, send = case
    assert send("progress")["accepted"]
    assert read()["evidence"] is None
    assert send("four")["accepted"]
    evidence = read()["evidence"]
    assert len(evidence["fixings"]) == 4
    assert evidence["mean_price"] is evidence["rule_amount"] is evidence["paid_amount"] is None
    assert send("five")["accepted"]
    evidence = read()["evidence"]
    assert evidence["mean_price"] == 2196.6 and evidence["rule_amount"] == 2670
    assert evidence["assessed_amount"] is evidence["approved_amount"] is None
    for stage in ("assessment", "approval", "partial"):
        assert send(stage)["accepted"]
    evidence = read()["evidence"]
    assert not evidence["verified"] and evidence["paid_amount"] == 1000
    assert send("paid")["accepted"] and send("repeat")["accepted"]
    evidence = read()["evidence"]
    assert evidence["verified"] and evidence["paid_amount"] == 2670 and len(evidence["funds"]) == 2
    assert send("paid")["duplicate"]
    with store.transaction() as conn:
        conn.execute("UPDATE v3_core_funds SET amount=99")
    assert not read()["evidence"]["verified"]


def test_partial_before_final_fixing_and_details_revocation(case):
    read, send = case
    assert send("four")["accepted"]
    assert send("assessment")["accepted"]
    assert read()["evidence"]["assessed_amount"] == 2670
    assert send("five", step_no=10, occurred_at="2099-01-01T00:00:00Z")["accepted"]
    assert read()["evidence"]["checks"]["assessment"]
    with store.transaction() as conn:
        conn.execute(
            "UPDATE v8_employees SET actions=? WHERE employee_id='EMP-001'",
            (json.dumps(["read", "sales"]),),
        )
    result = read()
    assert result["evidence"] is None and result["status"] == "settled"
    assert "assessment" not in json.dumps(result)


def test_untrusted_json_and_environment(tools, monkeypatch):
    for raw in ('{"event_id":"a","event_id":"b"}', "[]", "[{}]", '{"a":NaN}', '{"a":1e999}'):
        with pytest.raises(ValueError):
            receipts.parse_events(raw)
    for url in ("mysql://127.0.0.1:3313/grain_guard", "mysql://remote:3222/grain_guard", ""):
        monkeypatch.setenv("PLATFORM_DATABASE_URL", url)
        with pytest.raises(ValueError):
            receipts.require_isolation()


def test_amount_difference_and_conflicting_fund_keep_first_receipt(case):
    read, send = case
    for stage in ("four", "five", "assessment"):
        assert send(stage)["accepted"]
    assert send("approval", settlement={"approval": {"amount": 2600}})["accepted"]
    assert not read()["evidence"]["checks"]["approval"]
    assert send("paid")["accepted"]
    fund = read()["evidence"]["funds"][0]
    assert not send("repeat", settlement={"funds": [{**fund, "amount": 99}]})["accepted"]
    assert read()["evidence"]["funds"] == [fund]
    assert not read()["evidence"]["verified"]


def test_rollback_and_missing_original(case, monkeypatch):
    read, send = case

    def fail(*args):
        raise RuntimeError("interrupted")

    with monkeypatch.context() as context:
        context.setattr(receipts, "_project", fail)
        with pytest.raises(RuntimeError):
            send("four")
    assert read()["receipts"] == []
    assert send("four")["accepted"]
    with store.transaction() as conn:
        conn.execute("UPDATE v8_channel_dispatch SET payload='{}'")
        rejected = receipts.ingest(
            conn,
            "CH-001",
            {
                "project_id": "PRJ-001",
                "handoff_id": conn.execute("SELECT handoff_id FROM v3_handoffs").fetchone()[
                    "handoff_id"
                ],
                "proposal_id": "plan",
                "version": 1,
                "customer_ref": "CRM-001",
                "quote_id": "QT-1",
                "event_id": "e1",
                "step_no": 1,
                "occurred_at": "2026-12-01T00:00:00Z",
                "status": "supplement",
                "reason": "补件",
            },
        )
        assert not rejected["accepted"] and "归属" in rejected["reason"]


def test_no_rule_from_extra_or_wrong_contract_date(case):
    read, send = case
    assert send("four")["accepted"]
    detail = {
        "ticker": "C2701",
        "price_field": "settlePrice",
        "fixings": [{"date": "2026-10-26", "price": 2222}],
    }
    assert not send("five", settlement=detail)["accepted"]
    detail["fixings"][0]["date"] = "2026-10-23"
    assert not send("five", settlement={**detail, "ticker": "C2501"})["accepted"]
    assert not send("five", settlement={**detail, "price_field": "closePrice"})["accepted"]
    assert read()["evidence"]["rule_amount"] is None


def test_duplicate_raw_delivery_uses_single_source(case):
    read, send = case
    assert send("accepted")["accepted"]
    with store.transaction() as conn:
        payload = conn.execute("SELECT payload FROM v3_core_receipts").fetchone()["payload"]
    events = receipts.parse_events(payload)
    assert receipts.deliver("CH-001", events)[0]["duplicate"]
    assert not receipts.deliver("CH-002", events)[0]["accepted"]
    assert len(read()["receipts"]) == 1


def test_conflicting_fund_case_and_empty_payload_rejected(case):
    read, send = case
    assert not send("progress", settlement={})["accepted"]
    assert not send(
        "paid",
        settlement={"funds": [{"fund_no": "ABC", "amount": 1}, {"fund_no": "abc", "amount": 1}]},
    )["accepted"]
    assert not send("accepted", policy_no="unexpected")["accepted"]
    assert read()["receipts"] == []


def test_external_adjustment_and_missing_cash_are_independent(case):
    read, send = case
    for stage in ("four", "five"):
        assert send(stage)["accepted"]
    assert send(
        "assessment",
        settlement={"assessment": {"decision": "adjust", "amount": 2600, "reason": "数量复核调减"}},
    )["accepted"]
    assert send("approval", settlement={"approval": {"amount": 2600}})["accepted"]
    e = read()["evidence"]
    assert e["adjustment_amount"] == -70 and e["paid_amount"] is None and not e["verified"]
    assert send("paid", settlement={"funds": [{"fund_no": "PAY-01", "amount": 2600}]})["accepted"]
    assert read()["evidence"]["verified"]


def test_generated_receipts_follow_contract_schedule(case):
    from datetime import datetime

    read, send = case
    for stage in (
        "accepted",
        "issued",
        "progress",
        "four",
        "five",
        "assessment",
        "approval",
        "paid",
    ):
        assert send(stage)["accepted"]
    times = [datetime.fromisoformat(row["created_at"]) for row in read()["receipts"]]
    assert times == sorted(times)
    assert datetime.fromisoformat("2026-10-16T18:00:00+08:00") <= times[0]
    assert times[1] < datetime.fromisoformat("2026-10-19T00:00:00+08:00")
    assert times[2] >= datetime.fromisoformat("2026-10-23T18:00:00+08:00")


def test_legacy_local_receipts_replay_without_shifting_imported_times(case):
    read, send = case
    old = "2026-12-21T01:00:00+00:00"
    assert send("accepted", occurred_at=old)["accepted"]
    assert send("issued", occurred_at=old)["accepted"]
    assert send("progress", occurred_at=old)["accepted"]
    assert send("four", event_id="EXTERNAL-01", occurred_at=old)["accepted"]
    with store.transaction() as conn:
        raw = json.loads(conn.execute("SELECT payload FROM v3_proposals").fetchone()["payload"])
        raw.pop("recorded_at")
        raw["created_at"] = old
        for row in [raw["quote"], *raw["comparison"]["rows"][1:]]:
            row.pop("recorded_at")
            row.pop("valid_until")
            row.update(issued_at=old, expires_at="2026-12-22T01:00:00+00:00")
        conn.execute("UPDATE v3_proposals SET payload=?", (json.dumps(raw),))
    replay = read()
    assert replay == read()
    assert [row["created_at"][:10] for row in replay["receipts"]] == [
        "2026-10-16",
        "2026-10-16",
        "2026-10-23",
        "2026-12-21",
    ]
    assert replay["updated_at"] == old
    assert len(replay["evidence"]["fixings"]) == 4
    with store.transaction() as conn:
        for row in conn.execute("SELECT payload FROM v3_core_receipts").fetchall():
            assert json.loads(row["payload"])["occurred_at"] == old
