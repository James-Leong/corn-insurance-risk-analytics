"""Employee proposals, immutable comparison snapshots and single-use handoffs."""

import hashlib
import json
from datetime import UTC, datetime

from fastapi import HTTPException

from app.platform import catalog_v8 as catalog
from app.platform import core_v3 as core
from app.platform import mock_core_v3, receipts_v8, sales_advice, selections_v8, store
from app.platform.portal_v3 import local_demo, reject
from app.platform.sales_clock_v8 import (
    expired,
    issue_times,
    project_archive,
    project_old_quote,
    project_time,
    stamp,
)

PROPOSALS = """
SELECT p.*,i.customer_ref,h.handoff_id
FROM v3_proposals p
LEFT JOIN v3_intents i ON i.proposal_id=p.proposal_id AND i.version=p.version AND i.actor_id=p.actor_id
LEFT JOIN v3_handoffs h ON h.proposal_id=p.proposal_id AND h.version=p.version
 AND h.actor_id=p.actor_id AND h.project_id=p.project_id
WHERE p.project_id=?"""
HANDOFFS = """
SELECT h.*,d.status FROM v3_handoffs h
LEFT JOIN v8_channel_dispatch d ON d.handoff_id=h.handoff_id
 AND d.project_id=h.project_id AND d.channel_id=h.channel_id
WHERE h.project_id=?"""
SELECTED = (
    "basis_id",
    "product_version",
    "terms_version",
    "guarantee_price",
    "region",
    "sale_period",
    "planned_tons",
    "insured_tons",
)


def encode(data):
    return json.dumps(data, sort_keys=True, allow_nan=False, ensure_ascii=False)


def once(conn, user, operation, request, create):
    """Inside the serialized business transaction, record the write and its receipt together."""
    key = (user["project_id"], user["id"], request.request_id)
    payload = request.model_dump()
    if operation == "proposal" and payload["comparison"]["advice_request"] is None:
        # Keep pre-advice request fingerprints valid on a retry after an upgrade.
        del payload["comparison"]["advice_request"]
    digest = hashlib.sha256(encode([operation, payload]).encode()).hexdigest()
    row = conn.execute(
        "SELECT fingerprint,response FROM v8_sales_requests WHERE project_id=? AND actor_id=? AND request_id=?",
        key,
    ).fetchone()
    if row:
        if operation == "proposal" and row["fingerprint"] != digest:
            # A request with just quantity/budget also existed before preferences.
            if archived := request.comparison.archived_inputs():
                payload["comparison"]["advice_request"] = archived
                digest = hashlib.sha256(encode([operation, payload]).encode()).hexdigest()
        if row["fingerprint"] != digest:
            reject(409, "该请求号已用于其他内容，请刷新后核对")
        return json.loads(row["response"])
    result = create()
    conn.execute(
        "INSERT INTO v8_sales_requests(project_id,actor_id,request_id,fingerprint,response,created_at)"
        " VALUES(?,?,?,?,?,?)",
        (*key, digest, encode(result), core.now()),
    )
    return result


def matches(original, current):
    # business_at is a moving clock, not part of the underlying terms.
    return current and {**original, "business_at": current["business_at"]} == current


def terms(basis, scope, tons):
    p = basis["product"]
    if scope.region not in p["regions"] or scope.sale_period not in p["sale_periods"]:
        reject(409, "档位不适用于该地区或拟售期")
    if tons not in p["tons_options"] or tons > scope.planned_tons:
        reject(409, "请核对可保数量及预计售粮量")
    return {
        **{k: basis[k] for k in SELECTED[:4]},
        "region": scope.region,
        "sale_period": scope.sale_period,
        "planned_tons": scope.planned_tons,
        "insured_tons": tons,
    }


def trial_row(basis, selection):
    rate = basis["premium_per_ton"]
    amount = core.total(rate, selection["insured_tons"])
    return {
        **selection,
        "quote_id": None,
        "official_quote_id": None,
        "premium_per_ton": rate,
        "trial_premium": amount,
        "premium": amount,
        "issued_at": basis["adopted_at"] if rate is not None else None,
        "source_id": basis["receipt_id"] if rate is not None else None,
        "expires_at": None,
        "expired": False,
        "status": "trial" if rate is not None else "pending",
    }


