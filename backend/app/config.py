"""
TestSphere-AI — Member 3 Configuration Module.

Reads configuration settings from environment variables with safe defaults.
Does not hardcode any sensitive information.
"""

import json
import os
from pathlib import Path
from typing import Annotated

from dotenv import load_dotenv
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode

# Load .env into the process environment first: several defaults below are
# derived from other variables via os.getenv (e.g. DATABASE_BACKEND from
# FIREBASE_CREDENTIALS), which pydantic-settings' own .env loading does not
# cover.  Real environment variables still take precedence.
load_dotenv()


def _default_database_backend() -> str:
    explicit = os.getenv("DATABASE_BACKEND")
    if explicit:
        return explicit.strip().lower()
    if os.getenv("FIREBASE_CREDENTIALS") or os.getenv("GOOGLE_APPLICATION_CREDENTIALS") or os.getenv("FIRESTORE_EMULATOR_HOST"):
        return "firestore"
    return "local"


# Set by common hosting platforms; their servers are public, so local-path
# ingestion (reading the server's own disk) must be opted into explicitly there.
_CLOUD_MARKERS = ("RENDER", "DYNO", "RAILWAY_ENVIRONMENT", "FLY_APP_NAME", "K_SERVICE", "VERCEL")


def _hosted() -> bool:
    """A public deployment: a hosting platform, or any APP_ENV but development."""
    return os.getenv("APP_ENV", "development") != "development" or any(os.getenv(m) for m in _CLOUD_MARKERS)


def _split_origins(raw: str) -> list[str]:
    """Comma-separated origins, or a JSON list (the format older versions required)."""
    raw = raw.strip()
    items = json.loads(raw) if raw.startswith("[") else raw.split(",")
    return [str(origin).strip().rstrip("/") for origin in items if str(origin).strip()]


def _default_cors_origins() -> list[str]:
    """The Vite dev servers locally; none when hosted, where the dashboard is
    served from the API's own origin.  CORS_ORIGINS (comma-separated) overrides."""
    if _hosted():
        return []
    return [f"http://{host}:{port}" for host in ("localhost", "127.0.0.1") for port in (3000, 5173)]


def _default_allow_local_paths() -> bool:
    explicit = os.getenv("INGEST_ALLOW_LOCAL_PATHS")
    if explicit is not None:
        return explicit.lower() in ("true", "1")
    on_cloud = any(os.getenv(marker) for marker in _CLOUD_MARKERS)
    return os.getenv("APP_ENV", "development") == "development" and not on_cloud


def _default_allow_private_targets() -> bool:
    explicit = os.getenv("ALLOW_PRIVATE_TARGETS")
    if explicit is not None:
        return explicit.lower() in ("true", "1")
    on_cloud = any(os.getenv(marker) for marker in _CLOUD_MARKERS)
    return os.getenv("APP_ENV", "development") == "development" and not on_cloud


def _default_auth_required() -> bool:
    """Sign-in is required once Firebase is configured, unless explicitly turned off."""
    explicit = os.getenv("AUTH_REQUIRED")
    if explicit is not None:
        return explicit.lower() in ("true", "1")
    return bool(os.getenv("FIREBASE_CREDENTIALS") or os.getenv("GOOGLE_APPLICATION_CREDENTIALS"))


def _default_firebase_project_id() -> str:
    """FIREBASE_PROJECT_ID, else the project_id inside the service-account JSON.

    The JSON is found the way the database finds it (quoted values, a Render
    Secret File given by name), so sign-in and Firestore agree on the project.
    """
    explicit = os.getenv("FIREBASE_PROJECT_ID")
    if explicit:
        return explicit
    raw = (os.getenv("FIREBASE_CREDENTIALS") or "").strip()
    try:
        source = service_account_info(raw, SECRET_FILES_DIR) if raw else None
        if isinstance(source, str):
            with open(source, encoding="utf-8") as fh:
                source = json.load(fh)
        return str(source.get("project_id") or "") if isinstance(source, dict) else ""
    except (OSError, ValueError):
        return ""


