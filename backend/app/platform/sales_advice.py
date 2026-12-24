"""Compare validated insurer offers without changing the employee's choice."""

from collections import Counter
from decimal import Decimal
from itertools import pairwise

from app.platform import core_v3 as core

PRICE_FIELDS = ("forecast", "baseline")
RULES = {
    "compare": "仅按保障价并列展示，不指定建议档。",
    "economy": "按整单总保费从低到高比较。",
    "protection": "零免赔且每吨赔付上限相同时，按保障价从高到低比较。",
}


def _difference(left, right):
    return float(Decimal(str(left)) - Decimal(str(right)))


def _exposure(scope):
    needs = scope.advice_request
    unlocked = excess = gap = None
    if needs.locked_tons is not None:
        unlocked = _difference(scope.planned_tons, needs.locked_tons)
        excess = max(0, _difference(needs.insured_tons, unlocked))
        if needs.cost_per_ton is not None:
            shortfall = max(
                0, _difference(needs.cost_per_ton, core.rounded_price(scope.local_price))
            )
            gap = core.rounded_price(Decimal(str(shortfall)) * Decimal(str(unlocked)))
    return {"unlocked_tons": unlocked, "excess_tons": excess, "cost_gap": gap}


def _row(quote, needs, prices, evidence):
    over = None if needs.budget is None else max(0, _difference(quote["premium"], needs.budget))
    reference = evidence["references"].get(quote["basis_id"]) if evidence else None
    return {
        **{
            k: quote[k]
            for k in ("basis_id", "quote_id", "guarantee_price", "premium", "payout", "net")
        },
        **{
            field + "_payout": core.calculate(quote["product"], needs.insured_tons, prices[field])
            if evidence
            else None
            for field in PRICE_FIELDS
        },
        "budget_over": over,
        "meets_targets": not over,
        "below_reference": quote["premium_per_ton"] < reference if reference is not None else None,
        "tied": False,
    }


def _same_limits(offers):
    return (
        all(q["product"]["deductible_per_ton"] == 0 for q in offers)
        and len({q["product"]["payout_cap_per_ton"] for q in offers}) == 1
    )


def _upgrade(low, high):
    lower = upper = None
    # With identical caps the incremental payout rises from zero, plateaus,
    # then falls to zero as both liabilities reach the cap.
    extra = _difference(high["premium_per_ton"], low["premium_per_ton"])
    cap = low["product"]["payout_cap_per_ton"]
    if _same_limits([low, high]) and 0 <= extra < min(
        cap, _difference(high["guarantee_price"], low["guarantee_price"])
    ):
        lower = _difference(low["guarantee_price"], _difference(cap, extra))
        upper = _difference(high["guarantee_price"], extra)
        if lower < 0:
            lower = upper = None
    return {
        "from_basis_id": low["basis_id"],
        "to_basis_id": high["basis_id"],
        **{
            field + "_difference": _difference(high[field], low[field])
            for field in ("premium", "payout", "net")
        },
        "lower_price": lower,
        "upper_price": upper,
    }


def _rank(result, offers, preference):
    if preference == "protection" and not _same_limits(offers):
        result["message"] = "存在免赔额或每吨赔付上限不一致，请人工比较责任条款。"
        return

    def priority(row):
        return row["premium"] if preference == "economy" else -row["guarantee_price"]

    rows = result["rows"]
    if preference != "compare":
        rows.sort(key=lambda row: (not row["meets_targets"], priority(row)))
    matched = [r for r in rows if r["meets_targets"]]
    if not matched:
        result.update(status="unmet", message="各档总保费均超出预算，请核对差额。")
        return
    if preference == "compare":
        result.update(status="compared", message="请对照各档保费和情景赔款，自主选档。")
        return
    counts = Counter(priority(row) for row in matched)
    for row in matched:
        row["tied"] = counts[priority(row)] > 1
    if matched[0]["tied"]:
        result.update(status="tied", message="多档并列首位，请人工选档。")
        return
    result.update(status="ready", recommended_basis_id=matched[0]["basis_id"])
    if len(matched) == 1:
        result["message"] = "仅一档符合预算，未列备选。"
    elif matched[1]["tied"]:
        result["message"] = "多档并列第二，请人工选择备选档。"
    else:
        result["alternative_basis_id"] = matched[1]["basis_id"]
        result["message"] = "请核对建议档与备选档的保费和情景赔款，自主选档。"


def suggest(scope, selection, evidence, bases, rows):
    needs = scope.advice_request
    same_volume = [row for row in rows if row["insured_tons"] == needs.insured_tons]
    candidates = len(same_volume)
    if selection:
        products = (bases[key]["product"] for key in selection["basis_ids"])
        candidates = sum(
            scope.region in product["regions"]
            and scope.sale_period in product["sale_periods"]
            and needs.insured_tons in product["tons_options"]
            for product in products
        )
    offers = sorted(
        (row for row in same_volume if row["status"] == "quoted"),
        key=lambda q: (q["guarantee_price"], q["basis_id"]),
    )
    prices = {key: core.rounded_price(evidence[key]) if evidence else None for key in PRICE_FIELDS}
    result = {
        "status": "incomplete",
        "request": needs.model_dump(),
        "selection_id": selection and selection["selection_id"],
        "selection_version": selection and selection["version"],
        **prices,
        **_exposure(scope),
        "model_tons": evidence and evidence["model_tons"],
        "recommended_basis_id": None,
        "alternative_basis_id": None,
        "rule": "仅比较同量有效回价，有预算时剔除超预算档。" + RULES[needs.preference],
        "rows": [_row(q, needs, prices, evidence) for q in offers],
        "upgrades": [
            _upgrade(low, high)
            for low, high in pairwise(offers)
            if low["guarantee_price"] < high["guarantee_price"]
        ],
    }
    if candidates < 2:
        result["message"] = "同量适用档位不足两档，可继续手动选档。"
    elif len(offers) != candidates:
        result["message"] = f"已取得 {len(offers)}/{candidates} 档有效回价，请补齐询价或手动选档。"
    elif result["excess_tons"]:
        result.update(status="compared", message="仅作并列比较，可继续手动选档。")
    else:
        _rank(result, offers, needs.preference)
    if result["excess_tons"]:
        result["rule"] = RULES["compare"]
        result["message"] += "保障量超过未锁价量，请核实敞口。"
    return result
