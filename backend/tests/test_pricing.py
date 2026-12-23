"""Option-pricing boundary tests. SQL is always isolated by conftest."""

import json
from copy import deepcopy
from email.message import Message
from io import BytesIO

import pytest
from pricing_fixtures import api as api
from pricing_fixtures import login, post

from app.core.config import get_settings
from app.platform import pricing, store


REQUEST = {
    "instrument_id": "corn",
    "strike_price": 120,
    "quantity": 2,
    "observation_days": 1,
    "expense_rate": 0.2,
    "risk_free_rate": 0,
}
INSTRUMENT = {
    "instrument_id": "corn",
    "name": "玉米",
    "symbol": "C2609",
    "unit": "吨",
    "source_label": "历史收盘价，波动率为假设",
}
MODEL = {"paths": 50000, "trading_days": 252, "seed": 42}
MARKET = {**INSTRUMENT, "initial_price": 100, "volatility": 0, "as_of": "2025-12-30"}
PLAN = {
    "mean_payout": 40,
    "pure_premium": 40,
    "premium": 50,
    "premium_rate": 50 / 240,
    "payout_probability": 1,
}


@pytest.fixture
def service(monkeypatch):
    quote = {
        "input": REQUEST,
        "market": MARKET,
        "model": dict(MODEL),
        "elapsed_ms": 1.75,
        "calculated_at": "2026-12-19T14:09:18.558834123Z",
        "result": {
            "a": dict(PLAN),
            "b": dict(PLAN),
            "sum_insured": 240,
            "term_years": 1 / 252,
            "discount_factor": 1,
            "examples": [{"prices": [100, 100], "payout_a": 40, "payout_b": 40}],
            "band": [{"day": i, "low": 100, "median": 100, "high": 100} for i in (0, 1)],
        },
    }
    data = deepcopy(
        {
            "instruments": {"instruments": [INSTRUMENT], "model": MODEL},
            "health": {"version": "v1", "instruments": 1},
            "markets/corn": {**MARKET, "initial_price": 99},
            "quotes": quote,
        }
    )

    def request(path, body=None):
        if path == "quotes":
            assert json.loads(body) == data.get("expected_input", REQUEST)
        else:
            assert body is None
        return data[path]

    monkeypatch.setattr(pricing, "_request", request)
    return data


def test_quote_uses_post_snapshot_and_keeps_contract_separate(api, service, monkeypatch):
    assert api.get("pricing/health").json() == service["health"]
    assert api.get("pricing/markets/corn").json()["initial_price"] == 99
    report = post(api, "pricing/quotes", **REQUEST)
    assert report["market"] == MARKET and report["result"] == service["quotes"]["result"]
    assert report["model"] == MODEL and report["model_version"] == "v261220"
    assert report["input"] == REQUEST and report["report_id"].startswith("PRICE-")
    assert "_actor_id" not in report
    service["instruments"]["instruments"][0]["symbol"] = "C2705"
    service["quotes"]["market"]["symbol"] = "C2705"
    latest = post(api, "pricing/quotes", **REQUEST)
    assert latest["market"]["symbol"] == "C2705"
    monkeypatch.setattr(pricing, "_request", lambda *a: pytest.fail("历史读取不得请求上游"))
    assert api.get("pricing/reports/" + report["report_id"]).json() == report
    listing = api.get("pricing/reports?limit=1").json()["items"]
    assert len(listing) == 1 and listing[0]["report_id"] == latest["report_id"]
    assert "examples" not in listing[0]["result"] and "band" not in listing[0]["result"]
    assert not api.get("pricing/evaluations").json()["items"]
    assert not api.get("pricing/selections").json()["items"]


