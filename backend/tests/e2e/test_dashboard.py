"""
End-to-end: the real backend serving the real built dashboard, in Chromium.

Every page must render its main content with no uncaught JavaScript error,
and the privacy notice must be reachable before sign-in.  Needs the built
dashboard (``cd frontend && npm run build``); skipped without it.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[3]  # repository root (frontend/ lives there)
BACKEND = ROOT / "backend"  # the server runs from here (app.main)
DIST = ROOT / "frontend" / "dist" / "index.html"
AXE = ROOT / "frontend" / "node_modules" / "axe-core" / "axe.min.js"
WCAG_AA = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]

pytestmark = pytest.mark.skipif(not DIST.exists(), reason="dashboard not built (cd frontend && npm run build)")

PAGES = [
    ("", "h1.home-title"),
    ("autopilot", "h1:has-text('Projects')"),
    ("runs", "h1:has-text('Runs')"),
    ("healing", "h1:has-text('Self-Healing')"),
    ("studio", "h1:has-text('Test Studio')"),
    ("security/attacker", "[role=tab][aria-selected=true]:has-text('Findings')"),
    ("security/remediation", "[role=tab][aria-selected=true]:has-text('Fixes')"),
    ("security/validation", "[role=tab][aria-selected=true]:has-text('Retests and deploys')"),
    ("audit", "h1:has-text('Audit')"),
    ("profile", "h1:has-text('Settings')"),
    ("privacy", "h1:has-text('Privacy')"),
]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    port = _free_port()
    env = {**os.environ, "DATABASE_BACKEND": "local", "AUTH_REQUIRED": "false", "SCHEDULER_ENABLED": "false",
           "LOCAL_DB_PATH": str(tmp_path_factory.mktemp("db") / "db.json"), "LOG_FORMAT": "text"}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
                            cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(60):
        try:
            if httpx.get(f"{base}/api/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.5)
    else:
        proc.kill()
        pytest.fail("backend did not start")
    yield base
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.mark.parametrize(("route", "selector"), PAGES, ids=[p[0] or "home" for p in PAGES])
def test_every_page_renders_without_errors(server, browser, route, selector):
    page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{server}/#/{route}")
    page.wait_for_selector(selector, timeout=15_000)
    page.wait_for_timeout(500)  # let the first data refresh settle
    assert "Backend unreachable" not in page.content()
    assert errors == []
    page.close()


@pytest.mark.skipif(not AXE.exists(), reason="axe-core not installed (cd frontend && npm ci)")
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(("route", "selector"), PAGES, ids=[p[0] or "home" for p in PAGES])
def test_every_page_meets_wcag_21_aa(server, browser, route, selector, scheme):
    """axe-core automated checks (contrast, names, labels, ARIA) in both themes; not a substitute for a manual audit."""
    # Reduced motion: axe must measure final colours, not a fade-in halfway through
    page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900}, color_scheme=scheme, reduced_motion="reduce")
    page.goto(f"{server}/#/{route}")
    page.wait_for_selector(selector, timeout=15_000)
    page.wait_for_timeout(500)
    page.add_script_tag(path=str(AXE))
    violations = page.evaluate("tags => axe.run(document, {runOnly: {type: 'tag', values: tags}}).then(r => r.violations)", WCAG_AA)
    page.close()
    assert [f"{v['id']} ({len(v['nodes'])}): {v['help']}" for v in violations] == []


SHOTS = Path(os.environ["E2E_SHOTS"]) if os.getenv("E2E_SHOTS") else None


def test_privacy_notice_is_reachable_before_sign_in(server, browser):
    page = browser.new_page(bypass_csp=True)
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def sign_in_required(route):  # pretend this server uses Supabase sign-in
        route.fulfill(json={
            "service": "TestSphere", "api_version": 3,
            "privacy": {"contact": "dpo@example.org", "ai_processing": "cloud", "error_reporting": False},
            "auth": {"required": True, "provider": "supabase",
                     "supabase": {"url": "https://demo.supabase.co", "publishableKey": "sb_publishable_test"}},
        })

    page.route("**/api/system", sign_in_required)
    page.goto(server)
    page.get_by_role("button", name="How we handle your data").click()
    page.wait_for_selector("h1:has-text('Privacy')")
    assert page.get_by_role("link", name="dpo@example.org").count() == 1
    page.get_by_role("button", name="Back to sign in").click()
    page.get_by_role("button", name="Continue with Google").wait_for()
    assert page.get_by_role("button", name="Continue with GitHub").count() == 1
    # Sign-in methods this deployment does not offer are not shown
    for gone in ("Continue with Microsoft", "Try it as a guest", "Use a phone number instead"):
        assert page.get_by_role("button", name=gone).count() == 0, gone
    if SHOTS:
        page.screenshot(path=str(SHOTS / "sign-in.png"))
    page.get_by_role("button", name="Forgot password?").click()
    page.get_by_role("button", name="Send reset link").wait_for()
    page.get_by_role("button", name="Back to sign in").click()
    page.get_by_role("button", name="Continue with Google").wait_for()
    assert errors == []
    page.close()


@pytest.mark.parametrize(("route", "selector"), PAGES, ids=[p[0] or "home" for p in PAGES])
def test_every_page_fits_a_phone(server, browser, route, selector):
    """At 390px wide nothing may push the page sideways."""
    page = browser.new_page(bypass_csp=True, viewport={"width": 390, "height": 844})
    page.goto(f"{server}/#/{route}")
    page.wait_for_selector(selector, timeout=15_000)
    page.wait_for_timeout(500)
    overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    page.close()
    assert overflow <= 0


STUDIO_PROJECT = {"id": 1, "name": "Shop", "app_url": "https://shop.example/login", "created_at": "2026-10-24T10:00:00Z"}
STUDIO_DRAFT = {
    "name": "Sign in", "instruction": "log in as demo", "start_url": STUDIO_PROJECT["app_url"], "page_title": "Shop",
    "source": "ai", "note": None, "not_covered": ["see the invoices"], "problems": [], "quarantine": True,
    "steps": [
        {"step_number": 1, "action": "FILL", "target": "#user", "value": "demo", "description": "type demo",
         "status": "found", "note": None},
        {"step_number": 2, "action": "CLICK", "target": ':is(button,a,[role=button]):has-text("Log in")', "value": None,
         "description": "click Log in", "status": "text", "note": "Found by its visible text when the test runs."},
        {"step_number": 3, "action": "ASSERT_VISIBLE", "target": "#inventory-list-with-a-long-selector", "value": None,
         "description": "the products show", "status": "unverified",
         "note": "Not seen on the analyzed page; the test is saved quarantined until you trust it."},
    ],
}


@pytest.mark.skipif(not AXE.exists(), reason="axe-core not installed (cd frontend && npm ci)")
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_test_studio_review_is_accessible_and_fits_a_phone(server, browser, scheme):
    """The drafted steps table (statuses, notes, inputs) meets WCAG 2.1 AA and does not push a phone page sideways."""
    for width in (1280, 390):
        page = browser.new_page(bypass_csp=True, viewport={"width": width, "height": 900}, color_scheme=scheme,
                                reduced_motion="reduce")
        page.route("**/api/projects", lambda r: r.fulfill(json=[STUDIO_PROJECT]))
        page.route("**/api/projects/1/studio/tests", lambda r: r.fulfill(json=[]))
        page.route("**/api/projects/1/studio/draft", lambda r: r.fulfill(json=STUDIO_DRAFT))
        page.goto(f"{server}/#/studio")
        page.get_by_label("What should the test do?").fill("log in as demo")
        page.get_by_role("button", name="Write the steps").click()
        page.wait_for_selector("h3:has-text('Review the steps')", timeout=15_000)
        page.wait_for_timeout(300)
        if width == 1280:
            page.add_script_tag(path=str(AXE))
            violations = page.evaluate(
                "tags => axe.run(document, {runOnly: {type: 'tag', values: tags}}).then(r => r.violations)", WCAG_AA)
            assert [f"{v['id']} ({len(v['nodes'])}): {v['help']} {[n['html'][:120] for n in v['nodes']]}"
                    for v in violations] == []
        else:
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0
        page.close()


STAGE_KEYS = ["codebase", "analyze", "plan", "execute", "heal", "security", "unit", "fix", "report"]


def test_a_running_pipeline_shows_its_step_on_projects(server, browser):
    """A running run is one line on Projects: which step it is on, the run's trace, and a way to stop it."""
    statuses = ["done", "done", "done", "running", "pending", "pending", "pending", "pending", "pending"]
    run = {"id": 7, "project_id": 1, "project_name": "Shop", "status": "running", "trigger": "manual",
           "created_at": "2026-10-24T10:00:00Z", "started_at": "2026-10-24T10:00:00Z", "finished_at": None,
           "stages": [{"key": k, "label": k.title(), "status": st, "detail": None} for k, st in zip(STAGE_KEYS, statuses, strict=True)],
           "summary": None, "tests": [], "regressions": []}
    page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
    page.route("**/api/pipelines/runs?*", lambda r: r.fulfill(json=[run]))
    page.goto(f"{server}/#/autopilot")
    page.wait_for_selector(".run-sheet")
    assert "Testing Shop: step 4 of 9, Execute" in page.locator(".run-sheet").inner_text()
    assert page.locator(".run-sheet").get_by_role("button", name="Cancel run").count() == 1
    assert page.locator(".run-sheet").get_by_role("button", name="Open run #7").count() == 1
    page.close()


PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0f01f0005000201e2d6a3"
    "c00000000049454e44ae426082")


def test_run_page_shows_steps_healing_and_screenshots(server, browser):
    run = {"id": 9, "project_id": 1, "project_name": "Shop", "status": "passed", "trigger": "schedule",
           "created_at": "2026-10-24T10:00:00Z", "started_at": "2026-10-24T10:00:00Z", "finished_at": "2026-10-24T10:02:00Z",
           "stages": [{"key": k, "label": k.title(), "status": "done", "detail": None} for k in STAGE_KEYS],
           "summary": {"total": 1, "passed": 1, "failed": 0, "healed": 1, "flaky": 1, "findings": None},
           "tests": [{"test_case_id": 3, "name": "Scenario: log in", "execution_id": 41, "status": "HEALED",
                      "healed": True, "flaky": True, "error": None}],
           "regressions": []}
    execution = {"id": 41, "test_case_id": 3, "status": "HEALED", "duration_ms": 900, "created_at": "2026-10-24T10:00:00Z",
                 "trace": "local-dev/executions/41/trace.zip",
                 "steps": [{"step_id": "open", "description": "Open https://shop.example/", "status": "passed", "duration_ms": 300},
                           {"step_id": "login", "description": 'Click "Log in" button', "status": "healed", "duration_ms": 600,
                            "locator": "#login-btn", "screenshot": "local-dev/executions/41/login/screenshot.png",
                            "healing": {"original_locator": "[data-testid=login]", "selected_locator": "#login-btn",
                                        "strategy": "fingerprint", "confidence": 0.87,
                                        "candidates": [{"locator": "#login-btn", "score": 0.87}, {"locator": "button", "score": 0.4}]}}]}
    page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/pipelines/runs/9", lambda r: r.fulfill(json=run))
    page.route("**/api/test-executions/41", lambda r: r.fulfill(json=execution))
    page.route("**/api/test-executions/41/artifact?*", lambda r: r.fulfill(body=PNG_1PX, content_type="image/png"))
    page.goto(f"{server}/#/runs/9/41")
    page.wait_for_selector(".step-list")

    assert page.locator(".step").count() == 2
    heal = page.locator(".heal-box")
    assert "[data-testid=login]" in heal.inner_text() and "#login-btn" in heal.inner_text() and "87%" in heal.inner_text()
    page.wait_for_selector(".shot img")
    assert page.locator(".shot img").evaluate("img => img.complete && img.naturalWidth > 0")
    assert page.locator(".verdict-word.flaky").count() >= 1
    assert page.get_by_role("button", name="Trace").count() == 1

    page.add_script_tag(path=str(AXE))
    violations = page.evaluate("tags => axe.run(document, {runOnly: {type: 'tag', values: tags}}).then(r => r.violations)", WCAG_AA)
    assert [f"{v['id']} {[n['target'] for n in v['nodes']]}: {v['help']}" for v in violations] == []

    page.locator(".shot").click()
    assert page.locator("dialog.lightbox[open]").count() == 1
    page.keyboard.press("Escape")
    assert errors == []
    page.close()


