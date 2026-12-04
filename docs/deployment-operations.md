# TestSphere-AI Deployment, Operations & Configuration Guide

## 1. System Requirements & Environment

TestSphere-AI runs on a developer machine or as a container. Containers come as two images, the backend and the frontend (section 3). Production runs them on one AWS EC2 instance with Docker Compose (Caddy, frontend, backend, worker; see [`deploy/aws-ec2`](../deploy/aws-ec2/README.md)); the same images run on any container host.

### Minimum Requirements:
- **Operating System**: Linux (Ubuntu 22.04+ recommended), macOS, or Windows 10/11
- **Python**: 3.11 or 3.12 (`backend/pyproject.toml` requires >= 3.11)
- **Memory**: 4 GB RAM minimum (8 GB recommended when running headed Playwright browsers)
- **Disk Space**: 2 GB free disk space for browser binaries and test artifact storage

---

## 2. Environment Configuration Reference

All settings can be configured via environment variables or a `.env` file at repository root.

### 2.1 Backend & Database Settings
| Variable | Default Value | Description |
| :--- | :--- | :--- |
| `DATABASE_BACKEND` | `postgres` if `DATABASE_URL` set, else `local` | `postgres` (production: Supabase), `local` (JSON file), `memory` (tests) |
| `DATABASE_URL` | `""` | PostgreSQL connection string. On Supabase: Connect → **Session pooler** (`postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres`); the direct `db.<ref>.supabase.co` address is IPv6-only. On EC2 the value comes from SSM (`/testsphere/*`) |
| `DB_POOL_MAX` | `5` | Database connections each process (API, worker) keeps open at most |
| `SUPABASE_URL` | `""` | `https://<project-ref>.supabase.co`: sign-in, and artifact storage with the secret key |
| `SUPABASE_PUBLISHABLE_KEY` | `""` | Public key (`sb_publishable_…` or the legacy anon key) the dashboard signs in with (Project settings → API keys). Not a secret |
| `SUPABASE_SECRET_KEY` | `""` | **Secret**, server only (`sb_secret_…` or the legacy service_role key): artifact storage, and deleting a user's sign-in when they delete their account |
| `LOCAL_DB_PATH` | `./data/local_db.json` | Database file for `DATABASE_BACKEND=local` |
| `API_HOST` | `0.0.0.0` | Host binding interface for FastAPI |
| `API_PORT` | `8000` | Port for FastAPI server |
| `DEBUG` | `False` | Enable detailed stack traces and auto-reloading |
| `CORS_ORIGINS` | Vite dev servers (`localhost`/`127.0.0.1` on 3000 and 5173) locally; none when hosted | Comma-separated origins of a dashboard hosted elsewhere (e.g. `https://dashboard.example.com`). Not needed when the dashboard is on the API's origin (the frontend container's proxy, or the API serving a local build) |

### 2.1a Sign-in & Automated Pipeline
| Variable | Default Value | Description |
| :--- | :--- | :--- |
| `AUTH_REQUIRED` | `true` if `SUPABASE_URL` set, else `false` | Require Supabase sign-in for every API call; each user sees only their own data. `false` = single local user. On a hosted server (`APP_ENV` other than `development`, or a known hosting platform) the backend **refuses to start** if sign-in is off only because Supabase is not configured; set `AUTH_REQUIRED=false` to run open on purpose |
| `SCHEDULER_ENABLED` | `true` | Run scheduled pipeline re-runs while the server is awake |
| `SCHEDULER_INTERVAL_SECONDS` | `60` | How often the scheduler checks for due projects |
| `CRON_SECRET` | `""` | Enables `POST /api/pipelines/scheduler/tick` (header `X-Cron-Secret`) so an external cron can wake a sleeping host and start due runs |

Supabase setup for sign-in (Authentication): under *Sign In / Providers* enable **Email** and, if wanted, **Google**
and **GitHub** (each needs an OAuth app whose callback URL is `https://<project-ref>.supabase.co/auth/v1/callback`);
under *URL Configuration* set the **Site URL** to the dashboard's address and add `https://<dashboard-domain>/**` to the
Redirect URLs. The backend checks each access token's signature against the project's public keys
(`SUPABASE_URL/auth/v1/.well-known/jwks.json`), its audience and issuer, so it needs no JWT secret.

