"""
TestSphere-AI — Authentication (Supabase Auth).

The dashboard signs users in with Supabase Auth (email/password, Google or
GitHub) and sends the session's access token (a JWT) as
``Authorization: Bearer <token>``.  The ``get_current_user`` dependency
verifies its signature against the project's public signing keys (JWKS at
``SUPABASE_URL/auth/v1/.well-known/jwks.json``), its audience and issuer: no
secret is needed to check a sign-in.

With ``AUTH_REQUIRED=false`` (local development, tests) every request runs as
one local user and data is not partitioned.

Agents (the MCP server, scripts) that cannot renew an hour-long access token
send a personal API token instead (``tsk_...``, made in Profile).  Only its
SHA-256 hash is stored; it acts as the user who made it until revoked.

Ownership: every stored document carries ``owner_uid``.  ``scope(user)`` gives
the equality filter that limits a query to the caller's documents, and
``ensure_owned`` turns someone else's document into a 404 (never a 403, so ids
of other users' data are not confirmed).
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Header, HTTPException, status

from app.config import settings

logger = logging.getLogger("testsphere.auth")


@dataclass(frozen=True)
class User:
    uid: str
    email: str | None = None
    name: str | None = None
    picture: str | None = None
    provider: str | None = None
    local: bool = False

    @property
    def label(self) -> str:
        """How this user appears in the audit trail."""
        return self.name or self.email or self.uid


LOCAL_USER = User(uid="local-dev", name="Local developer", provider="local", local=True)

API_TOKEN_PREFIX = "tsk_"
# last_used_at is refreshed at most this often (a write per request would add up)
_TOKEN_USE_RESOLUTION = timedelta(hours=1)


def new_api_token() -> str:
    return API_TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_api_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _user_for_api_token(token: str) -> User:
    """The user an API token belongs to (401 for an unknown or revoked one)."""
    from app.database.session import get_store
    from app.models import API_TOKENS, USERS

    db = get_store()
    row = db.find_one(API_TOKENS, token_hash=hash_api_token(token))
    if row is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="This API token is unknown or was revoked. Make a new one in Profile.",
                            headers={"WWW-Authenticate": "Bearer"})
    now = datetime.now(UTC)
    try:
        last = datetime.fromisoformat(row["last_used_at"]) if row.get("last_used_at") else None
    except ValueError:
        last = None
    if last is None or now - last > _TOKEN_USE_RESOLUTION:
        db.update(API_TOKENS, row["id"], last_used_at=now.isoformat())
    profile = db.find_one(USERS, uid=row["owner_uid"]) or {}
    return User(uid=row["owner_uid"], email=profile.get("email"), name=profile.get("display_name"),
                provider="api_token")


class AuthUnavailableError(RuntimeError):
    """Sign-in cannot be checked on this server (misconfiguration or Supabase unreachable)."""


_jwks_client: Any = None
_jwks_lock = threading.Lock()


def _jwks() -> Any:
    """The project's signing keys, fetched once and cached (re-fetched for an unknown key id)."""
    global _jwks_client
    if not settings.SUPABASE_URL:
        raise AuthUnavailableError("SUPABASE_URL is not set, so sign-ins cannot be checked.")
    with _jwks_lock:
        if _jwks_client is None:
            from jwt import PyJWKClient

            _jwks_client = PyJWKClient(f"{settings.SUPABASE_URL}/auth/v1/.well-known/jwks.json",
                                       cache_keys=True, lifespan=3600, timeout=10)
        return _jwks_client


def reset_jwks_cache() -> None:
    """Forget the cached signing keys (tests, or after SUPABASE_URL changes)."""
    global _jwks_client
    with _jwks_lock:
        _jwks_client = None


