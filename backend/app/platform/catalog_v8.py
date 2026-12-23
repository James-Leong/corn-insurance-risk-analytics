"""Project-specific insurer catalog, customer references and separate quoting inputs."""

import json
import re
from datetime import date, datetime, timedelta, timezone
from math import isfinite

from app.platform.portal_v3 import reject

BEIJING = timezone(timedelta(hours=8))

# Allowlist the fields that may leave the insurer adapter.
PRODUCT_FIELDS = (
    "name",
    "version",
    "product_version",
    "terms_version",
    "ticker",
    "price_field",
    "instrument_id",
    "as_of",
    "sales_cutoff",
    "fixing_dates",
    "guarantee_price",
    "premium_per_ton",
    "deductible_per_ton",
    "payout_cap_per_ton",
    "tons_options",
    "regions",
    "sale_periods",
    "formula",
)


def _time(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("missing time zone")
    return result


def _amount(value):
    return type(value) in (int, float) and 0 <= value < 10**10 and isfinite(value)


PRODUCT_FIELDS_SET = frozenset(PRODUCT_FIELDS)

# The settlement rule is fixed. Dates and rates come from the insurer catalog.
_SETTLEMENT = {
    "price_field": "settlePrice",
    "formula": "min(max(保障价－五日结算均价－免赔额,0),每吨赔付上限)×保障吨数",
}
# V8's original wire format implies these units and calculation conventions.
# Check any explicit declarations before the public field projection.
_CONVENTIONS = {
    "price_unit": "元/吨",
    "quantity_unit": "吨",
    "currency": "CNY",
    "unit": "吨",
    "premium_unit": "元/吨",
    "fixing_method": "arithmetic_mean",
    "aggregation": "arithmetic_mean",
    "observation_days": 5,
}


def _money(value):
    return _amount(value) and round(value, 2) == value


def _trading_days(conn, ticker):
    """Read the registered calendar without requiring market prices or a model run."""
    row = conn.execute(
        "SELECT payload FROM research_objects WHERE id=? AND kind='v8_calendar'",
        ("CALENDAR-" + ticker,),
    ).fetchone()
    if row:
        calendar = json.loads(row["payload"])
        if calendar["ticker"] != ticker:
            return []
        days = calendar["dates"]
    else:
        # Installations with only the registered observation window can validate
        # that exact window, never arbitrary dates supplied by one catalog entry.
        source = conn.execute(
            "SELECT as_of,fixing_dates FROM v8_market_sources WHERE instrument_id=? "
            "AND ticker=? AND price_field=?",
            ("corn_" + ticker.lower(), ticker.lower(), _SETTLEMENT["price_field"]),
        ).fetchone()
        if not source:
            return []
        dates = json.loads(source["fixing_dates"])
        if not isinstance(dates, list) or len(dates) != 5:
            return []
        days = [str(source["as_of"]), *dates]
        if days != sorted(days):
            return []
    if not isinstance(days, list) or len(set(days)) != len(days):
        return []
    return sorted(days)


def supports_product(product):
    """Validate a live or frozen product without depending on today's sale window."""
    if not isinstance(product, dict) or not PRODUCT_FIELDS_SET.issubset(product):
        return False
    ticker = product["ticker"]
    if (
        not isinstance(ticker, str)
        or not re.fullmatch(r"C[0-9]{2}(?:0[1-9]|1[0-2])", ticker)
        or product["instrument_id"] != "corn_" + ticker.lower()
        or product.get("contract", ticker) not in (ticker, ticker.lower())
    ):
        return False
    if any(product[key] != expected for key, expected in _SETTLEMENT.items()):
        return False
    if any(product.get(key, expected) != expected for key, expected in _CONVENTIONS.items()):
        return False
    for key in ("name", "version", "product_version", "terms_version"):
        if not isinstance(product[key], str) or not product[key].strip():
            return False
    try:
        cutoff = _time(product["sales_cutoff"]).astimezone(BEIJING)
        dates = product["fixing_dates"]
        if not isinstance(dates, list) or len(dates) != 5:
            return False
        window = [product["as_of"], *dates]
        if window != sorted(set(window)) or any(
            date.fromisoformat(day).isoformat() != day or date.fromisoformat(day).weekday() >= 5
            for day in window
        ):
            return False
    except (ValueError, TypeError, OverflowError):
        return False
    first_fixing = datetime.fromisoformat(product["fixing_dates"][0]).replace(tzinfo=BEIJING)
    if cutoff.date().isoformat() < product["as_of"] or cutoff > first_fixing:
        return False
    for key in ("regions", "sale_periods"):
        values = product[key]
        if (
            not isinstance(values, list)
            or not values
            or not all(isinstance(v, str) and v.strip() for v in values)
        ):
            return False
    options = product["tons_options"]
    if (
        not isinstance(options, list)
        or not options
        or not all(type(v) is int and 0 < v <= 1_000_000 for v in options)
        or len(set(options)) != len(options)
    ):
        return False
    strike = product["guarantee_price"]
    deductible = product["deductible_per_ton"]
    cap = product["payout_cap_per_ton"]
    rate = product["premium_per_ton"]
    return (
        _money(strike)
        and _money(deductible)
        and deductible < strike
        and _money(cap)
        and cap > 0
        and (rate is None or _money(rate))
    )


def _basis(row, conn, calendars):
    data = json.loads(row["product"])
    if not supports_product(data):
        return None
    product = {key: data[key] for key in PRODUCT_FIELDS}
    ticker = product["ticker"]
    if ticker not in calendars:
        calendars[ticker] = _trading_days(conn, ticker)
    trading_days = calendars[ticker]
    if product["as_of"] not in trading_days:
        return None
    start = trading_days.index(product["as_of"]) + 1
    if trading_days[start : start + 5] != product["fixing_dates"]:
        return None
    business_at = _time(row["business_at"])
    if business_at.astimezone(BEIJING).date().isoformat() < product["as_of"]:
        return None
    if (
        not _time(row["adopted_at"])
        <= business_at
        < min(_time(row["expires_at"]), _time(product["sales_cutoff"]))
    ):
        return None
    return {
        **{
            k: row[k] for k in ("basis_id", "receipt_id", "adopted_at", "expires_at", "business_at")
        },
        **{
            k: product[k]
            for k in ("product_version", "terms_version", "guarantee_price", "premium_per_ton")
        },
        "product": product,
    }


def bases(conn, project):
    calendars = {}
    rows = conn.execute(
        "SELECT b.project_id,b.basis_id,b.receipt_id,b.adopted_at,b.expires_at,b.product,c.business_at "
        "FROM v8_bases b JOIN v8_clock c ON c.project_id=b.project_id "
        "WHERE b.project_id=? AND b.enabled=1",
        (project,),
    ).fetchall()
    result = []
    for row in rows:
        try:
            if row["project_id"] == project and (item := _basis(row, conn, calendars)):
                result.append(item)
        except (KeyError, ValueError, TypeError, OverflowError):
            # Reject a malformed entry without hiding independent saleable products.
            continue
    return sorted(result, key=lambda b: (b["guarantee_price"], b["basis_id"]))


def resolve(conn, project, basis_id):
    for basis in bases(conn, project):
        if basis["basis_id"] == basis_id:
            return basis
    reject(409, "该档位当前不可售，请刷新目录")


def customers(conn, project):
    rows = conn.execute(
        "SELECT customer_ref,label FROM v8_customers "
        "WHERE project_id=? AND enabled=1 ORDER BY customer_ref",
        (project,),
    ).fetchall()
    return [dict(row) for row in rows]


def quote_rate(conn, project, basis_id):
    resolve(conn, project, basis_id)
    row = conn.execute(
        "SELECT premium_per_ton FROM v8_rates WHERE project_id=? AND basis_id=?",
        (project, basis_id),
    ).fetchone()
    if not row or row["premium_per_ton"] is None:
        return None
    value = float(row["premium_per_ton"])
    if not _amount(value):
        reject(409, "无法核实保司回价")
    return value


def channel(conn, project):
    row = conn.execute(
        "SELECT channel_id,delivery FROM v8_channels WHERE project_id=?", (project,)
    ).fetchone()
    if (
        not row
        or not row["channel_id"]
        or row["delivery"] not in ("accepted", "redirect", "timeout")
    ):
        reject(409, "本项目尚无可用交接渠道")
    return dict(row)
