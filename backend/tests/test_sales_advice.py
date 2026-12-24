"""Use real publication, forecast, pricing validation and held-offer paths on the SQL double."""

import hashlib
import json

import pytest
from pricing_fixtures import api as api
from pricing_fixtures import login, post
from test_pilot import IDS, compare, options, publish_url
from test_pilot import forecast as forecast
from test_pilot import model as model
from test_sales_v3 import body, change_product, comparison, deliver, execute, intent, path, quote

from app.api.sales_v3_routes import Comparison
from app.platform import core_v3, pilot, sales_advice, sales_v3, store


@pytest.fixture
def publication(api, forecast):
    report = forecast(judgment_id="J-forecast")
    evaluation = compare(api)
    version = post(
        api,
        publish_url(evaluation),
        **options(basis_ids=IDS, research_report_id=report["id"], use_for_advice=True),
    )
    return version, report


def offers(api, publication, tons=100, **goals):
    quotes = [quote(api, tons, key) for key in IDS]
    request = body(*quotes)
    request["comparison"].update(
        selection_id=publication[0]["selection_id"],
        advice_request={"insured_tons": tons, **goals},
    )
    return request


def preview(api, request, **changes):
    return post(api, "compare", **{**request["comparison"], **changes})["advice"]


def test_anchors_manual_scenario_and_budget(api, publication, model):
    version, report = publication
    request = offers(api, publication)
    advice = preview(api, request)
    assert advice["selection_version"] == version["version"]
    assert advice["forecast"] == core_v3.rounded_price(report["prediction"])
    assert advice["baseline"] == 2208.8
    assert advice["status"] == "compared" and advice["request"]["preference"] == "compare"
    assert advice["recommended_basis_id"] is advice["alternative_basis_id"] is None
    assert "forecast_stress" not in advice and "stress_drop" not in advice["request"]
    low, mid, high = advice["rows"]
    assert high["below_reference"] and not low["below_reference"] and not mid["below_reference"]
    assert [row["baseline_payout"] for row in advice["rows"]] == [0, 4120, 9120]
    assert [row["payout"] for row in advice["rows"]] == [10000, 15000, 20000]
    assert [row["net"] for row in advice["rows"]] == [7500, 9000, 12000]
    assert all("min_payout" not in row for row in advice["rows"])
    assert mid["budget_over"] is None
    assert advice["unlocked_tons"] is advice["excess_tons"] is advice["cost_gap"] is None
    assert len(model) == 6
    opts = request["comparison"]["advice_request"]
    opts.update(preference="economy", budget=6000)
    ready = preview(api, request)
    assert ready["recommended_basis_id"] == IDS[0]
    assert ready["alternative_basis_id"] == IDS[1]
    assert ready["rows"][1]["budget_over"] == 0
    assert ready["rows"][2]["budget_over"] == 2000
    opts.update(preference="protection", budget=8000)
    for price in (0, 2100, 5000):
        changed = preview(api, request, settlement_price=price, local_price=price)
        assert changed["recommended_basis_id"] == IDS[2]
        assert changed["alternative_basis_id"] == IDS[1]
    assert all(r["payout"] == 0 for r in changed["rows"])
    opts.update(budget=5999.99)
    only_low = preview(api, request)
    assert only_low["recommended_basis_id"] == IDS[0]
    assert only_low["alternative_basis_id"] is None
    opts.update(budget=0)
    unmet = preview(api, request)
    assert unmet["status"] == "unmet"
    assert unmet["recommended_basis_id"] is unmet["alternative_basis_id"] is None


