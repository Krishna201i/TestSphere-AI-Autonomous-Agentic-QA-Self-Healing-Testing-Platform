"""
ingestion/analyzer.py
=====================
Static analysis of a source tree into a project ``Blueprint`` (module 5.1).

Pure filesystem work — nothing in the repository is executed.  The blueprint
records what the rest of the pipeline needs to know about a codebase:
languages, frameworks, dependencies, existing test suites, entry points,
HTTP routes (candidate targets for QA and the Attacker Agent) and risks found
statically (committed secrets, committed .env files, debug flags).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tomllib
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

SKIP_DIRS = {
    ".git", "node_modules", "venv", ".venv", "env", "__pycache__", "dist", "build", ".next",
    ".nuxt", "coverage", ".pytest_cache", ".mypy_cache", "target", "vendor", ".idea", ".vscode",
}
# Safety caps for one repository (INGEST_MAX_FILES / INGEST_MAX_FILE_BYTES)
MAX_FILES = max(1, int(os.getenv("INGEST_MAX_FILES", "20000")))
MAX_TEXT_BYTES = max(1, int(os.getenv("INGEST_MAX_FILE_BYTES", "1000000")))

LANGUAGES = {
    ".py": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".java": "Java", ".kt": "Kotlin", ".go": "Go",
    ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".rs": "Rust", ".swift": "Swift", ".c": "C",
    ".h": "C", ".cpp": "C++", ".hpp": "C++", ".html": "HTML", ".css": "CSS", ".scss": "CSS",
    ".vue": "Vue", ".svelte": "Svelte", ".sql": "SQL", ".sh": "Shell", ".ps1": "PowerShell",
}

# dependency name -> framework label
FRAMEWORKS = {
    "react": "React", "next": "Next.js", "vue": "Vue", "@angular/core": "Angular", "svelte": "Svelte",
    "express": "Express", "fastify": "Fastify", "@nestjs/core": "NestJS", "vite": "Vite",
    "tailwindcss": "Tailwind CSS", "fastapi": "FastAPI", "django": "Django", "flask": "Flask",
    "sqlalchemy": "SQLAlchemy", "langchain-core": "LangChain", "langgraph": "LangGraph",
    "playwright": "Playwright", "@playwright/test": "Playwright", "pytest": "pytest", "jest": "Jest",
    "vitest": "Vitest", "cypress": "Cypress", "spring-boot-starter-web": "Spring Boot", "rails": "Rails",
    "laravel/framework": "Laravel", "github.com/gin-gonic/gin": "Gin",
}

ROUTE_PATTERNS = [
    # FastAPI / Flask / APIRouter:  @app.get("/x"), @router.post('/x'), @bp.route("/x")
    (re.compile(r"@(?P<var>\w+)\.(get|post|put|patch|delete|route)\(\s*['\"]([^'\"]*)['\"]"), "python"),
    # Express / Fastify:  app.get('/x', ...), router.post("/x", ...)
    (re.compile(r"\b(?:app|router|server|api)\.(get|post|put|patch|delete|all)\(\s*['\"`]([^'\"`]+)['\"`]"), "js"),
    # Spring:  @GetMapping("/x")
    (re.compile(r"@(Get|Post|Put|Patch|Delete|Request)Mapping\(\s*(?:value\s*=\s*|path\s*=\s*)?['\"]([^'\"]+)['\"]"), "java"),
    # Django:  path("x/", view), re_path(r"^x/$", view), url(r"^x/?$", view)
    (re.compile(r"\b(path|re_path|url)\(\s*r?['\"]([^'\"]*)['\"]\s*,"), "django"),
    # Django REST framework:  router.register(r"articles", ViewSet)
    (re.compile(r"\b\w+\.(register)\(\s*r?['\"]([^'\"]+)['\"]\s*,"), "django"),
    # Rails (config/routes.rb):  get "about", post '/login', resources :users
    (re.compile(r"^\s*(get|post|put|patch|delete|match)\s+['\"]([^'\"]+)['\"]", re.M), "ruby"),
    (re.compile(r"^\s*(resources?)\s+:(\w+)", re.M), "ruby"),
    # Laravel (routes/*.php):  Route::get('/x', ...), Route::any("/x", ...)
    (re.compile(r"Route::(get|post|put|patch|delete|any|match|view)\(\s*['\"]([^'\"]+)['\"]"), "php"),
    # Go: gin/echo r.GET("/x"), chi r.Get("/x"), net/http http.HandleFunc("/x")
    (re.compile(r"\b\w+\.(GET|POST|PUT|PATCH|DELETE|Any|Get|Post|Put|Patch|Delete|HandleFunc|Handle)\(\s*\"([^\"]+)\""), "go"),
]

# Next.js file routes: pages/blog/[slug].tsx, app/(shop)/cart/page.tsx, app/api/x/route.ts
_NEXT_ROUTE = re.compile(
    r"(?:^|/)(?:src/)?(?:(pages)/(.+?)|(app)/(?:(.+?)/)?(page|route))\.(?:jsx?|tsx?|mdx)$")

# Flask:  @bp.route("/x", methods=["POST", "DELETE"])
_FLASK_METHODS = re.compile(r"methods\s*=\s*[\[(]([^\])]*)[\])]")

SECRET_PATTERNS = [
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("Slack token", re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}\b")),
    ("Hardcoded credential", re.compile(
        r"(?i)\b(?:api[_-]?key|secret|password|passwd|token|access[_-]?key)\b\s*[:=]\s*['\"]([^'\"\s]{8,})['\"]")),
]
_FIREBASE_CONFIG = re.compile(r"authDomain|firebaseapp\.com|initializeApp\(", re.I)
_PLACEHOLDER = re.compile(r"(?i)(example|changeme|your[_-]|xxx|<|\$\{|\{|placeholder|dummy|test|sample|\*\*\*)")

# FastAPI:  router = APIRouter(prefix="/security", ...)
ROUTER_PREFIX = re.compile(r"(\w+)\s*=\s*APIRouter\([^)]*?prefix\s*=\s*['\"]([^'\"]+)['\"]", re.S)

TEST_FILE = re.compile(r"(^test_.*\.py$|_test\.py$|\.(test|spec)\.[jt]sx?$|_test\.go$|Test\.java$|Tests?\.cs$)")


class LanguageStat(BaseModel):
    files: int = 0
    lines: int = 0


class TestSuite(BaseModel):
    framework: str
    files: int
    examples: list[str] = Field(default_factory=list)


class Route(BaseModel):
    method: str
    path: str
    file: str
    line: int
    # A front-end router's page (React Router, Vue Router): the browser renders
    # it from the app's one HTML page, so the server answers it with that page
    client: bool = False
    # Found from where its file is (Next.js pages/ and app/ folders)
    from_file: bool = False


class Risk(BaseModel):
    kind: str
    file: str
    line: int | None = None
    detail: str


class Blueprint(BaseModel):
    name: str
    source: str
    analyzed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    files_total: int = 0
    truncated: bool = False
    languages: dict[str, LanguageStat] = Field(default_factory=dict)
    frameworks: list[str] = Field(default_factory=list)
    dependencies: dict[str, list[str]] = Field(default_factory=dict)
    test_suites: list[TestSuite] = Field(default_factory=list)
    entry_points: list[str] = Field(default_factory=list)
    routes: list[Route] = Field(default_factory=list)
    config_files: list[str] = Field(default_factory=list)
    risks: list[Risk] = Field(default_factory=list)

    @property
    def primary_language(self) -> str | None:
        code = {k: v for k, v in self.languages.items() if k not in ("HTML", "CSS")}
        pool = code or self.languages
        return max(pool, key=lambda k: pool[k].lines) if pool else None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def analyze_repo(root: Path, *, source: str | None = None, name: str | None = None) -> Blueprint:
    """Walk *root* and build its ``Blueprint``."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Not a directory: {root}")

    bp = Blueprint(name=name or root.name, source=source or str(root))
    files = _list_files(root, bp)
    rel = lambda p: p.relative_to(root).as_posix()  # noqa: E731

    langs: dict[str, LanguageStat] = {}
    tests: dict[str, list[str]] = {}
    for path in files:
        _scan_file(bp, path, rel(path), langs, tests)

    bp.languages = dict(sorted(langs.items(), key=lambda kv: -kv[1].lines))
    bp.test_suites = [TestSuite(framework=f, files=len(v), examples=v[:5]) for f, v in sorted(tests.items())]
    bp.dependencies = _dependencies(root)
    bp.frameworks = _frameworks(bp.dependencies, tests)
    bp.routes = _served_routes(bp.routes, files, bp.dependencies)
    bp.entry_points = _entry_points(root, files, rel)
    bp.routes = bp.routes[:500]
    return bp


