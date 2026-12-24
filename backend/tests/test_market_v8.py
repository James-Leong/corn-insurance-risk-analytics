"""Scoped dashboard, immutable evidence, temporal queries and model adapter."""

from contextlib import closing

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api import market_v8_routes as routes
from app.platform import data, decision, portal_v3, research, store
from app.platform.catalog_store import insert_row
from app.platform.schema import row_values


USER = {
    "id": "EMP-001",
    "actions": ["research", "read"],
    "project_id": "PRJ-001",
    "project_ids": ["PRJ-001"],
}
OTHER = {**USER, "id": "EMP-004", "project_id": "PRJ-002", "project_ids": ["PRJ-002"]}
DAY = "2026-10-16"
POINT = {
    "date": DAY,
    "source_published_at": DAY + "T15:00:00+08:00",
    "first_seen_at": DAY + "T17:00:00+08:00",
    "source_version": "release-A",
}
TICKER = "c2701"
SERIES = "market.c2701.settlePrice"


def seed(table, **record):
    with store.transaction() as conn:
        insert_row(conn, table, row_values(table, record))


def bar(**changes):
    row = {
        **POINT,
        "id": "day-1",
        "ticker": TICKER,
        "trade_date": DAY,
        "settle_price": 2207,
        "close_price": 2206,
    }
    seed("market_daily_bars", **{**row, **changes})


@pytest.fixture
def market():
    seed("market_contracts", id=TICKER, ticker=TICKER)
    seed(
        "data_series",
        id=SERIES,
        ticker=TICKER,
        field="settlePrice",
        kind="market",
        status="available",
        source_id="uqer",
    )
    bar()
    for code, name in [("231200", "绥化市"), ("230800", "佳木斯市")]:
        region = {"project_id": "PRJ-001", "region_code": code, "region_name": name}
        seed(
            "environment_daily",
            **region,
            id=code,
            observation_date=DAY,
            published_at=POINT["first_seen_at"],
        )
        for key, until in [("lodging", "2026-10-18"), ("frost", DAY)]:
            seed(
                "hazard_assessments",
                **region,
                id=code + key,
                hazard_type=key,
                model_id="region-model",
                model_version="1",
                probability=0.23,
                risk_level="low",
                as_of=POINT["source_published_at"],
                valid_until=until + "T17:00:00+08:00",
            )


@pytest.fixture
def app():
    instance = FastAPI()
    instance.include_router(routes.router)
    instance.include_router(routes.internal_router)
    instance.dependency_overrides[portal_v3.require_employee] = lambda: USER
    return instance


