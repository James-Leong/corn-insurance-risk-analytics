"""Compare capped average-price contracts with paired Go pricing reports."""

import json
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from itertools import combinations
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from app.platform import catalog_v8, decision, pricing, research, store
from app.platform.pricing_models import QuoteInput
from app.platform.research_v3 import record_hash

EVALUATION = "v8_evaluation"
SELECTION = "v8_selection"


def conflict(message):
    pricing.fail(409, "COMPARISON_CONFLICT", message)


def insert(conn, kind, key, doc):
    payload = json.dumps(
        {**doc, "_record_hash": record_hash(doc)}, allow_nan=False, ensure_ascii=False
    )
    conn.execute(
        "INSERT INTO research_objects (id,kind,payload) VALUES (?,?,?)", (key, kind, payload)
    )


def decode(row, project, id_field):
    try:
        doc = json.loads(row["payload"])
        if (
            doc.pop("_record_hash") != record_hash(doc)
            or doc["project_id"] != project
            or doc[id_field] != row["id"]
        ):
            raise ValueError
        return doc
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        conflict("测算报告校验失败，请核实来源")


def fetch(conn, project, key, kind=EVALUATION):
    row = conn.execute(
        pricing.SELECT_PROJECT + " AND id=?", (kind, json.dumps(project), key)
    ).fetchone()
    if not row or row["id"] != key:
        return None
    return decode(row, project, "evaluation_id" if kind == EVALUATION else "selection_id")


def owned(conn, user, key):
    doc = fetch(conn, user["project_id"], key)
    if not doc or doc["_actor_id"] != user["id"]:
        pricing.fail(404, "NOT_FOUND", "未找到可访问的测算报告")
    return doc


def verify(conn, doc):
    # All legs are immutable. A lost or replaced source invalidates its references.
    reports = doc["_reports"]
    placeholders = ",".join("?" for _ in reports)
    rows = conn.execute(
        f"SELECT id,payload FROM research_objects WHERE kind=? AND id IN ({placeholders})",
        (pricing.KIND, *reports),
    ).fetchall()
    if len(rows) != len(reports):
        conflict("定价原始报告缺失，请重新测算")
    for row in rows:
        report = pricing.load_report(row, doc["project_id"], doc["_actor_id"])
        if record_hash(report) != reports.get(row["id"]):
            conflict("定价原始报告缺失或已变化，请重新测算")


def research_digest(conn, keys):
    """Pin the authenticated source records without copying private text to sales."""
    placeholders = ",".join("?" for _ in keys)
    rows = conn.execute(
        f"SELECT id,kind,payload FROM research_objects WHERE id IN ({placeholders})", tuple(keys)
    ).fetchall()
    if len(rows) != len(keys):
        conflict("内部依据缺失，请重新选择报告版本")
    try:
        return record_hash({r["id"]: [r["kind"], json.loads(r["payload"])] for r in rows})
    except (ValueError, TypeError, OverflowError):
        conflict("内部依据损坏，请重新选择报告版本")


def verify_reference(conn, version):
    if version.get("research_report_id") and (
        research_digest(conn, version["_research_keys"]) != version["_research_digest"]
    ):
        conflict("内部依据发生变更，请重新选择报告版本")


def versions(conn, doc):
    sql = (
        pricing.SELECT_OWNER
        + """ AND JSON_EXTRACT(payload,'$.evaluation_id')=JSON_EXTRACT(?, '$')
        ORDER BY sequence_no"""
    )
    args = (
        SELECTION,
        json.dumps(doc["project_id"]),
        json.dumps(doc["_actor_id"]),
        json.dumps(doc["evaluation_id"]),
    )
    return [
        decode(row, doc["project_id"], "selection_id") for row in conn.execute(sql, args).fetchall()
    ]


def visible(conn, doc):
    result = {k: v for k, v in doc.items() if not k.startswith("_")}
    result["versions"] = []
    for item in versions(conn, doc):
        version = {k: v for k, v in item.items() if not k.startswith("_")}
        try:
            verify_reference(conn, item)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            version["research_reference_valid"] = False
        result["versions"].append(version)
    return result


