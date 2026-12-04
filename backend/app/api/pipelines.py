"""
TestSphere-AI — Automated Pipeline API Router.

Start a full pipeline run for a project (or straight from a URL), follow its
progress, and list past runs.  Runs execute in the background; poll
``GET /pipelines/runs/{id}`` for stage-by-stage progress.
"""

import asyncio
import hmac
import html
import re
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from app.api.projects import owned_project
from app.api.schemas import _check_http_url
from app.auth import User, actor_for, ensure_owned, get_current_user, scope
from app.config import settings
from app.database.session import get_db
from app.database.store import Record, Store
from app.models import DEPLOYMENTS, PIPELINE_RUNS, PROJECTS
from app.pipeline import deploy, scheduler
from app.pipeline.profile import GenerationProfile
from app.pipeline.runner import active_run, cancel_run, start_run
from app.ratelimit import limit_runs
from app.reporting.document import build_report, recommendations, render_html
from app.reporting.pdf import html_to_pdf
from app.services.project_service import ProjectService

router = APIRouter(prefix="/pipelines", tags=["Automated Pipeline"])


class RunRequest(BaseModel):
    project_id: int
    ingest: bool = Field(False, description="Re-ingest the repository even if a blueprint exists")


class QuickRunRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=1024)
    prompt: str | None = Field(None, max_length=500)
    repo_url: str | None = Field(None, max_length=1024)
    # Settings for the project this run creates or updates, so the very first
    # run already generates and scans the way the user chose (None: unchanged)
    generation_profile: GenerationProfile | None = None
    sign_in_first: bool | None = None
    active_scan: bool | None = None


def _ensure_startable(db: Store, project: Record) -> None:
    if not project.get("app_url"):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                            detail="Set the project's app URL before running the pipeline.")
    running = active_run(db, project["id"])
    if running:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=f"Pipeline #{running['id']} is already {running['status']} for this project.")


async def _start(db: Store, user: User, project: Record, ingest: bool = False) -> Record:
    # Database reads run in a thread so a slow store never stalls other requests;
    # start_run stays on the event loop, where it schedules the run (inline mode)
    actor = await asyncio.to_thread(actor_for, user, None)
    await asyncio.to_thread(_ensure_startable, db, project)
    return start_run(db, project, trigger="manual", actor=actor, ingest=ingest)


@router.post("/run", status_code=status.HTTP_202_ACCEPTED)
async def run_project(req: RunRequest, db: Store = Depends(get_db), user: User = Depends(limit_runs)) -> dict[str, Any]:
    """Run the whole pipeline for one of the caller's projects."""
    project = await asyncio.to_thread(owned_project, db, user, req.project_id)
    return await _start(db, user, project, req.ingest)


@router.post("/quick", status_code=status.HTTP_202_ACCEPTED)
async def quick_run(req: QuickRunRequest, db: Store = Depends(get_db), user: User = Depends(limit_runs)) -> dict[str, Any]:
    """One click from a URL: reuse the caller's project for that URL (or create one) and run it."""
    try:
        url = _check_http_url(req.url, "URL")
        repo = _check_http_url(req.repo_url, "Repository URL") or None
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    chosen = req.model_dump(include={"generation_profile", "sign_in_first", "active_scan"}, exclude_none=True)
    project = await asyncio.to_thread(_quick_project, db, user, url, repo, req.prompt, chosen)
    return await _start(db, user, project)


def _quick_project(db: Store, user: User, url: str, repo: str | None, prompt: str | None,
                   chosen: dict[str, Any] | None = None) -> Record:
    """The caller's project for *url*, created or updated with this run's goal,
    repository and chosen settings (test generation, sign in first, active scan)."""
    chosen = chosen or {}
    project = db.find_one(PROJECTS, app_url=url, **scope(user))
    if project is None:
        return ProjectService.create_project(
            db, name=urlparse(url).netloc or url, description="Created from a one-click pipeline run",
            owner_uid=user.uid, app_url=url, repo_url=repo, prompt=prompt, **chosen,
        )
    changes = {k: v for k, v in {"prompt": prompt, "repo_url": repo, **chosen}.items()
               if v is not None and v != "" and v != project.get(k)}
    return ProjectService.update_project(db, project["id"], **changes) if changes else project