def test_fix_patch_is_shown_as_a_reviewable_diff(server, browser):
    target = "http://127.0.0.1:9/"
    finding = {"key": "k1", "check_id": "SEC-HDR-FRAME", "severity": "medium", "title": "Page can be framed",
               "status": "open", "target_url": target, "component": target, "evidence": [], "root_cause": "x",
               "recommendation": "Send X-Frame-Options", "confidence": 0.9, "first_seen": "2026-10-24T10:00:00Z",
               "last_seen": "2026-10-24T10:00:00Z",
               "remediation": {"kind": "header", "summary": "s", "diff": [{"kind": "added", "text": "X-Frame-Options: DENY"}], "snippets": {}}}
    patch = {"id": 3, "target_url": target, "repo": "https://github.com/acme/shop", "commit": "abc1234",
             "frameworks": ["fastapi"], "created_at": "2026-10-24T10:00:00Z",
             "applied": [{"check_id": "SEC-HDR-FRAME", "file": "app/main.py", "how": "HTTP middleware sets X-Frame-Options"}],
             "manual": [{"check_id": "SEC-TRANSPORT-HTTP", "reason": "Serve the site over HTTPS."}],
             "files": [{"path": "app/main.py", "verified": True, "check_note": None,
                        "diff": "--- a/app/main.py\n+++ b/app/main.py\n@@ -1,2 +1,3 @@\n app = FastAPI()\n+# fix\n x = 1\n"}],
             "patch": "..."}
    page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/security/findings", lambda r: r.fulfill(json=[finding]))
    page.route("**/api/security/patches?*", lambda r: r.fulfill(json=[patch]))
    page.goto(f"{server}/#/security/remediation")
    page.wait_for_selector(".udiff")
    assert page.locator(".ud-add").inner_text().strip() == "+# fix"
    assert "Serve the site over HTTPS." in page.locator("#patch-title").locator("xpath=ancestor::section").inner_text()
    assert page.get_by_role("button", name="Download .patch").count() == 1

    page.add_script_tag(path=str(AXE))
    violations = page.evaluate("tags => axe.run(document, {runOnly: {type: 'tag', values: tags}}).then(r => r.violations)", WCAG_AA)
    assert [f"{v['id']} {[n['target'] for n in v['nodes']]}" for v in violations] == []
    assert errors == []
    page.close()


