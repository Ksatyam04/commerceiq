"""FastAPI assembly for the CommerceIQ identity and dataset foundation."""

from functools import partial
from http import HTTPStatus
from uuid import uuid4

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from . import analytics_routes, auth, datasets, decision_routes, forecast_routes, import_routes, job_routes, publication_routes, tenants
from .db import ROOT, Settings, connect, decisions_ready, forecasting_ready, ingestion_ready, publication_ready, runtime_ready
from .http_contract import Problem
from .import_files import PRIVATE_ROOT


def problem_response(request, status, code, detail):
    return JSONResponse(
        status_code=status,
        media_type="application/problem+json",
        content={
            "type": f"urn:commerceiq:problem:{code.lower()}",
            "title": HTTPStatus(status).phrase,
            "status": status,
            "detail": detail,
            "code": code,
            "trace_id": str(request.state.trace_id),
        },
    )


def document_http_contract(app):
    schema = app.openapi()
    components = schema["components"]
    components["securitySchemes"] = {
        "SessionCookie": {"type": "apiKey", "in": "cookie", "name": auth.SESSION_COOKIE},
        "CsrfToken": {"type": "apiKey", "in": "header", "name": "X-CSRF-Token"},
    }
    components["schemas"]["Problem"] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["type", "title", "status", "detail", "code", "trace_id"],
        "properties": {
            "type": {"type": "string"},
            "title": {"type": "string"},
            "status": {"type": "integer"},
            "detail": {"type": "string"},
            "code": {"type": "string"},
            "trace_id": {"type": "string", "format": "uuid"},
            "errors": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"field": {"type": "string"}, "message": {"type": "string"}},
                    "required": ["field", "message"],
                },
            },
        },
    }
    schema["security"] = [{"SessionCookie": []}]
    owners = {"addMember", "changeMember", "publishVersion", "freezeHoldout"}
    writers = {"createDataset", "patchDataset", "uploadFile", "createMapping", "previewMapping",
               "buildVersion", "cancelJob", "retryJob", "acknowledgeWarning", "createScenario",
               "patchScenario", "createTask", "patchTask", "createExperiment"}
    for path, operations in schema["paths"].items():
        for verb, operation in operations.items():
            responses = operation["responses"]
            if path.startswith("/health/"):
                operation["security"] = []
                continue
            name = operation["operationId"]
            if name == "getCsrf":
                operation["security"] = []
            elif name in {"login", "register"}:
                operation["security"] = [{"CsrfToken": []}]
            elif verb in {"post", "patch"}:
                operation["security"] = [{"SessionCookie": [], "CsrfToken": []}]
            if "{tenant_id}" in path:
                operation["x-roles"] = (["owner"] if name in owners else
                                        ["owner", "editor"] if name in writers else
                                        ["owner", "editor", "viewer"])
            for parameter in operation.get("parameters", []):
                if parameter["name"] == "X-CSRF-Token":
                    parameter["required"] = True
                    parameter["schema"] = {"type": "string", "minLength": 16}
            problem = {
                "description": "Safe error response",
                "content": {"application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}},
            }
            responses["default"] = problem
            if "422" in responses:
                responses["422"] = problem
    components["schemas"].pop("HTTPValidationError", None)
    components["schemas"].pop("ValidationError", None)


def create_app(settings=None, *, connect_db=None, storage=PRIVATE_ROOT, require_ingestion=False,
               require_publication=False, require_decisions=False, require_forecasting=False):
    settings = settings or Settings.local()
    app = FastAPI(title="CommerceIQ", version="0.1.0", redirect_slashes=False)
    app.state.settings = settings
    app.state.connect = connect_db or partial(connect, settings.database_url)
    app.state.storage = storage
    app.state.forecasting = require_forecasting
    app.state.auth_limit = auth.AuthRateLimit()
    app.state.dummy_hash = auth.PASSWORDS.hash(uuid4().hex)
    app.include_router(auth.router)
    app.include_router(tenants.router)
    app.include_router(datasets.router)
    app.include_router(import_routes.router)
    app.include_router(job_routes.router)
    app.include_router(publication_routes.router)
    app.include_router(analytics_routes.router)
    app.include_router(decision_routes.router)
    if require_forecasting:
        app.include_router(forecast_routes.router)

    @app.middleware("http")
    async def response_headers(request, call_next):
        request.state.trace_id = uuid4()
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Problem)
    async def application_problem(request: Request, exc: Problem):
        return problem_response(request, exc.status, exc.code, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def validation_problem(request: Request, _exc: RequestValidationError):
        return problem_response(request, 422, "VALIDATION_ERROR", "The request did not match the required format.")

    @app.exception_handler(HTTPException)
    async def http_problem(request: Request, exc: HTTPException):
        return problem_response(request, exc.status_code, "HTTP_ERROR", "The request could not be served.")

    @app.exception_handler(psycopg.Error)
    async def database_problem(request: Request, exc: psycopg.Error):
        if isinstance(exc, psycopg.OperationalError):
            return problem_response(request, 503, "DATABASE_UNAVAILABLE", "The database is temporarily unavailable.")
        return problem_response(request, 500, "DATABASE_ERROR", "The database could not complete the request.")

    @app.get("/health/live", operation_id="healthLive")
    def health_live():
        return {"status": "ok"}

    @app.get("/health/ready", operation_id="healthReady", responses={503: {"description": "Database unavailable"}})
    def health_ready():
        try:
            with app.state.connect() as conn:
                if (runtime_ready(conn, publication=require_publication)
                        and (not require_ingestion or ingestion_ready(conn))
                        and (not require_publication or publication_ready(conn))
                        and (not require_decisions or decisions_ready(conn))
                        and (not require_forecasting or forecasting_ready(conn))):
                    return {"status": "ok"}
        except psycopg.Error:
            pass
        return JSONResponse(status_code=503, content={"status": "unavailable"})

    web = ROOT / "frontend" / "dist"
    if (web / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=web / "assets"), name="web-assets")

        @app.get("/", include_in_schema=False)
        @app.get("/t/{path:path}", include_in_schema=False)
        def web_app():
            return FileResponse(web / "index.html", headers={"Cache-Control": "no-cache"})

    document_http_contract(app)
    return app
