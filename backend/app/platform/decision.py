"""Database-backed decision context and stored regional risk assessments."""

from __future__ import annotations

import copy
import json
import math
from contextlib import closing
from datetime import UTC, date, datetime

from app.platform import store, data

from fastapi import HTTPException

from app.core.config import get_settings
from app.platform.business import BusinessError, get_workspace
from app.platform.data import CASDE_FIELDS, DERIVED, read_casde, safe_ratio
from app.repositories.market_cache import MarketCacheError, read_market_snapshot

SCHEMA_VERSION = "decision-v1"
NOTICE = (
    "本页用于承保与客户服务决策参考；当前产品为价格保险，天气、土壤及灾害提示不直接触发合同赔付。"
)
AGRI_SOURCES = [
    {
        "id": "nmc_agro",
        "name": "中央气象台农业气象",
        "source_uri": "https://www.nmc.cn/publish/crop/index.htm",
        "status": "reference_only",
        "note": "官方原文入口；平台尚未接入地区观测或预报数值。",
    },
    {
        "id": "nmc_soil",
        "name": "中央气象台土壤水分监测",
        "source_uri": "https://www.nmc.cn/publish/agro/soil-moisture-monitoring-10cm.html",
        "status": "reference_only",
        "note": "土层深度与原指标定义必须保留；不能将土壤湿度直接称为水分饱和度。",
    },
    {
        "id": "nmc_agro_warning",
        "name": "中央气象台农业气象灾害风险预警",
        "source_uri": "https://www.nmc.cn/publish/nongyeqixiang/quanguonongyeqixiangzaihaifengxianyujing/index.html",
        "status": "reference_only",
        "note": "仅提供官方入口，未抓取或推断当前地区预警。",
    },
]
POLICY_SOURCES = [
    {
        "id": "moa_policy",
        "name": "农业农村部公开文件",
        "source_uri": "https://www.moa.gov.cn/govpublic/",
        "status": "reference_only",
        "note": "国内农业政策原文入口；非平台实时政策流。",
    },
    {
        "id": "mof_policy",
        "name": "财政部政策发布",
        "source_uri": "https://www.mof.gov.cn/zhengwuxinxi/zhengcefabu/",
        "status": "reference_only",
        "note": "财政、保险补贴及关税等文件须核对适用地区与生效时间。",
    },
    {
        "id": "usda_ers_policy",
        "name": "USDA玉米市场与农业政策背景报告",
        "source_uri": "https://ers.usda.gov/publications/115534",
        "status": "reference_only",
        "note": "官方专题报告入口；不代表完整、实时或适用所有国家的政策清单。",
    },
]
RISK_REQUIREMENTS = [
    {
        "id": "environment_observations",
        "name": "带发布时间、有效期和质量标识的地区天气／土壤数据",
        "status": "not_connected",
    },
    {
        "id": "spatial_mapping",
        "name": "地区或地块与站点／格网的有效映射",
        "status": "not_connected",
    },
    {"id": "crop_context", "name": "种植时间、生育阶段及适用作物资料", "status": "not_verified"},
    {
        "id": "validated_hazard_model",
        "name": "经本地区历史事件验证的灾害模型与批准版本",
        "status": "not_available",
    },
]


def _base() -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "context_only": True,
        "not_claim_trigger": True,
        "notice": NOTICE,
    }


def _workspace(project_id: str, actor: dict, basis_id: str | None = None) -> dict:
    if "actions" in actor:
        from app.platform import catalog_v8

        if (
            actor.get("project_id") != project_id
            or "read" not in actor["actions"]
            or project_id not in actor.get("project_ids", [])
        ):
            raise HTTPException(
                403, detail={"code": "project_forbidden", "message": "无此项目访问权限"}
            )
        with closing(store.connect()) as conn:
            bases = catalog_v8.bases(conn, project_id)
        options = [
            {
                "basis_id": b["basis_id"],
                **{
                    key: b["product"][key]
                    for key in (
                        "name",
                        "regions",
                        "product_version",
                        "as_of",
                        "guarantee_price",
                        "ticker",
                    )
                },
            }
            for b in bases
        ]
        selected = next((row for row in options if row["basis_id"] == basis_id), None)
        if basis_id and not selected:
            raise HTTPException(
                409, detail={"code": "basis_changed", "message": "该档位已不可售，请刷新目录"}
            )
        product = selected or (options[0] if options else {})
        return {
            "id": project_id,
            "projects": [
                {"id": project_id, "name": project_id, "region": product.get("regions", [""])[0]}
            ],
            "product": {
                **product,
                "contract": product.get("ticker", "").lower(),
                "version": product.get("product_version"),
                "guarantee_price": product.get("guarantee_price"),
            },
            "basis_options": options,
        }
    if actor.get("role") not in {"operator", "reviewer"}:
        raise HTTPException(
            403, detail={"code": "decision_forbidden", "message": "决策数据仅向获授权业务团队开放"}
        )
    if project_id not in actor.get("project_ids", []):
        raise HTTPException(
            403, detail={"code": "project_forbidden", "message": "无此项目访问权限"}
        )
    try:
        return get_workspace(project_id, actor)
    except BusinessError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message}) from exc