def test_feed_matches_estimate_bar_without_future_data(app, market):
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 12345)) as http:
        path = "/internal/market/corn_c2701"
        assert http.get(path).json() == dict(
            instrument_id="corn_c2701", as_of=DAY, initial_price=2207, volatility=0.2
        )
        assert http.get(path, headers={"Origin": "http://localhost"}).status_code == 403
        assert http.get(path, headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403
        assert http.get("/internal/market/other").status_code == 503
        with store.transaction() as conn:
            conn.execute("UPDATE market_daily_bars SET settle_price=2222")
        assert http.get(path).status_code == 503
        bar(first_seen_at="2026-10-17T09:00:00+08:00")
        assert http.get(path).status_code == 503
        bar(source_published_at=None)
        assert http.get(path).status_code == 503
    with TestClient(app) as outside:
        assert outside.get(path).status_code == 403


def test_selected_basis_and_frozen_judgment(app, market):
    view = decision.dashboard("PRJ-001", USER, "BASIS-2250")
    assert view["product"]["guarantee_price"] == 2250
    assert decision.dashboard("PRJ-001", USER, "BASIS-2200")["product"]["guarantee_price"] == 2200
    assert decision.futures("PRJ-001", TICKER, USER)["latest"]["settle_price"] == 2207
    assert [r["hazard_type"] for r in view["agri_risk"]["all_assessments"]] == [
        "lodging",
        "lodging",
    ]
    refs = {
        r["region"]: {k: r[k] for k in ("id", "version")}
        for r in view["materials"]
        if r["type"] == "weather"
    }
    body = dict(
        as_of=DAY,
        region="佳木斯市",
        opinion="关注收获进度",
        reason="临近收获期",
        request_id="A",
        materials=[refs["佳木斯市"]],
        basis_id=view["basis_id"],
    )
    with TestClient(app) as http:
        path = "/api/v3/decision/judgments"
        assert http.post(path, json={**body, "materials": [refs["绥化市"]]}).status_code == 403
        saved = http.post(path, json=body).json()
        assert saved["ticker"] == "C2701"
        assert http.get(path).json()["items"] == [saved]
        assert http.post(path, json={**body, "reason": "其他理由"}).status_code == 409
        seed(
            "environment_daily",
            project_id="PRJ-001",
            id="230800",
            region_code="230800",
            region_name="佳木斯市",
            observation_date=DAY,
            temperature_c=2,
        )
        assert http.post(path, json=body).json() == saved
        assert http.post(path, json={**body, "request_id": "B"}).status_code == 409
        with closing(store.connect()) as conn:
            assert decision.judgment(conn, USER, saved["id"]) == saved
            for unauthorized in (OTHER, {**USER, "id": "EMP-002"}):
                assert not decision.judgments(conn, unauthorized)
                with pytest.raises(HTTPException):
                    decision.judgment(conn, unauthorized, saved["id"])
        app.dependency_overrides[portal_v3.require_employee] = lambda: {**USER, "actions": ["read"]}
        assert http.get(path).status_code == 403
        assert http.post(path, json=body).status_code == 403


def test_release_cutoff_and_first_seen_are_independent(market):
    bar(first_seen_at="2026-10-17T09:00:00+08:00")
    query = dict(series_id=SERIES, as_of=DAY + "T18:00:00")
    assert data.catalog(USER)["series"][0]["end_date"] == DAY
    assert data.query_data(query, USER)["observations"][0]["value"] == 2207
    frozen = research.save_dataset({**query, "name": "公开信息", "project_id": "PRJ-001"}, USER)
    assert frozen["observations"][0]["release_id"] == "release-A"
    platform = {**query, "availability_mode": "platform_available"}
    assert data.query_data(platform, USER)["observations"] == []
    assert data.query_data({**platform, "as_of": "2026-10-17T01:00:00Z"}, USER)["observations"]
    bar(source_published_at=None)
    assert not data.query_data(query, USER)["observations"]
    assert not data.query_data({**query, "as_of": DAY}, USER)["observations"]
    assert not data.query_data(platform, USER)["observations"]


def test_file_preview_confirmation_scope_and_ratios(app):
    payload = dict(
        kind="supply_demand",
        period_type="MY",
        unit="吨",
        name="供需年报",
        source_id="supply",
        source_uri="https://example.org/corn",
        source_revision="1",
        source_published_at=DAY,
        csv_content="entity_code,metric,marketing_year,period_start,period_end,value\n"
        "CHN,domestic_consumption,2026/27,2026-10-01,2027-09-30,80\n"
        "CHN,exports_my,2026/27,2026-10-01,2027-09-30,20",
    )
    path = "/api/v3/data/import"
    with TestClient(app) as http:
        assert http.post(path, json={**payload, "is_fixture": True}).status_code == 422
        wrong = payload["csv_content"].replace("entity_code", "customer_phone")
        assert http.post(path, json={**payload, "csv_content": wrong}).status_code == 422
        preview = http.post(path, json=payload).json()
        assert preview["row_count"] == 2 and not research.imported_data(USER)
        valid = {**payload, "mode": "confirm", "content_hash": preview["content_hash"]}
        changed = payload["csv_content"] + "1"
        assert http.post(path, json={**valid, "csv_content": changed}).status_code == 422
        confirmed = http.post(path, json=valid).json()
        assert confirmed["status"] == "confirmed"
        assert http.post(path, json=valid).json()["duplicate"]
        assert http.post(path, json={**payload, "csv_content": changed}).status_code == 422
        assert not research.imported_data(OTHER)
        assert not data.catalog(OTHER)["series"]
        by_metric = {s["id"].split(".")[-1]: s["id"] for s in data.catalog(USER)["series"]}
        for field, expected in [
            ("domestic_share", 0.8),
            ("export_share", 0.2),
            ("stocks_to_use", None),
        ]:
            result = data.query_data({"series_id": by_metric[field]}, USER)
            assert result["observations"][0]["value"] == expected
            assert result["series"]["verification_status"] == "unverified"
        app.dependency_overrides[portal_v3.require_employee] = lambda: {**USER, "actions": ["read"]}
        assert http.post(path, json=valid).status_code == 403


def test_latest_weather_and_policies_do_not_leak_into_earlier_evidence(market):
    seed(
        "environment_daily",
        id="future",
        region_code="231200",
        region_name="绥化市",
        project_id="PRJ-001",
        published_at="2026-10-29T12:00:00+08:00",
        observation_date="2026-10-29",
    )
    for code, stamp in [("past", "2026-10-15"), ("future", "2026-10-24")]:
        seed(
            "policy_events",
            id=code,
            project_id="PRJ-001",
            title=code,
            published_at=stamp + "T12:00:00+08:00",
            effective_at="2026-11-01",
        )
    result = decision.dashboard("PRJ-001", USER)
    assert len(result["policy"]["items"]) == 2
    assert result["agri_risk"]["latest_observation"]["id"] == "future"
    assert not result["agri_risk"]["assessments"]
    materials = result["materials"]
    assert {row["title"] for row in materials if row["type"] == "policy"} == {"past"}
    assert all(m["available_at"] <= DAY + "T18:00:00+08:00" for m in materials)
    assert [
        m["as_of"] for m in materials if m["region"] == "绥化市" and m["type"] == "weather"
    ] == [DAY]


def test_legacy_clock_requires_exact_match_and_never_overwrites(market):
    import json
    from app.platform.catalog_store import market_history

    def snapshot():
        with closing(store.connect()) as conn:
            return decision.model_snapshot(conn, "corn_c2701")

    expected = snapshot()
    bar(source_published_at=None, first_seen_at="2026-10-28T08:00:00Z", seed_batch="original")
    original = market_history(TICKER)[0]
    mapping = {
        "entries": {
            "day-1": {
                **original,
                "published_at": POINT["source_published_at"],
                "available_at": POINT["first_seen_at"],
            }
        },
        "basis": "发布与入库时间映射",
    }
    with pytest.raises(ValueError):
        snapshot()
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO research_objects(id,kind,payload) VALUES (?,?,?)",
            ("AVAILABILITY-CORN-20261029", "v8_availability", json.dumps(mapping)),
        )
    assert snapshot() == expected
    assert market_history(TICKER)[0] == original
    point = data.query_data(
        dict(series_id=SERIES, as_of=DAY, availability_mode="platform_available"), USER
    )["observations"][0]
    assert point["first_seen_at"] == expected["first_seen_at"]
    assert point["source_published_at"] == expected["source_published_at"]
    assert (
        decision.futures("PRJ-001", TICKER, USER)["latest"]["first_seen_at"]
        == expected["first_seen_at"]
    )
    bar(
        source_published_at=None,
        first_seen_at=original["first_seen_at"],
        seed_batch="original",
        source_version="other",
    )
    with pytest.raises(ValueError):
        snapshot()
    bar(first_seen_at="2026-10-17T09:00:00+08:00", seed_batch="original")
    with pytest.raises(ValueError):
        snapshot()


