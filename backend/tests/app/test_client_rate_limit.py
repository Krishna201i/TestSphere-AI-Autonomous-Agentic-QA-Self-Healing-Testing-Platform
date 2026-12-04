"""A flood from one address gets 429s instead of the API (M12)."""

import pytest
from fastapi.testclient import TestClient

from app import ratelimit
from app.config import settings
from app.main import app


@pytest.fixture
def limits(monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_API_PER_SECOND", 0.001)  # no refill during the test
    monkeypatch.setattr(settings, "RATE_LIMIT_API_BURST", 5)
    monkeypatch.setattr(settings, "RATE_LIMIT_PUBLIC_PER_MINUTE", 8)  # a burst of 2
    monkeypatch.setattr(settings, "TRUSTED_PROXY_HOPS", 2)
    return TestClient(app)


def _from(ip, spoofed="1.2.3.4"):
    # Caddy appended the real address, then nginx appended Caddy's
    return {"X-Forwarded-For": f"{spoofed}, {ip}, 172.18.0.5"}


def test_one_address_over_its_budget_gets_429_others_do_not(limits):
    codes = [limits.get("/api/system", headers=_from("9.9.9.9")).status_code for _ in range(7)]
    assert codes[:5] == [200] * 5 and codes[5:] == [429, 429]
    over = limits.get("/api/system", headers=_from("9.9.9.9"))
    assert int(over.headers["retry-after"]) >= 1 and "Too many requests" in over.json()["detail"]
    assert over.headers.get("x-content-type-options") == "nosniff"  # the hardening headers still apply
    assert limits.get("/api/system", headers=_from("8.8.8.8")).status_code == 200


def test_the_client_cannot_choose_its_key_with_the_header(limits):
    # A new spoofed left-most entry per request: still the same real client
    codes = [limits.get("/api/system", headers=_from("9.9.9.9", spoofed=f"10.0.0.{i}")).status_code
             for i in range(7)]
    assert codes.count(429) == 2


def test_health_checks_are_never_limited(limits):
    assert all(limits.get("/api/health", headers=_from("7.7.7.7")).status_code != 429 for _ in range(20))


def test_unauthenticated_database_reads_get_a_tighter_budget(limits):
    codes = [limits.get("/api/shared/not-a-token", headers=_from("6.6.6.6")).status_code for _ in range(4)]
    assert codes[:2] == [404, 404] and codes[2:] == [429, 429]
    # Also at the routers' root mount
    assert limits.get("/shared/not-a-token", headers=_from("6.6.6.6")).status_code == 429


def test_without_trusted_proxies_the_peer_is_the_client(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXY_HOPS", 0)
    scope = {"headers": [(b"x-forwarded-for", b"1.1.1.1")], "client": ("5.5.5.5", 1234)}
    assert ratelimit.client_address(scope) == "5.5.5.5"
    monkeypatch.setattr(settings, "TRUSTED_PROXY_HOPS", 1)
    assert ratelimit.client_address(scope) == "1.1.1.1"


def test_the_dashboards_own_files_never_spend_the_api_budget(limits):
    # One page load fetches many chunks: they must leave its API calls their budget
    for _ in range(20):
        limits.get("/", headers=_from("4.4.4.4"))
        limits.get("/assets/not-a-chunk.js", headers=_from("4.4.4.4"))
    assert limits.get("/api/system", headers=_from("4.4.4.4")).status_code == 200


def test_the_api_without_its_prefix_is_still_limited(limits):
    codes = [limits.get("/system", headers=_from("3.3.3.3")).status_code for _ in range(7)]
    assert codes.count(429) == 2


def test_no_api_path_is_mistaken_for_a_dashboard_file():
    from app import main

    segments = {route.path.split("/")[1] for router in main.api_routers for route in router.routes}
    assert "" not in segments  # "/" is the dashboard
    if main.target_dir.exists():
        assert not segments & {p.name for p in main.target_dir.iterdir()}