def _context(workspace: dict) -> tuple[dict, dict]:
    project = next((item for item in workspace["projects"] if item["id"] == workspace["id"]), None)
    if project is None:
        raise HTTPException(404, detail={"code": "project_missing", "message": "项目不存在"})
    return copy.deepcopy(project), copy.deepcopy(workspace["product"])


def _market_manifest(database_only=False) -> dict:
    from app.platform.catalog_store import records
    from app.platform.market_clock_v8 import market_history

    contracts = records("market_contracts")
    if contracts:
        histories = {c["ticker"]: market_history(c["ticker"]) for c in contracts}
        bars = [row for history in histories.values() for row in history]
        if not bars:
            raise MarketCacheError("缺少合约行情")
        return {
            "tickers": [ticker for ticker, history in histories.items() if history],
            "histories": histories,
            "requested_start": min(row["date"] for row in bars),
            "requested_end": max(row["date"] for row in bars),
            "created_at": bars[0].get("first_seen_at"),
            "files": {"market.parquet": {"sha256": bars[0]["source_version"]}},
            "storage": "database",
        }
    if database_only:
        raise MarketCacheError("行情目录未接入")
    try:
        root = get_settings().market_cache_dir
        if (root / "manifest.json").is_symlink():
            raise ValueError("symlink manifest")
        manifest = json.loads((root / "manifest.json").read_text())
        if not isinstance(manifest, dict) or manifest.get("schema_version") != "market-cache-v1":
            raise ValueError("invalid manifest")
        if not isinstance(manifest.get("tickers"), list) or not manifest["tickers"]:
            raise ValueError("empty manifest")
        date.fromisoformat(manifest["requested_start"])
        date.fromisoformat(manifest["requested_end"])
        version = manifest["files"]["market.parquet"]["sha256"]
        if not isinstance(version, str) or len(version) != 64:
            raise ValueError("invalid snapshot identity")
        return manifest
    except (ValueError, OSError, KeyError, TypeError) as exc:
        raise MarketCacheError("行情暂不可用，请核对来源版本和数据完整性") from exc


def _number(raw) -> float | None:
    if raw is None:
        return None
    try:
        result = float(raw)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _history(ticker: str, manifest: dict) -> list[dict]:
    if manifest.get("storage") == "database":
        return [data.public_row(row) for row in manifest["histories"][ticker]]
    rows, _ = read_market_snapshot(
        get_settings().market_cache_dir,
        ticker,
        manifest["requested_start"],
        manifest["requested_end"],
    )
    history = []
    previous = None
    for row in rows:
        settle = _number(row.get("settlePrice"))
        change = settle - previous if settle is not None and previous is not None else None
        ratio, _ = safe_ratio(change, previous)
        history.append(
            {
                "date": str(row["tradeDate"])[:10],
                "open_price": _number(row.get("openPrice")),
                "high_price": _number(row.get("highestPrice")),
                "low_price": _number(row.get("lowestPrice")),
                "close_price": _number(row.get("closePrice")),
                "settle_price": settle,
                "settle_change": change,
                "settle_change_ratio": ratio,
                "volume": _number(row.get("turnoverVol")),
                "open_interest": _number(row.get("openInt")),
                "quality_flag": "measured_snapshot",
                "source_published_at": None,
            }
        )
        previous = settle
    return history


def _source_context(manifest: dict | None, casde: dict | None, market_as_of: str | None) -> dict:
    return {
        "market_version": (manifest or {}).get("files", {}).get("market.parquet", {}).get("sha256"),
        "casde_version": (casde or {}).get("release_id"),
        "data_as_of": market_as_of,
        "market_as_of": market_as_of,
        "casde_published_at": (casde or {}).get("source_published_at"),
        "market_first_seen_at": (manifest or {}).get("created_at"),
        "source_status": {
            "market": "available" if manifest else "unavailable",
            "casde": "available" if casde else "unavailable",
        },
        "built_at": datetime.now(UTC).isoformat(),
        "not_live": True,
    }