def test_review03_same_year_revision_and_no_stock_substitution(market):
    def observation(field, value, revision="202610-current", year="2026/27"):
        day = year[:4] + "-10-01"
        seed(
            "data_observations",
            id=f"{year}-{revision}-{field}",
            series_id=f"casde.CHN.{field}",
            observation_date=day,
            date=day,
            period_type="MY",
            marketing_year=year,
            value=value,
            release_id="Oct",
            source_published_at="2026-10-09",
            first_seen_at="2026-10-10",
            statistic_status="年度预测",
            source_revision=revision,
        )

    def metrics():
        supply = decision.dashboard("PRJ-001", USER)["supply_demand"]
        assert (supply["marketing_year"], supply["source_revision"]) == (
            "2026/27",
            "202610-current",
        )
        return {metric["id"]: metric["value"] for metric in supply["metrics"]}

    observation("domestic_consumption", 80)
    observation("stock_change", -8)
    observation("feed_use", 40)
    observation("imports_my", 600)
    observation("exports_my", 400, year="2025/26")
    observation("exports_my", 300, revision="202609-comparator")
    observation("ending_stocks", 90, revision="202609-comparator")
    before = metrics()
    assert before["domestic_share"] is None and before["export_share"] is None
    observation("exports_my", 20)
    current = metrics()
    assert (current["domestic_share"], current["export_share"]) == (0.8, 0.2)
    assert current["stock_change"] == -8
    assert current["ending_stocks"] is None and current["stocks_to_use"] is None
    observation("ending_stocks", 35)
    assert metrics()["stocks_to_use"] == 0.35