def test_deployments_show_their_steps(server, browser):
    steps = [{"key": "deploy", "label": "Deploy", "status": "done", "detail": "api.render.com accepted it (HTTP 200) · commit bbbbbbb"},
             {"key": "health", "label": "Health check", "status": "done", "detail": "Healthy 3 times in a row after the page changed (80 ms)"},
             {"key": "smoke", "label": "Smoke tests", "status": "failed", "detail": "0 of 1 passed: Smoke: Shop (Timeout)"},
             {"key": "rollback", "label": "Rollback", "status": "done", "detail": "redeploy of last verified commit aaaaaaa"}]
    dep = {"id": 4, "project_id": 1, "project_name": "Shop", "status": "rolled_back", "trigger": "pipeline", "run_id": 9,
           "commit": "b" * 40, "rollback_to": "a" * 40, "error": "Smoke tests failed", "steps": steps,
           "health": [{"ok": True, "ms": 80}, {"ok": True, "ms": 90}, {"ok": False, "ms": 0}, {"ok": True, "ms": 70}],
           "created_at": "2026-10-24T10:00:00Z", "finished_at": "2026-10-24T10:05:00Z"}
    page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/pipelines/deployments?*", lambda r: r.fulfill(json=[dep]))
    page.goto(f"{server}/#/security/validation")
    page.wait_for_selector("#deploy-title")
    card = page.locator("section:has(#deploy-title)")
    assert "rolled back" in card.inner_text().lower() and "redeploy of last verified commit" in card.inner_text()
    assert card.locator(".stage-item.failed").count() == 1

    page.add_script_tag(path=str(AXE))
    violations = page.evaluate("tags => axe.run(document, {runOnly: {type: 'tag', values: tags}}).then(r => r.violations)", WCAG_AA)
    assert [f"{v['id']} {[n['target'] for n in v['nodes']]}" for v in violations] == []

    assert errors == []
    page.close()