def _agri_risk(project_id="PRJ-001", *, scoped=False, regional=None, region="") -> dict:
    from app.platform.catalog_store import regional_context, records

    observations, assessments, _ = regional or regional_context(project_id)
    if scoped:
        observations = [
            data.public_row(row) for row in observations if row.get("project_id") == project_id
        ]
        # The weather snapshot may have a later timestamp than the last trading day.
        times = {
            row["region_code"]: data._cutoff(row.get("published_at") or row["observation_date"])
            for row in observations
        }
        current = {}
        for row in assessments:
            timestamp = times.get(row["region_code"])
            if (
                row.get("project_id") == project_id
                and timestamp
                and data._cutoff(row["as_of"]) <= timestamp < data._cutoff(row["valid_until"])
            ):
                key = (row["region_code"], row["hazard_type"])
                if key not in current or data._cutoff(row["as_of"]) > data._cutoff(
                    current[key]["as_of"]
                ):
                    current[key] = data.public_row(row)
        assessments = list(current.values())
    default_region = region.split("·")[-1]
    local = [row for row in observations if row.get("region_name") == default_region] or [
        row for row in observations if row["region_code"] == observations[0]["region_code"]
    ]
    risks = [row for row in assessments if local and row["region_code"] == local[-1]["region_code"]]
    if local and (risks or scoped):
        return {
            "status": "available" if risks else "not_ready",
            "risk_level": max(risks, key=lambda row: row["probability"])["risk_level"]
            if risks
            else None,
            "probability": max((row["probability"] for row in risks), default=None),
            "model_id": risks[0]["model_id"] if risks else None,
            "model_version": risks[0]["model_version"] if risks else None,
            "latest_observation": local[-1],
            "history": local[-14:],
            "regional_observations": [
                next(row for row in reversed(observations) if row["region_code"] == code)
                for code in sorted({row["region_code"] for row in observations})
            ],
            "assessments": risks,
            "all_assessments": assessments,
            "missing_requirements": [],
            "sources": [
                data.public_row(row)
                for row in records("data_sources")
                if row["id"] in {"weather", "agri_risk"}
            ],
            "notice": "综合天气、土壤及生育阶段研判，风险提示供业务复核。",
            "soil_definition_notice": "土壤体积含水量与水分饱和度分别管理，观测深度以各地区资料为准。",
        }
    return {
        "status": "not_ready",
        "risk_level": None,
        "probability": None,
        "model_id": None,
        "missing_requirements": copy.deepcopy(RISK_REQUIREMENTS),
        "sources": copy.deepcopy(AGRI_SOURCES),
        "notice": "尚未接入本地区数据且无已验证灾害模型；不输出倒伏或渍涝概率。土壤湿度与水分饱和度须按原始定义区分。",
        "soil_definition_notice": "含水量、相对湿度与水分饱和度不是可直接互换的指标；保留测量方法、单位、深度和参照基准。",
    }


def _policy(project_id="PRJ-001", regional=None) -> dict:
    from app.platform.catalog_store import regional_context, records

    _, _, events = regional or regional_context(project_id)
    if events:
        return {
            "status": "available",
            "items": [
                data.public_row(row) for row in events if row.get("project_id") == project_id
            ],
            "sources": [
                data.public_row(row) for row in records("data_sources") if row["id"] == "policy"
            ],
            "notice": "按发布时间、生效时间及适用地区核对业务影响。",
        }
    return {
        "status": "not_connected",
        "items": [],
        "sources": copy.deepcopy(POLICY_SOURCES),
        "notice": "当前仅提供官方原文入口，没有采集或编造实时政策事件；适用性与影响须人工核验。",
    }


def _supply_demand() -> tuple[dict, dict]:
    doc = read_casde()
    # The final current release column is explicit. The previous-month comparator
    # stays in the raw source and is never relabelled as the current forecast.
    column = doc["columns"][-1]
    metrics = []
    for field, name in CASDE_FIELDS.items():
        value = column.get(field)
        reason = None
        if field in DERIVED:
            numerator = column.get(
                "domestic_consumption"
                if field == "domestic_share"
                else "exports_my"
                if field == "export_share"
                else "ending_stocks"
            )
            value, reason = safe_ratio(
                numerator, column["domestic_consumption"] + column["exports_my"]
            )
        elif value is not None:
            value *= doc["conversion_multiplier"]
        else:
            reason = "CASDE玉米表未提供库存水平；结余变化不能替代期末库存"
        metrics.append(
            {
                "id": field,
                "name": name,
                "value": value,
                "unit": "比例" if field in DERIVED else "吨",
                "raw_value": column.get(field),
                "original_unit": doc["original_unit"],
                "formula": DERIVED.get(field),
                "unavailable_reason": reason,
                "components": {
                    "domestic_consumption": column.get("domestic_consumption"),
                    "exports_my": column.get("exports_my"),
                    "ending_stocks": column.get("ending_stocks"),
                },
                "components_unit": doc["original_unit"],
            }
        )
    return {
        "status": "available",
        "source_id": doc["source_id"],
        "source_name": doc["source_name"],
        "source_uri": doc["source_uri"],
        "release_id": doc["release_id"],
        "source_revision": column["revision"],
        "published_at": doc["source_published_at"],
        "publication_time_precision": doc["publication_time_precision"],
        "first_seen_at": doc["first_seen_at"],
        "marketing_year": column["marketing_year"],
        "statistic_status": column["statistic_status"],
        "is_forecast": "预测" in column["statistic_status"],
        "period_type": doc["period_type"],
        "period_start": f"{column['marketing_year'][:4]}-10-01",
        "period_end": f"{int(column['marketing_year'][:4]) + 1}-09-30",
        "unit": "吨",
        "original_unit": doc["original_unit"],
        "metrics": metrics,
        "notes": doc["notes"],
        "not_live": True,
    }, doc


