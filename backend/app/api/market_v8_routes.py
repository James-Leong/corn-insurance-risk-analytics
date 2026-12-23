"""Research evidence, standard data ingestion and a local model price feed."""

import csv
import io
from calendar import monthrange
from contextlib import closing
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import Field

from app.api.platform_research_routes import StrictModel, invoke
from app.platform import data, decision, portal_v3, research, store

router = APIRouter(prefix="/api/v3", tags=["数据中心"])
internal_router = APIRouter(prefix="/internal/market", include_in_schema=False)


Researcher = Annotated[dict, Depends(portal_v3.require_research)]


class Material(StrictModel):
    id: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=200)


class JudgmentInput(StrictModel):
    request_id: str = Field(min_length=1, max_length=100)
    scope: Literal["latest", "valuation"] = "latest"
    basis_id: str | None = Field(default=None, min_length=1, max_length=80)
    region: str = Field(min_length=1, max_length=100)
    as_of: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    opinion: str = Field(min_length=1, max_length=1000)
    reason: str = Field(min_length=1, max_length=2000)
    materials: list[Material] = Field(min_length=1, max_length=100)


@router.get("/decision/judgment-context")
def context(user: Researcher, basis_id: str, scope: Literal["latest", "valuation"] = "valuation"):
    return invoke(decision.judgment_context, user, basis_id, scope)


@router.get("/decision/judgments")
def judgments(user: Researcher):
    with closing(store.connect()) as conn:
        return {"items": decision.judgments(conn, user)}


@router.post("/decision/judgments")
def save(body: JudgmentInput, user: Researcher):
    return invoke(decision.record_judgment, body.model_dump(), user)


class ImportBatch(StrictModel):
    mode: Literal["preview", "confirm"] = "preview"
    source_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,40}$")
    name: str = Field(min_length=1, max_length=120)
    source_uri: str = Field(min_length=8, max_length=1000)
    source_published_at: str = Field(min_length=10, max_length=40)
    source_revision: str = Field(min_length=1, max_length=80)
    kind: Literal["trade", "supply_demand"]
    period_type: Literal["calendar_month", "calendar_year", "MY", "TY"]
    unit: Literal["吨", "千吨", "万吨", "kg", "USD", "CNY"]
    rows: list[dict] = Field(default_factory=list, max_length=5000)
    csv_content: str | None = Field(default=None, max_length=2_000_000)
    content_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


SOURCE_HINT = "请使用公开的 HTTP 或 HTTPS 固定来源链接，去除账号、密码、查询参数和片段。"


class ImportRoute(APIRoute):
    """FastAPI's default validation errors may echo the whole file and source URL."""

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def validate(request: Request):
            try:
                return await handle(request)
            except RequestValidationError as exc:
                message = "资料格式不正确，请核对导入字段和文件大小。"
                if any("source_uri" in err["loc"] for err in exc.errors()):
                    message = SOURCE_HINT
                raise HTTPException(422, detail={"message": message}) from None

        return validate


def _ingest(batch: ImportBatch, user: dict):
    if not data.is_public_source_uri(batch.source_uri):
        raise ValueError(SOURCE_HINT)
    payload = batch.model_dump(exclude_none=True)
    rows = batch.rows
    if batch.csv_content is not None:
        if rows or len(batch.csv_content.encode()) > 2_000_000:
            raise ValueError("仅支持单份不超过 2 MB 的标准文件")
        try:
            reader = csv.DictReader(io.StringIO(batch.csv_content.lstrip("\ufeff")), strict=True)
            if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
                raise ValueError("文件表头缺失或重复")
            rows = []
            for row in reader:
                if len(rows) >= 5000:
                    raise ValueError("每批最多 5000 条记录")
                rows.append(row)
        except csv.Error as exc:
            raise ValueError("请核对 CSV 格式") from exc
        payload.pop("csv_content")
        payload["rows"] = rows
    required = {"period_start", "period_end", "value"}
    if batch.kind == "trade":
        required |= {"reporter", "partner", "flow", "hs_code", "hs_revision"}
    else:
        required |= {"entity_code", "metric", "marketing_year"}
    for index, row in enumerate(rows, 1):
        if not required <= row.keys() or row.keys() - required - {"unit"}:
            raise ValueError(f"第{index}行：仅接受标准表头中的研究字段")
        if any(
            type(v) not in (str, int, float)
            or not str(v).strip()
            or len(str(v)) > 80
            or (key != "value" and str(v).lstrip().startswith(("=", "+", "-", "@")))
            for key, v in row.items()
        ):
            raise ValueError(f"第{index}行：字段为空、格式不符或长度超限")
        try:
            start = date.fromisoformat(row["period_start"])
            end = date.fromisoformat(row["period_end"])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"第{index}行：统计日期须为 YYYY-MM-DD") from exc
        if start.isoformat() != row["period_start"] or end.isoformat() != row["period_end"]:
            raise ValueError(f"第{index}行：统计日期须为 YYYY-MM-DD")
        if batch.period_type == "calendar_month" and (
            start.day != 1 or end != start.replace(day=monthrange(start.year, start.month)[1])
        ):
            raise ValueError(f"第{index}行：月度贸易数据须覆盖同一个自然月")
        if batch.period_type == "calendar_year" and (
            (start.month, start.day) != (1, 1) or end != start.replace(month=12, day=31)
        ):
            raise ValueError(f"第{index}行：年度贸易数据须覆盖同一个自然年")
        dimensions = (
            ("reporter", "partner", "flow", "hs_revision", "hs_code")
            if batch.kind == "trade"
            else ("entity_code", "metric")
        )
        parts = [str(row[key]).strip() for key in dimensions]
        if (
            any("." in part for part in parts)
            or len(".".join(parts)) + len(batch.source_id) + 17 > 150
        ):
            raise ValueError(f"第{index}行：来源与维度编码过长或包含分隔符")
    result = research.import_data(payload, user)
    # Do not return internal persistence metadata on duplicate confirmations.
    return {
        k: result[k]
        for k in (
            "id",
            "status",
            "row_count",
            "content_hash",
            "rows",
            "warnings",
            "duplicate",
            "release_identity",
        )
        if k in result
    }


def import_file(body: ImportBatch, user: Researcher):
    return invoke(_ingest, body, user)


router.add_api_route(
    "/data/import", import_file, methods=["POST"], route_class_override=ImportRoute
)


@internal_router.get("/{instrument_id}")
def feed(instrument_id: str, request: Request, response: Response):
    if (
        request.client is None
        or request.client.host not in {"127.0.0.1", "::1"}
        or request.url.hostname not in {"127.0.0.1", "::1", "localhost"}
        or any(name in request.headers for name in ("forwarded", "x-forwarded-for", "origin"))
    ):
        raise HTTPException(403, detail="仅允许本机定价服务直接访问")
    response.headers["Cache-Control"] = "no-store"
    with closing(store.connect()) as conn:
        try:
            snap = decision.model_snapshot(conn, instrument_id)
        except (ValueError, TypeError, KeyError) as exc:
            raise HTTPException(503, detail="估值日行情不可用") from exc
    return {key: snap[key] for key in ("instrument_id", "initial_price", "volatility", "as_of")}