def _scan_file(bp: Blueprint, path: Path, r: str, langs: dict[str, LanguageStat], tests: dict[str, list[str]]) -> None:
    """What one file adds: its language and lines, the test suite it belongs to, and the
    config, routes and risks it holds."""
    lang = LANGUAGES.get(path.suffix.lower())
    is_env = path.name.startswith(".env")
    text = _read_text(path) if lang or _is_config(path) or is_env else None

    if lang:
        stat = langs.setdefault(lang, LanguageStat())
        stat.files += 1
        if text is not None:
            stat.lines += text.count("\n") + 1

    suite = _test_framework(path, r)
    if suite:
        tests.setdefault(suite, []).append(r)

    if _is_config(path):
        bp.config_files.append(r)

    if is_env and not path.name.endswith((".example", ".sample", ".template")):
        bp.risks.append(Risk(kind="Committed .env file", file=r, detail="Environment files often hold secrets; keep them out of version control."))

    if text is not None and lang:
        in_tests = bool(suite) or "/tests/" in f"/{r}" or r.startswith("test")
        if not suite:  # fixtures in tests are not the app's real routes
            bp.routes += _routes(text, r, path.suffix.lower())
        bp.risks += _secrets(text, r, in_tests=in_tests)
        bp.risks += _debug_flags(text, r)
        if not in_tests:
            bp.risks += _auth_risks(text, r)
    elif text is not None and is_env:
        bp.risks += _secrets(text, r)


