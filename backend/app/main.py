from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import market_v8_routes
from app.api.pilot_routes import router as pilot_router
from app.api.pricing_routes import router as pricing_router
from app.api.research_v3_routes import router as research_router
from app.api.sales_v3_routes import router as sales_router
from app.core.config import get_settings
from app.platform.store import database_url


@asynccontextmanager
async def lifespan(app: FastAPI):
    database_url()
    yield


settings = get_settings()
app = FastAPI(
    lifespan=lifespan,
    title="玉米价格险内部测算与展业支持",
    version="3.0.0",
    description="员工授权访问数据、模型测算、方案设计及交接进度。",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


SESSION_PATHS = {"/api/v3/session", "/api/v3/session/portal"}


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    # Standard validation errors can echo the entire credential payload.
    if request.url.path.rstrip("/") in SESSION_PATHS:
        return JSONResponse({"detail": {"message": "登录请求格式无效"}}, status_code=422)
    return await request_validation_exception_handler(request, exc)


@app.middleware("http")
async def employee_api(request: Request, call_next):
    if not request.url.path.startswith("/api/v3/"):
        return await call_next(request)
    query = request.query_params
    if (
        (request.url.path.rstrip("/") in SESSION_PATHS and query)
        or len(query.getlist("project_id")) > 1
        or {"persona", "role", "execution_mode", "test_mode", "simulation"} & query.keys()
    ):
        response = JSONResponse({"detail": {"message": "请求参数无效"}}, status_code=422)
    else:
        response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/v1/health")
def health():
    return {"status": "ok", "service": "corn-insurance-risk"}


app.include_router(sales_router)
app.include_router(research_router)
app.include_router(pricing_router)
app.include_router(pilot_router)
app.include_router(market_v8_routes.router)
app.include_router(market_v8_routes.internal_router)