def test_the_dashboard_runs_under_its_own_content_security_policy(server, browser):
    """No CSP violations while the real dashboard loads and navigates (CSP not bypassed)."""
    page = browser.new_page()
    violations: list[str] = []
    page.on("console", lambda m: violations.append(m.text) if "Content Security Policy" in m.text else None)
    page.on("pageerror", lambda e: violations.append(str(e)))
    for route in ("", "autopilot", "runs", "healing", "security/remediation", "studio", "profile", "privacy"):
        page.goto(f"{server}/#/{route}")
        page.wait_for_timeout(800)
    assert "content-security-policy" in page.evaluate("() => fetch('/api/health').then(r => [...r.headers.keys()].join(','))")
    assert violations == []
    page.close()


def test_fix_patch_opens_a_pull_request(server, browser):
    target = "http://127.0.0.1:9/"
    finding = {"key": "k1", "check_id": "SEC-HDR-FRAME", "severity": "medium", "title": "Page can be framed",
               "status": "open", "target_url": target, "component": target, "evidence": [], "root_cause": "x",
               "recommendation": "Send X-Frame-Options", "confidence": 0.9, "first_seen": "2026-10-24T10:00:00Z",
               "last_seen": "2026-10-24T10:00:00Z", "remediation": {"kind": "header", "summary": "s", "diff": [], "snippets": {}}}
    patch = {"id": 5, "target_url": target, "repo": "https://github.com/acme/shop", "commit": "b" * 40, "github": True,
             "pull_request": None, "frameworks": ["fastapi"], "created_at": "2026-10-24T10:00:00Z", "manual": [],
             "applied": [{"check_id": "SEC-HDR-FRAME", "file": "app/main.py", "how": "HTTP middleware sets X-Frame-Options"}],
             "files": [{"path": "app/main.py", "verified": True, "check_note": None,
                        "diff": "--- a/app/main.py\n+++ b/app/main.py\n@@ -1 +1,2 @@\n app = FastAPI()\n+# fix\n"}], "patch": "..."}
    page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/security/findings", lambda r: r.fulfill(json=[finding]))
    page.route("**/api/security/patches?*", lambda r: r.fulfill(json=[patch]))
    page.route("**/api/security/patches/5/pull-request",
               lambda r: r.fulfill(status=201, json={"url": "https://github.com/acme/shop/pull/12", "number": 12,
                                                    "branch": "testsphere/fix-5", "base": "main"}))
    page.goto(f"{server}/#/security/remediation")
    page.get_by_role("button", name="Open pull request").click()
    link = page.get_by_role("link", name="Pull request #12")
    link.wait_for()
    assert link.get_attribute("href") == "https://github.com/acme/shop/pull/12"
    assert "bbbbbbb" in page.locator("#patch-title").locator("xpath=ancestor::section").inner_text()
    assert errors == []
    page.close()