def detail(user, key):
    with closing(store.connect()) as conn:
        doc = owned(conn, user, key)
        verify(conn, doc)
        return visible(conn, doc)


def evaluations(user):
    with closing(store.connect()) as conn:
        args = (EVALUATION, json.dumps(user["project_id"]), json.dumps(user["id"]))
        rows = conn.execute(pricing.SELECT_OWNER + " ORDER BY sequence_no DESC", args).fetchall()
        items = []
        for row in rows:
            try:
                doc = decode(row, user["project_id"], "evaluation_id")
                if doc["_actor_id"] == user["id"]:
                    items.append(visible(conn, doc))
            except HTTPException as exc:
                if exc.status_code != 409:
                    raise
        return {"items": items, "invalid_count": len(rows) - len(items)}


def source(conn, product):
    try:
        snap = decision.model_snapshot(conn, product["instrument_id"])
        cutoff = datetime.fromisoformat(snap["cutoff_at"])
        if (
            not snap["source_version"]
            or datetime.fromisoformat(snap["available_at"]) > cutoff
            or cutoff.date().isoformat() != snap["as_of"]
            or any(
                snap[k] != product[k]
                for k in ("instrument_id", "ticker", "price_field", "fixing_dates", "as_of")
            )
            or product["price_field"] != "settlePrice"
            or product["deductible_per_ton"] != 0
            or product["payout_cap_per_ton"] <= 0
        ):
            raise ValueError
        return snap
    except (KeyError, TypeError, ValueError):
        conflict("行情来源、可得时点、采价日历或责任与产品不匹配")


def identity(basis):
    # The business clock advances without changing a product's identity.
    return record_hash({k: v for k, v in basis.items() if k != "business_at"})


def _inputs(conn, project, conditions):
    selected = set(conditions["basis_ids"])
    bases = [b for b in catalog_v8.bases(conn, project) if b["basis_id"] in selected]
    if not bases or len(bases) != len(conditions["basis_ids"]):
        conflict("请选择当前目录中不同的可售档位")
    if len({b["guarantee_price"] for b in bases}) != len(bases):
        conflict("请选择不同保障价的档位")
    product = bases[0]["product"]
    for b in bases:
        p = b["product"]
        if (
            any(
                product[k] != p[k]
                for k in (
                    "instrument_id",
                    "product_version",
                    "terms_version",
                    "ticker",
                    "price_field",
                    "fixing_dates",
                    "as_of",
                    "payout_cap_per_ton",
                    "deductible_per_ton",
                    "regions",
                    "sale_periods",
                )
            )
            or conditions["quantity"] not in p["tons_options"]
            or b["premium_per_ton"] is None
        ):
            conflict("请选择同一产品、条款和适用范围内有目录单价的档位及数量")
    snapshot = source(conn, product)
    if datetime.fromisoformat(bases[0]["business_at"]) < datetime.fromisoformat(
        snapshot["available_at"]
    ):
        conflict("当前业务时点尚不能使用该行情")
    return bases, snapshot


def _paths(report):
    return record_hash([e["prices"] for e in report["result"]["examples"]])


def _check(report, snap, first):
    market = report["market"]
    if (
        market["unit"] != "吨"
        or market["symbol"] != snap["ticker"]
        or any(
            market[k] != snap[k] for k in ("instrument_id", "as_of", "initial_price", "volatility")
        )
        or any(first[k] != report[k] for k in ("market", "model", "model_version", "api_version"))
        or _paths(first) != _paths(report)
    ):
        conflict("各次定价的行情、模型或路径不一致，请整组重新测算")


def _decimal(number):
    return Decimal(str(number))