def test_authorization_scope_and_corrupt_record(api, service):
    login(api, "research")
    one = post(api, "pricing/quotes", **REQUEST)
    detail = "pricing/reports/" + one["report_id"]
    login(api, "other")
    assert api.get(detail + "?project_id=PRJ-002").status_code == 404
    assert not api.get("pricing/reports?project_id=PRJ-002").json()["items"]
    assert api.post("pricing/quotes?project_id=PRJ-001", json=REQUEST).status_code == 403
    login(api, "sales")
    for url in (
        "pricing/health",
        "pricing/instruments",
        "pricing/markets/corn",
        "pricing/reports",
        detail,
    ):
        assert api.get(url).status_code == 403
    assert api.post("pricing/quotes", json=REQUEST).status_code == 403
    api.headers.pop("Authorization")
    assert api.get(detail).status_code == 401
    login(api, "research")
    with store.transaction() as db:
        db.execute(
            "UPDATE research_objects SET payload=json_set(payload,'$.model.seed',123) WHERE id=?",
            (one["report_id"],),
        )
    assert api.get(detail).status_code == 409
    assert api.get("pricing/reports").json() == {"items": [], "invalid_count": 1}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("url", "https://untrusted.invalid"),
        ("planned_tons", 30),
        ("seed", 42),
        ("volatility", 0.2),
        ("quantity", "2"),
        ("quantity", True),
        ("quantity", 1.234),
        ("quantity", 0),
        ("quantity", 1000001),
        ("strike_price", 0),
        ("strike_price", 0.001),
        ("observation_days", 1.0),
        ("observation_days", 253),
        ("expense_rate", 0.3001),
        ("risk_free_rate", -0.1001),
        ("risk_free_rate", 0.01234),
        ("instrument_id", "../health"),
        ("instrument_id", None),
    ],
)
def test_closed_six_field_contract(api, key, value, monkeypatch):
    monkeypatch.setattr(
        pricing, "_request", lambda *a: pytest.fail("invalid request reached upstream")
    )
    response = api.post("pricing/quotes", json={**REQUEST, key: value})
    assert response.status_code == 422 and "untrusted" not in response.text


def test_raw_body_and_query_controls(api, monkeypatch):
    monkeypatch.setattr(pricing, "_request", lambda *a: pytest.fail("unexpected network request"))
    for body, status in [
        (b"{", 400),
        (b" " * 16385, 413),
        (b"{}", 422),
        (b'{"quantity":1,"quantity":2}', 400),
        (
            json.dumps(REQUEST)
            .replace('"quantity": 2', '"quantity": 2.00000000000000001')
            .encode(),
            422,
        ),
    ]:
        assert (
            api.post(
                "pricing/quotes", headers={"Content-Type": "application/json"}, content=body
            ).status_code
            == status
        )
    assert api.post("pricing/quotes", content=b"{}").status_code == 415
    assert api.get("pricing/instruments?url=invalid").status_code == 422
    assert api.get("pricing/markets/a.b").status_code == 422
    assert api.get("pricing/health?project_id=PRJ-002&project_id=PRJ-001").status_code == 422


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("input", "quantity"), 1),
        (("market", "unit"), "千克"),
        (("market", "symbol"), "OTHER"),
        (("market", "as_of"), "2025-02-30"),
        (("model", "seed"), 9),
        (("market", "source_label"), "https://secret.invalid"),
        (("result", "band", 1, "high"), 99),
        (("result", "band", 0, "day"), 1),
        (("result", "examples", 0, "prices"), [100]),
        (("result", "examples", 0, "payout_b"), 41),
        (("result", "a", "premium"), 51),
        (("result", "b", "mean_payout"), float("nan")),
        (("result", "b", "payout_probability"), 1.1),
        (("result", "discount_factor"), 0.5),
        (("result", "a", "premium_rate"), "0.20"),
        (("calculated_at",), "incorrect"),
    ],
)
def test_invalid_response_never_archived(api, service, path, value):
    item = service["quotes"]
    for key in path[:-1]:
        item = item[key]
    item[path[-1]] = value
    response = api.post("pricing/quotes", json=REQUEST)
    assert response.status_code == 502 and "secret" not in response.text
    assert not api.get("pricing/reports").json()["items"]


@pytest.mark.parametrize(
    ("status", "expected"), [(302, 502), (404, 404), (500, 502), (502, 502), (503, 503), (504, 504)]
)
def test_transport_does_not_expose_credentials_or_follow_redirects(
    api, monkeypatch, status, expected
):
    class Transport:
        def request(self, method, path, body, headers):
            assert (method, path) == ("GET", "/api/v1/health")
            assert headers == {"Accept": "application/json"}

        def close(self):
            pass

        def getresponse(self):
            response = BytesIO(b"secret")
            response.headers = Message()
            response.headers["Location"] = "https://secret.invalid"
            response.status = status
            return response

    monkeypatch.setattr(pricing, "_connection", lambda timeout: Transport())
    response = api.get("pricing/health")
    assert response.status_code == expected and "secret" not in response.text


def test_unconfigured_unreachable_timeout(api, monkeypatch):
    monkeypatch.setattr(get_settings(), "pricing_service_url", None)
    assert api.get("pricing/health").json()["detail"]["code"] == "PRICING_UNCONFIGURED"
    monkeypatch.setattr(get_settings(), "pricing_service_url", "http://user:secret@invalid")
    assert api.get("pricing/health").status_code == 503
    for problem, status in [(TimeoutError, 504), (ConnectionError, 502)]:

        def unavailable(timeout):
            raise problem("secret")

        monkeypatch.setattr(pricing, "_connection", unavailable)
        response = api.post("pricing/quotes", json=REQUEST)
        assert response.status_code == status and "secret" not in response.text