def test_review03_monthly_total_and_partner_series_are_separate(app):
    for partner, value in [(None, 100), ("BRA", 60), ("USA", 40)]:
        series = f"trade.CHN.{partner}.imports" if partner else "trade.CHN.imports"
        seed(
            "data_series",
            id=series,
            name=series,
            kind="trade",
            source_id="customs",
            status="available",
            unit="吨",
            partner_code=partner,
        )
        seed(
            "data_observations",
            id="obs-" + series,
            series_id=series,
            period_type="calendar_month",
            date="2026-09-01",
            observation_date="2026-09-01",
            source_published_at="2026-10-10",
            first_seen_at="2026-10-11",
            partner_code=partner,
            value=value,
        )
    results = {}
    for series in data.catalog(USER)["series"]:
        if series["kind"] != "trade":
            continue
        rows = data.query_data({"series_id": series["id"], "as_of": DAY}, USER)["observations"]
        assert len(rows) == 1 and rows[0]["period_type"] == "calendar_month"
        results[rows[0]["partner_code"]] = rows[0]["value"]
    assert results[None] == results["BRA"] + results["USA"] == 100
    payload = dict(
        kind="trade",
        source_id="corn",
        period_type="calendar_month",
        unit="吨",
        name="九月进口",
        source_uri="https://example.org/corn",
        source_revision="Oct",
        source_published_at=DAY,
        rows=[
            dict(
                reporter="CHN",
                partner=partner,
                flow="import",
                hs_code="1005",
                hs_revision="2022",
                period_start="2026-09-01",
                period_end="2026-09-30",
                value=value,
            )
            for partner, value in results.items()
            if partner
        ],
    )
    with TestClient(app) as http:
        route = "/api/v3/data/import"
        assert http.post(route, json=payload).json()["row_count"] == 2
        for world in ("WLD", "World", "0"):
            aggregate = {**payload["rows"][0], "partner": world, "value": 100}
            wrong = http.post(route, json={**payload, "rows": [*payload["rows"], aggregate]})
            assert wrong.status_code == 422 and "世界伙伴" in wrong.json()["detail"]["message"]
        assert not research.imported_data(USER)


REGIONS = [("231200", "绥化市"), ("230200", "齐齐哈尔市"), ("230800", "佳木斯市")]
HAZARDS = [("lodging", "倒伏"), ("waterlogging", "渍涝"), ("drought", "干旱"), ("frost", "霜冻")]


def regional_records():
    for i, (code, name) in enumerate(REGIONS):
        region = dict(project_id="PRJ-001", region_code=code, region_name=name)
        seed(
            "environment_daily",
            id=code,
            **region,
            observation_date=DAY,
            published_at=POINT["source_published_at"],
            temperature_c=10 + i,
            soil_depth_cm="0-20",
            soil_water_content=(25 + i) / 100,
            soil_saturation=(60 + i) / 100,
            rainfall_mm=3 + i,
            wind_speed_ms=2 + i,
            growth_stage_name="成熟期",
            release_id="weather-1",
        )
        for j, (hazard, label) in enumerate(HAZARDS):
            seed(
                "hazard_assessments",
                id=code + hazard,
                **region,
                hazard_type=hazard,
                hazard_name=label,
                as_of=POINT["source_published_at"],
                valid_until="2026-10-22T18:00:00+08:00",
                model_id="regional",
                model_version="V1",
                risk_level="low",
                probability=(10 + i * 4 + j) / 100,
            )
    for country, category in [("CHN", "agriculture"), ("CHN", "trade"), ("USA", "trade")]:
        seed(
            "policy_events",
            id=country + category,
            project_id="PRJ-001",
            title=country + category,
            category=category,
            country_code=country,
            published_at="2026-10-15T14:00:00+08:00",
            effective_at="2026-10-21",
            version="1",
        )


