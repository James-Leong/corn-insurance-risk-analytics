"""Employee-only catalog, proposal, presentation and handoff endpoints."""

import json
import math
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from app.api.platform_research_routes import DataQuery, invoke
from app.platform import catalog_v8, core_v3, data, decision, portal_v3, research, sales_v3
from app.platform.store import transaction


async def unique_fields(request: Request):
    if "mode" in request.query_params:
        portal_v3.reject(422, "请求参数无效")

    def finite(value):
        if not math.isfinite(float(value)):
            portal_v3.reject(422, "数值必须有限")

    # Parsed dictionaries alone cannot reveal duplicated JSON object keys.
    def unique_object(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            portal_v3.reject(422, "请求字段不能重复")
        return fields

    if request.method == "POST" and (raw := await request.body()):
        try:
            json.loads(
                raw, object_pairs_hook=unique_object, parse_constant=finite, parse_float=finite
            )
        except ValueError:
            portal_v3.reject(422, "请求格式无效")


router = APIRouter(prefix="/api/v3", tags=["方案设计与展业"], dependencies=[Depends(unique_fields)])
Employee = Annotated[dict, Depends(portal_v3.require_employee)]
Sales = Annotated[dict, Depends(portal_v3.require_sales)]
Transfer = Annotated[dict, Depends(portal_v3.require_handoff)]
Key = Annotated[str, Field(min_length=1, max_length=80)]
Tons = Annotated[int, Field(ge=1, le=1000000)]
Price = Annotated[float, Field(ge=0, le=100000)]


class Strict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", allow_inf_nan=False, strict=True, str_strip_whitespace=True
    )


class Write(Strict):
    request_id: Key


class Scope(Strict):
    region: Key
    sale_period: Key
    planned_tons: Tons


class Quote(Scope, Write):
    basis_id: Key
    insured_tons: Tons


class Selection(Scope):
    basis_id: Key
    insured_tons: Tons
    product_version: Key
    terms_version: Key
    guarantee_price: Price


class Row(Strict):
    basis_id: Key
    insured_tons: Tons
    quote_id: Key | None = None


class Scenario(Strict):
    settlement_price: Price
    local_price: Price


class Frozen(Scenario):
    proposal_id: Key
    version: int = Field(ge=1)


class AdviceInputs(Strict):
    insured_tons: Tons
    budget: float | None = Field(default=None, ge=0, le=100_000_000_000)

    @field_validator("*")
    @classmethod
    def check_precision(cls, amount):
        if isinstance(amount, float) and round(amount, 2) != amount:
            raise ValueError("金额及数量最多保留两位小数")
        return amount


class AdviceRequest(AdviceInputs):
    preference: Literal["compare", "economy", "protection"] = "compare"
    area_mu: float | None = Field(default=None, gt=0, le=100_000_000)
    expected_yield_tons: float | None = Field(default=None, gt=0, le=100_000_000)
    locked_tons: float | None = Field(default=None, ge=0, le=1_000_000)
    cost_per_ton: Price | None = None


class ArchivedInputs(AdviceInputs):
    """For matching receipts of pre-upgrade proposals only."""

    min_payout: float | None = Field(default=None, ge=0, le=100_000_000_000)
    stress_drop: Price = 100.0


class Comparison(Scenario, Scope):
    selected_basis_id: Key | None = None
    selection_id: Key | None = None
    rows: list[Row] = Field(min_length=1, max_length=24)
    advice_request: AdviceRequest | None = None

    @model_validator(mode="after")
    def validate_volume(self):
        needs = self.advice_request
        if isinstance(needs, AdviceRequest):
            if (
                needs.expected_yield_tons is not None
                and self.planned_tons > needs.expected_yield_tons
            ):
                raise ValueError("预计售粮量不能超过预计总产量")
            if needs.locked_tons is not None and needs.locked_tons > self.planned_tons:
                raise ValueError("已锁价量不能超过预计售粮量")
        return self


class ProposalComparison(Comparison):
    advice_request: AdviceRequest | SkipJsonSchema[ArchivedInputs] | None = None

    @property
    def retry_only(self):
        return isinstance(self.advice_request, ArchivedInputs)

    def archived_inputs(self):
        needs = self.advice_request
        if isinstance(needs, AdviceRequest) and needs.model_fields_set <= {
            "insured_tons",
            "budget",
        }:
            return ArchivedInputs(insured_tons=needs.insured_tons, budget=needs.budget).model_dump()
        return None


class Proposal(Write):
    quote_id: Key
    selected: Selection
    comparison: ProposalComparison
    selection_id: Key | None = None
    proposal_id: Key | None = None
    expected_version: int | None = Field(default=None, ge=1)
    reason: str = Field(default="", max_length=500)