def quote(conn, user, request, *, trial=False):
    project = user["project_id"]
    basis = None

    def issue():
        nonlocal basis
        basis = catalog.resolve(conn, project, request.basis_id)
        q = trial_row(basis, terms(basis, request, request.insured_tons))
        rate = None if trial else catalog.quote_rate(conn, project, request.basis_id)
        if rate is not None:
            official = core.identifier("OFFER")
            q.update(
                status="quoted",
                premium_per_ton=rate,
                premium=core.total(rate, request.insured_tons),
                official_quote_id=official,
                source_id=official,
            )
        if q["premium"] is not None:
            q.update(quote_id=core.identifier("QT"), **issue_times(basis, rate is not None))
            conn.execute(
                "INSERT INTO v3_quotes(quote_id,project_id,actor_id,payload) VALUES (?,?,?,?)",
                (q["quote_id"], project, user["id"], encode({**q, "basis": basis})),
            )
        return q

    result = once(conn, user, "trial" if trial else "quote", request, issue)
    if basis is None and local_demo() and result.get("quote_id"):
        # An old request must never grant a new lifetime to an archived offer.
        if "recorded_at" not in result:
            row = conn.execute(
                "SELECT payload FROM v3_quotes WHERE quote_id=? AND project_id=? AND actor_id=?",
                (result["quote_id"], project, user["id"]),
            ).fetchone()
            if not row:
                reject(409, "无法核对旧版计费记录，请重新询价")
            project_old_quote(result, json.loads(row["payload"])["basis"])
            return result
    at = basis["business_at"] if basis else project_time(conn, project)
    return {**result, "expired": expired(result, at)}


def current_quote(conn, user, key, basis, selection):
    row = conn.execute(
        "SELECT payload FROM v3_quotes WHERE quote_id=? AND project_id=? AND actor_id=?",
        (key, user["project_id"], user["id"]),
    ).fetchone()
    if not row:
        reject(404, "计费记录不存在或无权使用")
    q = json.loads(row["payload"])
    fields = set(trial_row(basis, selection)) | {"basis"}
    if local_demo() and isinstance(q, dict):
        fields.add("recorded_at")
        if q.get("status") == "quoted":
            fields.add("valid_until")
    if not isinstance(q, dict) or set(q) != fields or not isinstance(q["basis"], dict):
        reject(409, "计费记录不完整，请重新询价")
    original = q.pop("basis")
    if (
        q["quote_id"] != key
        or not matches(original, basis)
        or (local_demo() and stamp(q["issued_at"]) != stamp(original.get("business_at")))
        or any(q[k] != v for k, v in selection.items())
    ):
        reject(409, "报价和所选档位、条款或数量不一致，请重新询价")
    if expired(q, basis["business_at"]) or stamp(
        q.get("recorded_at", q["issued_at"])
    ) > datetime.now(UTC):
        reject(409, "报价已过期或时间异常，请重新询价")
    if (
        q["status"] not in ("trial", "quoted")
        or (q["status"] == "quoted") != bool(q["official_quote_id"])
        or q["source_id"] != (q["official_quote_id"] or basis["receipt_id"])
        or q["expired"] is not False
        or type(q["premium_per_ton"]) not in (int, float)
        or q["premium"] is None
        or q["premium"] != core.total(q["premium_per_ton"], q["insured_tons"])
        or q["trial_premium"] != core.total(basis["premium_per_ton"], q["insured_tons"])
        or (q["status"] == "trial" and q["premium"] != q["trial_premium"])
    ):
        reject(409, "计费记录异常，请重新询价")
    return q


