"""
TestSphere-AI — Rate limits.

Per client address, on every request but health checks (``ClientRateLimit``): a token
bucket of ``RATE_LIMIT_API_PER_SECOND`` with a burst of
``RATE_LIMIT_API_BURST``, and a tighter ``RATE_LIMIT_PUBLIC_PER_MINUTE`` for
the endpoints anyone may call that still read the database (shared
reports, webhooks, sign-in).  A flood from one address gets 429s instead of
taking the API (and the database bill) with it.  The client is read from
X-Forwarded-For, counting ``TRUSTED_PROXY_HOPS`` from the right, so a
client cannot pick its own key by sending the header.

Per user, for expensive actions:

Browser runs, scans, repository clones and LLM calls cost memory, time and
API quota, so each user may start ``RATE_LIMIT_RUNS_PER_MINUTE`` of them per
minute (sliding window, shared across those endpoints).  Over the limit the
request gets a 429 with ``Retry-After``.

Counts live in process memory by default, right for one instance.  With
``RATE_LIMIT_BACKEND=database`` they live in the store instead, one row of
recent start times per user, updated by compare-and-set, so several
instances share one budget.
"""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict, defaultdict, deque
from typing import Any

from fastapi import Depends, HTTPException, status

from app.auth import User, get_current_user
from app.config import settings
from app.database.session import get_db
from app.database.store import Store
from app.models import RATE_LIMITS

WINDOW_SECONDS = 60.0

_lock = threading.Lock()
_starts: dict[str, deque[float]] = defaultdict(deque)


def reset() -> None:
    """Forget all counts (tests)."""
    with _lock:
        _starts.clear()
        _buckets.clear()


# ── per client address, every /api request ───────────────────────────────

# Paths without their /api prefix (the routers answer at both)
_PUBLIC_PREFIXES = ("/shared/", "/webhooks/", "/me/login")
_EXEMPT = "/health"  # the deploy's and the monitor's health checks
_MAX_CLIENTS = 50_000  # least recently seen addresses are forgotten past this
_buckets: OrderedDict[tuple[str, str], list[float]] = OrderedDict()  # (class, client) -> [tokens, last]


def client_address(scope: dict[str, Any]) -> str:
    """The caller's address: TRUSTED_PROXY_HOPS entries from the right of
    X-Forwarded-For (what our own proxies appended), else the peer."""
    hops = settings.TRUSTED_PROXY_HOPS
    if hops > 0:
        forwarded = next((v for k, v in scope.get("headers") or [] if k == b"x-forwarded-for"), b"")
        chain = [h.strip() for h in forwarded.decode("latin-1").split(",") if h.strip()]
        if chain:
            return chain[-hops] if len(chain) >= hops else chain[0]
    client = scope.get("client")
    return client[0] if client else "unknown"


def _take(kind: str, client: str, rate: float, burst: float) -> float:
    """Take one token; 0 when allowed, else the seconds until one is back."""
    now = time.monotonic()
    with _lock:
        tokens, last = _buckets.pop((kind, client), (burst, now))
        tokens = min(burst, tokens + (now - last) * rate)
        allowed = tokens >= 1
        _buckets[(kind, client)] = [tokens - 1 if allowed else tokens, now]
        while len(_buckets) > _MAX_CLIENTS:
            _buckets.popitem(last=False)
    return 0.0 if allowed else (1 - tokens) / rate


class ClientRateLimit:
    """ASGI middleware: 429 with Retry-After for a client over its budget.

    Only API requests count: paths whose first segment is ``api`` or one the API
    routes answer at without it (*api_segments*).  The dashboard's own files
    (``/``, ``/assets/...``), when this process serves them, are not API calls:
    counting them let one page load's chunks spend the budget its API calls need."""

    def __init__(self, app: Any, api_segments: frozenset[str]) -> None:
        self.app = app
        self.api_segments = api_segments | {"api"}

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("method") == "OPTIONS":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if (path.split("/", 2)[1] if path.startswith("/") else "") not in self.api_segments:
            return await self.app(scope, receive, send)
        path = path[4:] if path.startswith("/api/") else path
        if path == _EXEMPT or path.startswith(_EXEMPT + "/"):
            return await self.app(scope, receive, send)
        client = client_address(scope)
        wait = 0.0
        if settings.RATE_LIMIT_API_PER_SECOND > 0:
            wait = _take("api", client, settings.RATE_LIMIT_API_PER_SECOND, max(1, settings.RATE_LIMIT_API_BURST))
        if not wait and path.startswith(_PUBLIC_PREFIXES) and settings.RATE_LIMIT_PUBLIC_PER_MINUTE > 0:
            per_minute = settings.RATE_LIMIT_PUBLIC_PER_MINUTE
            wait = _take("public", client, per_minute / 60, max(1, per_minute // 4))
        if not wait:
            return await self.app(scope, receive, send)
        retry = str(max(1, math.ceil(wait)))
        body = b'{"detail":"Too many requests from this address. Try again in ' + retry.encode() + b's."}'
        await send({"type": "http.response.start", "status": 429,
                    "headers": [(b"content-type", b"application/json"), (b"retry-after", retry.encode()),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def _too_many(budget: int, retry_after: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=f"Too many runs: at most {budget} per minute. Try again in {retry_after}s.",
        headers={"Retry-After": str(retry_after)},
    )


def _limit_in_store(db: Store, uid: str, budget: int) -> None:
    """The shared budget: recent start times in one row per user, written
    only if no other instance changed them since they were read."""
    for _ in range(5):
        now = time.time()
        row = db.find_one(RATE_LIMITS, owner_uid=uid) or db.insert(RATE_LIMITS, owner_uid=uid, starts=[])
        recent = [t for t in row.get("starts") or [] if now - t < WINDOW_SECONDS]
        if len(recent) >= budget:
            raise _too_many(budget, max(1, int(WINDOW_SECONDS - (now - min(recent))) + 1))
        if db.update_if(RATE_LIMITS, row["id"], "starts", row.get("starts"), starts=[*recent, now]):
            return
    raise _too_many(budget, 1)  # contended by many concurrent starts: ask to retry shortly


def limit_runs(user: User = Depends(get_current_user), db: Store = Depends(get_db)) -> User:
    """FastAPI dependency: the caller, if they are under their run budget."""
    budget = settings.RATE_LIMIT_RUNS_PER_MINUTE
    if budget <= 0:
        return user
    if settings.RATE_LIMIT_BACKEND == "database":
        _limit_in_store(db, user.uid, budget)
        return user
    now = time.monotonic()
    with _lock:
        starts = _starts[user.uid]
        while starts and now - starts[0] >= WINDOW_SECONDS:
            starts.popleft()
        if len(starts) >= budget:
            raise _too_many(budget, max(1, int(WINDOW_SECONDS - (now - starts[0])) + 1))
        starts.append(now)
    return user
