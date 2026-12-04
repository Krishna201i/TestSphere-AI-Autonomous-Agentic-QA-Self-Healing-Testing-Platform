"""
TestSphere-AI — Test Studio: tests written in plain English.

A user describes a test ("log in as demo / secret, add the backpack to the
cart, check the cart shows 1").  This module

* asks the model (Groq or any configured provider) to turn the description
  into the platform's stored steps, given the live page's elements; with no
  real model, or when the model fails, the rule-based goal planner answers;
* checks every step against the page before anything runs, and says how each
  one will find its element (``status``):

    found       the element is on the analyzed page
    text        found by its visible text when the test runs (a later page)
    page        needs no element (open a page, check the URL, reload ...)
    unverified  a selector the analysis did not see: kept, but the test is
                saved quarantined (it reports, it cannot fail a run)
    invalid     cannot run as written (unknown action, missing value, a page
                on another site): the test cannot be saved

* exports a saved test as a Playwright ``.spec.ts`` file.

Steps are data the engine interprets, never code: a model that is fooled by
the page (the page text is fenced as untrusted) can only propose steps from a
fixed vocabulary, on the project's own site, which the user reviews.
"""

from __future__ import annotations

import itertools
import json
import logging
import re
from typing import Any
from urllib.parse import urljoin, urlparse

logger = logging.getLogger(__name__)

MAX_STEPS = 60  # a description at MAX_INSTRUCTION length can need about 50
MAX_INSTRUCTION = 2000
MAX_VALUE = 2000
MAX_TARGET = 500
MAX_PROMPT_ELEMENTS = 40

# Stored actions the engine runs (app/orchestration/orchestrator.py parse_stored_steps)
ACTIONS: dict[str, str] = {
    "NAVIGATE": "open a page of the site (value: path or URL on the same site)",
    "CLICK": "click an element",
    "FILL": "type value into a field",
    "PRESS": "press a key (value: e.g. Enter); target optional",
    "SELECT": "choose value in a dropdown",
    "CHECK": "tick a checkbox",
    "UNCHECK": "untick a checkbox",
    "HOVER": "move the mouse over an element",
    "WAIT": "wait (value: milliseconds, or empty to let the page settle)",
    "RELOAD": "reload the page",
    "GO_BACK": "go back in history",
    "ASSERT_VISIBLE": "the element is shown",
    "ASSERT_HIDDEN": "the element is not shown",
    "ASSERT_CONTAINS_TEXT": "the element's text contains value",
    "ASSERT_HAS_TEXT": "the element's text is exactly value",
    "ASSERT_VALUE": "the field's value is exactly value",
    "ASSERT_URL": "the page URL contains value",
    "ASSERT_URL_EQUALS": "the page URL is exactly value",
}
_NEEDS_TARGET = {"CLICK", "FILL", "SELECT", "CHECK", "UNCHECK", "HOVER", "ASSERT_VISIBLE", "ASSERT_HIDDEN",
                 "ASSERT_CONTAINS_TEXT", "ASSERT_HAS_TEXT", "ASSERT_VALUE"}
_NEEDS_VALUE = {"FILL", "PRESS", "SELECT", "ASSERT_CONTAINS_TEXT", "ASSERT_HAS_TEXT", "ASSERT_VALUE",
                "ASSERT_URL", "ASSERT_URL_EQUALS"}
_NO_TARGET = {"NAVIGATE", "WAIT", "RELOAD", "GO_BACK", "ASSERT_URL", "ASSERT_URL_EQUALS"}
# Always present on a rendered page
_ANY_PAGE = {"body", "main", "h1", "title", "head > title"}
# Playwright resolves these by visible text when the step runs
_TEXT_SELECTOR = re.compile(r":has-text\(|:text\(|:text-is\(|:text-matches\(|^text=|^role=|^internal:(?:role|text|label|attr|testid)=", re.IGNORECASE)
# A heading found by its text: h2:has-text("...") or :is(h1,h2):has-text("...")
_HEADING_TEXT = re.compile(r'^(?:(h[1-6])|:is\(\s*(h[1-6](?:\s*,\s*h[1-6])*)\s*\)):has-text\("((?:[^"\\]|\\.)*)"\)$',
                           re.IGNORECASE)