def _served_routes(routes: list[Route], files: list[Path], dependencies: dict[str, list[str]]) -> list[Route]:
    """The routes found, once per method and path, without pages/ files outside a Next.js app."""
    # A pages/ folder is a router only in a Next.js app (elsewhere,
    # src/pages/AuthPage.tsx is just a component, not a /AuthPage URL);
    # app/**/page.tsx and route.ts files are Next.js's own naming
    is_next = "next" in dependencies.get("npm", []) or any(f.name.startswith("next.config.") for f in files)
    if not is_next:
        routes = [r for r in routes if not (r.from_file and re.search(r"(?:^|/)pages/", r.file))]
    unique: dict[tuple[str, str], Route] = {}
    for route in routes:
        unique.setdefault((route.method, route.path), route)
    return list(unique.values())


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _git_files(root: Path) -> list[Path] | None:
    """Tracked + untracked-but-not-ignored files when *root* is a git checkout (respects .gitignore)."""
    if not (root / ".git").exists():
        return None
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    files = []
    for rel in result.stdout.decode("utf-8", errors="ignore").split("\0"):
        if not rel or any(part in SKIP_DIRS for part in rel.split("/")[:-1]):
            continue
        p = root / rel
        if p.is_file() and not p.is_symlink():
            files.append(p)
    return sorted(files)