**Dashboard hosted apart from the API.** In Docker the frontend container serves the dashboard and proxies `/api` on the
same origin; run from source, the API serves `frontend/dist` itself once it is built. Neither needs extra settings.
To host the dashboard elsewhere instead, build it with `VITE_API_URL` set to the backend's URL (e.g.
`https://api.example.com`), and set `CORS_ORIGINS` on the backend to the dashboard's origin. Without `VITE_API_URL` the dashboard
calls its own host, which answers with the app's HTML page; the dashboard then says so instead of failing to parse
it. For a local build, `VITE_API_URL` is read from the `.env` at the repository root. Google and GitHub sign-in are
full-page redirects (PKCE): the browser goes to the provider and comes back to the dashboard, which exchanges the
returned code for a session; no pop-ups and no third-party cookies are involved.
GitHub push webhooks are per project: the Automation page shows each project's payload URL and secret.

### 2.2 AI Agent Settings
| Variable | Default Value | Description |
| :--- | :--- | :--- |
| `LLM_PROVIDER` | `mock` | `mock` (offline, deterministic) or `api` (any OpenAI-compatible chat API), or `local` (an OpenAI-compatible server on this machine such as Ollama; no key needed, `LLM_BASE_URL` defaults to `http://localhost:11434/v1`). With `mock`, test generation and healing use only the built-in rules: the AI planner, AI healer and failure analyzer stay off |
| `LLM_API_KEY` | `""` | API key for the configured endpoint (required if `LLM_PROVIDER=api`) |
| `LLM_CHAIN` | `gemini,nvidia-nemotron,nvidia-kimi,groq` (largest context window first) | With `LLM_PROVIDER=chain`: providers asked in order. Each request goes to the first that answers; one that fails is left out process-wide for a while, so the remaining work of a run continues on the next: rate limit → its `Retry-After` (60 s without one), used-up quota → 1 h, bad key, or a model the provider no longer serves (HTTP 404/410) → 1 h (logged as a warning), 5xx/timeout/network → 30 s. Other errors (a bad answer) move just that request on. Providers without a key are skipped; `GET /api/system` lists the chain and how long each provider is left out. Check every provider with `cd backend && python -m agents.llm.check` |
| `NVIDIA_API_KEY` (or `NVIDIA_KIMI_API_KEY`, `NVIDIA_NEMOTRON_API_KEY`, `NVIDIA_GEMMA_API_KEY`) | — | build.nvidia.com key(s) for `nvidia-kimi` (`NVIDIA_KIMI_MODEL`, default `moonshotai/kimi-k3.1-pro`), `nvidia-gemma` (`NVIDIA_GEMMA_MODEL`; its default `google/gemma-4-31b-it` was retired on 2026-11-24) and `nvidia-nemotron` (`NVIDIA_NEMOTRON_MODEL`, default `nvidia/nemotron-3-ultra-550b-a55b`; `NVIDIA_NEMOTRON_THINKING=true` turns its reasoning on, off by default as it is slower and spends tokens) |
| `GROQ_API_KEY`, `GEMINI_API_KEY` | — | Keys for `groq` (`GROQ_MODEL`, default `openai/gpt-oss-120b`) and `gemini` (`GEMINI_MODEL`, default `gemini-3.8-flash`) |
| `LLM_BASE_URL` | OpenAI | Base URL of the OpenAI-compatible endpoint (OpenAI, Anthropic, Gemini, Groq, OpenRouter) |
| `LLM_MODEL` | `mock-model` | Model identifier sent to the endpoint |
| `LLM_TEMPERATURE` | `0.2` | Sampling temperature for test synthesis and healing decisions |
| `LLM_MAX_TOKENS` | `4096` | Max output tokens per request |
| `LLM_MAX_TOKENS_PER_RUN` | `300000` | Tokens all LLM calls of one pipeline run may use together (planner, explorer, failure analysis, healing, triage). Once used up, the run continues on the rule-based path. Each run records `llm_usage` (calls and tokens). `0` = no limit |
| `LLM_TIMEOUT` | `60` | Request timeout in seconds |
| `LLM_MAX_RETRIES` | `2` | Retries for transient errors (timeouts, 429, 5xx, network) |
| `AGENT_MEMORY_BACKEND` | `database` | `database` persists healing memory in the configured store (survives restarts); `memory` keeps it in-process |
| `AGENT_MEMORY_MAX_RECORDS` | `2000` | Newest healing records loaded at start-up; more remembers older heals but costs that many database reads per restart |
| `INGEST_WORKSPACE` | `./data/repos` | Where ingested repositories are cloned |
| `INGEST_GIT_HOSTS` | `github.com,gitlab.com,bitbucket.org` | Hosts public repositories may be cloned from (https only) |
| `INGEST_MAX_FILES` / `INGEST_MAX_FILE_BYTES` / `INGEST_CLONE_TIMEOUT` / `INGEST_MAX_REPO_MB` | `20000` / `1000000` / `120` / `500` | Safety caps per repository: files analyzed, bytes read per file, seconds a clone may take, size of the checkout (a larger one is deleted and refused). A checkout is deleted once it has been analyzed |
| `INGEST_ALLOW_LOCAL_PATHS` | `true` locally in development; `false` on Render/Heroku/Railway/Fly/Cloud Run unless set | Accept local folder paths for ingestion (reads the server's disk); never enable on a public server |
| `UNIT_TESTS` | `auto` | The repository's own unit tests in each run (stage *Repository tests*): `auto` reads its CI results (GitHub check runs on the run's commit) and falls back to the sandbox; `ci`, `sandbox` or `off`. Failing tests fail the run; CI still running does not |
| `UNIT_TESTS_CI_WAIT` | `300` | Seconds a run waits for the repository's CI checks to finish; still running after that is reported as such, not as a failure. The worker runs one run at a time, so a longer wait holds up the next one |
| `SANDBOX_ENABLED` | `false` (`true` for the EC2 worker) | Run a repository's tests in throwaway Docker containers when its CI has no results. Needs the Docker socket (only the worker has it on EC2). Dependencies install on the `SANDBOX_NETWORK` network; the tests run with no network; containers are capped, run as nobody with every capability dropped and a read-only root filesystem, and get no secrets. Refuses to run while that network can reach the cloud metadata service ([`sandbox-firewall.sh`](../deploy/aws-ec2/sandbox-firewall.sh)) |
| `AI_TEST_FIX` / `AI_FIX_TIMEOUT` | `auto` / `120` | When the repository's tests fail in the sandbox (or fail in CI and the failure reproduces there), the AI model proposes a change to the source, never to a test file. It is applied to a copy and the tests run again in the sandbox: only a change after which every test passes, with no fewer passing, is kept, as a fix the run page shows for review and approval as a pull request. Two attempts at most; a commit already tried is not sent to the model again. `auto` = on with a real (non-mock) model; seconds per model call |
| `SANDBOX_NETWORK` / `SANDBOX_MEMORY` / `SANDBOX_CPUS` / `SANDBOX_TIMEOUT` | `testsphere-sandbox` / `768m` / `1` / `600` | The sandbox's Docker network (bridge `ts-sandbox0`, created when missing), per-container memory and CPU caps, and seconds allowed for installing and again for testing |
| `SECURITY_SCAN_ALLOWED_HOSTS` | `""` | Extra hosts the scanner may contact (loopback always allowed); the active scanner is held to the same list |
| `SECURITY_ACTIVE_SCAN` | `false` | Allow active (DAST) scanning — reflected XSS, SQL injection and open-redirect probes that send crafted inputs. Off by default; turn it on only where you are authorized to attack the targets in `SECURITY_SCAN_ALLOWED_HOSTS`. A scan or project still has to ask for it |
| `SECURITY_ACTIVE_SCAN_USERS` | *(empty)* | Optional. With sign-in on, any account may run active scans against the sites whose ownership it verified (Security → Sites for active testing); a comma-separated list of user ids (Supabase Auth) narrows that to those accounts. Empty is accepted only while ownership proof is required (`REQUIRE_DOMAIN_VERIFICATION`). Ignored when sign-in is off |
| `SECURITY_ACTIVE_MAX_REQUESTS` | `300` | Hard cap on requests the active scanner sends per scan |
| `RATE_LIMIT_RUNS_PER_MINUTE` | `10` | Runs, scans and clones each user may start per minute (`0` disables); over it the API answers 429 |
| `RATE_LIMIT_BACKEND` | `memory` | `memory` counts per process (right for one instance); `database` shares the count between instances, at one read and one write per run start. With several API instances, also route each `/api/workflow/stream` client back to the instance running its workflow (sticky sessions): live run events stay in that instance's memory |
| `ENGINE_MAX_BROWSERS` | `2` | Browser instances that may run at once; further runs wait for a slot |
| `ENGINE_BROWSER` | `chromium` | Browser tests run in: `chromium`, `firefox` or `webkit` (Safari's engine). The backend image installs Chromium only; another browser is downloaded on its first run, or add `python -m playwright install --with-deps <browser>` to the build. The outbound request guard covers all three |
| `ENGINE_VIEWPORT` | `1280x720` | Browser window as WIDTHxHEIGHT (e.g. `390x844` for a phone). Changing it changes screenshots, so visual baselines are taken again |
| `VISUAL_REGRESSION` / `VISUAL_DIFF_THRESHOLD` | `true` / `0.02` | Compare each passing run's screenshot with the test's approved baseline; more than this share of changed pixels is a visual change to review |
| `VISUAL_FULL_PAGE` | `false` | Screenshot the whole page instead of the window, so changes below the fold count; a page that grows or shrinks is compared over the shared rows, the added or removed rows counting as changed |
| `PIPELINE_LINK_PAGES` / `PIPELINE_ROUTE_PAGES` | `3` / `5` | Same-site linked pages and codebase GET routes each pipeline run tests besides the target page |
| `PIPELINE_DEEP_PAGES` | `3` | How many of those pages are analyzed for content checks (title, heading, form controls present); the rest only must render. Forms on them are never submitted |
| `PIPELINE_AI_PLANNER` | `auto` | `auto`: AI-written tests when a real model is configured; `on` / `off` force it |
| `PIPELINE_AI_EXPLORER` / `PIPELINE_AI_EXPLORER_TIMEOUT` | `auto` / `240` | `auto`: with a real model, an AI agent reaches the project's written goal in a browser once (up to 15 steps, typing only values from the goal, refusing delete/pay/sign-out elements, ending with an outcome check it must pass) and saves the steps as the quarantined test "AI explored: …"; later runs replay it without the model, and the goal is explored again only after a failed replay or a changed goal. Seconds allowed for one exploration |
| `PIPELINE_EXECUTION` | `inline` | `inline`: pipeline runs execute in the API process. `worker`: the API only queues them and a separate `python -m app.worker` service executes them (and runs the scheduler). Requires the shared PostgreSQL database. See §3.1 |
| `WORKER_POLL_SECONDS` / `WORKER_HEARTBEAT_SECONDS` / `WORKER_STALE_SECONDS` | `5` / `30` / `600` | Worker queue polling; heartbeat while a run executes; a running run silent for longer than the stale limit is marked interrupted |
| `DASHBOARD_URL` | `""` | Public address of the dashboard, used for "Open run" links in Slack alerts |
| `PRIVACY_CONTACT` | `""` | E-mail or URL users contact about their data, shown on the dashboard's privacy notice (`#/privacy`, readable before sign-in). Without it the notice says "the operator of this server" |
| `LOG_LEVEL` | `INFO` | Level for the app's own loggers |
| `LOG_FORMAT` | `json` when hosted, `text` locally | `json` = one JSON object per line (ts, level, logger, message, request_id, extras), searchable with `docker compose logs`, CloudWatch or any log tool |
| `SENTRY_DSN` | `""` | Send unhandled errors to Sentry (free tier is enough); no personal data or performance tracing is sent |

### 2.3 Browser Engine Settings
| Variable | Default Value | Description |
| :--- | :--- | :--- |
| `BROWSER_TYPE` | `chromium` | Target browser engine: `chromium`, `firefox`, `webkit` |
| `HEADLESS` | `True` | Run browser in headless mode without visible window |
| `BROWSER_TIMEOUT_MS`| `10000` | Default element locator wait timeout in milliseconds |
| `CAPTURE_SCREENSHOTS`| `True` | Whether to capture PNG screenshots on step completion/failure |
| `CAPTURE_DOM_SNAPSHOT`| `True`| Whether to serialize DOM snapshot upon failure for healing |
| `ARTIFACTS_DIR` | `./data/artifacts` | With `ARTIFACT_STORE=local`: where screenshots, DOM snapshots and traces are kept per execution (the engine's own working copies under `./artifacts` are removed once stored) |

### 2.3a Run evidence and integrations
| Variable | Default Value | Description |
| :--- | :--- | :--- |
| `ARTIFACT_STORE` | `local` | `local` keeps run artifacts on this server's disk (lost with the disk). `supabase` stores them in a private Supabase Storage bucket, reached with `SUPABASE_URL` and `SUPABASE_SECRET_KEY`: it survives losing the server and is shared by the API and the worker (the EC2 compose file's default) |
| `ARTIFACT_BUCKET` | `testsphere-artifacts` | The Supabase Storage bucket. It and the `testsphere_artifact_names` function the store lists with are created by `supabase/migrations/` |
| `ARTIFACT_TRACES` | `true` | Record a Playwright trace (`.zip`, typically 1–5 MB) for every test run, downloadable from the run page |
| `ARTIFACT_RETENTION_DAYS` | `30` | Delete artifacts after this many days (`0` keeps them until the execution or account is deleted). The server deletes them itself every few hours; a visual baseline still in use is re-saved on every comparison, so it never expires |

**Fix patches** (Security → Remediation → *Fix patch for your code*): the open findings of a site become a
`git apply`-able diff against its repository (the project's *Git repository*, or one pasted in the form).
The server shallow-clones it into `INGEST_WORKSPACE/patches/` (same host allow-list as ingestion, so `git`
must be installed), edits a temporary copy, checks that edited Python/JavaScript still parses, stores the
result in `fix_patches` and deletes the clone. Supported: FastAPI/Starlette and Flask (header hook, CORS
allow-list, cookie flags, `uvicorn.run(server_header=False)`), Django settings, Express (header middleware,
`cors()`, `res.cookie` options, `x-powered-by`), nginx `server {}` blocks. Anything else is listed as a manual change.

**Verified deploy** (loop stage 6; Autopilot → project → Settings → *Verified deploy*, or *Deploy* on the
project row): TestSphere calls the project's deploy hook, records the commit (`git ls-remote` of its
repository), waits until the health URL (default: app URL) answers healthily `DEPLOY_HEALTHY_CHECKS` times in
a row — after the page changes, or after `DEPLOY_SETTLE_SECONDS` if it never does — within
`DEPLOY_TIMEOUT_SECONDS`, then runs the project's smoke tests. If health or smoke tests fail it calls the
rollback hook, or with a Render deploy hook or a GitHub workflow redeploys the last verified commit, and checks
health again. Hooks may only go to Render, Vercel, Netlify, GitHub or hosts in `DEPLOY_HOOK_HOSTS` (https, no
redirects).

**Any host through GitHub Actions** (AWS, a VPS, anything a workflow can deploy): use the workflow's dispatch URL
as the deploy hook, `https://api.github.com/repos/<owner>/<repo>/actions/workflows/<file>/dispatches`, with
`?ref=<branch>` if it is not `main`. TestSphere starts the workflow with the project owner's connected GitHub
token (Profile → GitHub) and passes the commit as the `commit` input, so the workflow must declare one
(`on: workflow_dispatch: inputs: commit:`), as [`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml)
does. A rollback starts the same workflow with the last verified commit. On `api.github.com` only that endpoint
is accepted, so a hook cannot use the token for anything else. *Deploy and verify automatically after a run passes* closes the loop. Deployments run in the
API process, also with `PIPELINE_EXECUTION=worker`.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `DEPLOY_HOOK_HOSTS` | `""` | Extra hosts deploy/rollback hooks may call (comma-separated) |
| `DEPLOY_TIMEOUT_SECONDS` | `600` | How long a deploy (and a rollback) may take to become healthy |
| `DEPLOY_SETTLE_SECONDS` | `90` | When the health URL looks the same before and after, wait this long before trusting it |
| `DEPLOY_POLL_SECONDS` / `DEPLOY_HEALTHY_CHECKS` | `10` / `3` | Health check interval and how many healthy answers in a row count |

**GitHub** (Profile → Integrations): each user connects GitHub with a fine-grained personal access token
limited to chosen repositories, with *Contents*, *Pull requests* and *Commit statuses* set to Read and write.
The token is checked with GitHub, encrypted with `TOKEN_ENCRYPTION_KEY` and never returned to the browser.
Then **Open pull request** on a fix patch creates a branch `testsphere/fix-<id>` from the commit the patch was
built against, with one commit of the patched files, and a pull request to the default branch. Runs started
by a GitHub push set a `TestSphere` commit status (success / failure / error) linking to the run page.

**Private repositories.** Fetching a repository (ingestion, pipeline runs, fix patches, the commit a deploy
ships) uses the owner's credentials for that host: the connected GitHub token for `github.com`, or a Git
credential saved for another allowed host with `PUT /api/integrations/git-credentials`
(`{"host": "gitlab.com", "token": "glpat-…"}`; for Bitbucket an API token or access token, since app passwords
no longer work). The token is
stored encrypted, sent as an `Authorization` header scoped to that one host (never in the URL, `.git/config`
or error messages, and not after a redirect to another host), and used only for its owner's projects.
A GitHub token needs *Contents: Read* on the repository to clone it.

**GitHub sign-in.** With the GitHub provider enabled in Supabase (Authentication → Sign In / Providers → GitHub,
using a GitHub OAuth App whose callback URL is `https://<project-ref>.supabase.co/auth/v1/callback`), the sign-in
page offers *Continue with GitHub*. Sign-in asks GitHub only for the user's identity. Repository access is separate:
**Connect with GitHub** in Profile → Integrations goes to GitHub asking for the `repo` scope, links GitHub to the
account (or re-confirms it) and, back on the dashboard, stores the token like a pasted one. Linking needs **Allow
manual linking** on (Authentication → Sign In / Providers). Users who want access to only some repositories can
paste a fine-grained token instead. Supabase links Google, GitHub and password sign-ins that share a verified
email to one account by itself.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `TOKEN_ENCRYPTION_KEY` | generated in `data/.token_key` locally; **required when hosted** | Fernet key for stored integration tokens. Generate: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Changing it disconnects every user's GitHub |

Slack alerts are set per project in Autopilot → project → Settings: paste a Slack incoming-webhook URL
(Slack → Apps → *Incoming Webhooks*; only `https://hooks.slack.com/services/...` is accepted) and choose
"when a run fails or regresses" or "after every run". Each run page also offers a **JUnit XML** download
(`GET /api/pipelines/runs/{id}/junit`) for CI test dashboards.

---

## 2.4 Database schema

All data lives in one PostgreSQL table, `public.documents` (collection, integer id, the document as JSONB), with
per-collection id counters in `public.document_counters`: [`backend/app/database/schema.sql`](../backend/app/database/schema.sql).
Equality filters are JSONB containment served by a GIN index, and most queries also use the `(collection,
owner_uid)` index. Row level security is on with no policies and the Supabase API roles have no privileges, so the
publishable key the dashboard holds cannot reach the data: only the backend, connected as the database owner, can.
The artifact bucket is in [`supabase/migrations/`](../supabase/migrations). Apply both in the Supabase SQL editor
(or `supabase db push`); the backend's tests and the migration script create the tables themselves.

**Moving from Firebase.** [`backend/scripts/migrate_firebase_to_supabase.py`](../backend/scripts/migrate_firebase_to_supabase.py)
copies Firebase Authentication users (matched by email), every Firestore document (same ids, each Firebase uid
replaced by the new user id) and optionally the S3 or Cloud Storage artifacts. Step by step: the EC2 runbook,
[*Moving from Firebase to Supabase*](../deploy/aws-ec2/README.md#moving-from-firebase-to-supabase).

---

## 3. Docker Containerization

TestSphere runs as **two containers**, one per image:

| Image | Dockerfile | Contents |
| --- | --- | --- |
| **backend** | [`backend/Dockerfile`](../backend/Dockerfile) | `python:3.11-slim` with the hash-checked lock (`pip install --require-hashes -r requirements.txt`), Chromium and its system libraries (`playwright install --with-deps chromium`), git, and the backend packages. Serves only the API on port 8000; the same image runs the pipeline worker (`python -m app.worker`). Runs as uid 10001 with a `HEALTHCHECK` on `/api/health`. Data lives in `/app/backend/data`. |
| **frontend** | [`frontend/Dockerfile`](../frontend/Dockerfile) | The dashboard built with `npm ci && npm run build` (`node:24-slim`), served by unprivileged nginx (`nginx-unprivileged`, uid 101) on port 8080. nginx proxies `/api`, `/docs` and `/openapi.json` to the backend (the docs answer only in development, or with `API_DOCS=true`) ([`frontend/nginx/`](../frontend/nginx/)), so the browser sees one origin: no CORS and no `VITE_API_URL`. Live pipeline events (SSE) are proxied unbuffered; the dashboard's own files get the same security headers as the API; hashed assets are cached for a year and `index.html` is always revalidated. |

The frontend finds the backend through `BACKEND_HOST` (default `backend:8000`) and resolves it on each request
with `NGINX_RESOLVER` (default Docker's `127.0.0.11`), so a recreated backend container is picked up without
restarting nginx. The frontend image holds no settings: the same image runs anywhere, and the Supabase sign-in
configuration comes from the backend (`/api/system`) at run time.

Locally, with [`docker-compose.yml`](../docker-compose.yml) at the root:

```bash
cp .env.example .env          # optional: settings; offline defaults otherwise
docker compose up --build     # dashboard and API on http://localhost:8080
```

The defaults run offline (local JSON database, sign-in off, mock model); anything set in `.env` overrides them.
Only the frontend's port is published (`FRONTEND_PORT`, default 8080); the backend is reachable only from the
frontend container. The images do not include `tests/`, `scripts/` or `docs/`.

Production runs the same two images on AWS EC2 with Docker Compose (backend, worker, frontend, and Caddy for
HTTPS), secrets in SSM Parameter Store and no SSH: see [`deploy/aws-ec2/README.md`](../deploy/aws-ec2/README.md)
for setup, continuous deployment and rollback.

### 3.1 Separate pipeline worker

By default pipeline runs (Autopilot, scheduled and webhook runs) execute inside the API process: one
service, fits a free host, but Chromium shares the API's memory and a restart interrupts queued runs.
With a worker:

1. Set `PIPELINE_EXECUTION=worker` on **both** the API and the worker (same environment otherwise,
   including `DATABASE_URL`; the worker refuses to start without a shared database).
2. Run the worker: `python -m app.worker` (Docker: `docker run --env-file .env testsphere-backend python -m app.worker`;
   on AWS EC2: the `worker` service in [`deploy/aws-ec2/docker-compose.yml`](../deploy/aws-ec2/docker-compose.yml)).

The API then only queues runs. The worker claims the oldest queued run atomically (several workers never
take the same run), executes one at a time, refreshes `heartbeat_at`, and runs the scheduler, so
scheduled runs fire even while the API sleeps. A run whose worker died is marked interrupted, not re-run.
Interactive runs from the Pipeline page (`/api/workflow/*`) still execute in the API process.

---

## 4. Continuous Integration

Deployment is a separate workflow, [`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml): after CI passes on `main` it builds the backend and frontend images and publishes them to ghcr.io, and a timer on the EC2 instance pulls them, checks their health and rolls back on failure (off until `DEPLOY_ENABLED` is set; see [`deploy/aws-ec2`](../deploy/aws-ec2/README.md#continuous-deployment)).

[`.github/workflows/ci.yml`](../.github/workflows/ci.yml) runs on every pull request and on pushes to `main`:

| Job | Steps |
|---|---|
| Backend | Install the lock with `--require-hashes`, install Chromium, `ruff check` (rules in `backend/pyproject.toml`), the full pytest suite, `pip-audit` |
| Frontend | `npm ci`, `npm run build`, `npm audit --omit=dev --audit-level=high` |

Make both jobs required checks on `main` (GitHub → Settings → Branches → branch protection rule) so
nothing reaches `main`, and from there the server, without passing them.

---

## 5. Production Observability & Logging

- **Structured JSON Logging**: one JSON object per line by default when hosted (`LOG_FORMAT=json|text` overrides), with a `request_id` on every line written while handling a request; works with CloudWatch, Datadog or Grafana Loki.
- **Request ids**: every response carries `X-Request-ID`; send one in to correlate with your own logs.
- **Error tracking**: set `SENTRY_DSN` to report unhandled errors to Sentry.
- **Health Checks**: `GET /api/health` (public) reports database connectivity and, in worker mode, the number of queued runs and `worker: stalled` (and `status: degraded`) when runs wait with none running for longer than an idle worker takes to poll. The worker container's health check is `python -m app.worker_alive`, which fails once the worker loop has not run for `WORKER_STALE_SECONDS`; signed-in users see browser availability in `GET /api/system`.
