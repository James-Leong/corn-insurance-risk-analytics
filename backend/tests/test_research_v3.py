"""Independent market fixture and API checks. The shared DB is never needed."""

import json
import math
from datetime import date, timedelta

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.research_v3_routes import router
from app.platform import research_v3 as r
from app.platform.portal_v3 import require_employee


def market():
    days = [date(2026, 10, 23) - timedelta(days=i) for i in reversed(range(215))]
    dates = [
        d.isoformat()
        for d in days
        if d.weekday() < 5 and not date(2026, 10, 1) <= d <= date(2026, 10, 7)
    ]
    values = [2300 + 30 * math.sin(i / 4) - i * 0.5 + i % 5 for i in range(len(dates))]
    values[-10:] = [2201, 2213, 2217, 2206, 2207, 2189, 2189, 2190, 2203, 2212]
    rows = [
        {"date": d, "settlePrice": v, "closePrice": v + 4}
        for d, v in zip(dates, values, strict=True)
    ]
    return {"dates": dates, "rows": rows, "data_version": "unit-fixture"}


def test_real_computation_and_parameter_effects():
    frozen = r.freeze(market(), r.Sample())

    def calculate(**kwargs):
        return r.calculate(r.public_sample(frozen), r.Settings(**kwargs))

    default = calculate()
    assert default == calculate()
    for change in (
        {"factors": ["change", "risk"]},
        {"window": 14},
        {"alpha": 50},
        {"model_id": "knn"},
        {"model_id": "knn", "neighbors": 2},
    ):
        updated = calculate(**change)
        assert default["prediction"] != updated["prediction"]
        assert updated["metrics"]["baseline"] == default["metrics"]["baseline"]
        assert [v["start"] for v in updated["validation"]] == [
            v["start"] for v in default["validation"]
        ]
    assert (
        calculate(model_id="knn", neighbors=2)["prediction"]
        != calculate(model_id="knn")["prediction"]
    )
    assert default["baseline"] == 2208.8
    assert r.reveal(frozen)["actual"] == 2196.6
    assert default["factor_values"] == pytest.approx(
        {"level": 2207, "gap": -1.8, "change": 2207 - frozen["history"][-6]["value"]}
    )
    for key, group in [("prediction", "model"), ("baseline", "baseline")]:
        assert default["metrics"][group]["mae"] == round(
            sum(abs(v[key] - v["actual"]) for v in default["validation"]) / 8, 4
        )


@pytest.mark.parametrize("model", ["ridge", "knn"])
def test_future_and_validation_labels_are_excluded(model):
    data = market()
    s = r.Settings(model_id=model)
    frozen = r.freeze(data, r.Sample())
    before = r.calculate(frozen, s)
    for row in data["rows"][-5:]:
        row["settlePrice"] += 500
    changed = r.freeze(data, r.Sample())
    assert frozen["content_hash"] == changed["content_hash"]
    assert r.calculate(changed, s) == before
    assert r.reveal(changed)["actual"] != r.reveal(frozen)["actual"]
    # Mutate the first validation label and all later prices, including later folds.
    first = before["validation"][0]
    for row in changed["history"]:
        if row["date"] >= first["start"]:
            row["value"] += 500
    new = r.calculate(changed, s)["validation"][0]
    assert first["prediction"] == new["prediction"]
    assert first["baseline"] == new["baseline"]
    assert first["actual"] != new["actual"]
    for v in before["validation"]:
        assert (
            v["last_training_origin"]
            < v["training_end"]
            < v["start"]
            < v["end"]
            <= frozen["cutoff"]
        )


def test_bad_samples_and_parameters():
    data = market()
    data["rows"][-6]["settlePrice"] = None
    with pytest.raises(ValueError, match="缺失"):
        r.freeze(data, r.Sample())
    data["rows"].pop(-6)
    with pytest.raises(ValueError, match="交易日历"):
        r.freeze(data, r.Sample())
    with pytest.raises(ValueError, match="至少需要"):
        r.calculate(r.freeze(market(), r.Sample(start_date=date(2026, 10, 12))), r.Settings())
    for values in [
        {"neighbors": 3},
        {"factors": []},
        {"factors": ["level", "level"]},
        {"window": 0},
        {"folds": 21},
        {"alpha": float("nan")},
    ]:
        with pytest.raises(ValidationError):
            r.Settings(**values)


