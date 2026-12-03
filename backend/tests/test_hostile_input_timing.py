"""Pages, responses and repository files come from outside: no crafted input
may make a regex backtrack for long (one slow parse stalls the API for everyone)."""

import time
from types import SimpleNamespace

import httpx
import pytest

from app.services import url_analyzer
from app.services.url_analyzer import URLAnalyzerService
from ingestion import analyzer as ingest
from ingestion import vulns
from security.passive_scanner import PageSnapshot, check_error_disclosure

N = 100_000
LIMIT = 2.0  # seconds; before the fix each of these took minutes


def _within_limit(fn):
    start = time.perf_counter()
    result = fn()
    elapsed = time.perf_counter() - start
    assert elapsed < LIMIT, f"took {elapsed:.1f}s"
    return result


HOSTILE_PAGES = {
    "unclosed meta": "<meta " + " " * N,
    "unclosed input": "<input " + " " * N,
    "unclosed buttons": "<button>" * (N // 8),
    "unclosed form tag": "<form" + " " * N,
    "unclosed link": "<a " + " " * N,
    "links without a close": '<a href="x">' * (N // 12),
    "unclosed image": "<img " + " " * N,
    "start tags without an end": "<a " * (N // 3),
    "anchors never closed": "<a>" * (N // 3),
    "one long attribute name": "<input " + "a" * N + ">",
    "submit inputs without an end": '<input type="submit" ' * (N // 21),
}


@pytest.mark.parametrize("page", HOSTILE_PAGES.values(), ids=HOSTILE_PAGES.keys())
async def test_a_hostile_page_is_analyzed_quickly(monkeypatch, page):
    async def fetch(url, timeout, headers, wake=False):
        return SimpleNamespace(status_code=200, url=url, text=page, headers={"content-type": "text/html"}), True

    async def no_browser(cls, url, *, mark_hidden=False, storage_state=None):
        return None

    monkeypatch.setattr(url_analyzer, "get_verifying_first", fetch)
    monkeypatch.setattr(URLAnalyzerService, "_render_in_browser", classmethod(no_browser))
    start = time.perf_counter()
    await URLAnalyzerService.analyze_live_website("https://hostile.example/")
    assert time.perf_counter() - start < LIMIT


HOSTILE_BODIES = {
    "java": "Error:" + " " * N,
    "java, repeated": "Error: " * (N // 7),
    ".net": "[AException: ]" + " " * N,
    ".net, unclosed": "[AException: " * (N // 13),
    "node": "Error: x\n at " + "a (/" * (N // 4),
}


@pytest.mark.parametrize("body", HOSTILE_BODIES.values(), ids=HOSTILE_BODIES.keys())
def test_a_hostile_response_is_checked_for_stack_traces_quickly(body):
    snap = PageSnapshot("https://x.test/", "https://x.test/", 200, httpx.Headers(), body)
    assert _within_limit(lambda: check_error_disclosure(snap)) == []


def test_hostile_source_is_checked_for_guessable_tokens_quickly():
    assert _within_limit(lambda: ingest._auth_risks("token = f'" + "{" * N, "auth.py")) == []


@pytest.mark.parametrize("gomod", ["a." * (N // 2), "\n" * N + "x"], ids=["long module path", "blank lines"])
def test_a_hostile_go_mod_is_read_quickly(tmp_path, gomod):
    (tmp_path / "go.mod").write_text(gomod)
    _within_limit(lambda: ingest._dependencies(tmp_path))
    _within_limit(lambda: vulns.pinned_packages(tmp_path))


# What the linear patterns must still find


def test_stack_traces_are_still_recognised():
    def found(body):
        return check_error_disclosure(PageSnapshot("https://x.test/", "https://x.test/", 200, httpx.Headers(), body))

    assert found("java.lang.NullPointerException: boom\n\tat com.shop.Cart.add(Cart.java:42)")
    assert found("java.lang.IllegalStateException: closed at com.shop.Cart.add(Cart.java:42)")  # one line
    assert found("[NullReferenceException: Object reference not set]\n   <br/> Shop.Cart.Add(")
    assert found("TypeError: x is undefined\n    at add (/srv/app/cart.js:12:5)")


def test_guessable_tokens_are_still_found_in_any_placeholder():
    text = 'token = f"{prefix}-{user.id}"\n'
    assert [r.kind for r in ingest._auth_risks(text, "auth.py")] == ["Guessable session token"]


def test_go_mod_requirements_are_still_read(tmp_path):
    (tmp_path / "go.mod").write_text("module example.com/shop\n\ngo 1.22\n\nrequire (\n"
                                     "\tgithub.com/gin-gonic/gin v1.9.0\n\tgolang.org/x/text v0.14.0 // indirect\n)\n"
                                     "require github.com/google/uuid v1.6.0\n")
    pinned = {(p["name"], p["version"]) for p in vulns.pinned_packages(tmp_path)}
    assert pinned == {("github.com/gin-gonic/gin", "v1.9.0"), ("golang.org/x/text", "v0.14.0"),
                      ("github.com/google/uuid", "v1.6.0")}
    assert set(ingest._dependencies(tmp_path)["go"]) == {"github.com/gin-gonic/gin", "golang.org/x/text"}


def test_tags_are_still_extracted():
    page = ('<meta name="description" content="A shop">'
            '<form action="/buy" method="post"><input type="email" name="mail" placeholder="Email">'
            '<input type="submit" value="Buy"><button class="go">Go <b>now</b></button></form>'
            '<a class="nav" href="/cart">Cart</a><a href="#top">Top</a><img src="/logo.png" alt="Logo">')
    U = URLAnalyzerService
    assert [i["name"] for i in U._extract_inputs(page)] == ["mail", None]  # the submit input too
    assert {b["text"] for b in U._extract_buttons(page)} == {"Go now", "Buy"}
    assert [f["action"] for f in U._extract_forms(page)] == ["/buy"]
    assert U._extract_links(page, "shop.example") == ["/cart"]
    assert [d["href"] for d in U._extract_link_details(page)] == ["/cart"]
    assert [i["src"] for i in U._extract_images(page)] == ["/logo.png"]