@router.get("/runs")
def list_runs(
    project_id: int | None = Query(None),
    limit: int = Query(30, ge=1, le=200),
    db: Store = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    """The caller's pipeline runs, newest first."""
    filters: dict[str, Any] = scope(user)
    if project_id is not None:
        filters["project_id"] = project_id
    return db.find(PIPELINE_RUNS, order_by="id", descending=True, limit=limit, **filters)


@router.get("/runs/{run_id}")
def get_run(run_id: int, db: Store = Depends(get_db), user: User = Depends(get_current_user)) -> dict[str, Any]:
    run = ensure_owned(user, db.get(PIPELINE_RUNS, run_id), "Pipeline run")
    return {**run, "recommendations": recommendations(run)}  # the same list the report shows


_XML_INVALID = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _xml_text(value: Any) -> str:
    """Escaped XML text/attribute value; drops characters XML 1.0 cannot hold (e.g. ANSI escapes)."""
    return html.escape(_XML_INVALID.sub("", str(value)), quote=True)


def _tag(name: str, attrs: dict[str, Any], body: str | None = None) -> str:
    attr = "".join(f' {k}="{_xml_text(v)}"' for k, v in attrs.items())
    return f"<{name}{attr}/>" if body is None else f"<{name}{attr}>{body}</{name}>"


def junit_xml(run: dict[str, Any]) -> str:
    """The run's tests as a JUnit XML report (what CI systems and test dashboards read).

    Written as escaped text: nothing is parsed, so no XML library is needed."""
    tests = run.get("tests") or []
    cases = []
    for t in tests:
        error = (t.get("error") or "").strip()
        first_line = error.splitlines()[0][:300] if error else ""
        inner = ""
        if t.get("status") == "FAILED" and t.get("quarantined"):
            inner += _tag("skipped", {"message": f"quarantined: {first_line}"})
        elif t.get("status") == "FAILED":
            inner += _tag("failure", {"message": first_line or "failed"}, _xml_text(error))
        notes = [n for n, on in (("self-healed", t.get("healed")), ("flaky", t.get("flaky"))) if on]
        if notes:
            inner += _tag("system-out", {}, _xml_text(f"{', '.join(notes)} (execution #{t.get('execution_id')})"))
        cases.append(_tag("testcase", {"classname": t.get("category") or "saved", "name": t.get("name", "")}, inner))
    suite = _tag("testsuite", {
        "name": f"TestSphere: {run.get('project_name', 'project')}",
        "tests": len(tests),
        "failures": sum(1 for t in tests if t.get("status") == "FAILED" and not t.get("quarantined")),
        "skipped": sum(1 for t in tests if t.get("status") == "FAILED" and t.get("quarantined")),
        "timestamp": run.get("started_at") or run.get("created_at") or "",
        "id": run.get("id"),
    }, "".join(cases))
    return f"<?xml version='1.0' encoding='utf-8'?>\n<testsuites>{suite}</testsuites>"




@router.post("/runs/{run_id}/cancel", status_code=status.HTTP_200_OK)
def cancel_pipeline_run(
    run_id: int, db: Store = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    """Cancel a queued or running pipeline run."""
    run = ensure_owned(user, db.get(PIPELINE_RUNS, run_id), "Pipeline run")
    if run["status"] not in ("queued", "running"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Run #{run_id} is already {run['status']} \u2014 cannot cancel.",
        )
    return cancel_run(db, run)


@router.get("/runs/{run_id}/junit")
def get_run_junit(run_id: int, db: Store = Depends(get_db), user: User = Depends(get_current_user)) -> Response:
    run = ensure_owned(user, db.get(PIPELINE_RUNS, run_id), "Pipeline run")
    return Response(content=junit_xml(run), media_type="application/xml",
                    headers={"Content-Disposition": f'attachment; filename="testsphere-run-{run_id}.xml"'})


# A report holds page text from the tested site: show it as a static document only
REPORT_CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


def _finished_run(db: Store, user: User, run_id: int) -> Record:
    run = ensure_owned(user, db.get(PIPELINE_RUNS, run_id), "Pipeline run")
    if run.get("status") not in ("passed", "failed", "cancelled", "interrupted"):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The run has not finished yet.")
    return run


def report_html_response(db: Store, run: Record, *, shared: bool = False) -> Response:
    html_doc = render_html(build_report(db, run), shared=shared)
    return Response(content=html_doc, media_type="text/html; charset=utf-8",
                    headers={"Content-Security-Policy": REPORT_CSP, "X-Robots-Tag": "noindex", "Cache-Control": "private, no-store"})


async def report_pdf_response(db: Store, run: Record, *, shared: bool = False) -> Response:
    document = await asyncio.to_thread(lambda: render_html(build_report(db, run), shared=shared))
    pdf = await html_to_pdf(document)
    return Response(content=pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="testsphere-run-{run["id"]}-report.pdf"', "Cache-Control": "private, no-store"})


@router.get("/runs/{run_id}/report")
def get_run_report(run_id: int, db: Store = Depends(get_db), user: User = Depends(get_current_user)) -> Response:
    """The run's report as a self-contained HTML document (the PDF's content)."""
    return report_html_response(db, _finished_run(db, user, run_id))


@router.get("/runs/{run_id}/report.pdf")
async def get_run_report_pdf(run_id: int, db: Store = Depends(get_db), user: User = Depends(get_current_user)) -> Response:
    """The run's report as a PDF: summary, stages, each failure with its diagnosis and screenshot, all tests."""
    return await report_pdf_response(db, await asyncio.to_thread(_finished_run, db, user, run_id))


@router.post("/projects/{project_id}/deploy", status_code=status.HTTP_201_CREATED)
async def deploy_project(project_id: int, db: Store = Depends(get_db), user: User = Depends(limit_runs)) -> dict[str, Any]:
    """Deploy the project through its hook, verify health and smoke tests, roll back on failure."""
    project = owned_project(db, user, project_id)
    if not project.get("deploy_hook_url"):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                            detail="Add a deploy hook to the project first (Autopilot → Settings).")
    if deploy.active_deployment(db, project_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A deployment of this project is already running.")
    return deploy.start_deployment(db, project, actor=actor_for(user, "dev_active"))


@router.get("/deployments")
def list_deployments(
    project_id: int | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
    db: Store = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    filters: dict[str, Any] = scope(user)
    if project_id is not None:
        filters["project_id"] = project_id
    return db.find(DEPLOYMENTS, order_by="id", descending=True, limit=limit, **filters)


@router.get("/deployments/{deployment_id}")
def get_deployment(deployment_id: int, db: Store = Depends(get_db), user: User = Depends(get_current_user)) -> dict[str, Any]:
    return ensure_owned(user, db.get(DEPLOYMENTS, deployment_id), "Deployment")


@router.post("/scheduler/tick")
async def scheduler_tick(x_cron_secret: str | None = Header(None), db: Store = Depends(get_db)) -> dict[str, Any]:
    """Start every due scheduled run now.  For an external cron that keeps a
    sleeping host's schedules on time; requires ``X-Cron-Secret: $CRON_SECRET``."""
    if not settings.CRON_SECRET:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="The external scheduler trigger is off: set CRON_SECRET on the server.")
    if not hmac.compare_digest(x_cron_secret or "", settings.CRON_SECRET):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid cron secret.")
    return {"started": await scheduler.tick(db)}