class Intent(Write):
    customer_ref: Key


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    username: str = Field(min_length=1, max_length=80)
    password: SecretStr = Field(min_length=1, max_length=200)

    @field_validator("password")
    @classmethod
    def valid_text(cls, value):
        value.get_secret_value().encode("utf-8")
        return value


@router.post("/session")
def login(body: Credentials, request: Request):
    peer = request.client.host if request.client else "unknown"
    with portal_v3.login_attempt(peer, body.username):
        return portal_v3.issue(body.username, body.password.get_secret_value())


@router.get("/session/portal")
def portal_status():
    return {"available": portal_v3.portal_available()}


@router.post("/session/portal")
def portal_login(body: Strict):
    return portal_v3.issue()


@router.get("/session")
def current(session: dict = Depends(portal_v3.session_info)):
    return session


@router.delete("/session", status_code=204)
def logout(
    session: dict = Depends(portal_v3.session_info), authorization: str = Header(default="")
):
    portal_v3.revoke(authorization)
    return Response(status_code=204)


@router.get("/workspace")
def workspace(user: Sales, scope: Literal["mine", "team"] = "mine"):
    with transaction() as conn:
        return sales_v3.workspace(conn, user, scope)


@router.get("/bases")
def bases(user: Sales):
    with transaction() as conn:
        return {"items": catalog_v8.bases(conn, user["project_id"])}


@router.post("/compare")
def compare(body: Comparison | Frozen, user: Sales):
    with transaction() as conn:
        if isinstance(body, Frozen):
            p = sales_v3.proposal(conn, user, body.proposal_id, body.version)
            return core_v3.scenario(p["comparison"], body.settlement_price, body.local_price)
        return sales_v3.comparison(conn, user, body)[0]


@router.get("/replay")
def replay(
    user: Sales,
    proposal_id: Key,
    version: Annotated[int, Query(ge=1)],
    local_price: float = Query(ge=0, le=100000),
):
    with transaction() as conn:
        p = sales_v3.proposal(conn, user, proposal_id, version)
        history = core_v3.historical(conn, p["product"])
        return core_v3.scenario(p["comparison"], None, local_price, history=history)


@router.post("/quotes")
def quote(body: Quote, user: Sales):
    with transaction() as conn:
        return sales_v3.quote(conn, user, body)


@router.post("/quotes/trial")
def trial(body: Quote, user: Sales):
    with transaction() as conn:
        return sales_v3.quote(conn, user, body, trial=True)


@router.post("/proposals")
def proposal(body: Proposal, user: Sales):
    with transaction() as conn:
        return sales_v3.save(conn, user, body)


@router.get("/proposals/{proposal_id}/{version}")
def get_proposal(proposal_id: str, version: int, user: Sales):
    with transaction() as conn:
        return sales_v3.proposal(conn, user, proposal_id, version)


@router.post("/proposals/{proposal_id}/{version}/intent")
def intent(proposal_id: str, version: int, body: Intent, user: Sales):
    with transaction() as conn:
        return sales_v3.intent(conn, user, proposal_id, version, body)


@router.post("/proposals/{proposal_id}/{version}/handoff")
def handoff(proposal_id: str, version: int, body: Write, user: Transfer):
    return sales_v3.transfer(user, proposal_id, version, body)


@router.get("/handoffs/{handoff_id}")
def receipt(handoff_id: str, user: Sales):
    with transaction() as conn:
        return sales_v3.query(conn, user, handoff_id)


@router.post("/handoffs/{handoff_id}/query")
def poll(handoff_id: str, user: Sales, body: Strict = Strict()):
    return receipt(handoff_id, user)


@router.get("/data/catalog")
def catalog(user: Employee):
    return {
        **invoke(data.catalog, user),
        "models": research.MODELS,
        "operators": research.OPERATORS,
    }


@router.post("/data/query")
def query(body: DataQuery, user: Employee):
    return invoke(data.query_data, body.model_dump(exclude_none=True), user)


@router.get("/decision/dashboard")
def dashboard(user: Employee, basis_id: Key | None = None):
    return invoke(decision.dashboard, user["project_id"], user, basis_id)


@router.get("/decision/futures")
def futures(user: Employee, ticker: Annotated[str | None, Query(pattern="^c[0-9]{4}$")] = None):
    return invoke(decision.futures, user["project_id"], ticker, user)


@router.get("/decision/capabilities")
def capabilities(user: Employee):
    return invoke(decision.capabilities, user["project_id"], user)


@router.get("/decision/policy-events")
def events(user: Employee):
    return invoke(decision.policy_events, user["project_id"], user)