_ALIASES = {"GOTO": "NAVIGATE", "OPEN": "NAVIGATE", "TYPE": "FILL", "ENTER": "FILL", "TAP": "CLICK",
            "WAIT_FOR": "WAIT", "BACK": "GO_BACK", "ASSERT_TEXT": "ASSERT_CONTAINS_TEXT",
            "ASSERT_NOT_VISIBLE": "ASSERT_HIDDEN", "ELEMENT_VISIBLE": "ASSERT_VISIBLE",
            "ELEMENT_NOT_VISIBLE": "ASSERT_HIDDEN", "ELEMENT_CONTAINS_TEXT": "ASSERT_CONTAINS_TEXT",
            "ELEMENT_HAS_TEXT": "ASSERT_HAS_TEXT", "URL_CONTAINS": "ASSERT_URL", "URL_EQUALS": "ASSERT_URL_EQUALS",
            "VALUE_EQUALS": "ASSERT_VALUE"}


# ---------------------------------------------------------------------------
# Checking steps against the page
# ---------------------------------------------------------------------------


def known_selectors(analysis: dict[str, Any]) -> set[str]:
    """Selectors of the elements the analysis found on the page."""
    inv = analysis.get("elements_inventory") or {}
    return {e["selector"] for e in [*(inv.get("inputs") or []), *(inv.get("buttons") or [])]
            if isinstance(e, dict) and e.get("selector")} | _ANY_PAGE


def _same_site(url: str, base_url: str) -> bool:
    a, b = urlparse(url), urlparse(base_url)
    return a.scheme in ("http", "https") and (a.hostname or "").lower() == (b.hostname or "").lower() \
        and (a.port or None) == (b.port or None)


def _selector(value: Any) -> str | None:
    """A target as one line, or None."""
    if value is None:
        return None
    return " ".join(str(value).split())[:MAX_TARGET] or None


def check_steps(raw_steps: list[Any], analysis: dict[str, Any], base_url: str) -> list[dict[str, Any]]:
    """*raw_steps* in the stored shape, numbered, each with ``status`` and ``note``.

    Never raises for a bad step: it is returned ``invalid`` with the reason,
    so the user sees every problem at once.
    """
    known = known_selectors(analysis)
    out: list[dict[str, Any]] = []
    for raw in list(raw_steps or [])[:MAX_STEPS]:
        s = raw if isinstance(raw, dict) else {}
        action = re.sub(r"[\s-]+", "_", str(s.get("action") or "").strip().upper())
        action = _ALIASES.get(action, action)
        target = _selector(s.get("target"))
        value = s.get("value")
        value = None if value is None else str(value)[:MAX_VALUE]
        description = str(s.get("description") or "").strip()[:300]
        step = {"step_number": len(out) + 1, "action": action, "target": target, "value": value,
                "description": description, "status": "page", "note": None}
        out.append(step)

        if action not in ACTIONS:
            step.update(status="invalid", note=f"Unknown action '{action or '(none)'}'.")
            continue
        if action in _NO_TARGET:
            step["target"] = None
        if action in _NEEDS_TARGET and not target:
            step.update(status="invalid", note="This action needs an element (target).")
            continue
        if action in _NEEDS_VALUE and (value is None or (value.strip() == "" and action != "FILL")):
            step.update(status="invalid", note="This action needs a value.")
            continue
        if action == "NAVIGATE":
            url = urljoin(base_url, (value or "").strip() or base_url)
            if not _same_site(url, base_url):
                step.update(status="invalid", note="Tests stay on the project's site: open a page of it.")
                continue
            step["value"] = url
        if action == "WAIT" and value and not value.strip().isdigit():
            step.update(status="invalid", note="WAIT takes a number of milliseconds (or nothing).")
            continue
        if not step["description"]:
            step["description"] = _describe(step)

        if action in _NO_TARGET or (action == "PRESS" and not target):
            step["status"] = "page"
        elif target in known:
            step["status"] = "found"
        elif _TEXT_SELECTOR.search(target or ""):
            fixed = _heading_on_page(target, analysis)
            if fixed:
                step["target"], note = fixed
                step.update(status="text", note=note)
            else:
                step.update(status="text", note="Found by its visible text when the test runs.")
        else:
            step.update(status="unverified",
                        note="Not seen on the analyzed page; the test is saved quarantined until you trust it.")
    return out


