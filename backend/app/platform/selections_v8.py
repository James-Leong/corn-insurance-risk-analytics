"""Versioned tier choices. Never derive sale eligibility or a price from model costs."""

import json
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import HTTPException

from app.platform import catalog_v8, pilot, pricing, research, research_v3
from app.platform.research_v3 import record_hash


def _sensitivity(conn, doc, chosen, key):
    user = {"project_id": doc["project_id"], "id": doc["_actor_id"]}
    other = pilot.owned(conn, user, key)
    pilot.verify(conn, other)
    row = other["items"][0]
    basis_id = row["basis_id"]
    original = next((r for r in doc["items"] if r["basis_id"] == basis_id), None)
    if (
        len(other["items"]) != 1
        or basis_id not in chosen
        or not original
        or doc["expense_rate"] == other["expense_rate"]
        or doc["_bases"][basis_id] != other["_bases"][basis_id]
        or original["reference_pure_premium"] != row["reference_pure_premium"]
        or any(
            doc[k] != other[k]
            for k in (
                "quantity",
                "risk_free_rate",
                "market",
                "model",
                "model_version",
                "_snapshot",
                "_paths",
            )
        )
    ):
        pilot.conflict("费用对照须为已选单档，除费用外的条件、路径和纯保费须相同")
    return record_hash(other)


def _matched(conn, doc, chosen, catalog):
    rows = [
        catalog[key]
        for key in chosen
        if key in catalog and doc["_bases"].get(key) == pilot.identity(catalog[key])
    ]
    if not rows:
        return []
    if pilot.source(conn, rows[0]["product"]) != doc["_snapshot"]:
        pilot.conflict("测算行情或观察窗口已变化，请重新测算")
    return [row["basis_id"] for row in rows]


def _catalog(conn, project):
    return {b["basis_id"]: b for b in catalog_v8.bases(conn, project)}


def _forecast(conn, user, key, product, doc):
    if not key:
        return {}, {}
    terms = {**product, "cutoff_at": doc["cutoff_at"], "source_version": doc["source_version"]}
    ref = research_v3.prediction_reference(conn, user, key, terms)
    report = research_v3.read(conn, "report", key, user["project_id"])
    keys = [key, ref["run_id"], report["dataset_id"]]
    if ref["judgment_id"]:
        keys.append(ref["judgment_id"])
    return ref, {"_research_keys": keys, "_research_digest": pilot.research_digest(conn, keys)}


def publish(user, key, data):
    if not {"research", "publish"}.issubset(user["actions"]):
        pricing.fail(403, "FORBIDDEN", "当前员工无报告发布授权")
    use_for_advice = data.get("use_for_advice") is True
    if use_for_advice and not data.get("research_report_id"):
        pricing.fail(422, "INVALID_INPUT", "授权方案推荐须关联同口径五日预测报告")
    try:
        expires = datetime.fromisoformat(data["expires_at"])
        if expires.utcoffset() is None:
            raise ValueError
        expires = expires.astimezone(UTC)
    except (ValueError, OverflowError):
        pricing.fail(422, "INVALID_INPUT", "请提供带时区的有效截止时间")
    with research.connection() as conn:
        doc = pilot.owned(conn, user, key)
        pilot.verify(conn, doc)
        versions = pilot.versions(conn, doc)
        if data["expected_version"] != len(versions):
            pilot.conflict("报告版本已更新，请重新查看后发布")
        chosen = data["basis_ids"]
        catalog = _catalog(conn, user["project_id"])
        if _matched(conn, doc, chosen, catalog) != chosen:
            pilot.conflict("所选档位不属于本次测算或目录已变更，请重新选择")
        ref, provenance = _forecast(
            conn, user, data.get("research_report_id"), catalog[chosen[0]]["product"], doc
        )
        sensitivity = data["sensitivity_id"]
        digest = _sensitivity(conn, doc, chosen, sensitivity) if sensitivity else None
        now = datetime.now(UTC)
        if expires <= now:
            pricing.fail(422, "INVALID_INPUT", "截止时间须晚于当前时间")
        version = {
            "selection_id": "SEL-" + uuid4().hex,
            "evaluation_id": key,
            "version": len(versions) + 1,
            "created_at": now.isoformat(),
            "basis_ids": chosen,
            "scope": data["scope"],
            "reason": data["reason"],
            "highlight": data["highlight"],
            "expires_at": expires.isoformat(),
            "sensitivity_id": sensitivity,
            "research_report_id": ref.get("report_id"),
            "research_report_version": ref.get("version"),
            "use_for_advice": use_for_advice,
            "judgment_id": ref.get("judgment_id"),
            "project_id": user["project_id"],
        }
        pilot.insert(
            conn,
            pilot.SELECTION,
            version["selection_id"],
            {
                **version,
                **provenance,
                "_actor_id": user["id"],
                "_evaluation_hash": record_hash(doc),
                "_sensitivity_hash": digest,
            },
        )
        return version