def test_employee_flow_and_scope(monkeypatch):
    monkeypatch.setattr(
        r, "MARKET_HASHES", {ticker: r.research._hash(market()) for ticker in ["C2701", "C2611"]}
    )
    with r.research.connection() as conn:
        for ticker in ["C2701", "C2611"]:
            conn.execute(
                "INSERT INTO research_objects (id,kind,payload) VALUES (?,?,?)",
                ("UQER-" + ticker, "v3_market", json.dumps(market())),
            )
    app = FastAPI()
    app.include_router(router, prefix="")
    user = {
        "id": "author",
        "project_id": "PRJ-001",
        "project_ids": ["PRJ-001"],
        "actions": ["read", "research", "team"],
    }
    app.dependency_overrides[require_employee] = lambda: user
    client = TestClient(app, base_url="http://testserver/api/v3/research/")
    assert client.get("catalog").status_code == 200
    for field in ["settlePrice", "closePrice"]:
        # Archived snapshots retain their historical labels but cannot create new forecasts.
        dataset = r.dataset(r.Sample(price_field=field), "PRJ-001")
        assert "holdout" not in dataset
        body = {"dataset_id": dataset["id"], "settings": {}}
        assert client.post("runs", json=body).status_code == 422
        run = r.experiment(r.Run(**body), "PRJ-001")
        assert "actual" not in run and "fixings" not in run
        assert client.get("runs/" + run["id"]).json()["dataset"] == dataset
        replay = client.get("runs/" + run["id"] + "/replay").json()
        proposal = {"run_id": run["id"], "name": "测算", "conclusion": "仅供研究"}
        assert client.post("reports", json={**proposal, "prediction": 1}).status_code == 422
        report = r.report(r.Report(**proposal), "PRJ-001")
        assert report["actual"] == replay["actual"]
        assert report["eligible"] == (field == "settlePrice")
        key = report["id"]
        archived = client.get("reports/" + key).json()
        assert archived["validation"] == run["validation"]
        assert archived["kind"] == "replay" and not archived["eligible"]
        assert client.get("runs/" + run["id"] + "/scenario").status_code == 409
        if report["eligible"]:
            assert r.report_for_proposal("PRJ-001", key) == report
        else:
            with pytest.raises(HTTPException) as exc:
                r.report_for_proposal("PRJ-001", key)
            assert exc.value.status_code == 422
        with pytest.raises(HTTPException) as exc:
            r.report_for_proposal("PRJ-002", key)
        assert exc.value.status_code == 404
    assert len(client.get("reports").json()["items"]) == 2
    user["actions"] = ["read"]
    assert client.get("reports").status_code == 403
    assert client.post("runs", json=body).status_code == 403
    user.update(project_id="PRJ-002", project_ids=["PRJ-002"], actions=["read", "research", "team"])
    assert client.get("reports").json()["items"] == []
    assert client.get("reports/" + key).status_code == 404


@pytest.mark.parametrize(
    "settings",
    [
        {"alpha": None},
        {"alpha": False},
        {"neighbors": True, "model_id": "knn"},
        {"window": "5"},
        {"model_id": "ridge", "unknown": 1},
        {"folds": 5.5},
    ],
)
def test_strict_parameters(settings):
    with pytest.raises(ValidationError):
        r.Settings(**settings)


def test_invalid_dates_and_missing_market():
    for value in (False, 0, "2026-02-29", "2026-10-16T00:00:00"):
        with pytest.raises(ValidationError):
            r.Sample(cutoff=value)
    with pytest.raises(ValueError, match="晚于"):
        r.freeze(market(), r.Sample(start_date=date(2026, 10, 19)))
    with pytest.raises(HTTPException) as caught:
        r.catalog()
    assert caught.value.status_code == 404
    with pytest.raises(HTTPException) as caught:
        r.dataset(r.Sample(), "PRJ-001")
    assert caught.value.status_code == 404