def _heading_on_page(target: str, analysis: dict[str, Any]) -> tuple[str, str] | None:
    """*target* naming the heading tag the page uses, and why, when it names another one.

    A model reads "a heading" and guesses h1 for the page's h2 tagline; that check can
    never pass. Text no heading of this page shows is left alone: a later page may."""
    match = _HEADING_TEXT.match(target)
    headings = (analysis.get("elements_inventory") or {}).get("heading_tags") or []
    if not match or not headings:
        return None
    named = {t.strip().lower() for t in (match.group(1) or match.group(2)).split(",")}
    needle = match.group(3).replace('\\"', '"').replace("\\\\", "\\").casefold()
    shown = sorted({h["tag"] for h in headings if needle in " ".join(str(h.get("text", "")).split()).casefold()})
    if not shown or named & set(shown):
        return None
    tag = shown[0] if len(shown) == 1 else f":is({','.join(shown)})"
    note = (f"The page shows this text in {' / '.join(f'<{t}>' for t in shown)}, not "
            f"{' / '.join(f'<{t}>' for t in sorted(named))}: the check now looks there.")
    return f'{tag}:has-text("{match.group(3)}")', note


def _describe(step: dict[str, Any]) -> str:
    action, target, value = step["action"], step.get("target"), step.get("value")
    verb = action.replace("ASSERT_", "check ").replace("_", " ").lower()
    parts = [verb, target or "", f"'{value[:60]}'" if value else ""]
    return " ".join(p for p in parts if p)


def blocking(steps: list[dict[str, Any]]) -> list[str]:
    """Why these steps cannot be saved ([] when they can)."""
    problems = [f"Step {s['step_number']}: {s['note']}" for s in steps if s["status"] == "invalid"]
    if not steps:
        problems.append("A test needs at least one step.")
    elif not any(s["action"].startswith("ASSERT_") for s in steps):
        problems.append("Add at least one check (an ASSERT_ step): a test without one cannot fail.")
    return problems


def stored_steps(steps: list[dict[str, Any]], base_url: str) -> list[dict[str, Any]]:
    """Checked steps as stored (and run): the test starts by opening *base_url*."""
    plain = [{k: s[k] for k in ("action", "target", "value", "description")} for s in steps]
    if not plain or plain[0]["action"] != "NAVIGATE":
        plain.insert(0, {"action": "NAVIGATE", "target": None, "value": base_url, "description": f"Open {base_url}"})
    return [{"step_number": i, **s} for i, s in enumerate(plain, start=1)]


def needs_quarantine(steps: list[dict[str, Any]]) -> bool:
    return any(s["status"] == "unverified" for s in steps)


# ---------------------------------------------------------------------------
# Plain English -> steps
# ---------------------------------------------------------------------------