def _verified(conn, version, catalog):
    if datetime.fromisoformat(version["expires_at"]) <= datetime.now(UTC):
        pilot.conflict("报告已过期，请重新选择或直接按目录办理")
    project = version["project_id"]
    doc = pilot.fetch(conn, project, version["evaluation_id"])
    if (
        not doc
        or doc["_actor_id"] != version["_actor_id"]
        or record_hash(doc) != version["_evaluation_hash"]
    ):
        pilot.conflict("报告来源已变化，请重新选择")
    pilot.verify(conn, doc)
    pilot.verify_reference(conn, version)
    if version["sensitivity_id"]:
        digest = _sensitivity(conn, doc, version["basis_ids"], version["sensitivity_id"])
        if digest != version["_sensitivity_hash"]:
            pilot.conflict("费用对照来源已变化，请重新选择")
    ids = _matched(conn, doc, version["basis_ids"], catalog)
    if not ids:
        pilot.conflict("候选档位与当前目录不匹配，请直接按目录办理")
    # Allowlist only the content deliberately released for sales.
    summary = {
        "basis_ids": ids,
        **{
            k: version[k]
            for k in (
                "selection_id",
                "evaluation_id",
                "version",
                "highlight",
                "scope",
                "expires_at",
            )
        },
    }
    # A private provenance link alone never authorizes release of derived payouts.
    if version.get("use_for_advice") is True and version.get("research_report_id"):
        summary["has_forecast"] = True
    return summary, doc


def _published(conn, project, selection_id):
    version = pilot.fetch(conn, project, selection_id, pilot.SELECTION)
    if not version:
        pilot.conflict("当前项目未找到可引用的报告版本")
    return version


def resolve(conn, project, selection_id):
    version = _published(conn, project, selection_id)
    return _verified(conn, version, _catalog(conn, project))[0]


def resolve_for_advice(conn, project, selection_id, catalog):
    """Keep the verified report and model inputs separate from the sales projection."""
    version = _published(conn, project, selection_id)
    summary, doc = _verified(conn, version, catalog)
    if not summary.get("has_forecast"):
        return summary, None

    # Publication checked the forecast contract, owner and full input chain.
    # _verified has pinned those exact records and the original product identities.
    report = research_v3.read(conn, "report", version["research_report_id"], project)
    if (
        report.get("kind") != "forecast"
        or report["version"] != version["research_report_version"]
        or report["owner_id"] != version["_actor_id"]
        or report["id"] not in version["_research_keys"]
    ):
        pilot.conflict("预测报告与发布版本不一致，请重新选择")
    return summary, {
        "forecast": report["prediction"],
        "baseline": report["baseline"],
        "model_tons": doc["quantity"],
        "references": {
            row["basis_id"]: row["reference_per_ton"]
            for row in doc["items"]
            if row["basis_id"] in summary["basis_ids"]
        },
    }


def available(conn, project):
    rows = conn.execute(
        pricing.SELECT_PROJECT + " ORDER BY sequence_no DESC",
        (pilot.SELECTION, json.dumps(project)),
    ).fetchall()
    catalog = _catalog(conn, project)
    items = []
    for row in rows:
        try:
            version = pilot.decode(row, project, "selection_id")
            items.append(_verified(conn, version, catalog)[0])
        except HTTPException as exc:
            if exc.status_code not in (404, 409):
                raise
    return {"items": items}
