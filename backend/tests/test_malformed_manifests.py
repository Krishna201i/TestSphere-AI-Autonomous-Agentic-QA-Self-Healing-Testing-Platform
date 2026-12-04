"""A repository's manifests may hold anything: every reader treats a malformed one as
"no information", never as an error that ends an ingestion or a run.

Each of these files crashed one of the readers before ingestion/manifest.py."""

from __future__ import annotations

import pytest

from app.pipeline.unit_tests import plan_for
from ingestion import analyze_repo, pinned_packages

MALFORMED = [
    ("package.json", b"[]"), ("package.json", b"null"), ("package.json", b'"x"'),
    ("package.json", b'{"dependencies": ["a"]}'), ("package.json", b'{"devDependencies": "x"}'),
    ("package.json", b'{"scripts": 5}'), ("package.json", b'{"scripts": {"test": 5}}'), ("package.json", b'{"scripts": []}'),
    ("pyproject.toml", b'project = "x"'), ("pyproject.toml", b"[project]\ndependencies = [1, 2]"),
    ("pyproject.toml", b"[project.optional-dependencies]\nx = [1]"), ("pyproject.toml", b"tool = 1"),
    ("pyproject.toml", b'[project]\nname = "\xff"\n'), ("requirements.txt", b"fl\xffask==1\n"),
    ("poetry.lock", b'package = "x"\n'), ("Pipfile.lock", b'{"default": {"a": {"version": 5}}}'),
    ("package-lock.json", b'{"packages": {"node_modules/a": {"version": 1}}}'),
]


@pytest.mark.parametrize(("name", "content"), MALFORMED, ids=[f"{n}:{c[:24]!r}" for n, c in MALFORMED])
def test_a_malformed_manifest_is_no_information_not_an_error(tmp_path, name, content):
    (tmp_path / name).write_bytes(content)
    blueprint = analyze_repo(tmp_path)
    assert all(isinstance(n, str) for names in blueprint.dependencies.values() for n in names)
    assert all(isinstance(p["version"], str) for p in pinned_packages(tmp_path))  # lenient, never raising
    assert plan_for(tmp_path) is None


def test_good_entries_next_to_bad_ones_are_kept(tmp_path):
    (tmp_path / "package.json").write_text('{"dependencies": {"react": "18"}, "devDependencies": [1], "scripts": {"start": 5}}')
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["Flask>=2", 3]\n[tool.poetry]\ngroup = "x"\n')
    deps = analyze_repo(tmp_path).dependencies
    assert deps == {"npm": ["react"], "pip": ["flask"]}