def test_two_days_distinguish_averaging_rules(api, service):
    from math import exp, sqrt

    message = service["quotes"]
    # A single trial visits 90 and 150 after day zero. With strike 120,
    # A has no loss; B pays the positive 30 gap on one of two days for two tons.
    message["input"] = {**REQUEST, "observation_days": 2}
    service["expected_input"] = message["input"]
    service["instruments"]["model"]["paths"] = 1
    message["model"]["paths"] = 1
    message["market"]["volatility"] = 0.2
    result = message["result"]
    result["term_years"] = 2 / 252
    result["examples"] = [{"prices": [100, 90, 150], "payout_a": 0, "payout_b": 30}]
    result["a"] = {k: 0 for k in PLAN}
    result["b"] = {
        "mean_payout": 30,
        "pure_premium": 30,
        "premium": 37.5,
        "premium_rate": 37.5 / 240,
        "payout_probability": 1,
    }
    result["band"] = []
    for day in range(3):
        s = 0.2 * sqrt(day / 252)
        result["band"].append(
            {
                "day": day,
                "low": 100 * exp(-s * s / 2 - 1.6448536269514722 * s),
                "median": 100 * exp(-s * s / 2),
                "high": 100 * exp(-s * s / 2 + 1.6448536269514722 * s),
            }
        )
    saved = post(api, "pricing/quotes", **message["input"])
    assert saved["result"] == result
    result["b"]["payout_probability"] = 0
    assert api.post("pricing/quotes", json=message["input"]).status_code == 502


@pytest.mark.parametrize(
    "raw",
    [
        b"not a response",
        b'{"status":"ok","data":null}',
        b'{"status":"ok","status":"error","data":{"version":"v1","instruments":1}}',
        b'{"status":"error","error":{"message":"secret"}}',
        b"X" * (1024 * 1024 + 1),
    ],
)
def test_invalid_transport_envelope_is_sanitized(api, monkeypatch, raw):
    class Adapter:
        def request(self, *args):
            pass

        def getresponse(self):
            response = BytesIO(raw)
            response.headers = Message()
            response.headers["Content-Type"] = "application/json"
            response.status = 200
            return response

        def close(self):
            pass

    monkeypatch.setattr(pricing, "_connection", lambda timeout: Adapter())
    response = api.get("pricing/health")
    assert response.status_code == 502 and "secret" not in response.text


def test_planned_tons_are_versioned_independently_of_pricing_reports(api, service):
    scope = {"region": "黑龙江省·绥化市", "sale_period": "2026-10", "planned_tons": 100}
    row = {"basis_id": "BASIS-2250", "insured_tons": 100}
    for value in (0, 50.5, 1000001, True, "100"):
        assert (
            api.post(
                "quotes", json={**scope, **row, "planned_tons": value, "request_id": "invalid"}
            ).status_code
            == 422
        )
    assert (
        api.post(
            "quotes", json={**scope, **row, "planned_tons": 49, "request_id": "bad"}
        ).status_code
        == 409
    )
    report = post(api, "pricing/quotes", **REQUEST)
    other = {}
    for index, (planned, insured) in enumerate(((100, 100), (125, 50)), 1):
        scope["planned_tons"] = planned
        row["insured_tons"] = insured
        quote = post(api, "quotes", request_id=f"q{index}", **scope, **row)
        selected = {
            **scope,
            **row,
            **{k: quote[k] for k in ("product_version", "terms_version", "guarantee_price")},
        }
        comparison = {
            **scope,
            "settlement_price": 2200,
            "local_price": 2100,
            "rows": [{**row, "quote_id": quote["quote_id"]}],
        }
        body = {
            **other,
            "request_id": f"p{index}",
            "selected": selected,
            "quote_id": quote["quote_id"],
            "comparison": comparison,
        }
        assert (
            api.post("proposals", json={**body, "selection_id": report["report_id"]}).status_code
            == 409
        )
        saved = post(api, "proposals", **body)
        assert saved["version"] == index and saved["quote"]["planned_tons"] == planned
        assert saved["quote"]["premium"] == 60 * insured
        assert saved["selection"] is None
        other = {"proposal_id": saved["proposal_id"], "expected_version": index}
    first = api.get("proposals/" + saved["proposal_id"] + "/1").json()
    assert first["quote"]["planned_tons"] == 100 and first["quote"]["premium"] == 6000
