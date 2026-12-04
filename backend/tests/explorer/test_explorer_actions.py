"""One explorer action at a time: what it refuses, what it does, what it records.

The page is a fake that records every call, so each case pins the note the
model reads, the step stored for the replay and the healing fallbacks."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agents.explorer import explorer as ex
from agents.explorer.page_view import PageElement, PageView

START = "https://shop.test/"


class FakeLocator:
    def __init__(self, page: FakePage, selector: str) -> None:
        self.page, self.selector = page, selector

    async def count(self) -> int:
        return self.page.matches.get(self.selector, 0)

    def __getattr__(self, action: str):
        async def act(*args: Any, **kwargs: Any) -> None:
            if self.page.fail:
                raise RuntimeError(f"{self.page.fail}\nCall log: ...")
            self.page.calls.append((action, self.selector, args, kwargs.get("label")))
        return act


class FakeKeyboard:
    def __init__(self, page: FakePage) -> None:
        self.page = page

    async def press(self, key: str) -> None:
        self.page.calls.append(("press", key))


class FakePage:
    def __init__(self, matches: dict[str, int] | None = None, fail: str | None = None) -> None:
        self.url, self.matches, self.fail, self.calls = START, matches or {}, fail, []
        self.keyboard, self.context = FakeKeyboard(self), type("Context", (), {"pages": [self]})()

    def locator(self, selector: str) -> FakeLocator:
        return FakeLocator(self, selector)

    async def goto(self, url: str, **_: Any) -> None:
        self.calls.append(("goto", url))
        self.url = url

    async def wait_for_load_state(self, *_: Any, **__: Any) -> None:
        return None


BUTTON = PageElement(index=1, role="button", tag="button", label="Add to cart", primary="#add", fallbacks=["text=Add to cart"])
SEARCH = PageElement(index=2, role="textbox", tag="input", label="Search", primary="#q")
SIZE = PageElement(index=3, role="combobox", tag="select", label="Size", primary="#size", options=["S", "M"])
DELETE = PageElement(index=4, role="button", tag="button", label="Delete account", primary="#del")
VIEW = PageView(url=START, title="Shop", text="", elements=[BUTTON, SEARCH, SIZE, DELETE])


def act(page: FakePage, action: str, element: int | None = None, value: Any = None,
        goal: str = "buy a shirt", allowed: set[str] | None = None) -> tuple[str, ex.ExplorationResult]:
    result = ex.ExplorationResult(reached=False)
    _, note = asyncio.run(ex.GoalExplorer(llm=None)._act(
        page, START, goal, allowed or set(), VIEW, {"element": element, "value": value}, action, result))
    return note, result


def test_goto_stays_on_the_site():
    note, result = act(FakePage(), "goto", value="https://evil.test/")
    assert note == "refused: goto 'https://evil.test/' leaves the site" and not result.steps
    note, result = act(FakePage(), "goto", value="/cart")
    assert note == "opened https://shop.test/cart → now at https://shop.test/cart"
    assert result.steps == [{"step_number": 1, "action": "NAVIGATE", "target": None, "value": "https://shop.test/cart",
                             "description": "Open https://shop.test/cart"}]


def test_only_known_keys_are_pressed():
    note, _ = act(FakePage(), "press", value="F12")
    assert note == "refused: key 'F12' is not one of ArrowDown, ArrowUp, Enter, Escape, Tab"
    page = FakePage()
    note, result = act(page, "press", value="Enter")
    assert page.calls == [("press", "Enter")] and note == f"pressed Enter → now at {START}"
    assert result.steps[0]["action"] == "PRESS" and result.steps[0]["value"] == "Enter"


@pytest.mark.parametrize(("action", "element", "value", "note"), [
    ("click", 9, None, "refused: there is no element 9 on this page"),
    ("click", 4, None, 'refused click on [4] button "Delete account": '),
    ("select", 3, "XL", "refused: 'XL' is not an option of [3] combobox \"Size\" (S, M)"),
    ("click", 1, None, 'could not act on [1] button "Add to cart": none of its locators matches exactly one element'),
])
def test_refusals_never_touch_the_page(action, element, value, note):
    page = FakePage()
    got, result = act(page, action, element, value)
    assert got.startswith(note) and page.calls == [] and not result.steps


def test_a_typed_value_must_come_from_the_goal():
    note, _ = act(FakePage({"#q": 1}), "fill", 2, "my real password", allowed={"shirt"})
    assert note.startswith("refused to type 'my real password' into [2] textbox \"Search\": ")


@pytest.mark.parametrize(("action", "element", "value", "call", "step", "note"), [
    ("click", 1, None, ("click", "#add", (), None), ("CLICK", None, 'Click "Add to cart"'), 'click [1] button "Add to cart"'),
    ("fill", 2, "shirt", ("fill", "#q", ("shirt",), None), ("FILL", "shirt", 'Type into "Search"'),
     "fill [2] textbox \"Search\" with 'shirt'"),
    ("select", 3, "M", ("select_option", "#size", (), "M"), ("SELECT", "M", 'Choose in "Size"'),
     "select [3] combobox \"Size\" with 'M'"),
    ("check", 2, None, ("check", "#q", (), None), ("CHECK", None, 'Tick "Search"'), 'check [2] textbox "Search"'),
    ("uncheck", 2, None, ("uncheck", "#q", (), None), ("UNCHECK", None, 'Untick "Search"'), 'uncheck [2] textbox "Search"'),
    ("hover", 1, None, ("hover", "#add", (), None), ("HOVER", None, 'Hover over "Add to cart"'), 'hover [1] button "Add to cart"'),
])
def test_each_action_is_done_and_recorded(action, element, value, call, step, note):
    page = FakePage({"#add": 1, "#q": 1, "#size": 1})
    got, result = act(page, action, element, value, allowed={"shirt"})
    assert page.calls == [call] and got == f"{note} → now at {START}"
    stored = result.steps[0]
    assert (stored["action"], stored["value"], stored["description"]) == step


def test_the_locator_used_is_recorded_with_its_fallbacks_once():
    page = FakePage({"#add": 2, "text=Add to cart": 1})  # the id matches twice: the text locator is used
    result = ex.ExplorationResult(reached=False)
    explorer = ex.GoalExplorer(llm=None)
    for _ in range(2):
        asyncio.run(explorer._act(page, START, "buy", set(), VIEW, {"element": 1}, "click", result))
    assert [s["target"] for s in result.steps] == ["text=Add to cart", "text=Add to cart"]
    assert result.healing_targets == [{"locator": "text=Add to cart", "fallback_locators": ["#add"], "fingerprint": None}]


def test_a_failed_action_is_reported_to_the_model_not_raised():
    note, result = act(FakePage({"#add": 1}, fail="Timeout 5000ms exceeded."), "click", 1)
    assert note == 'click on [1] button "Add to cart" failed: Timeout 5000ms exceeded.' and not result.steps
