"""
TestSphere-AI — The goal explorer.

An AI agent reaches a written goal in a live browser, one action at a time:
each step it reads the page (``page_view``), the model picks one action,
the guardrails check it (``guardrails``) and it runs with the element's
recorded locator.  The model ends by naming an outcome check ("the URL
contains /patient/login", "the page shows Sign in"); the explorer verifies it
itself.  Only a verified exploration becomes a recording: ordinary stored
steps, plus the fallback locators the healer needs, that later runs replay
without the model.

Model trouble never fails a pipeline run: an unreadable answer costs a step,
and a rate limit, timeout or outage ends the exploration with a reason.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from agents.explorer import guardrails
from agents.explorer.page_view import PageElement, PageView, read_page
from agents.llm import deadline
from agents.llm.exceptions import LLMError, LLMResponseError
from agents.llm.schemas import LLMRequest
from agents.llm.untrusted import UNTRUSTED_RULE, fence

logger = logging.getLogger("testsphere.explorer")

MAX_STEPS = 15
MAX_BAD_ANSWERS = 2
ACTION_TIMEOUT_MS = 5_000

SYSTEM = """You test a web application by reaching a goal in a real browser, one action at a time.
Each turn you see the page (URL, title, visible text, numbered elements) and the actions taken so far.
Answer with one JSON object and nothing else:
{"reason": "<one short sentence>", "action": "<click|fill|select|check|uncheck|hover|press|goto|done|give_up>",
 "element": <element number, for click/fill/select/check/uncheck/hover>,
 "value": "<text to type, option to choose, key to press, or URL path for goto>",
 "check": {"type": "<url_contains|text_visible>", "value": "<text>"}}
