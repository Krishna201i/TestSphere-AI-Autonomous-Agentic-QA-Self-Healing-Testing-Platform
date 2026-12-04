"""The API docs and OpenAPI map are a development aid, not public in production (M1)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
_SCRIPT = "from app.main import app; print(app.openapi_url, app.docs_url, app.redoc_url)"


@pytest.mark.parametrize(("env", "expected"), [
    ({"APP_ENV": "production"}, "None None None"),
    ({"APP_ENV": "staging"}, "None None None"),
    ({"APP_ENV": "development"}, "/openapi.json /docs /redoc"),
    ({"APP_ENV": "production", "API_DOCS": "true"}, "/openapi.json /docs /redoc"),  # a deliberate choice
])
def test_docs_are_served_only_in_development(env, expected):
    clean = {k: v for k, v in os.environ.items() if k not in ("APP_ENV", "API_DOCS")}
    out = subprocess.run([sys.executable, "-c", _SCRIPT], cwd=BACKEND, env={**clean, **env},
                         capture_output=True, text=True, timeout=120, check=True).stdout.strip().splitlines()[-1]
    assert out == expected