def test_run_page_explains_failures_summarises_the_run_and_shares_its_report(server, browser):
    diagnosis = {"kind": "ASSERTION_FAILURE", "label": "Check did not hold", "confidence": "high",
                 "explanation": "The expected application state does not match the observed state.",
                 "expected": "/hospital/", "actual": "https://carelink.example/",
                 "next_step": "Compare expected and actual: wrong content is an app bug; an outdated path means the check needs updating."}
    run = {"id": 52, "project_id": 1, "project_name": "CareLink", "status": "passed", "trigger": "manual",
           "created_at": "2026-10-31T05:00:00Z", "started_at": "2026-10-31T05:00:00Z", "finished_at": "2026-10-31T05:04:00Z",
           "stages": [{"key": k, "label": k.title(), "status": "done", "detail": None} for k in STAGE_KEYS],
           "summary": {"total": 2, "passed": 1, "failed": 0, "quarantined_failed": 1, "healed": 0, "flaky": 0, "findings": None,
                       "narrative": ["1 of 2 tests passed (50%).", "Nothing that passed in run #50 fails now.",
                                     "Verdict: the app looks healthy, but review the quarantined failures."]},
           "tests": [{"test_case_id": 1, "name": "Smoke: CareLink", "execution_id": 61, "status": "PASSED", "category": "smoke"},
                     {"test_case_id": 2, "name": "AI: Navigate to Hospital portal", "execution_id": 62, "status": "FAILED",
                      "category": "ai", "quarantined": True, "diagnosis": diagnosis,
                      "error": "assert_url failed: expected '/hospital/' in 'https://carelink.example/'"}],
           "regressions": []}
    execution = {"id": 62, "test_case_id": 2, "status": "FAILED", "duration_ms": 5100, "created_at": "2026-10-31T05:01:00Z",
                 "diagnosis": diagnosis, "steps": [{"step_id": "s1", "description": "URL contains '/hospital/'", "status": "failed",
                                                     "error": "assert_url failed: expected '/hospital/' in 'https://carelink.example/'"}]}
    shares: list[dict] = []

    def share_route(route):
        if route.request.method == "POST":
            link = {"id": 1, "run_id": 52, "created_at": "2026-10-31T05:05:00Z", "expires_at": "2026-11-07T05:05:00Z",
                    "revoked": False, "active": True, "created_by": "Krishna", "url": "https://testsphere.example/api/shared/abc"}
            shares.append(link)
            return route.fulfill(status=201, json=link)
        return route.fulfill(json=[{k: v for k, v in s.items() if k != "url"} for s in shares])

    page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/pipelines/runs/52", lambda r: r.fulfill(json=run))
    page.route("**/api/test-executions/62", lambda r: r.fulfill(json=execution))
    page.route("**/api/pipelines/runs/52/shares", share_route)
    page.route("**/api/pipelines/shares/1", lambda r: r.fulfill(status=204, body=""))
    page.goto(f"{server}/#/runs/52/62")
    page.wait_for_selector(".diagnosis")

    # A passed run with a quarantined failure is not "all passed"
    assert page.locator(".run-headline").inner_text() == "1 of 2 tests passed"
    assert "Nothing that passed in run #50 fails now." in page.locator(".run-summary").first.inner_text()
    why = page.locator(".diagnosis").inner_text()
    assert "Check did not hold" in why and "high confidence" in why and "/hospital/" in why and "Next step:" in why
    assert page.get_by_role("button", name="PDF report").count() == 1

    page.get_by_role("button", name="Create read-only link").click()
    page.wait_for_selector("#share-url")
    assert page.locator("#share-url").input_value() == "https://testsphere.example/api/shared/abc"
    assert "expires" in page.locator("section[aria-labelledby=share-title]").inner_text()

    page.add_script_tag(path=str(AXE))
    violations = page.evaluate("tags => axe.run(document, {runOnly: {type: 'tag', values: tags}}).then(r => r.violations)", WCAG_AA)
    assert [f"{v['id']} {[n['target'] for n in v['nodes']]}: {v['help']}" for v in violations] == []
    if os.getenv("E2E_SCREENSHOT_DIR"):
        page.screenshot(path=os.path.join(os.environ["E2E_SCREENSHOT_DIR"], "run-page.png"), full_page=True)

    page.once("dialog", lambda d: d.accept())  # revoking asks first
    page.get_by_role("button", name="Revoke link 1").click()
    page.wait_for_selector("#share-url", state="detached")
    assert errors == []
    page.close()
