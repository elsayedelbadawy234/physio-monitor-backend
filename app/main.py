"""FastAPI application: routers, one error envelope, one request id per call."""
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import config
from app.db import close_pool, open_pool
from app.errors import ApiError
from app.routers import agent, audit, auth, device, health, patients, readings, reports, sessions, users

log = logging.getLogger("physio")


@asynccontextmanager
async def lifespan(_: FastAPI):
    open_pool()
    try:
        yield
    finally:
        close_pool()


app = FastAPI(
    title="Physio Monitor AI API",
    version="0.1.0",
    description=(
        "Telemetry, sessions and reports for Physio Monitor AI. Measured values only: "
        "no diagnostic model output and no clinical claims in this version."
    ),
    lifespan=lifespan,
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=config.cors_origins,
    allow_credentials=False,  # Bearer tokens, not cookies
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def attach_request_id(request: Request, call_next):
    request.state.request_id = uuid.uuid4().hex
    response = await call_next(request)
    response.headers["X-Request-Id"] = request.state.request_id
    return response


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError):
    return JSONResponse(
        status_code=exc.status,
        content={
            "error": {
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
                "request_id": getattr(request.state, "request_id", None),
            }
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    details = []
    for error in exc.errors():
        loc = list(error.get("loc", ()))
        part = loc[0] if loc and loc[0] in ("body", "query", "path", "header") else "body"
        path = ".".join(str(item) for item in (loc[1:] if part == loc[0] else loc))
        details.append({"part": part, "path": path, "message": error.get("msg", "invalid")})
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "unprocessable",
                "message": "Request validation failed",
                "details": details,
                "request_id": getattr(request.state, "request_id", None),
            }
        },
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    log.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "internal_error",
                "message": "Unexpected server error",
                "details": None,
                "request_id": getattr(request.state, "request_id", None),
            }
        },
    )


for router in (
    auth.router,
    users.router,
    patients.router,
    readings.router,
    device.router,
    sessions.router,
    reports.router,
    agent.router,
    audit.router,
):
    app.include_router(router, prefix="/api/v1")

app.include_router(health.router, prefix="/api/v1")
app.include_router(health.router)

# The clinician console is served from the same process when a build is present, so
# the local demo is one command and one port. The API routes above are matched first.
DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if DIST.is_dir():
    assets = DIST / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def serve_console(full_path: str):
        candidate = (DIST / full_path).resolve()
        if full_path and candidate.is_file() and DIST.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(DIST / "index.html")
