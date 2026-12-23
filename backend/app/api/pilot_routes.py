"""Contract-aligned model comparisons and publication of candidate tiers."""

from contextlib import closing
from typing import Annotated

from fastapi import APIRouter, Depends, Header
from pydantic import Field, StringConstraints, field_validator

from app.api.pricing_routes import Researcher
from app.api.sales_v3_routes import unique_fields
from app.platform import catalog_v8, pilot, pricing, selections_v8, store
from app.platform.portal_v3 import require_sales
from app.platform.pricing_models import Wire

router = APIRouter(
    prefix="/api/v3/pricing", tags=["档位对比与报告引用"], dependencies=[Depends(unique_fields)]
)
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=80, pattern=r"^\S+$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class Tiers(Wire):
    basis_ids: list[Identifier] = Field(min_length=1)

    @field_validator("basis_ids")
    @classmethod
    def distinct(cls, ids):
        if len(ids) != len(set(ids)):
            raise ValueError("不能重复选择同一档位")
        return ids


class Conditions(Tiers):
    quantity: float
    expense_rate: float
    risk_free_rate: float


class Publication(Tiers):
    reason: Text
    highlight: Text
    scope: Text
    expires_at: str = Field(max_length=64)
    expected_version: int = Field(ge=0)
    sensitivity_id: Identifier | None = None
    research_report_id: Identifier | None = None
    use_for_advice: bool = False


@router.get("/product")
def product(user: Researcher):
    with closing(store.connect()) as conn:
        return {"items": catalog_v8.bases(conn, user["project_id"])}


@router.post("/evaluations/compare")
def compare(
    user: Researcher,
    body: Conditions,
    idempotency_key: Annotated[str | None, Header(pattern=r"^[a-zA-Z0-9_-]{1,80}$")] = None,
):
    return pilot.compare(user, body.model_dump(), idempotency_key)


@router.get("/evaluations")
def evaluations(user: Researcher):
    return pilot.evaluations(user)


@router.get("/evaluations/{evaluation_id}")
def evaluation(user: Researcher, evaluation_id: str):
    return pilot.detail(user, evaluation_id)


@router.post("/evaluations/{evaluation_id}/publish")
def publish(user: Researcher, evaluation_id: str, body: Publication):
    if "publish" not in user["actions"]:
        pricing.fail(403, "FORBIDDEN", "当前员工无报告发布授权")
    return selections_v8.publish(user, evaluation_id, body.model_dump())


@router.get("/selections")
def selections(user: Annotated[dict, Depends(require_sales)]):
    with closing(store.connect()) as conn:
        return selections_v8.available(conn, user["project_id"])
