"""Staff-only research on isolated, versioned observations."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.research_v3_routes import router
from app.platform import research_v3 as r
from app.platform.portal_v3 import require_employee
from test_research_v3 import market


def bars(rows):
    with r.research.connection() as conn:
        for row in rows:
            day = row["date"]
            bar = {
                "date": day,
                "ticker": "c2701",
                "source_version": "release",
                "source_published_at": day + "T15:00:00+08:00",
                "first_seen_at": day + "T17:00:00+08:00",
                "settle_price": row["settlePrice"],
                "close_price": row["closePrice"],
            }
            conn.execute(
                "INSERT INTO market_daily_bars(id,ticker,trade_date,settle_price,close_price,origin_type,payload) "
                "VALUES (?,?,?,?,?,?,?)",
                (
                    day,
                    "c2701",
                    day,
                    row["settlePrice"],
                    row["closePrice"],
                    "verified",
                    json.dumps(bar),
                ),
            )


@pytest.fixture
def api():
    source = market()
    with r.research.connection() as conn:
        conn.execute(
            "INSERT INTO research_objects(id,kind,payload) VALUES (?,?,?)",
            (
                "CALENDAR-C2701",
                "v8_calendar",
                json.dumps({"ticker": "C2701", "dates": source["dates"]}),
            ),
        )
        series = {
            "id": "market.c2701.settlePrice",
            "name": "C2701",
            "field": "settlePrice",
            "kind": "market",
            "unit": "元/吨",
            "ticker": "c2701",
            "status": "available",
        }
        conn.execute(
            "INSERT INTO data_series(id,origin_type,payload) VALUES (?,?,?)",
            (series["id"], "verified", json.dumps(series)),
        )
    bars(source["rows"][:-5])
    user = {
        "id": "one",
        "project_id": "PRJ-001",
        "project_ids": ["PRJ-001"],
        "actions": ["read", "research", "team"],
    }
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_employee] = lambda: user
    with TestClient(app, base_url="http://testserver/api/v3/research/") as client:
        yield client, user


def post(client, path, **payload):
    response = client.post(path, json=payload)
    assert response.is_success, response.text[:220]
    return response.json()


def test_forecast_without_future_labels(api):
    client, user = api
    user["actions"].remove("team")
    assert client.get("catalog").json()["dates"]["C2701"][-1] == "2026-10-16"
    ds = post(client, "datasets", ticker="c2701")
    assert "holdout" not in ds and ds["target_dates"] == r.DATES
    run = post(client, "runs", dataset_id=ds["id"], settings={})
    changed = post(
        client,
        "runs",
        dataset_id=ds["id"],
        settings={"factors": ["level", "change", "gap", "risk"]},
    )
    assert run["id"] != changed["id"] and run["prediction"] != changed["prediction"]
    assert run["baseline"] == changed["baseline"] == 2208.8
    report = post(client, "reports", name="均价", conclusion="内部研究", run_id=run["id"])
    assert report["share_scope"] == "private" and not report["eligible"]
    assert not {"fixings", "actual", "holdout"}.intersection(report)
    path = f"runs/{run['id']}"
    before = client.get(path).json()
    assert client.post(path + "/replay").status_code == 409
    scenario = client.get(path + "/scenario")
    assert scenario.status_code == 200, scenario.text
    assert len(scenario.json()["items"]) == 6
    assert scenario.json()["run_id"] == run["id"]
    close = post(client, "datasets", price_field="closePrice")
    other = post(client, "runs", dataset_id=close["id"], settings={})
    assert client.get(f"runs/{other['id']}/scenario").status_code == 409
    bars(market()["rows"][-5:-1])
    assert client.post(path + "/replay").status_code == 409
    bars(market()["rows"][-1:])
    verification = post(client, path + "/replay")
    assert post(client, path + "/replay") == verification
    assert verification["actual"] == 2196.6 and verification["baseline_error"] == 12.2
    assert client.get(path).json() == before
    assert client.get("reports").json()["items"] == [report]
    assert "actual" not in client.get("reports/" + report["id"]).json()
    assert post(client, "runs", dataset_id=ds["id"], settings={})["prediction"] == run["prediction"]


def test_private_shared_and_project_visibility(api):
    client, user = api
    ds = post(client, "datasets")
    run = post(client, "runs", dataset_id=ds["id"], settings={})
    p = {"name": "研究", "run_id": run["id"], "conclusion": "研究说明"}
    private = post(client, "reports", **p)
    user["actions"].remove("team")
    assert client.post("reports", json={**p, "share_scope": "team"}).status_code == 403
    user.update(id="two", actions=["read", "research", "team"])
    assert client.get("reports").json()["items"] == []
    assert client.get("reports/" + private["id"]).status_code == 404
    assert client.get("runs/" + run["id"]).status_code == 404
    assert client.post("runs", json={"dataset_id": ds["id"], "settings": {}}).status_code == 404
    user["id"] = "one"
    shared = post(client, "reports", **p, share_scope="team")
    user["id"] = "two"
    assert client.get("reports").json()["items"] == [shared]
    assert client.get("reports/" + shared["id"]).is_success
    assert client.get("runs/" + run["id"]).is_success
    assert post(client, "runs", dataset_id=ds["id"], settings={})["prediction"] == run["prediction"]
    assert client.post("reports", json=p).status_code == 404
    user.update(project_id="PRJ-002", project_ids=["PRJ-002"])
    assert client.get("reports").json()["items"] == []
    assert client.get("reports/" + shared["id"]).status_code == 404
    user["actions"] = ["read", "sales"]
    for url in ("reports", "classic/reports", "catalog", "runs/" + run["id"] + "/scenario"):
        assert client.get(url).status_code == 403


def test_release_and_first_seen(api):
    client, _ = api
    body = {
        "name": "市场",
        "series_id": "market.c2701.settlePrice",
        "as_of": "2026-10-16T18:00:00+08:00",
    }
    with r.research.connection() as conn:
        bar = json.loads(
            conn.execute(
                "SELECT payload FROM market_daily_bars WHERE trade_date='2026-10-16'"
            ).fetchone()["payload"]
        )
        bar["first_seen_at"] = "2026-10-17T09:00:00+08:00"
        conn.execute(
            "UPDATE market_daily_bars SET payload=? WHERE trade_date='2026-10-16'",
            (json.dumps(bar),),
        )
    released = post(client, "classic/datasets", **body, availability_mode="source_published")
    available = post(client, "classic/datasets", **body, availability_mode="platform_available")
    assert released["observations"][-1]["date"] == "2026-10-16"
    assert available["observations"][-1]["date"] == "2026-10-15"
    assert client.post("datasets", json={}).status_code == 422
    with r.research.connection() as conn:
        bar["first_seen_at"] = "2026-10-16T17:00:00+08:00"
        bar["publication_time_precision"] = "unverified"
        conn.execute(
            "UPDATE market_daily_bars SET payload=? WHERE trade_date='2026-10-16'",
            (json.dumps(bar),),
        )
    assert client.post("datasets", json={}).status_code == 422


def test_classic_payout_and_test_exposure(api):
    client, user = api
    ds = post(
        client,
        "classic/datasets",
        name="价格",
        series_id="market.c2701.settlePrice",
        as_of="2026-10-16T18:00:00+08:00",
        availability_mode="platform_available",
    )
    factor = post(
        client,
        "classic/factors",
        name="比例",
        operator="expression",
        expression="ratio(value,lag(value,5))",
    )
    p = {
        "dataset_id": ds["id"],
        "name": "风险",
        "factor_ids": [factor["id"]],
        "model_id": "factor_ridge",
        "target": "payout",
        "policy_terms": {"strike": 2250, "quantity": 50},
    }
    run = post(client, "classic/runs", **p)
    assert run["status"] == "succeeded" and run["unit"] == "元"
    assert run["predictions"][-1]["actual"] == (2250 - 2207) * 50
    assert not run["validation"]["test_reused"]
    assert post(client, "classic/runs", **p)["validation"]["test_reused"]
    private = post(client, "classic/reports", run_id=run["id"], name="记录", conclusion="单日")
    shared = post(
        client,
        "classic/reports",
        run_id=run["id"],
        name="记录",
        conclusion="单日",
        share_scope="team",
    )
    user["id"] = "two"
    assert client.get("classic/reports/" + private["id"]).status_code == 403
    assert client.get("classic/reports").json()["items"] == [shared]
    user["actions"].remove("team")
    assert client.get("classic/reports").json()["items"] == []
    assert client.post("classic/runs", json=p).status_code == 403


def test_judgment_and_future_calendar_do_not_supply_prices(api, monkeypatch):
    from app.platform import decision

    client, user = api
    days = [f"2026-10-{d}" for d in range(26, 31)]
    calendar = {"ticker": "C2701", "dates": market()["dates"] + days}
    bars(market()["rows"][-5:])
    with r.research.connection() as conn:
        conn.execute(
            "UPDATE research_objects SET payload=? WHERE kind='v8_calendar'",
            (json.dumps(calendar),),
        )

    def lookup(conn, actor, key):
        assert actor["id"] == user["id"] and key == "judgment"
        return {"ticker": "C2701", "as_of": "2026-10-23"}

    monkeypatch.setattr(decision, "judgment", lookup)
    catalog = client.get("catalog").json()
    assert catalog["dates"]["C2701"][-1] == "2026-10-23"
    assert (catalog["default_ticker"], catalog["default_cutoff"]) == ("C2701", "2026-10-16")
    assert client.post("datasets", json={"judgment_id": "judgment"}).status_code == 409
    sample = post(client, "datasets", judgment_id="judgment", cutoff="2026-10-23")
    assert sample["target_dates"] == days
    run = post(client, "runs", dataset_id=sample["id"], settings={})
    report = post(client, "reports", name="预计均价", run_id=run["id"], conclusion="待验证")
    assert report["judgment_id"] == "judgment" and "actual" not in report
    assert client.get("runs/" + run["id"] + "/scenario").status_code == 409
    assert client.post("runs/" + run["id"] + "/replay").status_code == 409


def test_import_preview_bound_to_project_and_content(api):
    _, user = api
    source = {
        "source_id": "supply",
        "source_uri": "https://example.org/supply",
        "source_revision": "rev",
        "name": "产量",
        "source_published_at": "2026-10-16T15:00:00+08:00",
        "kind": "supply_demand",
        "period_type": "MY",
        "unit": "吨",
        "rows": [
            {
                "entity_code": "CN",
                "metric": "production",
                "marketing_year": "2025/26",
                "period_start": "2025-10-01",
                "period_end": "2026-09-30",
                "value": 30,
            }
        ],
    }
    preview = r.research.import_data(source, user)
    confirmed = {**source, "mode": "confirm", "content_hash": preview["content_hash"]}
    with pytest.raises(ValueError, match="重新预览"):
        r.research.import_data({**confirmed, "name": "其他"}, user)
    r.research.import_data(confirmed, user)
    assert r.research.import_data(confirmed, user)["duplicate"]
    assert len(r.research.imported_data(user)) == 1
    user.update(project_id="PRJ-002", project_ids=["PRJ-002"])
    assert not r.research.imported_data(user)
    with pytest.raises(ValueError, match="重新预览"):
        r.research.import_data(confirmed, user)
    assert r.research.import_data(source, user)["status"] == "preview"


def test_upgrade_timing_mapping_is_version_bound_and_preserves_forecast(api):
    client, _ = api
    fresh = post(client, "datasets")
    version = post(client, "runs", dataset_id=fresh["id"], settings={})
    with r.research.connection() as conn:
        bar = json.loads(
            conn.execute(
                "SELECT payload FROM market_daily_bars WHERE trade_date='2026-10-16'"
            ).fetchone()["payload"]
        )
        bar.update(
            id="c2701-2026-10-16",
            trade_date=bar["date"],
            seed_batch="initial",
            source_published_at=None,
            first_seen_at="2026-10-23T17:00:00+08:00",
        )
        mapping = {
            "basis": "历史可得时点假设",
            "entries": {
                bar["id"]: {
                    **bar,
                    "published_at": "2026-10-16T15:00:00+08:00",
                    "available_at": "2026-10-16T17:00:00+08:00",
                }
            },
        }
        conn.execute(
            "UPDATE market_daily_bars SET payload=? WHERE trade_date='2026-10-16'",
            (json.dumps(bar),),
        )
        conn.execute(
            "INSERT INTO research_objects(id,kind,payload) VALUES(?,?,?)",
            ("AVAILABILITY-CORN-20261029", "v8_availability", json.dumps(mapping)),
        )
    upgraded = post(client, "datasets")
    assert fresh["content_hash"] == upgraded["content_hash"]
    restored = post(client, "runs", dataset_id=upgraded["id"], settings={})
    assert restored["prediction"] == version["prediction"]
    with r.research.connection() as conn:
        original = json.loads(
            conn.execute(
                "SELECT payload FROM market_daily_bars WHERE trade_date='2026-10-16'"
            ).fetchone()["payload"]
        )
        assert original == bar
        original["source_version"] = "replacement"
        conn.execute(
            "UPDATE market_daily_bars SET payload=? WHERE trade_date='2026-10-16'",
            (json.dumps(original),),
        )
    assert client.post("datasets", json={}).status_code == 422
    assert client.get("runs/" + version["id"]).json()["prediction"] == version["prediction"]


def test_historical_validation_checks_its_own_data_cutoff(api):
    client, _ = api
    first_origin = market()["dates"][-46]
    with r.research.connection() as conn:
        bar = json.loads(
            conn.execute(
                "SELECT payload FROM market_daily_bars WHERE trade_date=?", (first_origin,)
            ).fetchone()["payload"]
        )
        bar["first_seen_at"] = "2026-10-16T09:00:00+08:00"
        conn.execute(
            "UPDATE market_daily_bars SET payload=? WHERE trade_date=?",
            (json.dumps(bar), first_origin),
        )
    ds = post(client, "datasets")
    response = client.post("runs", json={"dataset_id": ds["id"], "settings": {}})
    assert response.status_code == 422 and "验证窗口" in response.text


def test_author_only_prediction_reference_rechecks_judgment_and_terms(api):
    from fastapi import HTTPException
    from app.platform import catalog_v8

    client, user = api
    judgment = {
        "id": "J-1",
        "project_id": user["project_id"],
        "owner_id": user["id"],
        "as_of": "2026-10-16",
        "ticker": "C2701",
        "materials": [{"available_at": "2026-10-16T16:30:00+08:00"}],
    }
    with r.research.connection() as conn:
        conn.execute(
            "INSERT INTO research_objects(id,kind,payload) VALUES (?,?,?)",
            ("J-1", "v8_judgment", json.dumps({**judgment, "_hash": r.record_hash(judgment)})),
        )
        product = catalog_v8.bases(conn, user["project_id"])[0]["product"]
    sample = post(client, "datasets", judgment_id="J-1")
    run = post(client, "runs", dataset_id=sample["id"], settings={})
    report = post(
        client, "reports", name="业务研判", conclusion="预测", run_id=run["id"], share_scope="team"
    )
    with r.research.connection() as conn:

        def ref(actor, terms):
            return r.prediction_reference(conn, actor, report["id"], terms)

        assert ref(user, product) == {
            "report_id": report["id"],
            "run_id": run["id"],
            "version": 1,
            "judgment_id": "J-1",
        }
        for override in (
            {"price_field": "closePrice"},
            {"source_version": "changed"},
            {"fixing_dates": []},
            {"ticker": "C2611"},
            {"as_of": "2026-10-15"},
            {"cutoff_at": "2026-10-16T17:00:00+08:00"},
        ):
            with pytest.raises(HTTPException) as exc:
                ref(user, {**product, **override})
            assert exc.value.status_code == 409
        for override in ({"id": "two"}, {"actions": ["read", "sales"]}, {"project_id": "PRJ-002"}):
            with pytest.raises(HTTPException) as exc:
                ref({**user, **override}, product)
            assert exc.value.status_code in (403, 404)
        conn.execute("DELETE FROM research_objects WHERE id='J-1'")
        with pytest.raises(HTTPException) as exc:
            ref(user, product)
        assert exc.value.status_code == 404


@pytest.mark.parametrize("classic", [False, True], ids=["forecast", "classic"])
def test_two_employee_sessions_private_shared_and_revoked(
    api, monkeypatch, classic, employee_credentials
):
    """Exercise real request authorization against the per-test SQL fixture only."""
    from app.core.config import get_settings
    from app.platform import portal_v3, store

    client, _ = api
    client.app.dependency_overrides.clear()
    monkeypatch.setattr(get_settings(), "app_env", "demo")
    prefix = "classic/" if classic else ""
    path = prefix + "reports"
    sessions = {}
    for employee in ("EMP-001", "EMP-002", "EMP-004"):
        with store.transaction() as conn:
            conn.execute(
                "UPDATE v8_employees SET actions=? WHERE employee_id=?",
                (json.dumps(["read", "research", "team"]), employee),
            )
        sessions[employee] = "Bearer " + portal_v3.issue(**employee_credentials(employee))["token"]

    def issue_reports(employee):
        client.headers["Authorization"] = sessions[employee]
        if classic:
            dataset = post(
                client,
                prefix + "datasets",
                name="行情",
                series_id="market.c2701.settlePrice",
                as_of="2026-10-16T18:00:00+08:00",
            )
            run = post(client, prefix + "runs", name="单日", dataset_id=dataset["id"])
        else:
            dataset = post(client, "datasets")
            run = post(client, "runs", dataset_id=dataset["id"], settings={})
        payload = {"run_id": run["id"], "name": "均价", "conclusion": "复核"}
        private = post(client, path, **payload)
        shared = post(client, path, **payload, share_scope="team")
        assert private["share_scope"] == "private" and shared["share_scope"] == "team"
        return private["id"], shared["id"]

    first, second = issue_reports("EMP-001"), issue_reports("EMP-002")
    for employee, own, peer in (("EMP-001", first, second), ("EMP-002", second, first)):
        client.headers["Authorization"] = sessions[employee]
        items = client.get(path).json()["items"]
        assert {row["id"] for row in items} == {*own, peer[1]}
        assert client.get(path + "/" + peer[0]).status_code in (403, 404)
        assert client.get(path + "/" + own[0]).is_success
        assert client.get(path + "/" + peer[1]).is_success
        assert "execution_mode" not in json.dumps(items)
    with store.transaction() as conn:
        conn.execute(
            "UPDATE v8_employees SET actions=? WHERE employee_id='EMP-002'",
            (json.dumps(["read", "research"]),),
        )
    assert {row["id"] for row in client.get(path).json()["items"]} == set(second)
    assert client.get(path + "/" + first[1]).status_code in (403, 404)
    client.headers["Authorization"] = sessions["EMP-004"]
    assert client.get(path + "?project_id=PRJ-001").status_code == 403
    assert client.get(path + "?project_id=PRJ-002").json()["items"] == []
    for key in (*first, *second):
        assert client.get(path + "/" + key + "?project_id=PRJ-002").status_code in (403, 404)


def test_frozen_source_links_redacted_after_checks_without_rewriting_history(api):
    client, user = api
    public = "https://example.org/corn.pdf"
    sensitive = public + "?temporary=historicalMarker"
    frozen = post(
        client,
        "classic/datasets",
        name="价格时点",
        series_id="market.c2701.settlePrice",
        as_of="2026-10-16T18:00:00+08:00",
        availability_mode="platform_available",
    )
    frozen["series"]["source_uri"] = sensitive
    frozen["observations"][0]["source_uri"] = sensitive
    frozen["observations"][1]["source_uri"] = public
    frozen["content_hash"] = r.research._hash(
        {k: frozen[k] for k in ("query", "series", "observations")}
    )
    original = json.dumps(frozen)
    with r.research.connection() as conn:
        conn.execute("UPDATE research_objects SET payload=? WHERE id=?", (original, frozen["id"]))
    run = post(client, "classic/runs", name="日行情", dataset_id=frozen["id"])
    private = post(client, "classic/reports", name="个人", conclusion="仅供研究", run_id=run["id"])
    shared = post(
        client,
        "classic/reports",
        name="共享",
        conclusion="版本核对",
        run_id=run["id"],
        share_scope="team",
    )
    paths = [
        ("datasets", frozen["id"]),
        ("runs", run["id"]),
        ("reports", private["id"]),
        ("reports", shared["id"]),
    ]
    for payload in (run, private, shared):
        assert "historicalMarker" not in json.dumps(payload)
        assert public in json.dumps(payload)
    for collection, key in paths:
        for path in (collection, collection + "/" + key):
            response = client.get("classic/" + path)
            assert response.is_success and "historicalMarker" not in response.text
            assert public in response.text
    user["id"] = "two"
    assert client.get("classic/reports/" + private["id"]).status_code == 403
    public_view = client.get("classic/reports/" + shared["id"]).json()
    visible = public_view["run_snapshot"]["dataset_snapshot"]
    assert "source_uri" not in visible["series"] and "source_uri" not in visible["observations"][0]
    assert visible["observations"][1]["source_uri"] == public
    assert visible["content_hash"] == frozen["content_hash"]
    with r.research.connection() as conn:

        def raw(key):
            return conn.execute(
                "SELECT payload FROM research_objects WHERE id=?", (key,)
            ).fetchone()["payload"]

        assert raw(frozen["id"]) == original
        full_run = json.loads(raw(run["id"]))
        assert full_run["dataset_snapshot"] == frozen
        full_report = json.loads(raw(shared["id"]))
        assert full_report["run_snapshot"] == full_run
        assert public_view["input_hash"] == full_report["input_hash"] == r.research._hash(full_run)