def test_review04_switch_three_regions_and_preserve_original_references(app, market):
    regional_records()
    view = decision.dashboard("PRJ-001", USER)
    risks = view["agri_risk"]
    observations = {r["region_name"]: r for r in risks["regional_observations"]}
    assert len(observations) == 3 and len(risks["all_assessments"]) == 12
    policies = [
        e
        for e in view["policy"]["items"]
        if e["country_code"] == "CHN" and e["category"] == "trade"
    ]
    assert len(policies) == 1
    assert policies[0]["published_at"][:10] < DAY < policies[0]["effective_at"]
    path = "/api/v3/decision/judgments"
    with TestClient(app) as http:
        saved = []
        for i, (code, name) in enumerate(REGIONS):
            weather = observations[name]
            assert (weather["temperature_c"], weather["soil_depth_cm"]) == (10 + i, "0-20")
            assert weather["soil_water_content"] == (25 + i) / 100
            assert weather["soil_saturation"] == (60 + i) / 100
            local = {
                h["hazard_type"]: h["probability"]
                for h in risks["all_assessments"]
                if h["region_code"] == code
            }
            assert local == {key: (10 + i * 4 + j) / 100 for j, (key, _) in enumerate(HAZARDS)}
            refs = [
                {"id": m["id"], "version": m["version"]}
                for m in view["materials"]
                if m["region"] == name or m["id"] == "policy:CHNtrade"
            ]
            assert len(refs) == 6
            body = dict(
                request_id=code,
                opinion="核对收获风险",
                reason="已查看当地土壤与政策",
                region=name,
                as_of=DAY,
                materials=refs,
                basis_id=view["basis_id"],
            )
            response = http.post(path, json=body)
            assert response.status_code == 200
            saved.append(response.json())
        seed("environment_daily", **{**weather, "temperature_c": 19, "release_id": "weather-2"})
        current = decision.dashboard("PRJ-001", USER)
        latest = next(m for m in current["materials"] if m["id"] == "weather:230800")
        original = next(m for m in saved[-1]["materials"] if m["id"] == latest["id"])
        assert (
            latest["snapshot"]["temperature_c"] == 19
            and original["snapshot"]["temperature_c"] == 12
        )
        assert latest["source_version"] == "weather-2" and original["source_version"] == "weather-1"
        assert original["version"] != latest["version"]
        assert http.get(path).json()["items"] == saved[::-1]
        assert http.post(path, json={**body, "request_id": "new"}).status_code == 409
        with closing(store.connect()) as conn:
            assert decision.judgment(conn, USER, saved[-1]["id"]) == saved[-1]