SYSTEM = (
    "You turn a tester's plain-English description into steps of an automated browser test for TestSphere. "
    "Answer with ONLY one JSON object:\n"
    '{"name": "short test name", "steps": [{"action": "...", "target": "...", "value": "...", '
    '"description": "what the step does, in plain words"}], "not_covered": ["parts you could not turn into steps"]}\n'
    "Actions (nothing else is allowed):\n"
    + "\n".join(f"- {a}: {d}" for a, d in ACTIONS.items())
    + "\nRules:\n"
    "- The test already starts on the page described below; do not open it again.\n"
    "- For an element of THIS page, copy its selector exactly from the element list. Never invent ids or classes.\n"
    "- For an element on a page reached later, use a text selector, e.g. "
    ':is(button,a,[role=button]):has-text("Add to cart") or :is(h1,h2,h3):has-text("Products").\n'
    '- To check that text appears anywhere, use ASSERT_CONTAINS_TEXT with target "body".\n'
    "- After every action that should change something (submit, add, delete, log in), add a check that proves it did.\n"
    "- Use only values the description gives. Never invent passwords or user names: if one is needed and "
    "not given, put that part in not_covered.\n"
    "- At most 25 steps. If part of the description cannot be done with these actions, put it in not_covered "
    "instead of guessing.\n"
)


def element_list(analysis: dict[str, Any]) -> str:
    """The page's elements for the prompt (text from the site: fenced as untrusted by the caller)."""
    inv = analysis.get("elements_inventory") or {}
    lines: list[str] = []
    for i in (inv.get("inputs") or [])[:MAX_PROMPT_ELEMENTS]:
        bits = [f"type={i.get('type') or 'text'}"] + [f"{k}={str(i[k])[:40]}" for k in ("name", "placeholder", "label")
                                                    if i.get(k)]
        lines.append(f"input  selector={i['selector']}  " + " ".join(bits))
    for b in (inv.get("buttons") or [])[:MAX_PROMPT_ELEMENTS]:
        if b.get("selector"):
            lines.append(f"button selector={b['selector']}  text={str(b.get('text') or '')[:50]}")
    # With its tag: told only "heading", a model guesses h1 for an h2
    for h in (inv.get("heading_tags") or [{"tag": "heading", "text": h} for h in inv.get("headings") or []])[:6]:
        lines.append(f"{h['tag']} text={str(h['text'])[:60]}")
    return "\n".join(lines) or "(no form fields or buttons found)"


def build_prompt(instruction: str, analysis: dict[str, Any], *, part: tuple[int, int] = (1, 1),
                 earlier: str = "") -> str:
    """The prompt for *instruction*, or for part ``part[0]`` of ``part[1]`` of a longer
    one, told what the *earlier* parts of the description do before it."""
    from agents.llm.untrusted import fence

    page = f"URL: {analysis.get('url')}\nTitle: {analysis.get('page_title') or ''}\n\nElements:\n{element_list(analysis)}"
    which = f" (part {part[0]} of {part[1]}: turn only this part into steps)" if part[1] > 1 else ""
    prompt = f"Test description from the user{which}:\n{instruction.strip()[:MAX_INSTRUCTION]}\n\n"
    if earlier:
        prompt += ("What the test does before this part (written as steps separately; do not repeat it). "
                   "Continue from where it leaves the browser, which may be on another page by now:\n"
                   f"{earlier.strip()}\n\n")
    return prompt + f"The page the test starts on:\n{fence('page', page)}"


# A description longer than this is drafted in parts, asked at the same time:
# one answer for all of it can outgrow the model's token limit, and a slow model
# writes three short answers in parallel faster than one long one
PART_CHARS = 600
_QUOTES = '"“”'


def _cuts(text: str, marks: str) -> list[int]:
    """Where *text* may be cut: after one of *marks* followed by white space, or after
    a line break; never inside quotes (unless the quotes do not pair up)."""
    paired = text.count('"') % 2 == 0 and text.count("“") == text.count("”")
    cuts, quoted = [], False
    for i, ch in enumerate(text[:-1]):
        if paired and ch in _QUOTES:
            quoted = (not quoted) if ch == '"' else ch == "“"
        elif not quoted and (ch == "\n" or (ch in marks and text[i + 1].isspace())):
            cuts.append(i + 1)
    return cuts


