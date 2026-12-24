"""Authenticated backend's fixed Go API adapter and project-scoped quote archive."""

import http.client
import json
import re
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal, DecimalException
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException

from app.core.config import get_settings
from app.platform import research, store
from app.platform.pricing_models import Health, Instruments, Market, QuoteInput, QuoteOutput
from app.platform.research_v3 import record_hash

MAX_RESPONSE = 1024 * 1024
KIND = "v3_pricing"
SCOPE = "风险中性期权式定价研究，A 全期均价，B 逐日正差均值。独立于五日结算价合同，不可用作保司报价、采价或赔付。"
UPSTREAM_ERRORS = {
    400: ("INVALID_JSON", "定价服务无法解析请求"),
    404: ("UNKNOWN_INSTRUMENT", "标的不存在，请刷新标的列表"),
    413: ("BODY_TOO_LARGE", "试算请求过大"),
    415: ("CONTENT_TYPE", "试算请求应为 JSON"),
    422: ("INVALID_INPUT", "请核对试算参数"),
    502: ("MARKET_UNAVAILABLE", "定价行情不可用，请稍后重试"),
    503: ("BUSY", "定价服务繁忙，请稍后重试"),
    504: ("TIMEOUT", "定价服务响应超时，请稍后重试"),
}


def fail(status, code, message, field=None):
    detail = {"code": code, "message": message}
    if field in QuoteInput.model_fields:
        detail["field"] = field
    raise HTTPException(status, detail=detail) from None


def _unique(items):
    record = dict(items)
    if len(record) != len(items):
        raise ValueError("重复字段")
    return record


def decode(raw, *, exact=False):
    return json.loads(
        raw.decode("utf-8"), object_pairs_hook=_unique, parse_float=Decimal if exact else float
    )


def _connection(timeout):
    # Never forward browser cookies, authorization, redirects or proxy settings.
    root = get_settings().pricing_service_url
    if not root:
        fail(503, "PRICING_UNCONFIGURED", "尚未配置定价服务，请联系管理员")
    try:
        url = urlsplit(root)
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
            or url.path not in ("", "/")
            or url.port == 0
        ):
            raise ValueError
        cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        return cls(url.hostname, url.port, timeout=timeout)
    except (ValueError, http.client.HTTPException):
        fail(503, "PRICING_CONFIG", "定价服务配置无效，请联系管理员")


def _request(path, body=None):
    timeout = 24 if body is not None else 8
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        with closing(_connection(timeout)) as client:
            client.request("POST" if body is not None else "GET", "/api/v1/" + path, body, headers)
            with client.getresponse() as response:
                if response.status != 200:
                    code, message = UPSTREAM_ERRORS.get(
                        response.status, ("PRICING_FAILED", "定价服务暂不可用")
                    )
                    fail(
                        response.status if response.status in UPSTREAM_ERRORS else 502,
                        code,
                        message,
                    )
                if response.headers.get_content_type() != "application/json":
                    raise ValueError
                raw = response.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE:
                    raise ValueError
                envelope = decode(raw)
                if not isinstance(envelope, dict) or envelope.get("status") != "ok":
                    raise ValueError
                return envelope["data"]
    except TimeoutError:
        fail(504, *UPSTREAM_ERRORS[504])
    except (OSError, http.client.HTTPException):
        fail(502, "PRICING_UNAVAILABLE", "定价服务连接失败，请检查服务状态")
    except (ValueError, KeyError, RecursionError, OverflowError):
        fail(502, "INVALID_RESPONSE", "定价服务响应格式无效")