def test_pinned_source_and_frozen_payload(monkeypatch):
    data = market()
    monkeypatch.setitem(r.MARKET_HASHES, "C2701", r.research._hash(data))
    with r.research.connection() as conn:
        conn.execute(
            "INSERT INTO research_objects (id,kind,payload) VALUES (?,?,?)",
            ("UQER-C2701", "v3_market", json.dumps(data)),
        )
    assert set(r.catalog()["dates"]) == {"C2701"}
    ds = r.dataset(r.Sample(), "PRJ-001")
    assert "_record_hash" not in ds
    body = r.Run(dataset_id=ds["id"], settings=r.Settings())
    with pytest.raises(HTTPException) as caught:
        r.experiment(body, "PRJ-002")
    assert caught.value.status_code == 404

    # Both new snapshots and replays require the pinned release to be intact.
    original = json.dumps(data)
    data["rows"][0]["closePrice"] += 10
    with r.research.connection() as conn:
        conn.execute(
            "UPDATE research_objects SET payload=? WHERE id=?", (json.dumps(data), "UQER-C2701")
        )
    with pytest.raises(HTTPException) as caught:
        r.preview(r.Sample())
    assert caught.value.status_code == 409
    with pytest.raises(HTTPException) as caught:
        r.experiment(body, "PRJ-001")
    assert caught.value.status_code == 409
    with r.research.connection() as conn:
        conn.execute("UPDATE research_objects SET payload=? WHERE id=?", (original, "UQER-C2701"))
    run = r.experiment(body, "PRJ-001")
    assert r.experiment(body, "PRJ-001")["prediction"] == run["prediction"]
    saved = r.report(r.Report(name="验证", conclusion="历史回放", run_id=run["id"]), "PRJ-001")
    assert r.report_for_proposal("PRJ-001", saved["id"]) == saved

    with r.research.connection() as conn:
        stored = json.loads(
            conn.execute("SELECT payload FROM research_objects WHERE id=?", (ds["id"],)).fetchone()[
                "payload"
            ]
        )
        stored["holdout"][0]["value"] += 100
        conn.execute(
            "UPDATE research_objects SET payload=? WHERE id=?", (json.dumps(stored), ds["id"])
        )
    for operation in (
        lambda: r.report_for_proposal("PRJ-001", saved["id"]),
        lambda: r.detail("report", saved["id"], "PRJ-001"),
        lambda: r.replay(run["id"], "PRJ-001"),
        lambda: r.experiment(body, "PRJ-001"),
    ):
        with pytest.raises(HTTPException) as caught:
            operation()
        assert caught.value.status_code == 409


def test_legacy_hash_and_consistency():
    ds = {**r.freeze(market(), r.Sample()), "id": "D", "project_id": "A", "version": 1}
    assert r.unpack(json.dumps(ds), "dataset", "D", "A", lambda *_: market()) == ds
    ds["history"][0]["value"] += 1
    with pytest.raises(HTTPException) as caught:
        r.unpack(json.dumps(ds), "dataset", "D", "A", lambda *_: market())
    assert caught.value.status_code == 409
    # The JSON column may round this value in the last place on read.
    assert r.record_hash({"gap": 24.800000000000185}) == r.record_hash({"gap": 24.800000000000182})
    assert r.record_hash({"gap": 24.8001}) != r.record_hash({"gap": 24.8000})


def test_incomplete_legacy_references_are_rejected():
    with r.research.connection() as conn:
        conn.execute(
            "INSERT INTO research_objects (id,kind,payload) VALUES (?,?,?)",
            (
                "incomplete",
                "v3_report",
                json.dumps({"id": "incomplete", "project_id": "A", "eligible": True}),
            ),
        )
    for operation in (
        lambda: r.report_for_proposal("A", "incomplete"),
        lambda: r.detail("report", "incomplete", "A"),
    ):
        with pytest.raises(HTTPException) as caught:
            operation()
        assert caught.value.status_code == 409
    assert r.reports("B") == {"items": []}
    assert r.reports("A")["items"][0]["status"] == "invalid"


def test_early_run_checksum_requires_frozen_sample_reproduction():
    with r.research.connection() as conn:
        ds = r.save(conn, "dataset", r.freeze(market(), r.Sample()), "A")
        original = {
            **r.calculate(r.public_sample(ds), r.Settings()),
            "dataset_id": ds["id"],
            "id": "early",
            "project_id": "A",
        }
        raw = {**original, "_record_hash": r.research._hash(original)}
        raw["factor_values"]["gap"] = math.nextafter(raw["factor_values"]["gap"], math.inf)
        assert r.unpack(json.dumps(raw), "run", "early", "A", lambda *_: ds)["id"] == "early"
        raw["prediction"] += 1
        with pytest.raises(HTTPException) as caught:
            r.unpack(json.dumps(raw), "run", "early", "A", lambda *_: ds)
        assert caught.value.status_code == 409


