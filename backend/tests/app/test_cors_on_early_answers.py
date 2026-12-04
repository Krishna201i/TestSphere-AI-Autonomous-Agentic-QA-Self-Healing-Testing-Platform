"""A dashboard on another origin sees the API's early answers, not a CORS error (L158)."""

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.http_hardening import MAX_REQUEST_BYTES

ORIGIN = "https://dashboard.example"


@pytest.fixture
def client(monkeypatch):
    from app.main import app

    cors = next(m for m in app.user_middleware if m.cls.__name__ == "CORSMiddleware")
    monkeypatch.setitem(cors.kwargs, "allow_origins", [ORIGIN])
    app.middleware_stack = None  # rebuilt with the origin allowed
    yield TestClient(app)
    app.middleware_stack = None


def test_a_too_large_body_and_a_rate_limit_carry_cors_headers(client, monkeypatch):
    too_big = client.post("/api/me/login", content=b"x" * (MAX_REQUEST_BYTES + 1),
                          headers={"Origin": ORIGIN, "Content-Type": "application/json"})
    assert too_big.status_code == 413 and too_big.headers["access-control-allow-origin"] == ORIGIN

    monkeypatch.setattr(settings, "RATE_LIMIT_API_PER_SECOND", 0.001)
    monkeypatch.setattr(settings, "RATE_LIMIT_API_BURST", 1)
    client.get("/api/system", headers={"Origin": ORIGIN})
    limited = client.get("/api/system", headers={"Origin": ORIGIN})
    assert limited.status_code == 429 and limited.headers["access-control-allow-origin"] == ORIGIN