def test_exposure_and_upgrade_boundaries(api, publication):
    request = offers(
        api,
        publication,
        preference="economy",
        area_mu=300,
        expected_yield_tons=120,
        locked_tons=30.25,
        cost_per_ton=2010.01,
    )
    advice = preview(api, request, selection_id=None)
    assert advice["unlocked_tons"] == 69.75 and advice["excess_tons"] == 30.25
    assert advice["cost_gap"] == 698.2 and "敞口" in advice["message"]
    assert advice["status"] == "compared"
    assert advice["recommended_basis_id"] is advice["alternative_basis_id"] is None
    assert advice["upgrades"][0] == dict(
        from_basis_id=IDS[0],
        to_basis_id=IDS[1],
        premium_difference=3500,
        payout_difference=5000,
        net_difference=1500,
        lower_price=1635,
        upper_price=2215,
    )
    for price, delta in (
        (1634.99, -1),
        (1635, 0),
        (1635.01, 1),
        (2214.99, 1),
        (2215, 0),
        (2215.01, -1),
    ):
        change = preview(api, request, selection_id=None, settlement_price=price, local_price=2100)
        assert change["cost_gap"] == 0 and change["upgrades"][0]["net_difference"] == delta
    needs = request["comparison"]["advice_request"]
    needs.update(locked_tons=0)
    assert preview(api, request)["unlocked_tons"] == 100
    needs.update(locked_tons=None)
    assert preview(api, request)["cost_gap"] is None
    assert preview(api, request)["recommended_basis_id"] == IDS[0]
    needs.update(locked_tons=100, preference="protection")
    locked = preview(api, request)
    assert locked["unlocked_tons"] == 0 and locked["excess_tons"] == 100
    assert locked["recommended_basis_id"] is locked["alternative_basis_id"] is None
    assert post(api, "proposals", **request)["advice"]["request"] == {**needs, "budget": None}


def test_units_official_rates_and_incomplete_scenarios(api, publication):
    execute("UPDATE v8_rates SET premium_per_ton=40 WHERE basis_id=?", IDS[1])
    request = offers(api, publication, tons=50, preference="economy")
    comp = request["comparison"]
    comp["rows"].extend(comparison(quote(api, 100))["rows"])
    advice = preview(api, request)
    assert advice["model_tons"] == 100
    assert len(advice["rows"]) == 3
    mid = next(r for r in advice["rows"] if r["basis_id"] == IDS[1])
    assert mid["premium"] == 2000 and mid["below_reference"]
    assert mid["baseline_payout"] == 2060
    comp["rows"][1]["quote_id"] = quote(api, 50, IDS[1], trial=True)["quote_id"]
    for rows in (comp["rows"], comp["rows"][2:], comp["rows"][:1]):
        incomplete = preview(api, request, rows=rows, selected_basis_id=None)
        assert incomplete["status"] == "incomplete"
        assert incomplete["recommended_basis_id"] is incomplete["alternative_basis_id"] is None
        assert all(r["basis_id"] != IDS[1] for r in incomplete["rows"])
    comp["advice_request"]["insured_tons"] = 100
    assert api.post("proposals", json=request).status_code == 409


def test_ties_do_not_assign_arbitrary_choices(api, publication):
    execute("UPDATE v8_rates SET premium_per_ton=60 WHERE basis_id=?", IDS[0])
    request = offers(api, publication, preference="economy")
    tied = preview(api, request)
    assert tied["status"] == "tied"
    assert tied["recommended_basis_id"] is tied["alternative_basis_id"] is None
    assert [r["tied"] for r in tied["rows"]] == [True, True, False]
    request["comparison"]["rows"].reverse()
    assert preview(api, request) == tied
    execute("UPDATE v8_rates SET premium_per_ton=25 WHERE basis_id=?", IDS[0])
    execute("UPDATE v8_rates SET premium_per_ton=80 WHERE basis_id=?", IDS[1])
    advice = preview(api, offers(api, publication, preference="economy"))
    assert advice["recommended_basis_id"] == IDS[0] and advice["alternative_basis_id"] is None
    assert advice["upgrades"][0]["lower_price"] is advice["upgrades"][0]["upper_price"] is None


@pytest.mark.parametrize("terms", [{"deductible_per_ton": 10}, {"payout_cap_per_ton": 500}])
def test_different_terms_disable_protection_order_and_threshold(api, terms):
    change_product(IDS[1], **terms)
    request = body(quote(api, 100, IDS[0]), quote(api, 100, IDS[1]))
    opts = {"insured_tons": 100, "preference": "protection"}
    advice = preview(api, request, advice_request=opts)
    assert advice["status"] == "incomplete"
    assert advice["recommended_basis_id"] is None
    assert advice["upgrades"][0]["lower_price"] is advice["upgrades"][0]["upper_price"] is None
    opts.update(preference="economy")
    assert preview(api, request, advice_request=opts)["recommended_basis_id"] == IDS[0]