def _pieces(text: str, marks: str) -> list[str]:
    bounds = [0, *_cuts(text, marks), len(text)]
    return [piece for a, b in itertools.pairwise(bounds) if (piece := text[a:b].strip())]


def split_description(text: str, limit: int = PART_CHARS) -> list[str]:
    """*text* as parts of at most *limit* characters, cut between sentences.  A single
    sentence longer than *limit* is a part of its own (``halve`` cuts it if it must)."""
    text = text.strip()
    if len(text) <= limit:
        return [text]
    parts, current = [], ""
    for sentence in _pieces(text, ".!?"):
        if current and len(current) + 1 + len(sentence) > limit:
            parts.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    return [*parts, current]


def halve(text: str) -> tuple[str, str] | None:
    """*text* cut in two near its middle, between sentences, else between clauses; None if it cannot be."""
    for marks in (".!?", ",;"):
        if cuts := _cuts(text, marks):
            middle = min(cuts, key=lambda cut: abs(cut - len(text) / 2))
            return text[:middle].strip(), text[middle:].strip()
    return None


def parse_answer(data: Any) -> tuple[str, list[Any], list[str]]:
    """(name, raw steps, not covered) from the model's JSON; tolerant of shapes models use."""
    if not isinstance(data, dict):
        return "", [], []
    steps = data.get("steps") or data.get("test_steps") or []
    if isinstance(data.get("test"), dict):
        steps = steps or data["test"].get("steps") or []
    not_covered = data.get("not_covered") or data.get("unsupported") or []
    return (str(data.get("name") or "").strip()[:120], steps if isinstance(steps, list) else [],
            [str(x)[:200] for x in not_covered if x] if isinstance(not_covered, list) else [])


class NoStepsError(ValueError):
    """The model answered, but with no steps."""


def _step_words(step: Any) -> str:
    if not isinstance(step, dict):
        return str(step)[:200]
    words = step.get("description") or " ".join(str(step.get(k) or "") for k in ("action", "target", "value"))
    return str(words).strip()[:200]


Answer = tuple[str, list[Any], list[str]]  # (name, raw steps, not covered) of one part


async def _all_of(*aws: Any) -> list[Any]:
    """Results of *aws*, run together; each finishes (the shared deadline bounds them)
    before the first failure, if any, is raised: no request is left running unawaited."""
    import asyncio

    results = await asyncio.gather(*aws, return_exceptions=True)
    if failure := next((r for r in results if isinstance(r, BaseException)), None):
        raise failure
    return results


async def draft_with_model(instruction: str, analysis: dict[str, Any], llm: Any, *, timeout: float) -> dict[str, Any]:
    """Steps for *instruction* from the model.

    A long description is split into parts (``split_description``) asked at the
    same time, each told what the earlier parts do; their steps are joined in the
    description's order.  A part whose answer is cut off even with the client's
    larger retry is halved and asked again, down to one clause.  A part that still
    fails is listed in not_covered with the reason, and the others are kept; only
    when every part fails is the first failure raised.  All share *timeout*.  Steps
    past ``MAX_STEPS`` are listed in not_covered."""
    import asyncio

    from agents.llm import deadline
    from agents.llm.exceptions import LLMTruncatedError
    from agents.llm.schemas import LLMRequest
    from agents.llm.untrusted import UNTRUSTED_RULE

    async def ask(part: str, position: tuple[int, int], earlier: str) -> list[Answer]:
        request = LLMRequest(prompt=build_prompt(part, analysis, part=position, earlier=earlier),
                             system_instruction=f"{SYSTEM}\n{UNTRUSTED_RULE}", temperature=0.1, max_tokens=1800,
                             reasoning="low")
        try:
            return [parse_answer(await asyncio.wait_for(llm.generate_json(request),
                                                        timeout=max(deadline.remaining(), 0)))]
        except LLMTruncatedError:
            if (halves := halve(part)) is None:
                raise
            first, second = await _all_of(ask(halves[0], position, earlier),
                                          ask(halves[1], position, f"{earlier} {halves[0]}"))
            return first + second

    parts = split_description(instruction)
    with deadline.within(timeout):
        results = await asyncio.gather(*(ask(part, (n, len(parts)), " ".join(parts[:n - 1]))
                                         for n, part in enumerate(parts, 1)), return_exceptions=True)
    failures = [r for r in results if isinstance(r, BaseException)]
    if any(not isinstance(f, Exception) for f in failures) or len(failures) == len(results):
        raise failures[0]  # cancelled, or nothing drafted: the rule-based planner answers instead

    name, steps, not_covered = "", [], []
    for part, result in zip(parts, results, strict=True):
        if isinstance(result, Exception):
            logger.warning("Test Studio: part of a description not drafted: %s: %s", type(result).__name__, result)
            not_covered.append(f"Not drafted ({model_failure(result, timeout=timeout)}): {part}")
            continue
        for part_name, part_steps, part_not_covered in result:
            name = name or part_name
            steps += part_steps
            not_covered += part_not_covered
    if not steps:
        raise NoStepsError("the model returned no steps")
    over = [f"Past the {MAX_STEPS}-step limit of one test: {_step_words(s)}" for s in steps[MAX_STEPS:]]
    return {"name": name, "steps": steps[:MAX_STEPS], "not_covered": not_covered + over}


