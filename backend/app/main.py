"""
TestSphere-AI — Main FastAPI Application Entrypoint.

Exposes REST API endpoints and coordinates the TestSphere-AI platform services.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import (
    applications_router,
    audit_router,
    heals_router,
    health_router,
    ingest_router,
    integrations_router,
    me_router,
    patches_router,
    pipelines_router,
    projects_router,
    security_router,
    shared_reports_router,
    shares_router,
    studio_router,
    system_router,
    test_cases_router,
    test_executions_router,
    webhooks_router,
    workflow_router,
)
from app.config import settings, startup_safety_problem
from app.database.session import get_store, init_db
from app.database.store import StoreUnavailableError
from app.http_hardening import HardeningMiddleware
from app.netguard import check_target
from app.observability import (
    RequestContextMiddleware,
    configure_logging,
    default_log_format,
    git_commit,
    init_error_reporting,
)
from app.ratelimit import ClientRateLimit
from engine.browser import set_request_guard

configure_logging(settings.LOG_LEVEL, default_log_format())
logger = logging.getLogger("testsphere.backend")
if init_error_reporting(settings.SENTRY_DSN, settings.APP_ENV, git_commit()):
    logger.info("Error reporting to Sentry enabled")

# Browser runs fetch whatever a test step (or an LLM-planned step) points at:
# hold them to the same SSRF policy as the server's own HTTP requests.
set_request_guard(check_target)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Manage application startup and shutdown events."""
    if problem := startup_safety_problem():
        logger.critical("Refusing to start: %s", problem)
        raise RuntimeError(problem)
    if not settings.AUTH_REQUIRED and settings.APP_ENV != "development":
        logger.warning("Sign-in is OFF (AUTH_REQUIRED=false): anyone who can reach this server shares one account.")
    logger.info("Initializing TestSphere-AI backend services...")
    try:
        init_db()
        logger.info("Database connection verified successfully.")
    except Exception as exc:  # noqa: BLE001 - startup check: log and keep serving
        logger.warning("Database connection initialization check encountered: %s", exc)
    try:
        from app.pipeline.runner import recover_interrupted

        if interrupted := recover_interrupted(get_store()):
            logger.warning("Marked %d pipeline run(s) interrupted by the restart.", interrupted)
        from app.pipeline.deploy import recover_interrupted as recover_deployments

        if interrupted := recover_deployments(get_store()):
            logger.warning("Marked %d deployment(s) interrupted by the restart.", interrupted)
    except Exception as exc:  # noqa: BLE001 - startup check: log and keep serving
        logger.warning("Could not check for interrupted pipeline runs: %s", exc)
    scheduler_task = None
    if settings.PIPELINE_EXECUTION == "worker":
        logger.info("Pipeline runs are queued for the worker (PIPELINE_EXECUTION=worker); it also runs the scheduler.")
    elif settings.SCHEDULER_ENABLED:
        from app.pipeline.scheduler import scheduler_loop

        scheduler_task = asyncio.create_task(scheduler_loop())
    logger.info("Sign-in %s.", "required (Supabase Auth)" if settings.AUTH_REQUIRED else "OFF: single local user")
    try:
        yield
    finally:  # an unclean exit too: never leave the scheduler task pending
        if scheduler_task:
            scheduler_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await scheduler_task
        logger.info("TestSphere-AI backend shutting down.")


app = FastAPI(
    title=settings.APP_NAME,
    description="Backend API and Application Orchestration for TestSphere-AI Platform",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.API_DOCS else None,
    redoc_url="/redoc" if settings.API_DOCS else None,
    openapi_url="/openapi.json" if settings.API_DOCS else None,
)



@app.exception_handler(StoreUnavailableError)
async def database_unavailable(_request: Request, exc: StoreUnavailableError) -> JSONResponse:
    """Storage failures: 503 with a readable cause instead of a raw driver dump."""
    logger.error("Database error: %s", exc)
    return JSONResponse(status_code=503, content={"detail": f"Database unavailable: {exc}"})


# The API routers: included below both under /api and at the root
api_routers = [
    health_router,
    projects_router,
    applications_router,
    test_cases_router,
    test_executions_router,
    workflow_router,
    security_router,
    audit_router,
    ingest_router,
    system_router,
    me_router,
    integrations_router,
    patches_router,
    pipelines_router,
    shares_router,
    shared_reports_router,
    webhooks_router,
    studio_router,
    heals_router,
]

# Middleware added last runs first.  From the inside out:
# A flood from one address gets 429s, not the API
# Rate-limit API paths only, not the dashboard's own files (mounted at / below)
app.add_middleware(ClientRateLimit, api_segments=frozenset(
    route.path.split("/")[1] for router in api_routers for route in router.routes))

# Security headers on every response (429s included); oversized bodies refused before reading
app.add_middleware(HardeningMiddleware)

# CORS: only for a dashboard hosted on another origin (CORS_ORIGINS).  Outside
# the two above, so their early answers (413, 429) carry its headers too: a
# dashboard on another origin then sees the 413 or 429, not a CORS error
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Outermost: request ids and the access log cover CORS answers too
app.add_middleware(RequestContextMiddleware)

for router in api_routers:
    app.include_router(router, prefix="/api")
    app.include_router(router)

# Mount frontend dashboard (serve React production build if dist exists, else static dir)
frontend_dir = Path(__file__).resolve().parents[2] / "frontend"  # <repo>/frontend
frontend_dist = frontend_dir / "dist"
target_dir = frontend_dist if frontend_dist.exists() else frontend_dir
if target_dir.exists():
    app.mount("/", StaticFiles(directory=str(target_dir), html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
    )