# Where Render mounts Secret Files (a Docker service only has them here)
SECRET_FILES_DIR = Path("/etc/secrets")


def service_account_info(credentials: str, secret_dir: Path) -> dict | str | None:
    """FIREBASE_CREDENTIALS as the parsed key JSON or the path of the key
    file; None when it names a file that exists neither as given nor in
    *secret_dir*.  Tolerates the value being wrapped in quotes.  Raises
    ``ValueError`` for malformed JSON."""
    info = credentials.strip()
    if len(info) >= 2 and info[0] == info[-1] and info[0] in "'\"":
        info = info[1:-1].strip()
    if info.startswith("{"):
        return json.loads(info)
    if Path(info).is_file():
        return info
    secret = secret_dir / Path(info).name
    return str(secret) if secret.is_file() else None


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # Application settings
    APP_NAME: str = "TestSphere-AI Backend"
    APP_ENV: str = Field(default_factory=lambda: os.getenv("APP_ENV", "development"))
    # The interactive API docs and the OpenAPI map of every endpoint: in
    # development only by default (in production they hand out the attack surface)
    API_DOCS: bool = Field(default_factory=lambda: os.getenv(
        "API_DOCS", str(os.getenv("APP_ENV", "development") == "development")).lower() in ("true", "1"))
    API_V1_PREFIX: str = "/api/v1"
    DEBUG: bool = Field(default_factory=lambda: os.getenv("DEBUG", "false").lower() in ("true", "1"))

    # Server settings
    HOST: str = Field(default_factory=lambda: os.getenv("BACKEND_HOST", "127.0.0.1"))
    PORT: int = Field(default_factory=lambda: int(os.getenv("BACKEND_PORT", "8000")))

    # Other origins allowed to call the API from a browser (e.g. a dashboard on
    # Vercel). Auth is a bearer token, never a cookie, so credentials stay off.
    CORS_ORIGINS: Annotated[list[str], NoDecode] = Field(default_factory=_default_cors_origins)

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value):
        return _split_origins(value) if isinstance(value, str) else value

    # Database settings (SQLite default for local development)
    # Storage: "firestore" (production), "local" (JSON file, offline dev) or
    # "memory" (tests).  Defaults to firestore when Firebase credentials or the
    # emulator are configured, otherwise local.
    DATABASE_BACKEND: str = Field(default_factory=lambda: _default_database_backend())
    LOCAL_DB_PATH: str = Field(default_factory=lambda: os.getenv("LOCAL_DB_PATH", "./data/local_db.json"))
    # Service-account JSON (the whole key file contents) or a path to it
    FIREBASE_CREDENTIALS: str = Field(default_factory=lambda: os.getenv("FIREBASE_CREDENTIALS", ""))
    FIREBASE_PROJECT_ID: str = Field(default_factory=lambda: _default_firebase_project_id())

    # Sign-in (Firebase Authentication).  When required, every API call needs
    # a Firebase ID token and users only see their own data; when off, the
    # API runs as a single local user (development).
    AUTH_REQUIRED: bool = Field(default_factory=lambda: _default_auth_required())
    # Public web-app config handed to the dashboard so it can show the login
    # page (Firebase console → Project settings → General → Your apps).
    FIREBASE_WEB_API_KEY: str = Field(default_factory=lambda: os.getenv("FIREBASE_WEB_API_KEY", ""))
    FIREBASE_AUTH_DOMAIN: str = Field(default_factory=lambda: os.getenv("FIREBASE_AUTH_DOMAIN", ""))

    # Automated pipeline: scheduled re-runs are checked every
    # SCHEDULER_INTERVAL_SECONDS while the server is awake.  CRON_SECRET lets an
    # external cron wake a sleeping host and trigger due runs (POST /api/scheduler/tick).
    SCHEDULER_ENABLED: bool = Field(
        default_factory=lambda: os.getenv("SCHEDULER_ENABLED", "true").lower() in ("true", "1")
    )
    SCHEDULER_INTERVAL_SECONDS: int = Field(default_factory=lambda: int(os.getenv("SCHEDULER_INTERVAL_SECONDS", "60")))

    # Where pipeline runs execute: "inline" in the API process (one service,
    # fits a free host), or "worker": the API only queues them and
    # `python -m app.worker` (a separate service) claims and runs them,
    # and runs the scheduler.  Queued runs then survive API restarts.
    PIPELINE_EXECUTION: str = Field(
        default_factory=lambda: os.getenv("PIPELINE_EXECUTION", "inline").strip().lower())
    CRON_SECRET: str = Field(default_factory=lambda: os.getenv("CRON_SECRET", ""))

    # Security scanning: comma-separated extra hosts the passive scanner may
    # contact (loopback is always allowed). Only list hosts you own.
    SECURITY_SCAN_ALLOWED_HOSTS: str = Field(
        default_factory=lambda: os.getenv("SECURITY_SCAN_ALLOWED_HOSTS", "")
    )
    # Passive scans (one GET per page, as a browser visit) may target any public
    # website; private and internal addresses stay blocked on a hosted server.
    # Active scans and the /.git and /.env probes still need the list above.
    SECURITY_PASSIVE_ANY_HOST: bool = Field(
        default_factory=lambda: os.getenv("SECURITY_PASSIVE_ANY_HOST", "true").lower() in ("true", "1"))
    # Active (DAST) scanning sends crafted inputs, so it is off unless turned on
    # here, and even then only ever touches SECURITY_SCAN_ALLOWED_HOSTS.
    SECURITY_ACTIVE_SCAN: bool = Field(
        default_factory=lambda: os.getenv("SECURITY_ACTIVE_SCAN", "false").lower() in ("true", "1"))
    # With sign-in on, active scans need proof of site ownership (Security →
    # Sites for active testing): any account may attack the sites it verified.
    # A comma-separated list of Firebase uids here narrows that to those
    # accounts; empty is accepted only while proof is required (hosted).
    SECURITY_ACTIVE_SCAN_USERS: str = Field(
        default_factory=lambda: os.getenv("SECURITY_ACTIVE_SCAN_USERS", ""))
    # Besides the app URL, how many of the pages the pipeline reached (linked
    # pages and code routes on the same site) its security stage scans too
    SECURITY_MAX_PAGES: int = Field(default_factory=lambda: max(0, int(os.getenv("SECURITY_MAX_PAGES", "5"))))
    # Active scans need proof the account owns the host (a token at
    # /.well-known/testsphere-verify.txt): "auto" (a hosted server with
    # sign-in), "on" or "off"
    REQUIRE_DOMAIN_VERIFICATION: str = Field(
        default_factory=lambda: os.getenv("REQUIRE_DOMAIN_VERIFICATION", "auto").strip().lower())
    SECURITY_ACTIVE_MAX_REQUESTS: int = Field(
        default_factory=lambda: max(1, int(os.getenv("SECURITY_ACTIVE_MAX_REQUESTS", "300"))))
    # AI triage of scan findings (prioritize, explain, draft fixes). Like the
    # planner: "auto" uses it when a real model is configured, else "on"/"off".
    # It only reasons over findings the scanners already produced in scope; it
    # never contacts the target itself.
    SECURITY_AI: str = Field(default_factory=lambda: os.getenv("SECURITY_AI", "auto").lower())
    # Tokens every LLM call of one pipeline run may use together (AI planner,
    # explorer, failure analysis, healing, security triage); once used up the
    # run continues on the rule-based path.  0 = no limit (usage still recorded).
    LLM_MAX_TOKENS_PER_RUN: int = Field(
        default_factory=lambda: max(0, int(os.getenv("LLM_MAX_TOKENS_PER_RUN", "300000"))))
    SECURITY_AI_TIMEOUT: float = Field(
        default_factory=lambda: float(os.getenv("SECURITY_AI_TIMEOUT", "60")))

    # Agent healing memory: "database" persists it (survives restarts),
    # "memory" keeps it in-process only (tests).
    AGENT_MEMORY_BACKEND: str = Field(
        default_factory=lambda: os.getenv("AGENT_MEMORY_BACKEND", "database")
    )
    # Healing records replayed at start-up (each is a database read)
    AGENT_MEMORY_MAX_RECORDS: int = Field(
        default_factory=lambda: max(1, int(os.getenv("AGENT_MEMORY_MAX_RECORDS", "2000")))
    )

    # Codebase ingestion: where clones go, which Git hosts may be cloned, and
    # whether local folder paths are accepted (development only by default).
    INGEST_WORKSPACE: str = Field(default_factory=lambda: os.getenv("INGEST_WORKSPACE", "./data/repos"))
    INGEST_GIT_HOSTS: str = Field(
        default_factory=lambda: os.getenv("INGEST_GIT_HOSTS", "github.com,gitlab.com,bitbucket.org")
    )
    INGEST_ALLOW_LOCAL_PATHS: bool = Field(default_factory=lambda: _default_allow_local_paths())
    # Visual regression: compare each passing test's final screen with its baseline;
    # more than VISUAL_DIFF_THRESHOLD (share of pixels) changed = a visual change
    VISUAL_REGRESSION: bool = Field(default_factory=lambda: os.getenv("VISUAL_REGRESSION", "true").lower() in ("true", "1"))
    VISUAL_DIFF_THRESHOLD: float = Field(default_factory=lambda: float(os.getenv("VISUAL_DIFF_THRESHOLD", "0.02")))
    # LLM Test Planner in the pipeline: "auto" (when LLM_PROVIDER is a real model), "on" or "off"
    # Other pages a pipeline tests: linked pages and codebase routes, and how
    # many of them are analyzed for content checks (the rest only must render)
    PIPELINE_LINK_PAGES: int = Field(default_factory=lambda: max(0, int(os.getenv("PIPELINE_LINK_PAGES", "20"))))
    PIPELINE_ROUTE_PAGES: int = Field(default_factory=lambda: max(0, int(os.getenv("PIPELINE_ROUTE_PAGES", "5"))))
    PIPELINE_DEEP_PAGES: int = Field(default_factory=lambda: max(0, int(os.getenv("PIPELINE_DEEP_PAGES", "15"))))
    # The coverage suite (app/pipeline/coverage.py): a test per heading, field,
    # button, link and image of every analyzed page.  "off" plans only the core suite.
    PIPELINE_COVERAGE: bool = Field(default_factory=lambda: os.getenv("PIPELINE_COVERAGE", "on").lower() not in ("off", "false", "0"))
    # At most this many generated tests per run (the coverage suite is cut first)
    PIPELINE_MAX_TESTS: int = Field(default_factory=lambda: max(1, int(os.getenv("PIPELINE_MAX_TESTS", "400"))))
    # Reuse one running browser for a whole run (each test still gets its own
    # isolated context): far less time starting Chromium for every test
    PIPELINE_SHARED_BROWSER: bool = Field(default_factory=lambda: os.getenv(
        "PIPELINE_SHARED_BROWSER", "on").lower() not in ("off", "false", "0"))
    # Tests of one run executed at once (each takes a browser slot: ENGINE_MAX_BROWSERS)
    PIPELINE_TEST_CONCURRENCY: int = Field(default_factory=lambda: max(1, int(os.getenv(
        "PIPELINE_TEST_CONCURRENCY", os.getenv("ENGINE_MAX_BROWSERS", "2")))))
    PIPELINE_AI_PLANNER: str = Field(default_factory=lambda: os.getenv("PIPELINE_AI_PLANNER", "auto").lower())
    # Export the trusted generated tests as Playwright files for the project's repository
    PIPELINE_EXPORT_SUITE: bool = Field(default_factory=lambda: os.getenv("PIPELINE_EXPORT_SUITE", "true").lower() in ("true", "1"))
    PIPELINE_AI_PLANNER_TIMEOUT: float = Field(default_factory=lambda: float(os.getenv("PIPELINE_AI_PLANNER_TIMEOUT", "120")))
    # An AI agent reaches the written goal in a browser once and records it as a test (auto: with a real model)
    PIPELINE_AI_EXPLORER: str = Field(default_factory=lambda: os.getenv("PIPELINE_AI_EXPLORER", "auto").lower())
    PIPELINE_AI_EXPLORER_TIMEOUT: float = Field(default_factory=lambda: float(os.getenv("PIPELINE_AI_EXPLORER_TIMEOUT", "240")))
    # Acceptance check: a generated test that passed runs once more on a
    # deliberately broken copy of its page; at most this many per run (each is
    # one more browser run, and a test is checked once per version of its steps)
    ACCEPTANCE_MAX_PER_RUN: int = Field(default_factory=lambda: max(0, int(os.getenv("ACCEPTANCE_MAX_PER_RUN", "5"))))
    # Page analysis renders the page in the engine's browser and plans tests
    # only on controls a visitor can see (not those in a closed dialog, tab or
    # menu); off, it plans from the raw HTML (client-rendered pages always render)
    ANALYZE_VISIBILITY: bool = Field(default_factory=lambda: os.getenv("ANALYZE_VISIBILITY", "true").lower() in ("true", "1"))
    # Check pinned dependency versions against OSV.dev (sends package names and versions, never code)
    DEPENDENCY_SCAN: bool = Field(default_factory=lambda: os.getenv("DEPENDENCY_SCAN", "true").lower() in ("true", "1"))

    # The repository's own unit tests (pipeline stage "unit"): "auto" reads its CI
    # results (GitHub checks) and falls back to the sandbox; "ci", "sandbox" or "off"
    UNIT_TESTS: str = Field(default_factory=lambda: os.getenv("UNIT_TESTS", "auto").lower())
    # How long a run waits for the repository's CI checks to finish (seconds; the worker runs
    # one run at a time, so a long wait holds up the next run)
    UNIT_TESTS_CI_WAIT: int = Field(default_factory=lambda: max(0, int(os.getenv("UNIT_TESTS_CI_WAIT", "300"))))
    # AI fixes for the repository's failing tests, kept only when the sandbox shows every
    # test passing with them: "auto" = on with a real (non-mock) model, "on" or "off"
    AI_TEST_FIX: str = Field(default_factory=lambda: os.getenv("AI_TEST_FIX", "auto").lower())
    AI_FIX_TIMEOUT: float = Field(default_factory=lambda: float(os.getenv("AI_FIX_TIMEOUT", "120")))
    # The sandbox runs untrusted repository code in throwaway Docker containers:
    # off unless enabled, and it refuses to run when its network can reach the
    # cloud metadata service (deploy/aws-ec2/sandbox-firewall.sh blocks it)
    SANDBOX_ENABLED: bool = Field(default_factory=lambda: os.getenv("SANDBOX_ENABLED", "false").lower() in ("true", "1"))
    SANDBOX_NETWORK: str = Field(default_factory=lambda: os.getenv("SANDBOX_NETWORK", "testsphere-sandbox"))
    SANDBOX_MEMORY: str = Field(default_factory=lambda: os.getenv("SANDBOX_MEMORY", "768m"))
    SANDBOX_CPUS: str = Field(default_factory=lambda: os.getenv("SANDBOX_CPUS", "1"))
    # Seconds for installing dependencies, and again for running the tests
    SANDBOX_TIMEOUT: int = Field(default_factory=lambda: max(30, int(os.getenv("SANDBOX_TIMEOUT", "600"))))
    # The sandbox gate (python -m app.sandbox_gate): the only process with the
    # Docker socket.  Set, the worker sends it each docker command instead of
    # holding the socket itself, and it runs only the commands the sandbox makes.
    SANDBOX_GATE_URL: str = Field(default_factory=lambda: os.getenv("SANDBOX_GATE_URL", "").rstrip("/"))
    # The largest repository (as a tar stream) the gate accepts
    SANDBOX_MAX_UPLOAD: int = Field(default_factory=lambda: int(os.getenv("SANDBOX_MAX_UPLOAD", str(1 << 30))))

    # Whether tests and page analysis may target private/internal addresses
    # (localhost, 10.x, 169.254.x ...). Off on hosted servers (SSRF), on in local development.
    ALLOW_PRIVATE_TARGETS: bool = Field(default_factory=lambda: _default_allow_private_targets())

    # Test artifacts (screenshots, DOM snapshots, Playwright traces) kept per
    # execution: "local" (ARTIFACTS_DIR on this server), "gcs" (a Cloud
    # Storage bucket, e.g. the Firebase project's <project>.appspot.com) or
    # "s3" (an S3 bucket, AWS credentials from the instance role), which
    # survive redeploys and are shared with a separate worker.  Kept for
    # ARTIFACT_RETENTION_DAYS (0 = until the execution or account is deleted).
    ARTIFACT_STORE: str = Field(default_factory=lambda: os.getenv("ARTIFACT_STORE", "local").strip().lower())
    ARTIFACT_BUCKET: str = Field(default_factory=lambda: os.getenv("ARTIFACT_BUCKET", ""))
    ARTIFACTS_DIR: str = Field(default_factory=lambda: os.getenv("ARTIFACTS_DIR", "./data/artifacts"))
    ARTIFACT_TRACES: bool = Field(
        default_factory=lambda: os.getenv("ARTIFACT_TRACES", "true").lower() in ("true", "1"))
    ARTIFACT_RETENTION_DAYS: int = Field(default_factory=lambda: int(os.getenv("ARTIFACT_RETENTION_DAYS", "30")))

    # Verified deploy (loop stage 6): deploy hooks may only go to these hosts
    # (Render, Vercel, Netlify and GitHub workflow dispatches are always allowed), and a deployment must be
    # healthy DEPLOY_HEALTHY_CHECKS times in a row within DEPLOY_TIMEOUT_SECONDS.
    # Without a visible change on the health URL, the new version is assumed
    # live after DEPLOY_SETTLE_SECONDS.
    DEPLOY_HOOK_HOSTS: str = Field(default_factory=lambda: os.getenv("DEPLOY_HOOK_HOSTS", ""))
    DEPLOY_TIMEOUT_SECONDS: int = Field(default_factory=lambda: int(os.getenv("DEPLOY_TIMEOUT_SECONDS", "600")))
    DEPLOY_SETTLE_SECONDS: int = Field(default_factory=lambda: int(os.getenv("DEPLOY_SETTLE_SECONDS", "90")))
    DEPLOY_POLL_SECONDS: int = Field(default_factory=lambda: int(os.getenv("DEPLOY_POLL_SECONDS", "10")))
    DEPLOY_HEALTHY_CHECKS: int = Field(default_factory=lambda: int(os.getenv("DEPLOY_HEALTHY_CHECKS", "3")))
    # An active deployment that has not saved progress for this long belongs
    # to a process that died (e.g. a worker killed mid-deploy) and is ended
    DEPLOY_STALE_SECONDS: int = Field(default_factory=lambda: int(os.getenv("DEPLOY_STALE_SECONDS", "1200")))

    # Fernet key that encrypts stored integration tokens (GitHub).  Required
    # on hosted servers; local development generates data/.token_key.
    TOKEN_ENCRYPTION_KEY: str = Field(default_factory=lambda: os.getenv("TOKEN_ENCRYPTION_KEY", ""))

    # The dashboard's public address, for links in notifications (Slack).
    # On Render it defaults to the service's own URL.
    DASHBOARD_URL: str = Field(default_factory=lambda: os.getenv("DASHBOARD_URL", ""))

    # Shown on the dashboard's privacy notice: who users contact about their
    # data (e-mail or URL of the operator / grievance officer).
    PRIVACY_CONTACT: str = Field(default_factory=lambda: os.getenv("PRIVACY_CONTACT", ""))

    # Logging & error reporting (see app/observability.py)
    LOG_LEVEL: str = Field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO"))
    SENTRY_DSN: str = Field(default_factory=lambda: os.getenv("SENTRY_DSN", ""))

    # Abuse limits: expensive actions (browser runs, scans, clones, LLM calls)
    # each signed-in user may start per minute; 0 disables the limit.
    RATE_LIMIT_RUNS_PER_MINUTE: int = Field(default_factory=lambda: int(os.getenv("RATE_LIMIT_RUNS_PER_MINUTE", "10")))
    # "memory": counted per process (one instance); "database": shared by every
    # instance (one read and one write per run start)
    RATE_LIMIT_BACKEND: str = Field(default_factory=lambda: os.getenv("RATE_LIMIT_BACKEND", "memory").strip().lower())
    # Every /api request, per client address (signed in or not): a sustained
    # rate and the burst a page load needs; 0 disables.  Unauthenticated
    # endpoints that read the database for anyone (shared reports, webhooks,
    # sign-in) get the tighter per-minute budget.
    RATE_LIMIT_API_PER_SECOND: float = Field(default_factory=lambda: float(os.getenv("RATE_LIMIT_API_PER_SECOND", "20")))
    RATE_LIMIT_API_BURST: int = Field(default_factory=lambda: int(os.getenv("RATE_LIMIT_API_BURST", "60")))
    RATE_LIMIT_PUBLIC_PER_MINUTE: int = Field(default_factory=lambda: int(os.getenv("RATE_LIMIT_PUBLIC_PER_MINUTE", "120")))
    # Proxies in front of the API that append to X-Forwarded-For (production:
    # Caddy and the dashboard's nginx = 2).  The client is that many entries
    # from the right; entries further left are whatever the client sent.
    TRUSTED_PROXY_HOPS: int = Field(default_factory=lambda: int(os.getenv("TRUSTED_PROXY_HOPS", "0")))

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