@pytest.mark.parametrize("excluded", ["regions", "sale_periods", "tons_options"])
def test_other_inapplicable_tiers_do_not_prevent_comparison(api, forecast, excluded):
    if excluded == "tons_options":
        change_product(IDS[2], tons_options=[100])
    doc = compare(api)
    version = post(
        api,
        publish_url(doc),
        **options(basis_ids=IDS, research_report_id=forecast()["id"], use_for_advice=True),
    )
    if excluded != "tons_options":
        change_product(IDS[2], **{excluded: ["其他范围"]})
    request = body(quote(api, 50, IDS[0]), quote(api, 50, IDS[1]))
    result = preview(
        api,
        request,
        selection_id=version["selection_id"],
        advice_request={"insured_tons": 50, "preference": "economy"},
    )
    assert result["status"] == "ready"
    assert {row["basis_id"] for row in result["rows"]} == set(IDS[:2])


def test_advice_rounds_forecast_to_cents_before_payout_like_manual_scenario(api):
    request = comparison(quote(api, 100, IDS[0]), quote(api, 100, IDS[1]))
    request.update(
        settlement_price=2221.3149,
        advice_request={"insured_tons": 100, "preference": "protection"},
    )
    manual = post(api, "compare", **request)
    selection = {"basis_ids": IDS[:2], "selection_id": "example", "version": 1}
    evidence = {
        "forecast": 2221.3149,
        "baseline": 2208.8,
        "model_tons": 100,
        "references": {IDS[0]: 10, IDS[1]: 50},
    }
    bases = {b["basis_id"]: b for b in api.get("bases").json()["items"]}
    result = sales_advice.suggest(Comparison(**request), selection, evidence, bases, manual["rows"])
    assert result["forecast"] == manual["settlement_price"] == 2221.31
    assert result["rows"][0]["forecast_payout"] == manual["rows"][2]["payout"] == 2869
    assert result["recommended_basis_id"] == IDS[1]


def test_save_recomputes_from_new_publication_without_repricing_or_forcing_choice(api, publication):
    request = offers(api, publication, preference="protection")
    initial = preview(api, request)
    assert initial["recommended_basis_id"] == IDS[2]
    higher_expense = compare(api, expense_rate=0.30)
    revised = post(
        api,
        publish_url(higher_expense),
        **options(basis_ids=IDS, research_report_id=publication[1]["id"], use_for_advice=True),
    )
    request["comparison"]["selection_id"] = revised["selection_id"]
    saved = post(api, "proposals", **request)
    assert saved["advice"]["recommended_basis_id"] == IDS[2]
    assert saved["advice"]["rows"][1]["below_reference"]
    assert {row["quote_id"]: row["premium"] for row in saved["advice"]["rows"]} == {
        row["quote_id"]: row["premium"] for row in initial["rows"]
    }
    request["comparison"]["advice_request"]["budget"] = 1
    assert api.post("proposals", json=request).status_code == 409


def test_legacy_request_fingerprint_kept_when_advice_is_omitted(api):
    request = body(quote(api))
    saved = post(api, "proposals", **request)
    assert "advice" not in saved
    old = {
        **request,
        "selection_id": None,
        "proposal_id": None,
        "expected_version": None,
        "reason": "",
        "selected": {**request["selected"], "guarantee_price": 2250.0},
        "comparison": {
            **request["comparison"],
            "selection_id": None,
            "settlement_price": 2100.0,
            "local_price": 2000.0,
        },
    }
    digest = hashlib.sha256(sales_v3.encode(["proposal", old]).encode()).hexdigest()
    receipt = execute(
        "SELECT fingerprint FROM v8_sales_requests WHERE request_id=?", request["request_id"]
    )[0]
    assert digest == receipt["fingerprint"]


def test_internal_snapshot_allows_manual_non_recommended_choice(api, publication):
    version, report = publication
    login(api, "sales")
    request = offers(api, publication, preference="protection", budget=6000)
    advice = preview(api, request)
    assert advice["recommended_basis_id"] == IDS[1]
    assert all(advice[k] is not None for k in sales_advice.PRICE_FIELDS)
    request["reason"] = "经办人保留低档"
    saved = post(api, "proposals", **request)
    assert saved["advice"] == advice and saved["reason"] == request["reason"]
    assert saved["selection"]["has_forecast"] is True
    assert saved["basis_id"] == IDS[0] and saved["quote"]["premium"] == 2500
    assert not saved["handoff_id"] and not saved["intent"]
    for private in (
        version["reason"],
        report["id"],
        report["conclusion"],
        report["judgment_id"],
        "reference_per_ton",
        "reference_premium",
        "expense_rate",
        "factor_values",
    ):
        assert private not in json.dumps(saved, ensure_ascii=False)
    assert not any(k.startswith("advice") for k in saved["comparison"])
    frozen = post(
        api,
        "compare",
        proposal_id=saved["proposal_id"],
        version=1,
        settlement_price=1900,
        local_price=2200,
    )
    assert not any(k.startswith("advice") for k in frozen)
    execute("DELETE FROM research_objects WHERE id=?", report["id"])
    assert api.post("compare", json=request["comparison"]).status_code == 409
    assert api.get(path(saved)).json() == saved
    assert post(api, "proposals", **request) == saved
    assert api.post("proposals", json={**request, "reason": "不同说明"}).status_code == 409
    assert deliver(api, intent(api, saved))["quote_id"] == request["quote_id"]
    envelope = execute("SELECT payload FROM v8_channel_dispatch")[0]["payload"]
    assert "advice" not in envelope and request["reason"] not in envelope