def dashboard(project_id: str, actor: dict, basis_id: str | None = None) -> dict:
    workspace = _workspace(project_id, actor, basis_id)
    project, product = _context(workspace)
    scoped = "actions" in actor
    market = {
        "status": "unavailable",
        "default_ticker": product["contract"],
        "cards": [],
        "unit": "元/吨",
        "source_id": "uqer",
        "warnings": [],
    }
    manifest, market_as_of = None, None
    try:
        manifest = _market_manifest("actions" in actor)
        histories = [(ticker, _history(ticker, manifest)) for ticker in manifest["tickers"]]
        for ticker, history in histories:
            latest = history[-1]
            market["cards"].append(
                {
                    "ticker": ticker,
                    "name": f"玉米期货 {ticker.upper()}",
                    **latest,
                    "as_of": latest["date"],
                    "observation_count": len(history),
                    "first_date": history[0]["date"],
                    "last_date": latest["date"],
                    "is_product_contract": ticker == product["contract"],
                    "source_version": latest.get("source_version")
                    or manifest["files"]["market.parquet"]["sha256"],
                    "not_live": True,
                }
            )
        market["cards"].sort(key=lambda item: (not item["is_product_contract"], item["ticker"]))
        primary = next((item for item in market["cards"] if item["is_product_contract"]), None)
        market_as_of = primary["as_of"] if primary else None
        if primary:
            manifest["files"]["market.parquet"]["sha256"] = primary["source_version"]
            manifest["created_at"] = primary.get("first_seen_at")
        market["status"] = "available" if product["contract"] in manifest["tickers"] else "partial"
        if market["status"] == "partial":
            market["warnings"].append("产品指定合约未接入；其他历史合约不得替代合同采价。")
    except (MarketCacheError, ValueError, KeyError, TypeError, IndexError) as exc:
        market["cards"] = []
        market["warnings"].append(str(exc))
        manifest = None
    market["warnings"].append("历史行情仅供参考。日变动按本合约上一交易日结算价计算。")
    try:
        supply, doc = _database_supply() if scoped else _supply_demand()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        supply, doc = {"status": "unavailable", "metrics": [], "notes": [str(exc)]}, None
    from app.platform.catalog_store import records, regional_context

    regional = regional_context(project_id)
    agri = _agri_risk(
        project_id, scoped=scoped, regional=regional, region=project.get("region") or ""
    )
    policy = _policy(project_id, regional)
    trade_available = any(
        row.get("kind") == "trade"
        and row.get("status") == "available"
        and row.get("project_id", project_id) == project_id
        for row in records("data_series")
    )
    coverage = [
        {
            "id": "market",
            "name": "玉米具体合约行情",
            "status": market["status"],
            "source_uri": "https://uqer.datayes.com/",
            "note": "历史合约行情，非实时交易报价。",
        },
        {
            "id": "casde",
            "name": "中国玉米供需与消费结构",
            "status": supply["status"],
            "source_uri": "https://scs.moa.gov.cn/jcyj/",
            "note": "固定报告当前预测列；不提供玉米库存水平。",
        },
        {
            "id": "trade",
            "name": "海关月度贸易与国外供需",
            "status": "available" if trade_available else "not_connected",
            "note": "月度贸易与年度供需分列，合计与分项不重复累加。",
        },
        {
            "id": "environment",
            "name": "区域天气与土壤",
            "status": "available" if agri.get("latest_observation") else "not_connected",
            "note": "分区查看天气、土壤水分与生育阶段。",
        },
        {
            "id": "agri_disaster_risk",
            "name": "倒伏、渍涝、干旱和霜冻风险",
            "status": agri["status"],
            "note": "按区域观测时点核对风险评估的有效期。",
        },
        {
            "id": "policy_events",
            "name": "国内外政策事件",
            "status": policy["status"],
            "note": "分别核对发布时间、生效日和适用范围。",
        },
    ]
    source_context = _source_context(manifest, doc, market_as_of)
    if agri.get("latest_observation"):
        source_context.update(
            environment_version=agri["latest_observation"].get("release_id")
            or agri["latest_observation"].get("seed_batch")
            or agri["latest_observation"]["id"],
            risk_model_version=agri["model_version"],
            risk_as_of=agri["assessments"][0]["as_of"] if agri["assessments"] else None,
            policy_version=policy["items"][0].get("release_id")
            or policy["items"][0].get("version")
            or policy["items"][0].get("seed_batch")
            if policy["items"]
            else None,
        )
        source_context["source_status"].update(
            environment="available",
            agri_disaster_risk=agri["status"],
            policy_events=policy["status"],
        )
    market["as_of"] = market_as_of
    return {
        **_base(),
        "basis_options": workspace.get("basis_options", []),
        "basis_id": product.get("basis_id"),
        "valuation_as_of": product.get("as_of"),
        "materials": _materials(market, supply, regional, project_id) if scoped else [],
        "project_id": project_id,
        "project": project,
        "product": product,
        "market": market,
        "supply_demand": supply,
        "agri_risk": agri,
        "policy": policy,
        "coverage": coverage,
        "sources": agri["sources"] + policy["sources"]
        if scoped or agri["status"] == "available"
        else copy.deepcopy(AGRI_SOURCES + POLICY_SOURCES),
        "source_context": source_context,
    }