settings = Settings()


def git_hosts() -> frozenset[str]:
    """Git hosts repositories may be fetched from (INGEST_GIT_HOSTS)."""
    return frozenset(h.strip().lower() for h in settings.INGEST_GIT_HOSTS.split(",") if h.strip())


def pipeline_problem() -> str | None:
    if settings.PIPELINE_EXECUTION not in ("inline", "worker"):
        return f"PIPELINE_EXECUTION must be 'inline' or 'worker', not {settings.PIPELINE_EXECUTION!r}."
    if settings.PIPELINE_EXECUTION == "worker" and settings.DATABASE_BACKEND != "firestore":
        return (f"PIPELINE_EXECUTION=worker needs a database the API and the worker share (Firestore), "
                f"but DATABASE_BACKEND is {settings.DATABASE_BACKEND!r}: queued runs would never be seen.")
    return None


def startup_safety_problem() -> str | None:
    """Why this server must not start as configured, or None.

    Sign-in defaults to off when no Firebase credentials are set.  On a public
    server that would silently put every visitor in one shared account with
    all its data, so it has to be chosen explicitly (AUTH_REQUIRED=false).
    """
    if _hosted() and not settings.AUTH_REQUIRED and os.getenv("AUTH_REQUIRED") is None:
        return ("Sign-in is off on a public server because no Firebase credentials are set: every visitor "
                "would share one account and all of its data. Set FIREBASE_CREDENTIALS (sign-in then turns "
                "on), or set AUTH_REQUIRED=false to run without sign-in on purpose.")
    return pipeline_problem()
