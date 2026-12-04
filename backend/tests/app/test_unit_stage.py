"""The unit stage's every outcome: what it reads (CI, then the sandbox), what it
reports, and that it never fails a run for a reason other than failing tests.

Each case runs the stage alone, with CI, the sandbox, the checkout and the AI fix
faked, and records the stage line and what is saved on the run."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.config import settings
from app.github import GitHubError
from app.pipeline import ai_fix, runner, unit_tests
from ingestion import SourceError

GITHUB = "https://github.com/acme/shop"
CI_FAILED = {"source": "ci", "status": "failed", "passed": 3, "failed": 1, "detail": "CI on aaaaaaa: 3 passed, 1 failed"}
SANDBOX_FAILED = {"source": "sandbox", "status": "failed", "passed": 0, "failed": 1, "detail": "Sandbox (pytest): 0 passed, 1 failed"}
SANDBOX_PASSED = {"source": "sandbox", "status": "passed", "passed": 2, "failed": 0, "detail": "Sandbox (pytest): 2 passed, 0 failed"}


class Recorder:
    """A run's state that keeps what the stage reports and saves."""

    def __init__(self, db: Any) -> None:
        self.db, self.doc, self.stages, self.saved = db, {"id": 1, "actor": "t", "commit_sha": None}, [], {}

    @property
    def id(self) -> int:
        return 1

    def stage(self, key: str, status: str, detail: str | None = None) -> None:
        self.stages.append((status, detail))

    def save(self, **changes: Any) -> None:
        self.saved.update(changes)


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Everything the stage reaches outside itself, set per case through this dict."""
    w: dict[str, Any] = {"ci": None, "ci_error": None, "reason": None, "plan": "pytest", "sandbox": SANDBOX_FAILED,
                         "sandbox_error": None, "fix": False, "clones": [], "discarded": [], "root": tmp_path}

    async def from_ci(repo, token, sha, *, wait):
        if w["ci_error"]:
            raise GitHubError(w["ci_error"])
        return w["ci"]

    def sandbox(root, plan):
        if w["sandbox_error"]:
            raise unit_tests.SandboxError(w["sandbox_error"])
        return w["sandbox"]

    def clone(repo, workspace, hosts, *, auth):
        w["clones"].append(repo)
        return w["root"]

    async def fix(state, project, root, plan, failing):
        return "AI fix verified"

    monkeypatch.setattr(settings, "UNIT_TESTS", "auto")
    monkeypatch.setattr(settings, "INGEST_ALLOW_LOCAL_PATHS", True)
    monkeypatch.setattr(unit_tests, "from_ci", from_ci)
    monkeypatch.setattr(unit_tests, "unavailable_reason", lambda: w["reason"])
    monkeypatch.setattr(unit_tests, "plan_for", lambda root: w["plan"] and type("Plan", (), {"framework": w["plan"]})())
    monkeypatch.setattr(unit_tests, "run_in_sandbox", sandbox)
    monkeypatch.setattr(ai_fix, "enabled", lambda: w["fix"])
    monkeypatch.setattr(runner, "_ai_fix", fix)
    monkeypatch.setattr("ingestion.clone", clone)
    monkeypatch.setattr("ingestion.discard_checkout", lambda root: w["discarded"].append(root))
    monkeypatch.setattr("ingestion.resolve_local", lambda repo: w["root"])
    return w


def run_stage(db, repo: str, blueprint: dict[str, Any] | None = None) -> Recorder:
    state = Recorder(db)
    asyncio.run(runner._stage_unit(state, {"id": 1, "owner_uid": "u1", "repo_url": repo}, blueprint))
    return state


@pytest.mark.parametrize(("mode", "repo", "blueprint", "expected"), [
    ("off", GITHUB, None, ("skipped", "Off on this server (UNIT_TESTS=off)")),
    ("auto", "", None, ("skipped", "No repository linked to this project")),
    ("auto", GITHUB, {"test_suites": []}, ("skipped", "The repository has no unit tests")),
])
def test_nothing_to_run(fresh_store, world, monkeypatch, mode, repo, blueprint, expected):
    monkeypatch.setattr(settings, "UNIT_TESTS", mode)
    assert run_stage(fresh_store, repo, blueprint).stages == [expected]


def test_ci_unreadable_and_no_sandbox(fresh_store, world):
    world["ci_error"], world["reason"] = "403 rate limited", "the sandbox is off"
    state = run_stage(fresh_store, GITHUB)
    assert state.stages[-1] == ("skipped", "CI results not readable: 403 rate limited; sandbox not used: the sandbox is off")
    assert not state.saved


def test_ci_mode_without_ci_results_is_skipped_with_why(fresh_store, world, monkeypatch):
    monkeypatch.setattr(settings, "UNIT_TESTS", "ci")
    assert run_stage(fresh_store, GITHUB).stages[-1] == ("skipped", "No CI checks on this commit")
    assert run_stage(fresh_store, "/srv/shop").stages[-1] == ("skipped", "CI results are read from GitHub only")


def test_the_sandbox_runs_a_clone_and_discards_it(fresh_store, world):
    state = run_stage(fresh_store, GITHUB)
    assert world["clones"] == [GITHUB] and world["discarded"] == [world["root"]]
    assert state.stages[-1] == ("failed", "Sandbox (pytest): 0 passed, 1 failed")
    assert state.saved["unit_tests"] == SANDBOX_FAILED


def test_a_local_folder_is_never_discarded(fresh_store, world):
    world["sandbox"] = SANDBOX_PASSED
    state = run_stage(fresh_store, "/srv/shop")
    assert state.stages[-1] == ("done", "Sandbox (pytest): 2 passed, 0 failed")
    assert world["clones"] == [] and world["discarded"] == []


def test_local_folders_off_fails_the_sandbox_not_the_server(fresh_store, world, monkeypatch):
    monkeypatch.setattr(settings, "INGEST_ALLOW_LOCAL_PATHS", False)
    assert run_stage(fresh_store, "/srv/shop").stages[-1] == ("failed", "Sandbox: Local folder paths are disabled on this server")


def test_no_test_command_is_skipped_with_why(fresh_store, world):
    world["plan"] = None
    state = run_stage(fresh_store, GITHUB)
    assert state.stages[-1] == ("skipped", "No CI checks on this commit; no pytest, npm/yarn/pnpm test script or go test found to run")
    assert world["discarded"] == [world["root"]]  # the clone is removed on every way out


def test_a_sandbox_error_fails_the_stage(fresh_store, world):
    world["sandbox_error"] = "image pull failed"
    assert run_stage(fresh_store, GITHUB).stages[-1] == ("failed", "Sandbox: image pull failed")
    assert world["discarded"] == [world["root"]]


def test_a_failing_sandbox_run_asks_for_an_ai_fix(fresh_store, world):
    world["fix"] = True
    assert run_stage(fresh_store, GITHUB).stages[-1] == ("failed", "Sandbox (pytest): 0 passed, 1 failed · AI fix verified")


@pytest.mark.parametrize(("change", "note"), [
    ({"reason": "the sandbox is off"}, "AI fix not tried: the sandbox is off"),
    ({"plan": None}, "AI fix not tried: no test command the sandbox can run"),
    ({"sandbox_error": "no docker"}, "AI fix not tried: no docker"),
    ({"sandbox": SANDBOX_PASSED}, "AI fix not tried: the CI failure did not reproduce in the sandbox"),
    ({}, "AI fix verified"),
])
def test_a_ci_failure_keeps_cis_result_whatever_the_fix_does(fresh_store, world, change, note):
    world.update(ci=CI_FAILED, fix=True, **change)
    state = run_stage(fresh_store, GITHUB)
    assert state.stages[-1] == ("failed", f"CI on aaaaaaa: 3 passed, 1 failed · {note}")
    assert state.saved["unit_tests"] == CI_FAILED


def test_a_ci_failure_without_ai_fixes_does_not_touch_the_sandbox(fresh_store, world):
    world.update(ci=CI_FAILED, fix=False)
    state = run_stage(fresh_store, GITHUB)
    assert state.stages[-1] == ("failed", "CI on aaaaaaa: 3 passed, 1 failed") and world["clones"] == []