def futures(project_id: str, ticker: str | None, actor: dict) -> dict:
    _, product = _context(_workspace(project_id, actor))
    manifest = _market_manifest("actions" in actor)
    selected = (ticker or product["contract"]).lower()
    if selected not in manifest["tickers"]:
        raise HTTPException(
            404,
            detail={
                "code": "contract_unavailable",
                "message": "指定合约未接入；未使用其他合约替代",
            },
        )
    histories = {contract: _history(contract, manifest) for contract in manifest["tickers"]}
    history = histories[selected]
    latest = history[-1]
    if latest.get("source_version"):
        manifest["files"]["market.parquet"]["sha256"] = latest["source_version"]
        manifest["created_at"] = latest.get("first_seen_at")
    choices = [
        {
            "ticker": contract,
            "name": f"玉米期货 {contract.upper()}",
            "is_product_contract": contract == product["contract"],
            "first_date": points[0]["date"],
            "last_date": points[-1]["date"],
        }
        for contract, points in histories.items()
    ]
    choices.sort(key=lambda item: (not item["is_product_contract"], item["ticker"]))
    return {
        **_base(),
        "project_id": project_id,
        "ticker": selected,
        "default_ticker": product["contract"],
        "contract_choices": choices,
        "history": history,
        "latest": history[-1],
        "unit": "元/吨",
        "volume_unit": "手",
        "open_interest_unit": "手",
        "source_id": "uqer",
        "source_uri": "https://uqer.datayes.com/",
        "source_version": manifest["files"]["market.parquet"]["sha256"],
        "as_of": history[-1]["date"],
        "not_live": True,
        "source_context": _source_context(manifest, None, history[-1]["date"]),
        "warnings": [
            "具体合约历史快照，非实时行情；不同合约不拼接，不以过期合约代替产品合约。",
            "收盘价与结算价分别展示。缺少前日结算价时不计算涨跌。",
            "请以逐日记录的发布时间及首次入库时间核验可得性。",
        ],
    }


def capabilities(project_id: str, actor: dict) -> dict:
    context = dashboard(project_id, actor)
    if "actions" in actor or context["agri_risk"]["status"] == "available":
        return {
            **_base(),
            "project_id": project_id,
            "status": "available"
            if all(c["status"] == "available" for c in context["coverage"])
            else "partial",
            "items": context["coverage"],
            "sources": context["agri_risk"]["sources"] + context["policy"]["sources"],
            "soil_definition_notice": context["agri_risk"]["soil_definition_notice"],
        }
    market_status, supply_status = context["market"]["status"], context["supply_demand"]["status"]
    return {
        **_base(),
        "project_id": project_id,
        "status": "partial",
        "items": [
            {
                "id": "market_supply",
                "name": "行情与供需快照",
                "status": "available"
                if market_status == supply_status == "available"
                else "partial"
                if "available" in {market_status, supply_status}
                else "unavailable",
                "scope": "可用范围见监控首页",
            },
            {
                "id": "environment",
                "name": "天气与土壤数值接入",
                "status": "not_connected",
                "scope": "站点、格网、土层深度、指标定义、观测与预报时间尚待接入",
            },
            {
                "id": "hazard_prediction",
                "name": "倒伏与渍涝风险评估",
                "status": "not_ready",
                "missing_requirements": copy.deepcopy(RISK_REQUIREMENTS),
            },
            {
                "id": "policy_events",
                "name": "政策事件库",
                "status": "not_connected",
                "scope": "仅提供官方原文入口",
            },
        ],
        "sources": copy.deepcopy(AGRI_SOURCES + POLICY_SOURCES),
        "soil_definition_notice": _agri_risk()["soil_definition_notice"],
        "risk_request_fields": [
            "project_id",
            "region_code",
            "region_name",
            "crop",
            "growth_stage",
            "as_of",
            "hazard_types",
            "horizon_days",
        ],
    }


def policy_events(project_id: str, actor: dict) -> dict:
    _workspace(project_id, actor)
    return {**_base(), "project_id": project_id, **_policy(project_id)}


def risk_assessment(payload: dict, actor: dict) -> dict:
    _workspace(payload["project_id"], actor)
    from app.platform.catalog_store import records

    requested = datetime.fromisoformat(payload["as_of"].replace("Z", "+00:00"))
    candidates = [
        row
        for row in records(
            "hazard_assessments",
            project_id=payload["project_id"],
            region_code=payload["region_code"],
        )
        if row["hazard_type"] in payload["hazard_types"]
        and datetime.fromisoformat(row["as_of"])
        <= requested
        < datetime.fromisoformat(row["valid_until"])
        and row["horizon_days"] >= payload["horizon_days"]
    ]
    if len({row["hazard_type"] for row in candidates}) == len(payload["hazard_types"]):
        latest = {
            hazard: max(
                (row for row in candidates if row["hazard_type"] == hazard),
                key=lambda row: row["as_of"],
            )
            for hazard in payload["hazard_types"]
        }
        items = list(latest.values())
        leading = max(items, key=lambda row: row["probability"])
        return {
            **_base(),
            "status": "available",
            "request": payload,
            "items": items,
            "risk_level": leading["risk_level"],
            "probability": leading["probability"],
            "model_id": leading["model_id"],
            "model_version": leading["model_version"],
            "origin_type": leading["origin_type"],
            "seed_batch": leading.get("seed_batch"),
            "message": "区域风险评估记录已返回。",
        }
    return {
        **_base(),
        "status": "not_ready",
        "request": payload,
        "risk_level": None,
        "probability": None,
        "model_id": None,
        "model_version": None,
        "missing_requirements": copy.deepcopy(RISK_REQUIREMENTS),
        "sources": copy.deepcopy(AGRI_SOURCES),
        "soil_definition_notice": _agri_risk()["soil_definition_notice"],
        "message": "请求字段已受理，但该地区数据与经验证模型尚未接入；未执行预测或生成保单、赔款。",
    }