def fetch(resource, *, instrument_id=None, quote=None):
    paths = {"health": Health, "instruments": Instruments, "quotes": QuoteOutput, "markets": Market}
    if resource not in paths or (resource == "quotes") != isinstance(quote, QuoteInput):
        raise ValueError("未知定价操作")
    path = resource
    if resource == "markets":
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", instrument_id or ""):
            fail(422, "INVALID_INPUT", "标的编号格式无效", "instrument_id")
        path += "/" + instrument_id
    # A contract may roll under the same instrument ID. Check published
    # metadata on each request, without substituting a prior price preview.
    published = None
    if quote or resource == "markets":
        catalog = fetch("instruments")
        key = quote.instrument_id if quote else instrument_id
        published = next((i for i in catalog["instruments"] if i["instrument_id"] == key), None)
        if published is None:
            fail(404, *UPSTREAM_ERRORS[404], "instrument_id")
    raw = _request(path, quote.model_dump_json().encode() if quote else None)
    try:
        response = paths[resource].model_validate(raw)
        if published:
            market = response.market if quote else response
            if market.model_dump(include=set(published)) != published:
                raise ValueError
            if quote and (
                response.input != quote or response.model.model_dump() != catalog["model"]
            ):
                raise ValueError
        return response.model_dump()
    except (ValueError, DecimalException, OverflowError, TypeError):
        fail(502, "INVALID_RESPONSE", "定价响应与请求、行情或计算口径不符，未保存报告")


def build_report(user, quote):
    data = fetch("quotes", quote=quote)
    return {
        "report_id": "PRICE-" + uuid4().hex,
        "project_id": user["project_id"],
        "model_version": "v261220",
        "api_version": "v1",
        "scope": SCOPE,
        "created_at": datetime.now(UTC).isoformat(),
        **data,
    }


def save_report(conn, user, report):
    snapshot = {**report, "_actor_id": user["id"]}
    payload = json.dumps(
        {**snapshot, "_record_hash": record_hash(snapshot)}, allow_nan=False, ensure_ascii=False
    )
    conn.execute(
        "INSERT INTO research_objects (id,kind,payload) VALUES (?,?,?)",
        (report["report_id"], KIND, payload),
    )


def calculate(user, quote):
    # Complete external I/O before acquiring the shared research write lock.
    report = build_report(user, quote)
    with research.connection() as conn:
        save_report(conn, user, report)
    return report


def load_report(row, project, actor_id):
    try:
        doc = json.loads(row["payload"])
        if (
            doc.pop("_record_hash") != record_hash(doc)
            or doc["report_id"] != row["id"]
            or doc["project_id"] != project
            or doc["_actor_id"] != actor_id
        ):
            raise ValueError
        doc.pop("_actor_id")
        QuoteOutput.model_validate({key: doc[key] for key in QuoteOutput.model_fields})
        return doc
    except (ValueError, TypeError, KeyError, AttributeError, DecimalException, OverflowError):
        fail(409, "INVALID_REPORT", "定价报告校验未通过，请核实原始记录")


SELECT_PROJECT = """SELECT id,payload FROM research_objects
WHERE kind=? AND JSON_EXTRACT(payload,'$.project_id')=JSON_EXTRACT(?, '$')"""
SELECT_OWNER = SELECT_PROJECT + " AND JSON_EXTRACT(payload,'$._actor_id')=JSON_EXTRACT(?, '$')"


def reports(user, limit):
    project = user["project_id"]
    with closing(store.connect()) as conn:
        rows = conn.execute(
            SELECT_OWNER + " ORDER BY sequence_no DESC LIMIT ?",
            (KIND, json.dumps(project), json.dumps(user["id"]), limit),
        ).fetchall()
    items = []
    invalid = 0
    for row in rows:
        try:
            report = load_report(row, project, user["id"])
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            invalid += 1
            continue
        for key in ("examples", "band"):
            del report["result"][key]
        items.append(report)
    return {"items": items, "invalid_count": invalid}


def detail(user, report_id):
    project = user["project_id"]
    with closing(store.connect()) as conn:
        row = conn.execute(
            SELECT_OWNER + " AND id=?",
            (KIND, json.dumps(project), json.dumps(user["id"]), report_id),
        ).fetchone()
    if not row or row["id"] != report_id:
        fail(404, "REPORT_NOT_FOUND", "当前项目无此定价报告")
    return load_report(row, project, user["id"])