Rules:
- One action per turn. Use only element numbers from the current list.
- Type only the values the goal provides; never invent data. Keys: Enter, Tab, Escape, ArrowDown, ArrowUp.
- Never delete, pay, buy, transfer, sign out or change settings unless the goal says so.
- When the goal is reached, answer "done" with a "check" that proves it on the current page:
  url_contains with part of the current URL, or text_visible with a short phrase from the visible text.
  Pick something the start page did not already show (not the site's name): it must prove the goal's result.
- If the goal cannot be reached, answer "give_up" and say why.
- """ + UNTRUSTED_RULE


@dataclass
class ExplorationResult:
    reached: bool
    steps: list[dict[str, Any]] = field(default_factory=list)          # stored-step format
    healing_targets: list[dict[str, Any]] = field(default_factory=list)  # fallbacks per recorded locator
    outcome: dict[str, str] | None = None
    notes: list[str] = field(default_factory=list)                     # what happened, step by step
    reason: str | None = None                                          # why it was not reached
    model_calls: int = 0


class GoalExplorer:
    """Reaches *goal* on a live page and records the verified steps."""

    def __init__(self, llm: Any, *, max_steps: int = MAX_STEPS, step_timeout: float = 60.0) -> None:
        self.llm = llm
        self.max_steps = max_steps
        self.step_timeout = step_timeout

    async def explore(self, page: Any, start_url: str, goal: str, values: dict[str, str] | None = None) -> ExplorationResult:
        # Second line of defence: a harmless-looking button can still send a
        # DELETE or POST /account/delete.  Every page of the context is covered.
        blocked: list[str] = []

        async def guard(route: Any) -> None:
            request = route.request
            try:
                body = request.post_data
            except Exception:  # noqa: BLE001 - a binary body (an upload) names no action
                body = None
            why = guardrails.request_reason(request.method, request.url, body, goal)
            if why:
                blocked.append(why)
                await route.abort("blockedbyclient")
            else:
                await route.fallback()

        await page.context.route("**/*", guard)
        try:
            return await self._explore(page, start_url, goal, values, blocked)
        finally:
            with contextlib.suppress(Exception):  # the browser may already be gone
                await page.context.unroute("**/*", guard)

    async def _explore(self, page: Any, start_url: str, goal: str, values: dict[str, str] | None,
                       blocked: list[str]) -> ExplorationResult:
        result = ExplorationResult(reached=False)
        allowed = {v for v in (values or {}).values() if v}
        await _open(page, start_url)
        result.steps.append(_stored(1, "NAVIGATE", value=start_url, description=f"Open {start_url}"))
        bad_answers = 0
        # What was already true before any action: a check that held there proves nothing
        start = {"url": page.url, "text": " ".join((await page.inner_text("body")).split())}

        for turn in range(1, self.max_steps + 1):
            view = await read_page(page)
            try:
                decision = await self._decide(goal, allowed, view, result.notes)
                result.model_calls += 1
            except LLMResponseError as exc:
                result.model_calls += 1
                bad_answers += 1
                result.notes.append(f"{turn}. unreadable answer from the model ({exc})")
                if bad_answers > MAX_BAD_ANSWERS:
                    result.reason = "the model kept answering with something other than one JSON action"
                    return result
                continue
            except (LLMError, TimeoutError) as exc:
                result.reason = f"the model is unavailable ({type(exc).__name__}: {str(exc)[:120]})"
                return result

            action = str(decision.get("action") or "").strip().lower()
            if action not in guardrails.ACTIONS:
                result.notes.append(f"{turn}. refused: unknown action {action!r}")
                continue
            if action == "give_up":
                result.reason = f"the model gave up: {str(decision.get('reason') or 'no reason given')[:200]}"
                return result
            if action == "done":
                check = decision.get("check") if isinstance(decision.get("check"), dict) else {}
                verdict = await _verify(page, check, start)
                if verdict is None:
                    result.reached, result.outcome = True, {"type": check["type"], "value": str(check["value"])}
                    result.steps.append(_check_step(len(result.steps) + 1, result.outcome))
                    result.notes.append(f"{turn}. goal reached: {check['type']} {check['value']!r} verified on {page.url}")
                    return result
                result.notes.append(f"{turn}. said done, but the check did not hold: {verdict}")
                continue

            page, note = await self._act(page, start_url, goal, allowed, view, decision, action, result)
            if blocked:  # told to the model, so it can try another way
                note += "; the browser refused to send " + "; ".join(blocked[:3])
                blocked.clear()
            result.notes.append(f"{turn}. {note}")

        result.reason = f"did not reach the goal within {self.max_steps} steps"
        return result

    async def _decide(self, goal: str, allowed: set[str], view: PageView, notes: list[str]) -> dict[str, Any]:
        history = "\n".join(notes[-10:]) or "(none yet)"
        values = ", ".join(repr(v) for v in sorted(allowed)) or "(none: do not type anything)"
        prompt = (f"Goal: {goal}\nValues you may type: {values}\n\nActions so far:\n{history}\n\n"
                  f"Current page:\n{fence('page', view.describe())}\n\nYour next action (JSON):")
        request = LLMRequest(prompt=prompt, system_instruction=SYSTEM, temperature=0.1, max_tokens=400,
                             response_format="json", reasoning="low")
        with deadline.within(self.step_timeout):  # retries and fallbacks start only with time to finish
            return await asyncio.wait_for(self.llm.generate_json(request), timeout=self.step_timeout)

    async def _act(self, page: Any, start_url: str, goal: str, allowed: set[str], view: PageView,
                   decision: dict[str, Any], action: str, result: ExplorationResult) -> tuple[Any, str]:
        """Run one checked action; returns the (possibly new) page and a note for the history."""
        value = decision.get("value")
        value = None if value is None else str(value)
        n = len(result.steps) + 1
        if action == "goto":
            return await _goto(page, start_url, value, n, result)
        if action == "press":
            return await _press(page, value, n, result)

        element = view.element(decision.get("element"))
        if element is None:
            return page, f"refused: there is no element {decision.get('element')!r} on this page"
        name = f'[{element.index}] {element.role} "{element.label}"'
        refused = _refusal(element, name, action, value, goal, allowed)
        if refused:
            return page, refused

        locator = await _unique_locator(page, [element.primary, *element.fallbacks])
        if locator is None:
            return page, f"could not act on {name}: none of its locators matches exactly one element"
        try:
            page = await _perform(page, page.locator(locator), action, value)
        except Exception as exc:  # noqa: BLE001 - reported to the model, which can try something else
            return page, f"{action} on {name} failed: {str(exc).splitlines()[0][:160]}"
        _record(result, n, element, locator, action, value)
        return page, f"{action} {name}" + (f" with {value!r}" if value and action != "click" else "") + f" → now at {page.url}"


async def _goto(page: Any, start_url: str, value: str | None, n: int, result: ExplorationResult) -> tuple[Any, str]:
    if not value or not guardrails.same_site(start_url, value):
        return page, f"refused: goto {value!r} leaves the site"
    url = urljoin(page.url, value)
    await _open(page, url)
    result.steps.append(_stored(n, "NAVIGATE", value=url, description=f"Open {url}"))
    return page, f"opened {url} → now at {page.url}"


async def _press(page: Any, key: str | None, n: int, result: ExplorationResult) -> tuple[Any, str]:
    if key not in guardrails.KEYS:
        return page, f"refused: key {key!r} is not one of {', '.join(sorted(guardrails.KEYS))}"
    page = await _following(page, page.keyboard.press(key))
    result.steps.append(_stored(n, "PRESS", value=key, description=f"Press {key}"))
    return page, f"pressed {key} → now at {page.url}"


def _refusal(element: PageElement, name: str, action: str, value: str | None, goal: str, allowed: set[str]) -> str | None:
    """Why the guardrails refuse *action* on *element* (None: allowed): a risky control
    the goal does not name, a typed value the goal did not give, an option the list lacks."""
    why = guardrails.risky_reason(element.label, element.href, goal, texts=element.texts, targets=element.targets)
    if why:
        return f"refused {action} on {name}: {why}"
    if action == "fill":
        why = guardrails.typed_value_reason(value, allowed)
        if why:
            return f"refused to type {value!r} into {name}: {why}"
    if action == "select" and value not in (element.options or []) and value not in allowed:
        return f"refused: {value!r} is not an option of {name} ({', '.join(element.options or [])})"
    return None


async def _perform(page: Any, target: Any, action: str, value: str | None) -> Any:
    """Do *action* on *target*; returns the page to continue on (a click may open a tab)."""
    if action == "click":
        return await _following(page, target.click(timeout=ACTION_TIMEOUT_MS))
    if action == "fill":
        await target.fill(value or "", timeout=ACTION_TIMEOUT_MS)
    elif action == "select":
        await target.select_option(label=value, timeout=ACTION_TIMEOUT_MS)
    elif action in ("check", "uncheck", "hover"):
        await getattr(target, action)(timeout=ACTION_TIMEOUT_MS)
    return page


_VERBS = {"click": "Click", "fill": "Type into", "select": "Choose in", "check": "Tick", "uncheck": "Untick",
          "hover": "Hover over"}


def _record(result: ExplorationResult, n: int, element: PageElement, locator: str, action: str, value: str | None) -> None:
    """Store the step for the replay, and the element's other locators for healing it later."""
    result.steps.append(_stored(n, action.upper(), target=locator,
                                value=value if action in ("fill", "select") else None,
                                description=f'{_VERBS[action]} "{element.label or locator}"'))
    fallbacks = [loc for loc in [element.primary, *element.fallbacks] if loc != locator]
    if fallbacks and not any(t["locator"] == locator for t in result.healing_targets):
        result.healing_targets.append({"locator": locator, "fallback_locators": fallbacks, "fingerprint": None})


def _stored(n: int, action: str, *, target: str | None = None, value: str | None = None, description: str) -> dict[str, Any]:
    return {"step_number": n, "action": action, "target": target, "value": value, "description": description}


def _check_step(n: int, outcome: dict[str, str]) -> dict[str, Any]:
    if outcome["type"] == "url_contains":
        return _stored(n, "ASSERT_URL", value=outcome["value"], description=f"URL contains '{outcome['value']}'")
    return _stored(n, "ASSERT_CONTAINS_TEXT", target="body", value=outcome["value"],
                   description=f"Page shows '{outcome['value']}'")


async def _settle(page: Any) -> None:
    for state, ms in (("domcontentloaded", 5_000), ("networkidle", 2_000)):
        with contextlib.suppress(Exception):
            await page.wait_for_load_state(state, timeout=ms)


async def _open(page: Any, url: str) -> None:
    await page.goto(url, wait_until="domcontentloaded", timeout=20_000)
    await _settle(page)


async def _following(page: Any, action: Any) -> Any:
    """Run *action*; when it opens a tab, continue there (as the replay does)."""
    before = len(page.context.pages)
    await action
    await asyncio.sleep(0.3)
    pages = page.context.pages
    if len(pages) > before:
        page = pages[-1]
    await _settle(page)
    return page


async def _unique_locator(page: Any, candidates: list[str]) -> str | None:
    for locator in candidates:
        with contextlib.suppress(Exception):
            if await page.locator(locator).count() == 1:
                return locator
    return None


async def _verify(page: Any, check: dict[str, Any], start: dict[str, str] | None = None) -> str | None:
    """None when *check* holds on the current page, else why it does not.

    A check that already held on the start page (the site's name, the start
    URL) is refused: it would pass whether or not the goal was reached."""
    from engine.runner import _text_contains

    kind, value = check.get("type"), str(check.get("value") or "").strip()
    if kind not in ("url_contains", "text_visible") or not value:
        return "a done answer needs a check: url_contains or text_visible with a value"
    if kind == "url_contains":
        if start and value in start["url"]:
            return f"the start URL already contains {value!r}: pick something only the goal's result shows"
        return None if value in page.url else f"the URL {page.url} does not contain {value!r}"
    if start and _text_contains(start["text"], value):
        return f"the start page already shows {value!r}: pick something only the goal's result shows"
    text = " ".join((await page.inner_text("body")).split())
    return None if _text_contains(text, value) else f"the page does not show {value!r}"