@pytest.fixture
def pinned_market(monkeypatch):
    data = market()
    monkeypatch.setitem(r.MARKET_HASHES, "C2701", r.research._hash(data))
    with r.research.connection() as db:
        db.execute(
            "INSERT INTO research_objects (id,kind,payload) VALUES (?,?,?)",
            ("UQER-C2701", "v3_market", json.dumps(data)),
        )
    return data


@pytest.mark.parametrize("field", ["settlePrice", "closePrice"])
@pytest.mark.parametrize("partition", ["history", "holdout"])
def test_legacy_partitions_must_match_pinned_series(pinned_market, field, partition):
    ds = {
        **r.freeze(pinned_market, r.Sample(price_field=field)),
        "id": "D",
        "project_id": "A",
        "version": 1,
    }
    with r.research.connection() as db:
        db.execute(
            "INSERT INTO research_objects (id,kind,payload) VALUES (?,?,?)",
            ("D", "v3_dataset", json.dumps(ds)),
        )
    request = r.Run(dataset_id="D", settings=r.Settings())
    run = r.experiment(request, "A")
    draft = r.Report(run_id=run["id"], name="复核", conclusion="仅供研究")
    report = r.report(draft, "A")
    assert report["eligible"] == (field == "settlePrice")
    assert r.detail("report", report["id"], "A")["actual"] == r.reveal(ds)["actual"]

    # Preserve the window mean, and regenerate even the public training hash.
    ds[partition][0]["value"] += 1
    ds[partition][1]["value"] -= 1
    ds["content_hash"] = r.research._hash(
        {
            k: v
            for k, v in ds.items()
            if k not in {"id", "project_id", "version", "holdout", "content_hash"}
        }
    )
    with r.research.connection() as db:
        db.execute("UPDATE research_objects SET payload=? WHERE id='D'", (json.dumps(ds),))
    for call in (
        lambda: r.report(draft, "A"),
        lambda: r.report_for_proposal("A", report["id"]),
        lambda: r.detail("report", report["id"], "A"),
        lambda: r.replay(run["id"], "A"),
        lambda: r.experiment(request, "A"),
    ):
        with pytest.raises(HTTPException) as caught:
            call()
        assert caught.value.status_code == 409
    entry = r.reports("A")["items"][0]
    assert entry["status"] == "invalid" and not entry["eligible"]
    assert ("留出" if partition == "holdout" else "训练") in entry["scope"]


def test_batch_reports_isolate_missing_and_corrupt_records(pinned_market, monkeypatch):
    frozen = r.dataset(r.Sample(), "A")
    request = r.Run(dataset_id=frozen["id"], settings=r.Settings())
    ok = r.experiment(request, "A")
    lost = r.experiment(request, "A")

    def save(run):
        return r.report(r.Report(name="核验", conclusion="仅研究", run_id=run["id"]), "A")

    good = [save(ok) for _ in range(12)]
    missing = save(lost)
    broken = save(ok)
    with r.research.connection() as db:
        db.execute("DELETE FROM research_objects WHERE id=?", (lost["id"],))
        db.execute(
            "UPDATE research_objects SET payload=? WHERE id=?",
            (json.dumps({"project_id": "A", "id": broken["id"]}), broken["id"]),
        )
        connection_type = type(db)
    sql = []
    execute = connection_type.execute

    def tracked(self, statement, *args):
        sql.append(statement)
        return execute(self, statement, *args)

    monkeypatch.setattr(connection_type, "execute", tracked)
    items = r.reports("A")["items"]
    assert len(sql) == 3
    assert items[2:] == good[::-1]
    assert items[0]["id"] == broken["id"] and "校验失败" in items[0]["scope"]
    assert items[1]["id"] == missing["id"] and "运行" in items[1]["scope"]
    for item in items[:2]:
        assert not item["eligible"] and item["status"] == "invalid"
        assert "prediction" not in item
        with pytest.raises(HTTPException) as caught:
            r.report_for_proposal("A", item["id"])
        assert caught.value.status_code == 409
        with pytest.raises(HTTPException) as caught:
            r.detail("report", item["id"], "A")
        assert caught.value.status_code == 409
    assert r.reports("B")["items"] == []