def test_valuation_context_to_prediction_and_private_pricing_reference(
    market, monkeypatch, employee_credentials
):
    import json

    from pricing_fixtures import login
    from test_pilot import compare, options, publish_url, wire
    from test_research_v3 import market as samples

    from app.main import app as application
    from app.platform import pricing

    src = samples()
    with store.transaction() as conn:
        days = src["dates"] + [f"2026-10-{d}" for d in range(26, 31)]
        conn.execute(
            "INSERT INTO research_objects (id,kind,payload) VALUES (?,?,?)",
            ("CALENDAR-C2701", "v8_calendar", json.dumps({"ticker": "C2701", "dates": days})),
        )
        for point in src["rows"]:
            day = point["date"]
            if day == DAY:
                continue
            bar_row = dict(
                id="bar-" + day,
                date=day,
                trade_date=day,
                ticker=TICKER,
                source_published_at=day + "T15:00:00+08:00",
                first_seen_at=day + "T17:00:00+08:00",
                source_version="release-A",
                settle_price=point["settlePrice"],
                close_price=point["closePrice"],
            )
            insert_row(conn, "market_daily_bars", row_values("market_daily_bars", bar_row))
    regional_records()
    for revision, seen, value in (("1", "2026-10-15", 80), ("2", "2026-10-20", 90)):
        seed(
            "data_observations",
            id="casde-" + revision,
            series_id="casde.CHN.domestic_consumption",
            observation_date="2026-10-01",
            date="2026-10-01",
            period_type="MY",
            marketing_year="2026/27",
            value=value,
            release_id="Oct",
            source_published_at="2026-10-10",
            first_seen_at=seen,
            statistic_status="年度预测",
            source_revision=revision,
        )
    seed(
        "environment_daily",
        id="later",
        region_code="231200",
        region_name="绥化市",
        project_id="PRJ-001",
        published_at="2026-10-29T12:00:00+08:00",
        observation_date="2026-10-29",
        temperature_c=25,
    )
    monkeypatch.setattr(
        pricing, "fetch", lambda resource, *, quote: wire(quote, [1940, 2460, 2200, 2200, 2220])
    )
    with TestClient(application, base_url="http://testserver/api/v3/") as client:
        client.credentials = employee_credentials
        login(client)

        def post(path, **body):
            response = client.post(path, json=body)
            assert response.is_success, response.text[:500]
            return response.json()

        view = client.get("decision/dashboard").json()
        assert view["valuation_as_of"] == DAY and view["market"]["as_of"] == "2026-10-23"
        url = "decision/judgment-context?basis_id=" + view["basis_id"] + "&scope=valuation"
        info = client.get(url).json()
        assert info["as_of"] == DAY and info["ticker"] == "C2701"
        assert "2026-10-23" not in json.dumps(info) and "2026-10-29" not in json.dumps(info)
        refs = [m for m in info["materials"] if m["region"] in ("", "绥化市")]
        assert all(m["available_at"] <= DAY + "T18:00:00+08:00" for m in refs)
        assert next(m["snapshot"] for m in refs if m["type"] == "supply")["source_revision"] == "1"
        history = next(m for m in refs if m["type"] == "market")
        assert history["snapshot"]["settle_price"] == 2207
        assert next(m for m in refs if m["type"] == "weather")["snapshot"]["temperature_c"] == 10

        def ref(m):
            return {"id": m["id"], "version": m["version"]}

        body = dict(
            request_id="valuation",
            scope="valuation",
            region="绥化市",
            opinion="关注保障档差异",
            reason="估值日结算价与供需",
            basis_id=view["basis_id"],
            as_of=DAY,
            materials=list(map(ref, refs)),
        )
        latest = next(m for m in view["materials"] if m["type"] == "market")
        for changes in ({"as_of": "2026-10-23"}, {"scope": "latest"}, {"materials": [ref(latest)]}):
            assert client.post("decision/judgments", json={**body, **changes}).status_code == 409
        item = post("decision/judgments", **body)
        sample = post("research/datasets", judgment_id=item["id"], cutoff=DAY)
        assert sample["history"][-1]["date"] == DAY
        run = post("research/runs", dataset_id=sample["id"], settings={})
        assert "actual" not in run and "fixings" not in run
        report = post(
            "research/reports", name="估值日预测", conclusion="同口径预测", run_id=run["id"]
        )
        evaluation = compare(client)
        version = post(publish_url(evaluation), **options(research_report_id=report["id"]))
        assert version["judgment_id"] == item["id"]
        login(client, "sales")
        assert client.get(url).status_code == 403
        selections = client.get("pricing/selections")
        assert selections.json()["items"][0]["selection_id"] == version["selection_id"]
        assert item["id"] not in selections.text and report["id"] not in selections.text
        login(client)
        bar(first_seen_at="2026-10-17T09:00:00+08:00")
        assert client.get(url).status_code == 409
        assert (
            client.post("decision/judgments", json={**body, "request_id": "late"}).status_code
            == 409
        )


@pytest.fixture
def annual_upload():
    return {
        "kind": "supply_demand",
        "period_type": "MY",
        "unit": "吨",
        "name": "玉米供需",
        "source_id": "corn",
        "source_uri": "https://example.org/reports/corn.pdf",
        "source_revision": "October",
        "source_published_at": DAY,
        "rows": [
            {
                "entity_code": "CHN",
                "metric": "domestic_consumption",
                "marketing_year": "2026/27",
                "period_start": "2026-10-01",
                "period_end": "2027-09-30",
                "value": 80,
            }
        ],
    }