def flag_deadlines(conn, project, plans, business_at):
    """A shortened deadline can invalidate a quote, never rewrite a frozen price or term."""
    references = {}
    for p in plans:
        for q in [p["quote"], *p["comparison"]["rows"]]:
            if q["status"] == "quoted":
                references.setdefault((p["actor_id"], q["quote_id"]), []).append(q)
    ids = [key for _, key in references]
    for start in range(0, len(ids), 500):
        batch = ids[start : start + 500]
        marks = ",".join("?" for _ in batch)
        for row in conn.execute(
            f"SELECT quote_id,actor_id,payload FROM v3_quotes WHERE project_id=? AND quote_id IN ({marks})",
            (project, *batch),
        ).fetchall():
            records = references.get((row["actor_id"], row["quote_id"]), [])
            try:
                current = json.loads(row["payload"])
                disabled = current["status"] != "quoted" or expired(current, business_at)
            except (HTTPException, KeyError, TypeError, ValueError):
                disabled = True
            for q in records:
                q["expired"] = disabled or q["expired"]


def comparison(conn, user, request, selection_id=None):
    project = user["project_id"]
    if selection_id and request.selection_id and selection_id != request.selection_id:
        reject(409, "候选档位报告版本不一致")
    selection_id = selection_id or request.selection_id
    bases = {b["basis_id"]: b for b in catalog.bases(conn, project)}
    selection = evidence = None
    if selection_id and request.advice_request:
        selection, evidence = selections_v8.resolve_for_advice(conn, project, selection_id, bases)
    elif selection_id:
        selection = selections_v8.resolve(conn, project, selection_id)
    rows = [
        {
            "basis_id": None,
            "product_version": None,
            "terms_version": None,
            "guarantee_price": None,
            "insured_tons": 0,
            "product": None,
            "premium": 0,
            "trial_premium": 0,
            "status": "uninsured",
            "quote_id": None,
            "official_quote_id": None,
            "source_id": None,
            "issued_at": None,
            "expires_at": None,
            "expired": False,
        }
    ]
    seen = set()
    for item in request.rows:
        key = (item.basis_id, item.insured_tons)
        if key in seen:
            reject(422, "比较组合重复")
        seen.add(key)
        basis = bases.get(item.basis_id)
        if not basis or (selection and item.basis_id not in selection["basis_ids"]):
            reject(409, "档位不可售或不在候选报告范围，请刷新或改按目录办理")
        product = basis["product"]
        if len(rows) > 1 and any(
            product[k] != rows[1]["product"][k] for k in ("ticker", "price_field", "fixing_dates")
        ):
            reject(409, "合约或采价窗口不一致，无法同口径比较")
        chosen = terms(basis, request, item.insured_tons)
        q = (
            current_quote(conn, user, item.quote_id, basis, chosen)
            if item.quote_id
            else trial_row(basis, chosen)
        )
        rows.append({**q, "product": product, "catalog_receipt_id": basis["receipt_id"]})
    if request.selected_basis_id and not any(k == request.selected_basis_id for k, _ in seen):
        reject(409, "所选档位不在比较列表")
    data = request.model_dump(exclude={"rows", "advice_request"})
    data.update(rows=rows, selection_id=selection_id)
    result = core.scenario(data, request.settlement_price, request.local_price)
    if options := request.advice_request:
        if not any(tons == options.insured_tons for _, tons in seen):
            reject(409, "建议保障量不在比较列表中")
        result["advice"] = sales_advice.suggest(request, selection, evidence, bases, result["rows"])
    return result, selection, bases