def model_snapshot(conn, instrument_id: str) -> dict:
    """Validate the configured observation without consulting any future prices."""
    from app.platform.data import _cutoff, available_time, BAR_FIELDS
    from app.platform.market_clock_v8 import apply_times

    source = conn.execute(
        "SELECT * FROM v8_market_sources WHERE instrument_id=?", (instrument_id,)
    ).fetchone()
    if source is None or source["instrument_id"] != instrument_id:
        raise ValueError("未配置该定价标的")
    ticker, field = source["ticker"], source["price_field"]
    as_of = str(source["as_of"])
    cutoff = _cutoff(source["cutoff_at"])
    days = json.loads(source["fixing_dates"])
    if (
        cutoff.date().isoformat() != as_of
        or field not in {"settlePrice", "closePrice"}
        or not isinstance(days, list)
        or not days
        or not all(
            isinstance(day, str) and date.fromisoformat(day).isoformat() == day for day in days
        )
        or days != sorted(set(days))
        or days[0] <= as_of
    ):
        raise ValueError("定价合约、估值时间或观察日历无效")
    rows = conn.execute(
        "SELECT trade_date,ticker,settle_price,close_price,payload FROM market_daily_bars "
        "WHERE ticker=? AND trade_date=?",
        (ticker, as_of),
    ).fetchall()
    if len(rows) != 1:
        raise ValueError("估值日缺少唯一行情")
    row = rows[0]
    bar = apply_times(conn, [json.loads(row["payload"])])[0]
    key = BAR_FIELDS[field]
    if (
        not isinstance(bar, dict)
        or row["ticker"] != ticker
        or bar.get("ticker") != ticker
        or bar.get("date") != as_of
        or bar.get("trade_date") != as_of
        or not isinstance(bar.get("source_version"), str)
        or not bar["source_version"].strip()
        or row[key] is None
        or float(row[key]) != bar.get(key)
        or not 0 < float(row[key]) <= 1e8
        or not 0 <= float(source["volatility"]) <= 2
    ):
        raise ValueError("定价行情与来源版本不一致")
    available = available_time(bar, "platform_available")
    if not available or available > cutoff or available.date().isoformat() != as_of:
        raise ValueError("估值时点缺少可核验行情")
    return {
        "instrument_id": instrument_id,
        "ticker": ticker.upper(),
        "price_field": field,
        "as_of": as_of,
        "initial_price": float(row[key]),
        "volatility": float(source["volatility"]),
        "source_version": bar["source_version"],
        "available_at": available.isoformat(),
        "first_seen_at": bar["first_seen_at"],
        "source_published_at": bar["source_published_at"],
        "cutoff_at": cutoff.isoformat(),
        "fixing_dates": days,
    }


def _database_supply(cutoff=None) -> tuple[dict, dict]:
    """Only combine components from one marketing year, release and revision."""
    with closing(store.connect()) as conn:
        rows = conn.execute(
            "SELECT payload FROM data_observations WHERE series_id LIKE ?", ("casde.CHN.%",)
        ).fetchall()
    groups = {}
    for row in rows:
        point = json.loads(row["payload"])
        if point.get("period_type") != "MY" or point["source_revision"].endswith("-comparator"):
            continue
        if cutoff is not None:
            available = data.available_time(point, "platform_available")
            if not available or available > cutoff or point["date"] > cutoff.date().isoformat():
                continue
        key = tuple(
            point[field]
            for field in ("marketing_year", "source_published_at", "release_id", "source_revision")
        )
        groups.setdefault(key, {})[point["series_id"].split(".")[-1]] = point
    if not groups and cutoff is not None:
        return {"status": "unavailable", "metrics": []}, {}
    if not groups:
        raise ValueError("暂无同版中国玉米供需数据")
    (year, published, release, revision), points = max(groups.items())
    base = next(iter(points.values()))
    components = {
        key: points.get(key, {}).get("value")
        for key in ("domestic_consumption", "exports_my", "ending_stocks")
    }
    c, x = components["domestic_consumption"], components["exports_my"]
    total = c + x if c is not None and x is not None else None
    metrics = []
    for key, name in CASDE_FIELDS.items():
        value = points.get(key, {}).get("value")
        reason = None
        if key in DERIVED:
            component = {
                "domestic_share": "domestic_consumption",
                "export_share": "exports_my",
                "stocks_to_use": "ending_stocks",
            }[key]
            value, reason = safe_ratio(components[component], total)
        elif value is None:
            reason = (
                "缺少同版期末库存，结余变化不能代替库存"
                if key == "ending_stocks"
                else "缺少同版数据"
            )
        metrics.append(
            {
                "id": key,
                "name": name,
                "value": value,
                "unit": "比例" if key in DERIVED else "吨",
                "formula": DERIVED.get(key),
                "components": components,
                "components_unit": "吨",
                "unavailable_reason": reason,
            }
        )
    supply = {
        "status": "available",
        "source_id": "casde",
        "source_name": "中国玉米供需",
        "source_uri": base.get("source_uri"),
        "release_id": release,
        "source_revision": revision,
        "published_at": published,
        "source_published_at": published,
        "first_seen_at": max(
            (p["first_seen_at"] for p in points.values() if p.get("first_seen_at")),
            key=data._cutoff,
            default=None,
        ),
        "marketing_year": year,
        "statistic_status": base["statistic_status"],
        "period_type": "MY",
        "period_start": base["date"],
        "period_end": f"{int(year[:4]) + 1}-09-30",
        "unit": "吨",
        "original_unit": "吨",
        "metrics": metrics,
        "notes": ["年度国内消费与出口按同一发布版本比较。"],
        "not_live": True,
    }
    return supply, supply


