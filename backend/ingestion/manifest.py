"""
ingestion/manifest.py
=====================
Reading a repository's manifests (package.json, pyproject.toml, lock files).

They come from the user's repository, so any shape may arrive: ``[]`` or
``null`` for a whole package.json, a string where a table belongs, a number
where a version belongs.  These readers return what is there in the expected
shape and nothing else, so a malformed manifest means "no information"
instead of an exception that ends an ingestion or a run.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any


def read_json(path: Path) -> dict[str, Any] | None:
    """*path* as a JSON object; None when missing, unreadable, not JSON, or JSON but
    not an object (``[]``, ``null``)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # ValueError: not UTF-8, or not JSON
        return None
    return data if isinstance(data, dict) else None


def read_toml(path: Path) -> dict[str, Any] | None:
    """*path* as TOML; None when missing, unreadable, not UTF-8 or not TOML."""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # TOMLDecodeError and UnicodeDecodeError are ValueErrors
        return None


def table(data: Any, *keys: str) -> dict[str, Any]:
    """The mapping at *keys* inside *data* (``table(pkg, "scripts")``); {} as soon as
    a level is missing or is not a mapping."""
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data if isinstance(data, dict) else {}


def strings(value: Any) -> list[str]:
    """The strings in a list (a dependency list holding numbers or tables keeps only its strings)."""
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def text(value: Any) -> str:
    """*value* when it is a string, else "" (a script or entry point that is a number or a table)."""
    return value if isinstance(value, str) else ""