def model_failure(exc: BaseException, *, timeout: float) -> str:
    """Why asking the model failed, in words a tester can act on."""
    from agents.llm import exceptions as llm_errors

    reasons: list[tuple[type[BaseException] | tuple[type[BaseException], ...], str]] = [
        (llm_errors.LLMTruncatedError, "The AI's answer was cut off by its length limit, even after the request was "
                                       "split into smaller parts; shorter sentences usually fix it."),
        (llm_errors.LLMResponseError, "The AI answered in a form TestSphere could not read."),
        ((TimeoutError, llm_errors.LLMTimeoutError), f"The AI took longer than {timeout:.0f} s to answer."),
        (llm_errors.LLMRateLimitError, "The AI service is busy (its rate limit was reached); try again in a minute."),
        (llm_errors.LLMBudgetExceededError, "This server's AI budget is used up for now."),
        (llm_errors.LLMAuthenticationError, "The AI service refused this server's credentials; the administrator "
                                            "must update the API key."),
        (llm_errors.LLMConfigurationError, "The AI service is not set up correctly on this server."),
        ((llm_errors.LLMConnectionError, llm_errors.LLMProviderError), "The AI service could not be reached or "
                                                                       "failed; try again shortly."),
        (NoStepsError, "The AI returned no steps for this description."),
        (llm_errors.LLMError, "The AI service failed."),
    ]
    return next((words for kinds, words in reasons if isinstance(exc, kinds)),
                "Something unexpected went wrong while asking the AI.")


def draft_with_rules(instruction: str, analysis: dict[str, Any]) -> dict[str, Any]:
    """The rule-based planner's steps for the same description (analysis made with it as the goal)."""
    case = analysis.get("synthesized_test_case") or {}
    steps = list(case.get("steps") or [])
    if steps and str(steps[0].get("action", "")).upper() == "NAVIGATE":
        steps = steps[1:]  # the opening of the analyzed page: stored_steps adds it back
    goal = case.get("goal") or {}
    return {"name": "", "steps": steps, "not_covered": list(goal.get("untested") or [])}


def default_name(instruction: str) -> str:
    words = re.sub(r"\s+", " ", instruction).strip()
    return (words[:1].upper() + words[1:80]).rstrip(" .,") or "Studio test"


# ---------------------------------------------------------------------------
# Export as a Playwright test
# ---------------------------------------------------------------------------


def _js(text: str | None) -> str:
    return json.dumps(text or "")


_TITLE_TARGETS = {"head > title", "title"}