def test_released_scenarios_are_visible_to_sales_with_access_to_the_plan(api, publication):
    request = offers(api, publication, preference="economy")
    saved = post(api, "proposals", **request)
    assert saved["advice"]["forecast"] is not None
    login(api, "sales")
    assert api.get(path(saved)).status_code == 404
    execute("""UPDATE v8_employees SET actions='["read","sales","team"]'
        WHERE employee_id='EMP-003'""")
    team_plan = api.get("workspace?scope=team").json()["proposals"][0]
    for item in (team_plan, api.get(path(saved)).json()):
        assert item["advice"] == saved["advice"]
    # A legacy snapshot cannot inherit release from its linked publication.
    execute("UPDATE v3_proposals SET payload=json_remove(payload,'$._use_for_advice')")
    legacy = api.get(path(saved)).json()
    assert "advice" not in legacy and "has_forecast" not in legacy["selection"]


def test_private_links_and_legacy_versions_never_release_derived_values(api, forecast):
    doc = compare(api)
    report = forecast()
    params = options(basis_ids=IDS, research_report_id=report["id"])
    url = publish_url(doc)
    private = post(api, url, **params)
    assert private["use_for_advice"] is False
    with store.transaction() as conn:
        old = pilot.fetch(conn, "PRJ-001", private["selection_id"], pilot.SELECTION)
        del old["use_for_advice"]
        old.update(selection_id="SEL-legacy", version=2)
        pilot.insert(conn, pilot.SELECTION, old["selection_id"], old)
    public = post(api, url, **{**params, "expected_version": 2, "use_for_advice": True})
    assert public["use_for_advice"] is True
    assert api.get("pricing/evaluations/" + doc["evaluation_id"]).json()["versions"][-1] == public
    login(api, "sales")
    versions = {r["version"]: r for r in api.get("pricing/selections").json()["items"]}
    assert versions[3]["has_forecast"] is True
    request = offers(api, (public, report), preference="economy")
    assert preview(api, request)["status"] == "ready"
    for number in (1, 2):
        assert "has_forecast" not in versions[number]
        request["comparison"]["selection_id"] = versions[number]["selection_id"]
        result = preview(api, request)
        assert result["status"] == "ready"
        assert all(result[k] is None for k in sales_advice.PRICE_FIELDS)
        assert result["recommended_basis_id"] == IDS[0]
        assert result["model_tons"] is None
        assert all(
            r["forecast_payout"] is r["baseline_payout"] is r["below_reference"] is None
            for r in result["rows"]
        )
    saved = post(api, "proposals", **request)
    assert saved["advice"] == result and saved["basis_id"] == IDS[0]


def test_advice_publication_needs_publish_grant_and_an_aligned_forecast(api, forecast):
    url = publish_url(compare(api))
    assert api.post(url, json=options(use_for_advice=True)).status_code == 422
    assert api.post(url, json=options(use_for_advice="true")).status_code == 422
    close = forecast(price_field="closePrice")
    params = options(use_for_advice=True, research_report_id=close["id"])
    assert api.post(url, json=params).status_code == 409
    params["research_report_id"] = forecast()["id"]
    for actor in ("research", "sales"):
        login(api, actor)
        assert api.post(url, json=params).status_code == 403
    assert api.get("pricing/selections").json()["items"] == []


