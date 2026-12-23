"""Internal research. Sales only receives published selections via the product API."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.platform_research_routes import (
    DatasetInput,
    FactorInput,
    ReportInput,
    RunInput,
    invoke,
)
from app.platform import data, research, research_v3 as service
from app.platform.portal_v3 import require_employee

router = APIRouter(prefix="/api/v3/research", tags=["research-v3"])


def researcher(employee: Annotated[dict, Depends(require_employee)]):
    project = employee["project_id"]
    if (
        "research" not in employee["actions"]
        or not employee.get("id")
        or project not in employee.get("project_ids", [])
    ):
        raise HTTPException(403, detail={"message": "当前员工无本项目研究授权"})
    return {**employee, "project_ids": [project]}


Actor = Annotated[dict, Depends(researcher)]


def check_scope(scope, actor):
    if scope == "team" and "team" not in actor["actions"]:
        raise HTTPException(403, detail={"message": "无团队共享授权"})


@router.get("/catalog")
def catalog(actor: Actor):
    return invoke(service.forecast_catalog, actor["project_id"])


@router.post("/preview")
def preview(query: service.Forecast, actor: Actor):
    return invoke(service.forecast_sample, query, actor, False)


@router.post("/datasets", status_code=201)
def dataset(query: service.Forecast, actor: Actor):
    return invoke(service.forecast_sample, query, actor, True)


@router.post("/runs", status_code=201)
def run(query: service.Run, actor: Actor):
    return invoke(service.forecast_run, query, actor)


@router.get("/runs/{key}")
def run_detail(key: str, actor: Actor):
    return data.redact_source_links(service.forecast_detail("run", key, actor))


@router.get("/runs/{key}/replay")
@router.post("/runs/{key}/replay")
def replay(key: str, actor: Actor, request: Request):
    return data.redact_source_links(
        invoke(service.verify_forecast, key, actor, request.method == "POST")
    )


@router.post("/reports", status_code=201)
def report(query: service.ForecastReport, actor: Actor):
    check_scope(query.share_scope, actor)
    return data.redact_source_links(invoke(service.forecast_report, query, actor))


@router.get("/reports")
def reports(actor: Actor):
    return data.redact_source_links(service.reports(actor["project_id"], actor))


@router.get("/reports/{key}")
def report_detail(key: str, actor: Actor):
    return data.redact_source_links(service.forecast_detail("report", key, actor))


@router.get("/classic/catalog")
def classic_catalog(actor: Actor):
    return {
        **invoke(data.catalog, actor),
        "operators": research.OPERATORS,
        "models": research.MODELS,
    }


Collections = Literal["datasets", "factors", "runs", "reports"]


def classic_view(item):
    """Project only after the stored evidence has been read, checked and hashed."""
    result = data.redact_source_links(item)
    result.pop("execution_mode", None)
    if "run_snapshot" in result:
        result["run_snapshot"].pop("execution_mode", None)
    return result


@router.get("/classic/{collection}")
def classic_list(collection: Collections, actor: Actor):
    items = research.list_objects(collection[:-1], actor)["items"]
    return {"items": [classic_view(item) for item in items]}


@router.get("/classic/{collection}/{key}")
def classic_detail(collection: Collections, key: str, actor: Actor):
    return classic_view(research.get_object(collection[:-1], key, actor))


def classic_input(body, actor):
    if body.project_id is not None and body.project_id != actor["project_id"]:
        raise HTTPException(403, detail={"message": "无此项目研究权限"})
    return {**body.model_dump(exclude_none=True), "project_id": actor["project_id"]}


@router.post("/classic/datasets", status_code=201)
def classic_dataset(body: DatasetInput, actor: Actor):
    return classic_view(invoke(research.save_dataset, classic_input(body, actor), actor))


@router.post("/classic/factors", status_code=201)
def classic_factor(body: FactorInput, actor: Actor):
    return classic_view(invoke(research.save_factor, classic_input(body, actor), actor))


@router.post("/classic/runs", status_code=201)
def classic_run(body: RunInput, actor: Actor):
    return classic_view(invoke(research.run_experiment, classic_input(body, actor), actor))


@router.post("/classic/reports", status_code=201)
def classic_report(body: ReportInput, actor: Actor):
    check_scope(body.share_scope, actor)
    return classic_view(invoke(research.save_report, classic_input(body, actor), actor))


@router.get("/runs/{key}/scenario")
def scenario(key: str, actor: Actor):
    return invoke(service.forecast_scenario, key, actor)
