"""Employee research access to the independent option-style pricing service."""

from decimal import DecimalException
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import ValidationError

from app.platform import pricing
from app.platform.portal_v3 import require_employee
from app.platform.pricing_models import QuoteInput

router = APIRouter(prefix="/api/v3/pricing", tags=["产品定价研究"])


def require_pricing(request: Request, user: dict = Depends(require_employee)):
    if "research" not in user["actions"]:
        pricing.fail(403, "FORBIDDEN", "当前员工无定价研究授权")
    allowed = {"project_id"}
    if request.url.path.endswith("/reports"):
        allowed.add("limit")
    if any(
        k not in allowed or len(request.query_params.getlist(k)) != 1 for k in request.query_params
    ):
        pricing.fail(422, "INVALID_INPUT", "请求包含不支持的参数")
    return user


Researcher = Annotated[dict, Depends(require_pricing)]


@router.get("/health")
def health(user: Researcher):
    return pricing.fetch("health")


@router.get("/instruments")
def instruments(user: Researcher):
    return pricing.fetch("instruments")


@router.get("/markets/{instrument_id}")
def market(instrument_id: str, user: Researcher):
    return pricing.fetch("markets", instrument_id=instrument_id)


async def read_quote(request: Request):
    # Preserve duplicate keys and exact decimal input until validation. The
    # normal FastAPI body decoder would silently keep only the last occurrence.
    if (
        request.headers.get("content-type", "").partition(";")[0].strip().lower()
        != "application/json"
    ):
        pricing.fail(415, *pricing.UPSTREAM_ERRORS[415])
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 16384:
            pricing.fail(413, *pricing.UPSTREAM_ERRORS[413])
        raw.extend(chunk)
    try:
        data = pricing.decode(raw, exact=True)
        return QuoteInput.model_validate(data)
    except ValidationError as exc:
        loc = exc.errors(include_input=False)[0]["loc"]
        field = loc[0] if loc else None
        pricing.fail(422, "INVALID_INPUT", "请检查六个必填字段、类型、范围及精度", field)
    except (ValueError, RecursionError, DecimalException, OverflowError):
        pricing.fail(400, "INVALID_JSON", "请输入单个有效 JSON 对象，不可重复字段")


@router.post(
    "/quotes",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": QuoteInput.model_json_schema()}},
        }
    },
)
def calculate(user: Researcher, quote: QuoteInput = Depends(read_quote)):
    return pricing.calculate(user, quote)


@router.get("/reports")
def reports(user: Researcher, limit: int = Query(default=30, ge=1, le=100)):
    return pricing.reports(user, limit)


@router.get("/reports/{report_id}")
def detail(report_id: str, user: Researcher):
    return pricing.detail(user, report_id)