@pytest.mark.parametrize(
    "uri",
    [
        "https://user:%3CsecretABC%3E@example.org/file",
        "https://secretABC@example.org/file",
        "https://example.org/file?X-Amz-Signature=secretABC",
        "http://example.org/file?public=secretABC",
        "https://example.org/file#secretABC",
        "https://example.org/file%3Ftoken=secretABC",
        "https://example.org/secretABC?",
        "https://example.org/secretABC#",
        "https://[secretABC/file",
        "https://example.org:bad/secretABC",
        "ftp://example.org/secretABC",
        "http://localhost/secretABC",
        "http://127.0.0.1/secretABC",
        "https://example.org/secretABC" + "a" * 1001,
        {"url": "https://example.org/?token=secretABC"},
    ],
)
def test_import_rejects_sensitive_source_without_echo_on_both_steps(app, annual_upload, uri):
    with TestClient(app) as client:
        path = "/api/v3/data/import"
        preview = client.post(path, json=annual_upload).json()
        for mode in ("preview", "confirm"):
            response = client.post(
                path,
                json={
                    **annual_upload,
                    "source_uri": uri,
                    "mode": mode,
                    "content_hash": preview["content_hash"],
                },
            )
            assert response.status_code == 422
            assert "固定来源链接" in response.json()["detail"]["message"]
            assert "secretABC" not in response.text and "example.org" not in response.text
        del annual_upload["name"]
        invalid = client.post(path, json={**annual_upload, "source_uri": uri})
        assert invalid.status_code == 422
        assert "secretABC" not in invalid.text and "example.org" not in invalid.text
        assert not research.imported_data(USER)


@pytest.mark.parametrize("uri", ["http://example.org/corn", "https://example.org/资料/玉米.pdf"])
def test_public_source_retained_and_old_signed_records_redacted(app, annual_upload, uri):
    import json

    from app.api.sales_v3_routes import router

    app.include_router(router)
    with TestClient(app) as client:
        path = "/api/v3/data/import"
        annual_upload["source_uri"] = uri
        preview = client.post(path, json=annual_upload).json()
        confirmation = client.post(
            path, json={**annual_upload, "mode": "confirm", "content_hash": preview["content_hash"]}
        )
        assert confirmation.status_code == 200
        key = confirmation.json()["id"]
        catalog = data.catalog(USER)
        assert catalog["sources"][0]["source_uri"] == uri
        query = {"series_id": catalog["series"][0]["id"]}
        assert data.query_data(query, USER)["observations"][0]["source_uri"] == uri

        signed = uri + "?token=secretABC#credentials"
        with store.transaction() as conn:
            original = json.loads(
                conn.execute("SELECT payload FROM research_objects WHERE id=?", (key,)).fetchone()[
                    "payload"
                ]
            )
            original["data"]["source"]["source_uri"] = signed
            original["data"]["observations"][0]["source_uri"] = signed
            conn.execute(
                "UPDATE research_objects SET payload=? WHERE id=?", (json.dumps(original), key)
            )
        assert "source_uri" not in data.catalog(USER)["sources"][0]
        app.dependency_overrides[portal_v3.require_employee] = lambda: {
            **USER,
            "id": "EMP-003",
            "actions": ["read", "sales"],
        }
        visible = client.get("/api/v3/data/catalog")
        detail = client.post("/api/v3/data/query", json=query)
        assert visible.status_code == detail.status_code == 200
        assert "secretABC" not in visible.text + detail.text
        assert "source_uri" not in visible.json()["sources"][0]
        assert "source_uri" not in detail.json()["observations"][0]
        assert detail.json()["observations"][0]["value"] == 80
        result = data.query_data(query, USER)
        assert "source_uri" not in result["observations"][0]
        assert result["observations"][0]["value"] == 80
        assert result["observations"][0]["release_id"] == "October"
        history = {"run_snapshot": {"dataset_snapshot": original["data"]}}
        assert "secretABC" not in json.dumps(data.redact_source_links(history))
        assert "secretABC" in json.dumps(history)
        with closing(store.connect()) as conn:
            row = conn.execute("SELECT payload FROM research_objects WHERE id=?", (key,)).fetchone()
            assert json.loads(row["payload"]) == original