def unpack(row, bases, business_at, *, progress_only=False):
    if not row:
        reject(404, "建议书不存在或无权查看")
    p = json.loads(row["payload"])
    if (
        p["proposal_id"] != row["proposal_id"]
        or p["version"] != row["version"]
        or p["actor_id"] != row["actor_id"]
        or p["quote"]["quote_id"] != row["quote_id"]
    ):
        reject(409, "建议书与原始记录不一致")
    # Verify the actual archived terms. A later catalog withdrawal must not invalidate
    # a supported snapshot, nor turn an unsupported liability into a five-day settlement.
    if (
        not catalog.supports_product(p["product"])
        or p["basis"]["product"] != p["product"]
        or any(
            not catalog.supports_product(r.get("product"))
            for r in p["comparison"]["rows"]
            if r.get("basis_id") or r.get("insured_tons")
        )
    ):
        if progress_only and row["handoff_id"]:
            return {
                "proposal_id": row["proposal_id"],
                "version": row["version"],
                "actor_id": row["actor_id"],
                "handoff_id": row["handoff_id"],
                "customer_ref": row["customer_ref"],
                "basis_id": p["basis_id"],
                "quote": {"quote_id": row["quote_id"], "premium": p["quote"]["premium"]},
            }
        reject(409, "该版含不支持的采价或责任条款，请核对保司原始记录")
    # Never infer permission for a legacy snapshot from a linked report or a newer version.
    if p.pop("_use_for_advice", False) is not True:
        if p.get("selection"):
            p["selection"].pop("has_forecast", None)
        if p.get("advice") and p["advice"].get("model_tons") is not None:
            del p["advice"]
    for q in [p["quote"], *p["comparison"]["rows"]]:
        q["expired"] = expired(q, business_at)
    archived = project_archive(p)
    catalog_match = bool(matches(p["basis"], bases.get(p["basis_id"])))
    return {
        **p,
        "customer_ref": row["customer_ref"],
        "intent": row["customer_ref"] is not None,
        "handoff_id": row["handoff_id"],
        "archived": archived,
        "catalog_match": catalog_match,
        "available": not archived and catalog_match,
    }


def proposal(conn, user, key, version, *, latest=False):
    project = user["project_id"]
    sql = PROPOSALS + " AND p.proposal_id=?"
    params = [project, key]
    if latest or "team" not in user["actions"]:
        sql += " AND p.actor_id=?"
        params.append(user["id"])
    if not latest:
        sql += " AND p.version=?"
        params.append(version)
    row = conn.execute(sql + " ORDER BY p.version DESC LIMIT 1", params).fetchone()
    if row and row["version"] != version:
        reject(409, "已有更新版本，请刷新后操作")
    at = project_time(conn, project)
    result = unpack(row, {b["basis_id"]: b for b in catalog.bases(conn, project)}, at)
    flag_deadlines(conn, project, [result], at)
    return result


def save(conn, user, request):
    project = user["project_id"]

    def create():
        if request.comparison.retry_only:
            reject(422, "旧版压力幅度和最低赔款条件已停用，请重新比较")
        if bool(request.proposal_id) != (request.expected_version is not None):
            reject(422, "改版须同时提供原建议书编号和版本")
        if conn.execute(
            "SELECT 1 FROM v3_proposals WHERE quote_id=? AND project_id=? AND actor_id=?",
            (request.quote_id, project, user["id"]),
        ).fetchone():
            reject(409, "该计费记录已使用，请重新询价")
        chosen = request.selected.model_dump()
        inputs = request.comparison
        if inputs.advice_request and inputs.advice_request.insured_tons != chosen["insured_tons"]:
            reject(409, "建议保障量与选定保障量不一致，请重新比较")
        if inputs.selected_basis_id is None:
            inputs = inputs.model_copy(update={"selected_basis_id": chosen["basis_id"]})
        comp, selection, bases = comparison(conn, user, inputs, request.selection_id)
        advice = comp.pop("advice", None)
        basis = bases.get(chosen["basis_id"])
        row = next((r for r in comp["rows"] if r["quote_id"] == request.quote_id), None)
        if (
            not row
            or not basis
            or any(row[k] != v for k, v in chosen.items())
            or comp["selected_basis_id"] != chosen["basis_id"]
        ):
            reject(409, "比较行、选定条件和计费记录不符")
        q = current_quote(conn, user, request.quote_id, basis, chosen)
        key, version = core.identifier("PLAN"), 1
        if request.proposal_id:
            old = proposal(conn, user, request.proposal_id, request.expected_version, latest=True)
            if old["handoff_id"]:
                reject(409, "已交接的建议书只能按原流水跟进，请另建")
            if stamp(q.get("recorded_at", q["issued_at"])) < stamp(
                old.get("recorded_at", old["created_at"])
            ):
                reject(409, "改版请重新询价")
            key, version = old["proposal_id"], old["version"] + 1
        recorded = core.now()
        result = {
            "proposal_id": key,
            "version": version,
            "actor_id": user["id"],
            "created_at": basis["business_at"] if local_demo() else recorded,
            "selected": chosen,
            "basis": basis,
            "basis_id": chosen["basis_id"],
            "product": basis["product"],
            "quote": q,
            "comparison": comp,
            "selection_id": comp["selection_id"],
            "selection": selection,
            "matched_basis_ids": selection["basis_ids"] if selection else [],
            "reason": request.reason,
        }
        if local_demo():
            result["recorded_at"] = recorded
        if advice:
            result["advice"] = advice
        if selection and selection.get("has_forecast"):
            result["_use_for_advice"] = True
        conn.execute(
            "INSERT INTO v3_proposals(proposal_id,version,project_id,actor_id,quote_id,report_id,created_at,payload)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                key,
                version,
                project,
                user["id"],
                request.quote_id,
                comp["selection_id"],
                recorded,
                encode(result),
            ),
        )
        return {"proposal_id": key, "version": version}

    saved = once(conn, user, "proposal", request, create)
    return proposal(conn, user, saved["proposal_id"], saved["version"])


