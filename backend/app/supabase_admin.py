"""
TestSphere-AI — Server-side calls to Supabase's HTTP APIs with the secret key.

Used for the things the database connection cannot do: managing sign-in
accounts (Auth admin API) and artifact files (Storage API, app/artifacts.py).
The secret key (``SUPABASE_SECRET_KEY``: ``sb_secret_...`` or the legacy
service_role JWT) goes in both the ``apikey`` and ``Authorization`` headers;
Supabase's gateway swaps an ``sb_`` key for the matching service-role token.
It never leaves this server and is never logged.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger("testsphere.supabase")


class SupabaseConfigError(RuntimeError):
    """SUPABASE_URL or SUPABASE_SECRET_KEY is missing."""


def admin_headers(secret_key: str | None = None) -> dict[str, str]:
    key = secret_key if secret_key is not None else settings.SUPABASE_SECRET_KEY
    if not key:
        raise SupabaseConfigError("SUPABASE_SECRET_KEY is not set (Supabase → Project settings → API keys → Secret keys).")
    return {"apikey": key, "Authorization": f"Bearer {key}"}


def admin_client(*, url: str | None = None, secret_key: str | None = None, timeout: float = 30.0,
                 transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """An HTTP client for SUPABASE_URL authenticated with the secret key."""
    base = (url if url is not None else settings.SUPABASE_URL).rstrip("/")
    if not base:
        raise SupabaseConfigError("SUPABASE_URL is not set (https://<project-ref>.supabase.co).")
    return httpx.Client(base_url=base, headers=admin_headers(secret_key), timeout=timeout, transport=transport)


def delete_auth_user(uid: str, client: httpx.Client | None = None) -> bool:
    """Delete a Supabase Auth user; True when it is gone (or never existed)."""
    own = client is None
    client = client or admin_client()
    try:
        response = client.delete(f"/auth/v1/admin/users/{uid}")
        if response.status_code in (200, 204, 404):
            return True
        logger.error("Supabase refused to delete user %s: HTTP %s %s", uid, response.status_code, response.text[:200])
        return False
    finally:
        if own:
            client.close()


def list_auth_users(client: httpx.Client, per_page: int = 1000) -> list[dict[str, Any]]:
    """Every Supabase Auth user (paged)."""
    users: list[dict[str, Any]] = []
    page = 1
    while True:
        response = client.get("/auth/v1/admin/users", params={"page": page, "per_page": per_page})
        response.raise_for_status()
        batch = response.json().get("users") or []
        users.extend(batch)
        if len(batch) < per_page:
            return users
        page += 1


def create_auth_user(client: httpx.Client, **attributes: Any) -> dict[str, Any]:
    """Create a Supabase Auth user (POST /auth/v1/admin/users); returns it."""
    response = client.post("/auth/v1/admin/users", json=attributes)
    response.raise_for_status()
    return response.json()