def _row(basis, upper, lower):
    # Difference of two A legs, never B or a difference of hit probabilities.
    a, b = upper["result"]["a"], lower["result"]["a"]
    premium = _decimal(a["premium"]) - _decimal(b["premium"])
    pure = _decimal(a["pure_premium"]) - _decimal(b["pure_premium"])
    if min(premium, pure) < 0:
        conflict("封顶参考出现异常负值，请核实定价结果")
    quantity = _decimal(upper["input"]["quantity"])
    per_ton = premium / quantity
    return {
        **{
            k: basis[k]
            for k in (
                "basis_id",
                "product_version",
                "terms_version",
                "guarantee_price",
                "premium_per_ton",
            )
        },
        "quantity": float(quantity),
        "report_id": upper["report_id"],
        "lower_report_id": lower["report_id"],
        "lower_strike": lower["input"]["strike_price"],
        "upper_premium": a["premium"],
        "lower_premium": b["premium"],
        "upper_pure_premium": a["pure_premium"],
        "lower_pure_premium": b["pure_premium"],
        "reference_premium": float(premium),
        "reference_pure_premium": float(pure),
        "reference_per_ton": float(per_ton),
        "pure_per_ton": float(pure / quantity),
        "difference_per_ton": float(_decimal(basis["premium_per_ton"]) - per_ton),
    }


def _increment(low, high):
    def diff(field):
        return _decimal(high[field]) - _decimal(low[field])

    quantity = _decimal(high["quantity"])
    reference = diff("upper_premium") - diff("lower_premium")
    catalog = diff("premium_per_ton") * quantity
    return {
        "from_basis_id": low["basis_id"],
        "to_basis_id": high["basis_id"],
        "guarantee_price": float(diff("guarantee_price")),
        "reference_per_ton": float(reference / quantity),
        "premium_per_ton": float(diff("premium_per_ton")),
        "reference_premium": float(reference),
        "catalog_premium": float(catalog),
        "excess": float(reference - catalog),
    }


def _retry(conn, user, key, conditions):
    doc = fetch(conn, user["project_id"], key)
    if doc is None:
        return None
    if doc["_actor_id"] != user["id"] or doc["_conditions"] != conditions:
        conflict("同一请求编号的测算条件已改变")
    verify(conn, doc)
    return visible(conn, doc)


def compare(user, conditions, idempotency_key):
    project = user["project_id"]
    key = "EVAL-" + (
        record_hash([project, user["id"], idempotency_key]) if idempotency_key else uuid4().hex
    )
    with closing(store.connect()) as conn:
        if idempotency_key and (prior := _retry(conn, user, key, conditions)):
            return prior
        bases, snap = _inputs(conn, project, conditions)
    params = {k: v for k, v in conditions.items() if k != "basis_ids"}
    reports = []
    rows = []
    for basis in bases:
        strike = _decimal(basis["guarantee_price"])
        cap = _decimal(basis["product"]["payout_cap_per_ton"])
        for price in (strike, strike - cap):
            try:
                quote = QuoteInput(
                    instrument_id=snap["instrument_id"],
                    strike_price=price,
                    observation_days=len(snap["fixing_dates"]),
                    **params,
                )
            except ValidationError:
                pricing.fail(422, "INVALID_INPUT", "请核对数量、费率、利率和封顶后保障价")
            report = pricing.build_report(user, quote)
            if report["input"] != quote.model_dump():
                conflict("定价返回的条件与本次请求不一致")
            reports.append(report)
            _check(report, snap, reports[0])
        rows.append(_row(basis, *reports[-2:]))
    doc = {
        "evaluation_id": key,
        "project_id": project,
        "_actor_id": user["id"],
        "created_at": datetime.now(UTC).isoformat(),
        "_conditions": conditions,
        **params,
        "items": rows,
        "increments": [_increment(a, b) for a, b in combinations(rows, 2)],
        **{k: reports[0][k] for k in ("market", "model", "model_version")},
        **{k: snap[k] for k in ("source_version", "available_at", "fixing_dates", "cutoff_at")},
        "_snapshot": snap,
        "_catalog": bases,
        "_bases": {b["basis_id"]: identity(b) for b in bases},
        "_reports": {r["report_id"]: record_hash(r) for r in reports},
        "_paths": _paths(reports[0]),
    }
    # Do all network I/O before taking the lock, then recheck the sources.
    with research.connection() as conn:
        if idempotency_key and (prior := _retry(conn, user, key, conditions)):
            return prior
        if _inputs(conn, project, conditions) != (bases, snap):
            conflict("测算期间产品或行情发生变化，请重新测算")
        for report in reports:
            pricing.save_report(conn, user, report)
        insert(conn, EVALUATION, key, doc)
        verify(conn, doc)
        return visible(conn, doc)
