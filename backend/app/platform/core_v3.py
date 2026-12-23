"""Contract arithmetic for both quotations and frozen proposals."""

from datetime import UTC, datetime
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

from app.platform.business import claim_rule
from app.platform.portal_v3 import reject


def identifier(prefix):
    return f"{prefix}-{uuid4().hex[:16]}"


def now():
    return datetime.now(UTC).isoformat()


def calculate(product, tons, price):
    policy = {
        "product_snapshot": {**product, "version": product["product_version"]},
        "guarantee_price": product["guarantee_price"],
        "tons": tons,
    }
    return claim_rule(policy, {"average_price": price})["rule_amount"]


def historical(conn, product):
    days = product["fixing_dates"]
    if len(set(days)) != 5 or len(days) != 5 or product["price_field"] != "settlePrice":
        reject(409, "合同采价口径无效")
    bars = conn.execute(
        "SELECT trade_date,settle_price FROM market_daily_bars WHERE ticker=? "
        "AND trade_date IN (?,?,?,?,?) ORDER BY trade_date",
        (product["ticker"].lower(), *days),
    ).fetchall()
    if [str(b["trade_date"]) for b in bars] != days or any(
        b["settle_price"] is None or b["settle_price"] <= 0 for b in bars
    ):
        reject(409, "缺少有效的合同五日结算价，无法核验")
    return [{"date": str(b["trade_date"]), "price": float(b["settle_price"])} for b in bars]


def mean_price(fixings):
    return float(sum(Decimal(str(x["price"])) for x in fixings) / 5)


def rounded_price(value):
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def total(rate, tons):
    if rate is None:
        return None
    amount = Decimal(str(rate))
    if not amount.is_finite() or amount < 0 or amount != Decimal(str(rounded_price(amount))):
        reject(409, "计费单价无效，请核对保司报价")
    return rounded_price(amount * tons)


def scenario(comparison, settlement, local, *, history=None):
    """Reprice the hypothesis only. Preserve each row's original fee and liability."""
    price = mean_price(history) if history else rounded_price(settlement)
    local = rounded_price(local)
    income = Decimal(str(local)) * comparison["planned_tons"]
    rows = []
    for row in comparison["rows"]:
        tons, premium = row["insured_tons"], row["premium"]
        payout = calculate(row["product"], tons, price) if tons else 0
        net = Decimal(str(payout)) - Decimal(str(premium)) if premium is not None else None
        rows.append(
            {
                **row,
                "payout": payout,
                "net": float(net) if net is not None else None,
                "total": float(income + net) if net is not None else None,
                "premium_difference": None,
                "payout_difference": None,
            }
        )
    base = {r["insured_tons"]: r for r in rows if r["basis_id"] == comparison["selected_basis_id"]}
    for row in rows:
        other = base.get(row["insured_tons"])
        if not other or other is row:
            continue
        row["payout_difference"] = rounded_price(row["payout"] - other["payout"])
        if row["status"] == other["status"] and row["status"] in ("quoted", "trial"):
            row["premium_difference"] = rounded_price(row["premium"] - other["premium"])
    result = {
        **comparison,
        "rows": rows,
        "settlement_price": price,
        "local_price": local,
        "source": "assumption",
    }
    if history:
        result.update(source="historical", fixings=history, mean_price=price)
    return result