def test_missing_research_does_not_block_sales(api):
    version = post(api, publish_url(compare(api)), **options(basis_ids=IDS))
    request = offers(api, (version, None), preference="protection")
    for key in (version["selection_id"], None):
        response = preview(api, request, selection_id=key)
        assert response["status"] == "ready" and len(response["rows"]) == 3
        assert response["recommended_basis_id"] == IDS[2]
    saved = post(api, "proposals", **request)
    assert saved["quote"]["premium"] == 2500 and saved["advice"]["status"] == "ready"


def test_no_untrusted_inputs_or_offers(api, publication):
    request = offers(api, publication)
    comp = request["comparison"]
    for invalid in (
        {"budget": -1},
        {"preference": "auto"},
        {"area_mu": 0},
        {"expected_yield_tons": 99.99},
        {"locked_tons": 100.01},
        {"locked_tons": False},
        {"cost_per_ton": 0.001},
        {"stress_drop": 100},
        {"min_payout": 0},
        {"stress_drop": -1},
        {"min_payout": True},
        {"min_payout": 10.005},
        {"forecast": 2500},
        {"reference_per_ton": 10},
        {"recommended_basis_id": IDS[1]},
    ):
        bad = {**comp, "advice_request": {"insured_tons": 100, **invalid}}
        assert api.post("compare", json=bad).status_code == 422
        assert api.post("proposals", json={**request, "comparison": bad}).status_code == 422
    assert api.post("proposals", json={**request, "advice": {}}).status_code == 422
    assert api.post("compare", json={**comp, "region": "异地"}).status_code == 409
    swapped = {**request, "quote_id": comp["rows"][1]["quote_id"]}
    assert api.post("proposals", json=swapped).status_code == 409
    login(api, "sales")
    assert api.post("compare", json=comp).status_code == 404
    login(api, "other")
    assert api.post("compare?project_id=PRJ-002", json=comp).status_code == 409
    login(api)
    execute(
        """UPDATE v3_quotes SET payload=json_set(payload,'$.expires_at','2000-01-01T00:00:00Z')
        WHERE quote_id=?""",
        comp["rows"][-1]["quote_id"],
    )
    assert api.post("proposals", json=request).status_code == 409
    assert not execute("SELECT * FROM v3_proposals")


def test_archived_snapshot_and_request_retries_keep_original_rules(api, publication):
    from app.api.sales_v3_routes import Proposal

    request = offers(api, publication, budget=7000)
    saved = post(api, "proposals", **request)
    needs = request["comparison"]["advice_request"]
    needs.update(stress_drop=100, min_payout=None)
    original = Proposal(**request).model_dump()
    receipt = hashlib.sha256(sales_v3.encode(["proposal", original]).encode()).hexdigest()
    execute(
        "UPDATE v8_sales_requests SET fingerprint=? WHERE request_id=?",
        receipt,
        request["request_id"],
    )
    archived = {
        "request": needs.copy(),
        "model_tons": 100,
        "forecast_stress": 2100,
        "rows": [{"min_payout": 9000}],
    }
    execute(
        "UPDATE v3_proposals SET payload=json_set(payload,'$.advice',json(?))", json.dumps(archived)
    )
    assert api.get(path(saved)).json()["advice"] == archived
    assert post(api, "proposals", **request)["advice"] == archived
    del needs["stress_drop"], needs["min_payout"]
    assert post(api, "proposals", **request)["advice"] == archived
    needs.update(preference="compare")
    assert api.post("proposals", json=request).status_code == 409


def test_catalog_subset_uses_actual_rates_and_preserves_sales_grants(api):
    execute("UPDATE v8_rates SET premium_per_ton=55.12 WHERE basis_id=?", IDS[1])
    request = body(quote(api, 50, IDS[1]), quote(api, 50, IDS[0]))
    request["comparison"]["advice_request"] = {"insured_tons": 50, "preference": "economy"}
    advice = preview(api, request)
    assert advice["recommended_basis_id"] == IDS[0] and advice["alternative_basis_id"] == IDS[1]
    upgrade = advice["upgrades"][0]
    assert upgrade["premium_difference"] == 1506
    assert (upgrade["lower_price"], upgrade["upper_price"]) == (1630.12, 2219.88)
    saved = post(api, "proposals", **request)
    assert saved["advice"] == advice and saved["basis_id"] == IDS[1]
    execute("UPDATE v8_employees SET actions='[\"read\"]' WHERE employee_id='EMP-001'")
    assert api.post("compare", json=request["comparison"]).status_code == 403
    assert api.post("proposals", json=request).status_code == 403
    assert api.get(path(saved)).status_code == 403