def verify_token(token: str) -> dict[str, Any]:
    """Decoded claims of a valid Supabase access token (raises on anything else)."""
    import jwt

    try:
        signing_key = _jwks().get_signing_key_from_jwt(token)
    except jwt.PyJWKClientConnectionError as exc:
        raise AuthUnavailableError(f"Supabase's signing keys could not be fetched ({exc}).") from exc
    # A little clock skew tolerance: a host clock a few seconds behind
    # otherwise rejects brand-new tokens as "not yet valid".
    return jwt.decode(token, signing_key.key, algorithms=["ES256", "RS256", "EdDSA"],
                      audience="authenticated", issuer=f"{settings.SUPABASE_URL}/auth/v1", leeway=30,
                      options={"require": ["exp", "sub", "aud", "iss"]})


def get_current_user(authorization: str | None = Header(None)) -> User:
    """FastAPI dependency: the signed-in user (or the local user when sign-in is off)."""
    if not settings.AUTH_REQUIRED:
        return LOCAL_USER
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if token.strip().startswith(API_TOKEN_PREFIX):
        return _user_for_api_token(token.strip())
    try:
        claims = verify_token(token.strip())
    except AuthUnavailableError as exc:
        # Server-side misconfiguration or outage, not the user's fault
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail=f"Sign-in is unavailable on this server: {exc}") from exc
    except Exception as exc:
        reason = (str(exc).splitlines() or [repr(exc)])[0][:200]
        logger.info("Rejected access token: %s", reason)  # nosemgrep: python-logger-credential-disclosure - the library's reason, never the token
        detail = "Your session has expired or is invalid. Sign in again."
        if "issuer" in reason.lower() or "unable to find a signing key" in reason.lower():
            # The dashboard signed in to a different Supabase project
            detail = (f"This server checks sign-ins for the Supabase project at {settings.SUPABASE_URL}, but your "
                      "session is from another project. Make the dashboard and the server use the same SUPABASE_URL.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=detail,
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    if claims.get("is_anonymous"):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Guest sessions are not accepted. Sign in with an account.",
                            headers={"WWW-Authenticate": "Bearer"})
    meta = claims.get("user_metadata") or {}
    return User(
        uid=str(claims["sub"]),
        email=claims.get("email") or None,
        name=meta.get("full_name") or meta.get("name") or meta.get("user_name") or None,
        picture=meta.get("avatar_url") or meta.get("picture") or None,
        provider=(claims.get("app_metadata") or {}).get("provider"),
    )


def scope(user: User) -> dict[str, Any]:
    """Equality filter limiting a query to *user*'s documents (none for the local user)."""
    return {} if user.local else {"owner_uid": user.uid}


def owns(user: User, row: dict[str, Any] | None) -> bool:
    return row is not None and (user.local or row.get("owner_uid") == user.uid)


def ensure_owned(user: User, row: dict[str, Any] | None, what: str) -> dict[str, Any]:
    """*row* if *user* may see it, else 404 "<what> not found"."""
    if not owns(user, row):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{what} not found")
    return row  # type: ignore[return-value]


# Profile display names (users.display_name) by uid, so recording an action
# does not read the database each time: uid -> (name or None, expires at)
_DISPLAY_NAME_SECONDS = 600
_display_names: dict[str, tuple[str | None, float]] = {}
_display_lock = threading.Lock()


def remember_display_name(uid: str, name: str | None) -> None:
    """The profile's display name changed (or was read): use it from now on."""
    with _display_lock:
        _display_names[uid] = (name or None, time.monotonic() + _DISPLAY_NAME_SECONDS)


def _display_name(uid: str) -> str | None:
    with _display_lock:
        cached = _display_names.get(uid)
    if cached and cached[1] > time.monotonic():
        return cached[0]
    try:
        from app.database.session import get_store
        from app.models import USERS

        row = get_store().find_one(USERS, uid=uid)
    except Exception as exc:  # noqa: BLE001 - the token's name will do
        logger.debug("Display name of %s unavailable: %s", uid, exc)
        return None
    name = ((row or {}).get("display_name") or "").strip() or None
    remember_display_name(uid, name)
    return name


def actor_for(user: User, requested: str | None) -> str:
    """Name recorded in the audit trail: when signed in, the display name the
    user set in their profile (else their verified identity), otherwise
    whatever the local operator typed."""
    if user.local:
        return (requested or "").strip()[:64] or "dev_active"
    return _display_name(user.uid) or user.label
