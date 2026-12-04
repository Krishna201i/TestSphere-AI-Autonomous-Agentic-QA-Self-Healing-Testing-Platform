"""
TestSphere-AI — System Info API Router.

Tells the dashboard what this backend is and how it is configured, so the UI
can show which server it is talking to and why a feature might be refused.
Never returns secrets.

Before sign-in the dashboard only needs the sign-in configuration, so that is
all an anonymous caller gets; the rest (commit, LLM model, scan scope, browser
path...) maps out the deployment and is shown to signed-in users only.
"""

import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException

from agents.llm.config import LLMConfig
from app.auth import get_current_user
from app.config import settings
from app.observability import git_commit
from security.scope import LOOPBACK_HOSTS

router = APIRouter(prefix="/system", tags=["System"])

API_VERSION = 3  # bump when the dashboard needs new endpoints


_browser_cache: dict[str, Any] = {"at": 0.0, "value": None}


def _browser_status() -> dict[str, Any]:
    """Chromium availability, cached for a minute (probing starts the Playwright driver)."""
    if time.monotonic() - _browser_cache["at"] > 60 or _browser_cache["value"] is None:
        from engine.browser import chromium_status

        _browser_cache.update(at=time.monotonic(), value=chromium_status())
    return _browser_cache["value"]


def _signed_in(authorization: str | None) -> bool:
    """Whether the caller may see deployment details (no 401: an anonymous or
    expired session still needs the sign-in configuration)."""
    try:
        get_current_user(authorization)
        return True
    except HTTPException:
        return False


def _auth_config() -> dict[str, Any]:
    # Public Firebase web config (not secret) so the dashboard can render sign-in
    return {
        "required": settings.AUTH_REQUIRED,
        "provider": "firebase" if settings.AUTH_REQUIRED else "local",
        "firebase": {
            "apiKey": settings.FIREBASE_WEB_API_KEY,
            "authDomain": settings.FIREBASE_AUTH_DOMAIN
            or (f"{settings.FIREBASE_PROJECT_ID}.firebaseapp.com" if settings.FIREBASE_PROJECT_ID else ""),
            "projectId": settings.FIREBASE_PROJECT_ID,
        } if settings.AUTH_REQUIRED else None,
    }


def _privacy_facts() -> dict[str, Any]:
    """What the privacy notice must disclose (shown before sign-in)."""
    provider = LLMConfig.from_env().provider
    return {
        "contact": settings.PRIVACY_CONTACT or None,
        # where page content goes for AI planning/healing: a third-party API, this machine, or nowhere
        "ai_processing": {"api": "cloud", "chain": "cloud", "local": "local"}.get(provider, "none"),
        "error_reporting": bool(settings.SENTRY_DSN),
    }


WORKER_STATS_SECONDS = 60.0  # the dashboard polls this page every minute; each look is database reads
_worker_stats: dict[str, Any] = {"at": None, "stats": None}


def _worker_llm_stats() -> dict[str, Any] | None:
    """The worker's model-call stats as its latest heartbeat stored them, or None when there is none
    (or no worker: inline runs are this process's own)."""
    if settings.PIPELINE_EXECUTION != "worker":
        return None
    now = time.monotonic()
    if _worker_stats["at"] is not None and now - _worker_stats["at"] < WORKER_STATS_SECONDS:
        return _worker_stats["stats"]
    from app.database.session import get_store
    from app.database.store import StoreUnavailableError
    from app.models import PIPELINE_RUNS

    try:
        # A few rows: the newest heartbeat may be a just-claimed run's, written before any beat
        rows = get_store().find(PIPELINE_RUNS, order_by="heartbeat_at", descending=True, limit=3)
    except StoreUnavailableError:
        return None
    stats = next((row["llm_stats"] for row in rows if row.get("llm_stats") is not None), None)
    _worker_stats.update(at=now, stats=stats)
    return stats


def _llm_facts(llm: LLMConfig) -> dict[str, Any]:
    """The model in use; for the fallback chain, each provider in order and how long it is benched.

    Call stats are per process: this API's (Studio drafts) and the worker's (pipeline runs),
    the latter only once a worker has sent a heartbeat."""
    from agents.llm import telemetry

    by_process = {"api": telemetry.stats(), "worker": _worker_llm_stats()}

    def stats(name: str) -> dict[str, Any]:
        return {process: s.get(name) for process, s in by_process.items() if s is not None}

    if llm.provider != "chain":
        return {"provider": llm.provider, "model": llm.model, "configured": llm.is_configured,
                "stats": stats(llm.provider)}
    from agents.llm.config import chain_links
    from agents.llm.providers.chain import benched_for

    links = chain_links()
    return {"provider": "chain", "model": " -> ".join(link.model for link in links) or None,
            "configured": bool(links),
            "chain": [{"name": link.name, "model": link.model, "benched_seconds": round(benched_for(link.name)),
                       "stats": stats(link.name)}
                      for link in links]}


@router.get("")
def system_info(authorization: str | None = Header(None)) -> dict[str, Any]:
    public = {"service": settings.APP_NAME, "api_version": API_VERSION, "auth": _auth_config(),
              "privacy": _privacy_facts()}
    if not _signed_in(authorization):
        return public
    llm = LLMConfig.from_env()
    extra = [h.strip() for h in settings.SECURITY_SCAN_ALLOWED_HOSTS.split(",") if h.strip()]
    return {
        **public,
        "environment": settings.APP_ENV,
        "commit": git_commit(),
        "database": settings.DATABASE_BACKEND,
        "llm": _llm_facts(llm),
        "scan_scope": sorted(LOOPBACK_HOSTS) + extra,
        "passive_any_host": settings.SECURITY_PASSIVE_ANY_HOST,
        "active_scan": settings.SECURITY_ACTIVE_SCAN,
        "memory_backend": settings.AGENT_MEMORY_BACKEND,
        "ingestion": {
            "git_hosts": [h.strip() for h in settings.INGEST_GIT_HOSTS.split(",") if h.strip()],
            "local_paths": settings.INGEST_ALLOW_LOCAL_PATHS,
        },
        "scheduler": {"enabled": settings.SCHEDULER_ENABLED, "external_tick": bool(settings.CRON_SECRET)},
        "browser": _browser_status(),
    }