def _relative(url: str | None, base_url: str | None) -> str | None:
    """*url* as a path when it is on *base_url*'s site, so an exported suite
    runs against whatever ``BASE_URL`` points at (staging, a preview deploy)."""
    if not url or not base_url:
        return url
    from urllib.parse import urlsplit

    u, b = urlsplit(url), urlsplit(base_url)
    if not u.netloc or (u.scheme, u.netloc.lower()) != (b.scheme, b.netloc.lower()):
        return url
    return (u.path or "/") + (f"?{u.query}" if u.query else "") + (f"#{u.fragment}" if u.fragment else "")


def to_playwright(name: str, steps: list[dict[str, Any]], *, base_url: str | None = None,
                  standalone: bool = True) -> str:
    """A saved test as a Playwright Test file (TypeScript).  With *base_url*,
    pages on that site are opened by path (the config's ``baseURL`` picks the
    host).  *standalone* False returns only the ``test(...)`` block, for a file
    holding several tests."""
    lines = (["import { test, expect } from '@playwright/test';", "",
              "// Exported from TestSphere AI. Self-healing applies when it runs in TestSphere, not here."]
             if standalone else [])
    lines.append(f"test({_js(name)}, async ({{ page }}) => {{")
    for s in steps:
        a, t, v = s.get("action"), s.get("target"), s.get("value")
        loc = f"page.locator({_js(t)})" + (".first()" if t and _TEXT_SELECTOR.search(t) else "")
        if t in _TITLE_TARGETS and a in ("ASSERT_CONTAINS_TEXT", "ASSERT_HAS_TEXT"):
            # <title> is never visible on the page: Playwright checks it as the page title
            pattern = re.escape(v or "") if a == "ASSERT_CONTAINS_TEXT" else f"^{re.escape(v or '')}$"
            note = str(s.get("description") or "").replace("\n", " ")[:120]
            lines += [f"  // {note}" if note else "", f"  await expect(page).toHaveTitle(new RegExp({_js(pattern)}));"]
            continue
        if a in ("NAVIGATE", "ASSERT_URL", "ASSERT_URL_EQUALS"):
            v = _relative(v, base_url)
        code = {
            "NAVIGATE": f"await page.goto({_js(v)});",
            "CLICK": f"await {loc}.click();",
            "FILL": f"await {loc}.fill({_js(v)});",
            "PRESS": f"await {loc}.press({_js(v)});" if t else f"await page.keyboard.press({_js(v)});",
            "SELECT": f"await {loc}.selectOption({_js(v)});",
            "CHECK": f"await {loc}.check();",
            "UNCHECK": f"await {loc}.uncheck();",
            "HOVER": f"await {loc}.hover();",
            "WAIT": f"await page.waitForTimeout({int(v)});" if (v or "").strip().isdigit()
                    else "await page.waitForLoadState('networkidle');",
            "RELOAD": "await page.reload();",
            "GO_BACK": "await page.goBack();",
            "ASSERT_VISIBLE": f"await expect({loc}).toBeVisible();",
            "ASSERT_HIDDEN": f"await expect({loc}).toBeHidden();",
            "ASSERT_CONTAINS_TEXT": f"await expect({loc}).toContainText({_js(v)});",
            "ASSERT_HAS_TEXT": f"await expect({loc}).toHaveText({_js(v)});",
            "ASSERT_VALUE": f"await expect({loc}).toHaveValue({_js(v)});",
            "ASSERT_URL": f"await expect(page).toHaveURL(new RegExp({_js(re.escape(v or ''))}));",
            "ASSERT_URL_EQUALS": f"await expect(page).toHaveURL({_js(v)});",
        }.get(str(a))
        if code is None:
            code = f"// Not exported: {a}"
        comment = str(s.get("description") or "").replace("\n", " ")[:120]
        lines.append(f"  // {comment}" if comment else "")
        lines.append(f"  {code}")
    lines.append("});")
    return "\n".join(line for line in lines if line != "") + ("\n" if standalone else "")