def _materials(market, supply, regional, project_id) -> list[dict]:
    from app.platform.research_v3 import record_hash

    if not market["as_of"]:
        return []
    cutoff = data._cutoff(market["as_of"] + "T18:00:00+08:00")
    materials = []

    def available_at(row, fallback):
        value = row.get("published_at") or row.get("source_published_at") or fallback
        released = data._cutoff(value)
        if row.get("first_seen_at"):
            return max(released, data._cutoff(row["first_seen_at"]))
        return released

    def add(kind, row, title, at, region=""):
        stamp = (
            data.available_time(row, "platform_available")
            if kind == "market"
            else available_at(row, at)
        )
        if stamp is None or stamp > cutoff or (kind == "market" and row["date"] > market["as_of"]):
            return
        source = row.get("id") or row.get("release_id") or row["ticker"]
        materials.append(
            {
                "id": f"{kind}:{source}",
                "source_id": source,
                "title": title,
                "region": region,
                "type": kind,
                "as_of": at,
                "available_at": stamp.isoformat(),
                "version": record_hash(row),
                "source_version": (
                    row.get("source_version")
                    or row.get("release_id")
                    or row.get("model_version")
                    or row.get("version")
                    or record_hash(row)
                ),
                "snapshot": row,
            }
        )

    for card in market["cards"]:
        title = card["name"]
        if card.get("settle_price") is not None:
            title += f" 结算价 {card['settle_price']:g} 元/吨"
        add("market", card, title, card["as_of"])
    if supply["status"] == "available":
        add("supply", supply, f"{supply['marketing_year']} 中国玉米供需", supply["published_at"])
    observations, assessments, policies = regional
    by_code = {}
    for row in observations:
        if (
            row.get("project_id") == project_id
            and row["observation_date"] <= market["as_of"]
            and available_at(row, row["observation_date"]) <= cutoff
        ):
            by_code[row["region_code"]] = data.public_row(row)
    for row in by_code.values():
        name = row["region_name"]
        add("weather", row, f"{name} 气象与土壤", row["observation_date"], name)
    for row in assessments:
        if (
            row.get("project_id") != project_id
            or row["region_code"] not in by_code
            or not data._cutoff(row["as_of"]) <= cutoff < data._cutoff(row["valid_until"])
        ):
            continue
        name = by_code[row["region_code"]]["region_name"]
        add(
            "risk",
            data.public_row(row),
            f"{name} {row.get('hazard_name', row['hazard_type'])}",
            row["as_of"],
            name,
        )
    for row in policies:
        if row.get("project_id") == project_id:
            add(
                "policy",
                data.public_row(row),
                row["title"],
                row["published_at"],
                row.get("region_name", ""),
            )
    return materials


def _check_research(actor):
    if actor.get("project_id") not in actor.get("project_ids", []) or not {
        "research",
        "read",
    }.issubset(actor["actions"]):
        raise HTTPException(403, detail={"message": "没有本项目研判权限"})


def _verified_judgment(row, actor):
    from app.platform.research_v3 import record_hash

    doc = json.loads(row["payload"])
    if doc.get("project_id") != actor["project_id"] or doc.get("owner_id") != actor["id"]:
        return None
    digest = doc.pop("_hash", None)
    if row["id"] != doc["id"] or digest != record_hash(doc):
        raise HTTPException(409, detail={"message": "判断资料核验失败"})
    return doc


def judgments(conn, actor):
    _check_research(actor)
    rows = conn.execute(
        "SELECT id,payload FROM research_objects WHERE kind='v8_judgment' "
        "AND JSON_EXTRACT(payload,'$.project_id')=? AND JSON_EXTRACT(payload,'$.owner_id')=? "
        "ORDER BY sequence_no DESC",
        (actor["project_id"], actor["id"]),
    ).fetchall()
    return [item for row in rows if (item := _verified_judgment(row, actor))]