def check_customer(conn, user, ref):
    if not any(c["customer_ref"] == ref for c in catalog.customers(conn, user["project_id"])):
        reject(403, "客户引用未获授权，请到保司渠道核对")


def intent(conn, user, key, version, request):
    def create():
        p = proposal(conn, user, key, version, latest=True)
        check_customer(conn, user, request.customer_ref)
        if p["intent"]:
            if p["customer_ref"] != request.customer_ref:
                reject(409, "该版本已记录其他客户意向")
        else:
            if not p["available"]:
                reject(409, "当前档位条件有变，请重新询价")
            conn.execute(
                "INSERT INTO v3_intents(proposal_id,version,customer_ref,actor_id,created_at) VALUES(?,?,?,?,?)",
                (
                    key,
                    version,
                    request.customer_ref,
                    user["id"],
                    project_time(conn, user["project_id"]) or core.now(),
                ),
            )
        return {"proposal_id": key, "version": version}

    once(conn, user, ["intent", key, version], request, create)
    return proposal(conn, user, key, version)


def transfer(user, key, version, request):
    """Reserve a single local ID. A retry always reads that ID, even after a lost response."""
    project = user["project_id"]
    outbound = None
    with store.transaction() as conn:

        def reserve():
            nonlocal outbound
            p = proposal(conn, user, key, version, latest=True)
            if p["handoff_id"]:
                return {"handoff_id": p["handoff_id"]}
            if not p["intent"]:
                reject(409, "请先记录客户意向")
            check_customer(conn, user, p["customer_ref"])
            if not p["available"]:
                reject(409, "可售条件已变更，请重新询价")
            if p["quote"]["expired"]:
                reject(409, "报价已过期，请重新询价")
            q = current_quote(conn, user, p["quote"]["quote_id"], p["basis"], p["selected"])
            rows = [r for r in p["comparison"]["rows"] if r["quote_id"] == q["quote_id"]]
            if (
                q["status"] != "quoted"
                or q != p["quote"]
                or set(p["selected"]) != set(SELECTED)
                or p["comparison"]["selected_basis_id"] != q["basis_id"]
                or len(rows) != 1
                or any(rows[0].get(k) != v for k, v in q.items())
                or rows[0]["product"] != p["product"]
                or p["basis"]["product"] != p["product"]
            ):
                reject(409, "请使用与选中条件一致的有效正式报价交接")
            channel = catalog.channel(conn, project)
            if local_demo():
                channel["business_at"] = project_time(conn, project)
            handoff = core.identifier("HO")
            conn.execute(
                "INSERT INTO v3_handoffs(handoff_id,proposal_id,version,project_id,actor_id,channel_id,created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (
                    handoff,
                    key,
                    version,
                    project,
                    user["id"],
                    channel["channel_id"],
                    channel.get("business_at") or core.now(),
                ),
            )
            outbound = (
                channel,
                {
                    **p["selected"],
                    "project_id": project,
                    "proposal_id": key,
                    "version": version,
                    "customer_ref": p["customer_ref"],
                    "handoff_id": handoff,
                    "quote_id": q["quote_id"],
                    "official_quote_id": q["official_quote_id"],
                    "premium": q["premium"],
                },
            )
            return {"handoff_id": handoff}

        pointer = once(conn, user, ["handoff", key, version], request, reserve)
    if outbound:
        try:
            mock_core_v3.dispatch(*outbound)
        except (TimeoutError, ConnectionError):
            # Delivery outcome is unknown. Never replay an external submission here.
            pass
    with store.transaction() as conn:
        return query(conn, user, pointer["handoff_id"])