def _list_files(root: Path, bp: Blueprint) -> list[Path]:
    tracked = _git_files(root)
    if tracked is not None:
        bp.truncated = len(tracked) > MAX_FILES
        out = tracked[:MAX_FILES]
        bp.files_total = len(out)
        return out

    out: list[Path] = []
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            entries = sorted(d.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for p in entries:
            if p.is_symlink():
                continue  # never follow links out of the repository
            if p.is_dir():
                if p.name not in SKIP_DIRS:
                    stack.append(p)
            elif p.is_file():
                if len(out) >= MAX_FILES:
                    bp.truncated = True
                    bp.files_total = len(out)
                    return out
                out.append(p)
    bp.files_total = len(out)
    return out


def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_TEXT_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None


_CONFIG_NAMES = {
    "package.json", "requirements.txt", "pyproject.toml", "setup.py", "setup.cfg", "pom.xml", "build.gradle",
    "go.mod", "Gemfile", "composer.json", "Cargo.toml", "Dockerfile", "docker-compose.yml", "docker-compose.yaml",
    "vercel.json", "render.yaml", "netlify.toml", "tsconfig.json", "vite.config.js", "vite.config.ts",
    "playwright.config.ts", "playwright.config.js", "jest.config.js", "vitest.config.ts", "pytest.ini", "tox.ini",
}


def _is_config(path: Path) -> bool:
    return path.name in _CONFIG_NAMES or (path.parent.name == "workflows" and path.suffix in (".yml", ".yaml"))


def _test_framework(path: Path, rel: str) -> str | None:
    name = path.name
    if name.startswith("playwright.config") or "/e2e/" in f"/{rel}" and path.suffix in (".ts", ".js"):
        return "Playwright"
    if name.startswith("cypress.config") or rel.startswith("cypress/"):
        return "Cypress"
    if not TEST_FILE.search(name):
        return None
    if path.suffix == ".py":
        return "pytest"
    if path.suffix == ".go":
        return "go test"
    if path.suffix == ".java":
        return "JUnit"
    if path.suffix == ".cs":
        return ".NET test"
    return "Jest/Vitest"


# React Router:  <Route path="/auth" ...>  (the attribute may be on a later line)
_JSX_ROUTE = re.compile(r"<Route\b[^>]*?\bpath\s*=\s*\{?\s*[\"'`]([^\"'`]+)[\"'`]", re.S)
# Router configs (createBrowserRouter, Vue Router): { path: '/auth', element|component: ... }
_ROUTE_OBJECT = re.compile(r"\{\s*path\s*:\s*[\"'`]([^\"'`]+)[\"'`][^{}]*?\b(?:element|component|Component|lazy|"
                           r"loader|redirect)\s*:", re.S)
_CLIENT_SUFFIXES = (".js", ".jsx", ".ts", ".tsx", ".vue", ".mjs")


def _client_routes(text: str, rel: str, suffix: str) -> list[Route]:
    """Pages a front-end router serves; parameters (:id) become <id>, catch-alls are skipped."""
    if suffix not in _CLIENT_SUFFIXES or not re.search(r"react-router|vue-router|createBrowserRouter|<Route\b", text):
        return []
    found = []
    for m in (*_JSX_ROUTE.finditer(text), *_ROUTE_OBJECT.finditer(text)):
        path = m.group(1).strip()
        if not path.startswith("/") or "*" in path:
            continue
        path = re.sub(r":(\w+)\??", r"<\1>", path)
        found.append(Route(method="GET", path=path, file=rel, line=text.count("\n", 0, m.start()) + 1, client=True))
    return found


# Which files each kind of route pattern reads (by suffix and the file's path in the repository)
_PATTERN_FILES = {
    "python": lambda suffix, rel: suffix == ".py",
    "js": lambda suffix, rel: suffix in (".js", ".ts", ".mjs", ".cjs"),
    "java": lambda suffix, rel: suffix in (".java", ".kt"),
    "django": lambda suffix, rel: suffix == ".py" and rel.endswith("urls.py"),
    "ruby": lambda suffix, rel: rel.endswith("config/routes.rb"),
    "php": lambda suffix, rel: suffix == ".php" and "/routes/" in f"/{rel}",
    "go": lambda suffix, rel: suffix == ".go",
}
# A framework's word for "any method" (or for a page, VIEW) as the route's HTTP method
_METHOD_ALIASES = {"ROUTE": "ANY", "ALL": "ANY", "REQUEST": "ANY", "PATH": "ANY", "RE_PATH": "ANY", "URL": "ANY",
                   "REGISTER": "ANY", "MATCH": "ANY", "RESOURCES": "ANY", "RESOURCE": "ANY", "VIEW": "GET",
                   "HANDLEFUNC": "ANY", "HANDLE": "ANY"}


def _in_comment(text: str, start: int) -> bool:
    """A match on a commented-out line: an example in a comment, not a real route."""
    line_start = text.rfind("\n", 0, start) + 1
    return text[line_start:start].lstrip().startswith(("#", "//", "*", "/*"))


def _route_path(kind: str, path: str, rel: str, prefix: str) -> str:
    """The path as a visitor requests it: parameters as <name>, a router's prefix and Laravel's /api added."""
    if kind == "php" and rel.endswith("routes/api.php"):
        path = "/api/" + path.lstrip("/")  # Laravel serves routes/api.php under /api
    if kind in ("ruby", "php", "go"):
        # :id (Rails, gin, chi) and {id} / {id?} (Laravel, chi) -> <id>
        path = re.sub(r":(\w+)|\{(\w+)\??\}", lambda p: f"<{p.group(1) or p.group(2)}>", path)
        path = "/" + path.lstrip("/")
    if kind == "python":
        path = prefix + path
    if kind == "django":
        path = re.sub(r"^\^|/?\??\$$", "", path)  # regex anchors: ^articles/feed/?$ -> articles/feed
        path = re.sub(r"\(\?P<(\w+)>[^)]*\)", r"<\1>", path)  # (?P<slug>[-\w]+) -> <slug>
        path = "/" + path.lstrip("/")
    return path or "/"


def _listed_methods(text: str, end: int) -> list[str]:
    """``methods=["GET", "POST"]`` in a Flask route's call; empty when none is listed."""
    listed = _FLASK_METHODS.search(text[end: text.find(")", end) + 1])
    return [x.strip(" '\"").upper() for x in listed.group(1).split(",") if x.strip(" '\"")] if listed else []


def _routes(text: str, rel: str, suffix: str) -> list[Route]:
    routes = _client_routes(text, rel, suffix)
    prefixes = dict(ROUTER_PREFIX.findall(text)) if suffix == ".py" else {}
    for pattern, kind in ROUTE_PATTERNS:
        if kind in _PATTERN_FILES and not _PATTERN_FILES[kind](suffix, rel):
            continue
        for m in pattern.finditer(text):
            if _in_comment(text, m.start()):
                continue
            raw_method, raw_path = m.groups()[-2:]  # python patterns have a leading router-variable group
            if kind == "go" and not raw_path.startswith("/"):
                continue  # http.Get("https://...") is a client call, not a route
            method = _METHOD_ALIASES.get(raw_method.upper(), raw_method.upper())
            path = _route_path(kind, raw_path, rel, prefixes.get(m.group("var"), "") if kind == "python" else "")
            methods = (method == "ANY" and kind == "python" and _listed_methods(text, m.end())) or [method]
            line = text.count("\n", 0, m.start()) + 1
            routes += [Route(method=meth, path=path, file=rel, line=line) for meth in methods]
    return routes + _file_routes(rel)


def _file_routes(rel: str) -> list[Route]:
    """A Next.js page or route handler, routed by where its file is."""
    m = _NEXT_ROUTE.search(rel)
    if not m:
        return []
    if m.group(1):  # pages/ router
        parts = m.group(2).split("/")
        if parts[-1] == "index":
            parts = parts[:-1]
        if any(p.startswith("_") for p in parts):
            return []  # _app, _document, _error
    else:  # app/ router: folders make the path; (groups) and @slots do not
        parts = [p for p in (m.group(4) or "").split("/") if p and not p.startswith(("(", "@"))]
    # [slug], [...slug] and [[...slug]] -> <slug>
    path = "/" + "/".join(re.sub(r"^\[+(?:\.\.\.)?(\w+)\]+$", r"<\1>", p) for p in parts)
    api = parts[:1] == ["api"] or m.group(5) == "route"
    return [Route(method="ANY" if api else "GET", path=path, file=rel, line=1, from_file=True)]


def _redact(value: str) -> str:
    return value[:4] + "…" if len(value) > 4 else "…"


def _secrets(text: str, rel: str, in_tests: bool = False) -> list[Risk]:
    risks = []
    for label, pattern in SECRET_PATTERNS:
        if label == "Hardcoded credential" and in_tests:
            continue  # test fixtures use fake keys on purpose; high-confidence patterns still apply
        for m in pattern.finditer(text):
            value = m.group(1) if pattern.groups else m.group(0)
            if label == "Hardcoded credential" and _PLACEHOLDER.search(value):
                continue
            if label == "Hardcoded credential" and value.startswith("AIza") and _FIREBASE_CONFIG.search(text):
                continue  # a Firebase web app's apiKey is public by design (security rules protect the data)
            risks.append(Risk(
                kind=label, file=rel, line=text.count("\n", 0, m.start()) + 1,
                detail=f"Looks like a {label.lower()} ({_redact(value)}); move it to a secret store and rotate it.",
            ))
    return risks[:50]


_DEBUG = re.compile(r"^\s*DEBUG\s*=\s*True\b", re.M)


def _in_docstring(text: str, pos: int) -> bool:
    before = text[:pos]
    return before.count('"""') % 2 == 1 or before.count("\'\'\'") % 2 == 1


def _debug_flags(text: str, rel: str) -> list[Risk]:
    return [
        Risk(kind="Debug mode enabled", file=rel, line=text.count("\n", 0, m.start()) + 1,
             detail="DEBUG = True in code; make sure it is off in production.")
        for m in _DEBUG.finditer(text)
        if not _in_docstring(text, m.start())
    ]


# A route handler: its decorator or registration names an HTTP method and a path
_PY_ROUTE = re.compile(r"^@\w+(?:\.\w+)*\.(get|post|put|patch|delete|route)\(\s*[\"']([^\"']*)", re.M | re.I)
_JS_ROUTE = re.compile(r"\b(?:app|router|server)\.(get|post|put|patch|delete|all)\(\s*[\"'`]([^\"'`]*)", re.I)
_LOGIN_PATH = re.compile(r"log-?in|sign-?in|/auth/?(?:token)?$|/token$|/session", re.I)
# What real authentication looks like: a password hash check, a provider, a signed token
_VERIFIES = re.compile(r"verify|check_?password|compare|bcrypt|argon|scrypt|pbkdf|hashpw|authenticate|"
                       r"passlib|firebase|supabase|cognito|auth0|jwt\.|jose|itsdangerous|signin_?with|"
                       r"signInWith|passport", re.I)
# A password handed on to something that checks it (a service, a query); not len(), strip() ...
_PASSES_PASSWORD = re.compile(r"\b(?!len\b|bool\b|str\b|print\b|if\b)\w+\s*\((?:[^()]*,\s*)?[\w.]*\bpassword\b\s*[,)]",
                              re.I)
# Bounded repeats: an open-ended pair backtracks for minutes on a crafted line ("token = f'{{{{...")
_GUESSABLE_TOKEN = re.compile(r"[\"']?(?:access_)?token[\"']?\s*[:=]\s*f?[\"'`][^\"'`\n]{0,200}\{[^}\n]{0,100}(?:hash\(|email|user(?:name)?\b|id\b)",
                              re.I)
# Anything that authenticates a request
_REQUEST_AUTH = re.compile(r"Depends\(\s*\w*(?:auth|user|token|login|session|current)|Security\(|HTTPBearer|"
                           r"OAuth2PasswordBearer|APIKeyHeader|login_required|permission_classes|IsAuthenticated|"
                           r"verify_id_token|jwt\.decode|jwtVerify|requireAuth|isAuthenticated|authMiddleware|"
                           r"passport\.authenticate|getServerSession|@auth|authorize", re.I)
_STATE_CHANGING = ("post", "put", "patch", "delete")


def _code_only(code: str) -> str:
    """*code* without comments, docstrings and string literals ("Authenticate the
    user" in a docstring is not authentication)."""
    code = re.sub(r'(?s)""".*?"""|\'\'\'.*?\'\'\'', " ", code)
    code = re.sub(r"(?m)(?:#|//).*$", " ", code)
    return re.sub(r"\"[^\"\n]*\"|'[^'\n]*'|`[^`]*`", '""', code)


def _handler_body(text: str, start: int) -> str:
    """The code after a route decorator up to the next top-level decorator or definition."""
    nxt = re.search(r"^(?:@|def |async def |class )", text[start:], re.M)
    first = nxt.end() if nxt else 0  # skip the handler's own def line
    end = re.search(r"^(?:@|class )", text[start + first:], re.M)
    return text[start: start + first + end.start()] if end else text[start:]


def _auth_risks(text: str, rel: str) -> list[Risk]:
    """Authentication that only looks like it: a login that never checks the
    password, a session token built from the user's own data, and a file of
    state-changing routes with no authentication anywhere."""
    risks: list[Risk] = []
    line = lambda pos: text.count("\n", 0, pos) + 1  # noqa: E731
    syntax = _PY_ROUTE if rel.endswith(".py") else _JS_ROUTE  # one route syntax per language
    routes = [(m.start(), m.group(1).lower(), m.group(2)) for m in syntax.finditer(text)]
    for pos, method, path in routes:
        if method not in ("post", "route", "all") or not _LOGIN_PATH.search(path):
            continue
        body = _code_only(_handler_body(text, pos))
        if re.search(r"\bpassword\b", body, re.I) and not _VERIFIES.search(body) and not _PASSES_PASSWORD.search(body):
            risks.append(Risk(kind="Login does not check the password", file=rel, line=line(pos),
                              detail=f"The {path} handler reads a password but never verifies it against a stored "
                                     "hash or an identity provider: any password signs in."))
    for m in _GUESSABLE_TOKEN.finditer(text):
        risks.append(Risk(kind="Guessable session token", file=rel, line=line(m.start()),
                          detail="The token is built from the user's own data (email, id or its hash): anyone can "
                                 "compute it. Use a random or signed token (secrets.token_urlsafe, a JWT)."))
    changing = [r for r in routes if r[1] in _STATE_CHANGING]
    if len(changing) >= 3 and not _REQUEST_AUTH.search(text):
        risks.append(Risk(kind="State-changing routes without authentication", file=rel, line=line(changing[0][0]),
                          detail=f"{len(changing)} POST/PUT/PATCH/DELETE routes and no authentication check in this "
                                 "file: anyone who can reach the API can call them."))
    return risks[:20]


def _dependencies(root: Path) -> dict[str, list[str]]:
    deps: dict[str, set[str]] = {}

    for pkg in [root / "package.json", *root.glob("*/package.json")]:
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        names = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
        deps.setdefault("npm", set()).update(names)

    for req in [root / "requirements.txt", *root.glob("*/requirements.txt")]:
        try:
            for line in req.read_text(encoding="utf-8").splitlines():
                name = re.split(r"[<>=!~\[;\s]", line.strip(), maxsplit=1)[0]
                if name and not name.startswith(("#", "-")):
                    deps.setdefault("pip", set()).add(name.lower())
        except OSError:
            continue

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            project = data.get("project", {})
            entries = list(project.get("dependencies", []))
            for extra in project.get("optional-dependencies", {}).values():
                entries += extra
            for group in data.get("dependency-groups", {}).values():  # PEP 735 (uv, pdm)
                entries += [e for e in group if isinstance(e, str)]
            for entry in entries:
                name = re.split(r"[<>=!~\[;\s]", entry.strip(), maxsplit=1)[0]
                if name:
                    deps.setdefault("pip", set()).add(name.lower())
            poetry = data.get("tool", {}).get("poetry", {})
            tables = [poetry.get("dependencies", {}), poetry.get("dev-dependencies", {}),
                      *(g.get("dependencies", {}) for g in poetry.get("group", {}).values())]
            for table in tables:
                deps.setdefault("pip", set()).update(n.lower() for n in table if n.lower() != "python")
        except (OSError, tomllib.TOMLDecodeError):
            pass

    gomod = root / "go.mod"
    if gomod.is_file():
        for m in re.finditer(r"^[ \t]*([\w/-]+\.[\w./-]+)[ \t]+v", gomod.read_text(encoding="utf-8", errors="ignore"), re.M):
            deps.setdefault("go", set()).add(m.group(1))

    pom = root / "pom.xml"
    if pom.is_file():
        for m in re.finditer(r"<artifactId>([^<]+)</artifactId>", pom.read_text(encoding="utf-8", errors="ignore")):
            deps.setdefault("maven", set()).add(m.group(1))

    return {eco: sorted(names) for eco, names in sorted(deps.items())}


def _frameworks(deps: dict[str, list[str]], tests: dict[str, list[str]]) -> list[str]:
    found = Counter()
    for names in deps.values():
        for n in names:
            label = FRAMEWORKS.get(n.lower())
            if label:
                found[label] += 1
    for suite in tests:
        if suite in ("Playwright", "Cypress", "pytest"):
            found[suite] += 1
    return sorted(found)


_ENTRY_NAMES = {"main.py", "app.py", "manage.py", "wsgi.py", "asgi.py", "server.js", "server.ts", "index.js",
                "app.js", "main.go", "main.ts", "main.jsx", "main.tsx", "Program.cs", "Application.java"}


def _entry_points(root: Path, files: list[Path], rel) -> list[str]:
    entries = [rel(p) for p in files if p.name in _ENTRY_NAMES and rel(p).count("/") <= 3]
    pkg = root / "package.json"
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
            if data.get("main"):
                entries.append(f"package.json main: {data['main']}")
            for script in ("start", "dev"):
                if data.get("scripts", {}).get(script):
                    entries.append(f"npm run {script}: {data['scripts'][script]}")
        except (OSError, ValueError):
            pass
    return sorted(dict.fromkeys(entries))[:25]