def judgment(conn, actor, judgment_id):
    _check_research(actor)
    row = conn.execute(
        "SELECT id,payload FROM research_objects WHERE id=? AND kind='v8_judgment'", (judgment_id,)
    ).fetchone()
    item = _verified_judgment(row, actor) if row else None
    if item is None:
        raise HTTPException(404, detail={"message": "判断记录不存在或无权查看"})
    cutoff = data._cutoff(item["as_of"] + "T18:00:00+08:00")
    if any(
        not m.get("available_at") or data._cutoff(m["available_at"]) > cutoff
        for m in item["materials"]
    ):
        raise HTTPException(
            409, detail={"message": "所选资料在判断截止时点未能核实，请重新记录判断"}
        )
    return item


def judgment_context(actor, basis_id, scope="latest"):
    """Reconstruct evidence at the insurer's valuation day, independently of today's cards."""
    from app.platform.catalog_store import regional_context
    from app.platform.market_clock_v8 import apply_times

    _check_research(actor)
    project = actor["project_id"]
    if scope == "latest":
        view = dashboard(project, actor, basis_id)
        return {
            "scope": scope,
            "basis_id": view["basis_id"],
            "as_of": view["market"]["as_of"],
            "ticker": view["product"]["contract"].upper(),
            "materials": view["materials"],
        }
    if scope != "valuation" or not basis_id:
        raise ValueError("按产品估值日研判须选择可售档位")
    product = _workspace(project, actor, basis_id)["product"]
    ticker, day = product["contract"], product["as_of"]
    cutoff = data._cutoff(day + "T18:00:00+08:00")
    with closing(store.connect()) as conn:
        rows = conn.execute(
            "SELECT settle_price,payload FROM market_daily_bars WHERE ticker=? AND trade_date=?",
            (ticker, day),
        ).fetchall()
        if len(rows) != 1:
            raise HTTPException(409, detail={"message": "产品估值日缺少唯一行情"})
        bar = apply_times(conn, [json.loads(rows[0]["payload"])])[0]
    if (
        not isinstance(bar, dict)
        or bar.get("date") != day
        or bar.get("trade_date") != day
        or bar.get("ticker") != ticker
        or not bar.get("source_version")
        or not rows[0]["settle_price"]
        or float(rows[0]["settle_price"]) != bar.get("settle_price")
        or bar["settle_price"] <= 0
    ):
        raise HTTPException(409, detail={"message": "产品估值日结算价与来源版本不一致"})
    stamp = data.available_time(bar, "platform_available")
    if not stamp or stamp > cutoff or stamp.date() != cutoff.date():
        raise HTTPException(409, detail={"message": "截至产品估值时点，指定合约结算价尚不可用"})
    card = {**data.public_row(bar), "name": f"玉米期货 {ticker.upper()}", "as_of": day}
    market = {"as_of": day, "cards": [card]}
    supply, _ = _database_supply(cutoff)
    return {
        "scope": scope,
        "basis_id": basis_id,
        "ticker": ticker.upper(),
        "as_of": day,
        "materials": _materials(market, supply, regional_context(project), project),
    }


def record_judgment(body, actor):
    from app.platform import research
    from app.platform.research_v3 import record_hash

    _check_research(actor)
    project = actor["project_id"]
    identity = [project, actor["id"], body["request_id"]]
    key = "J-" + record_hash(identity)[:32]
    # Preserve idempotence of requests submitted before the optional scope existed.
    fingerprint = record_hash({k: v for k, v in body.items() if k != "scope" or v != "latest"})
    with research.connection() as conn:
        prior = conn.execute(
            "SELECT id,payload FROM research_objects WHERE id=? AND kind='v8_judgment'", (key,)
        ).fetchone()
        if prior:
            item = _verified_judgment(prior, actor)
            if not item or item["fingerprint"] != fingerprint:
                raise HTTPException(409, detail={"message": "请求编号已用于其他判断内容"})
            return item
        context = judgment_context(actor, body.get("basis_id"), body.get("scope", "latest"))
        if body["as_of"] != context["as_of"]:
            raise HTTPException(409, detail={"message": "行情截至日已变化，请刷新后重新核对"})
        region = body["region"]
        lookup = {item["id"]: item for item in context["materials"]}
        selected = []
        for ref in body["materials"]:
            item = lookup.pop(ref["id"], None)
            if not item or item["version"] != ref["version"]:
                raise HTTPException(409, detail={"message": "选用资料重复或版本已变化，请重新核对"})
            if item["region"] and item["region"] != region:
                raise HTTPException(403, detail={"message": "不能引用其他地区资料"})
            selected.append(item)
        if region not in {m["region"] for m in context["materials"] if m["type"] == "weather"}:
            raise HTTPException(403, detail={"message": "该地区不在项目资料范围内"})
        doc = {
            **body,
            "materials": selected,
            "id": key,
            "owner_id": actor["id"],
            "basis_id": context["basis_id"],
            "project_id": project,
            "ticker": context["ticker"],
            "created_at": research.now(),
            "fingerprint": fingerprint,
        }
        conn.execute(
            "INSERT INTO research_objects(id,kind,payload) VALUES (?,'v8_judgment',?)",
            (
                key,
                json.dumps({**doc, "_hash": record_hash(doc)}, ensure_ascii=False, allow_nan=False),
            ),
        )
        return doc