def render(conn, user, row, p):
    if not p or row["actor_id"] != p["actor_id"] or row["handoff_id"] != p["handoff_id"]:
        reject(404, "无权查阅该交接流水")
    handoff = {**dict(row), "status": row["status"] or "pending"}
    if "product" not in p:
        # Only the original channel progress is meaningful for unsupported contracts.
        user = {**user, "actions": [a for a in user["actions"] if a != "details"]}
    return receipts_v8.read_receipts(conn, handoff, p, user)


def query(conn, user, handoff_id):
    row = conn.execute(
        HANDOFFS + " AND h.handoff_id=?", (user["project_id"], handoff_id)
    ).fetchone()
    if not row or (row["actor_id"] != user["id"] and "team" not in user["actions"]):
        reject(404, "未找到交接流水")
    linked = conn.execute(
        PROPOSALS + " AND h.handoff_id=?", (user["project_id"], handoff_id)
    ).fetchone()
    at = project_time(conn, user["project_id"])
    return render(conn, user, row, unpack(linked, {}, at, progress_only=True))


def workspace(conn, user, scope):
    if scope == "team" and "team" not in user["actions"]:
        reject(403, "当前员工无团队查看授权")
    project = user["project_id"]
    params = (project, user["id"]) if scope == "mine" else (project,)
    bases = {b["basis_id"]: b for b in catalog.bases(conn, project)}
    at = project_time(conn, project)
    sql = (
        PROPOSALS
        + (" AND p.actor_id=?" if scope == "mine" else "")
        + " ORDER BY p.created_at DESC,p.version DESC"
    )
    plans, warnings, linked = [], [], {}
    latest = {}
    for row in conn.execute(sql, params).fetchall():
        # Count authorized revisions before screening their contents. An isolated
        # newer revision must never make the last readable one editable again.
        key = row["proposal_id"]
        latest[key] = max(latest.get(key, 0), row["version"])
        try:
            p = unpack(row, bases, at, progress_only=True)
            if p["handoff_id"]:
                linked[p["handoff_id"]] = p
            if "product" in p:
                plans.append(p)
            else:
                warnings.append(
                    f"{p['proposal_id']} V{p['version']} 条款不适用，仅保留原流水 {p['handoff_id']} 的办理进度"
                )
        except (HTTPException, ValueError, TypeError, KeyError):
            warnings.append(
                f"{row['proposal_id']} V{row['version']} 版本资料异常，已隔离，请核实原记录"
            )
    for p in plans:
        p["latest_version"] = latest[p["proposal_id"]]
    flag_deadlines(conn, project, plans, at)
    sql = (
        HANDOFFS + (" AND h.actor_id=?" if scope == "mine" else "") + " ORDER BY h.created_at DESC"
    )
    handoffs = []
    for row in conn.execute(sql, params).fetchall():
        if row["handoff_id"] in linked:
            try:
                handoffs.append(render(conn, user, row, linked[row["handoff_id"]]))
            except (HTTPException, ValueError, TypeError, KeyError):
                warnings.append(f"{row['handoff_id']} 回执资料异常，请按原流水核实")
    return {
        "scope": scope,
        "project_id": project,
        "bases": list(bases.values()),
        "warnings": warnings,
        "product": next(iter(bases.values()))["product"] if bases else None,
        "customers": catalog.customers(conn, project),
        "proposals": plans,
        "handoffs": handoffs,
    }
