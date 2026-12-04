"""A long description is drafted in parts, a part the model cannot finish is
halved, and a draft that fails says why in words, not an exception's name."""

from __future__ import annotations

import asyncio
import re
import time

import pytest

from agents.llm.exceptions import (
    LLMAuthenticationError,
    LLMRateLimitError,
    LLMResponseError,
    LLMTruncatedError,
)
from app.services import test_studio as studio

# The description that fell back to the rule-based planner (a tester's, email replaced)
LONG = (
    'On the login page, check the heading "Legally", the subtitle "AI-Powered Legal Intelligence Platform" and the '
    'Email Address and Password fields, the "Remember me" checkbox, the "Forgot password?" link, the Sign In, Google, '
    'GitHub buttons, the Terms of Service, Privacy Policy links are all visible. Click Sign In with both fields empty, '
    'check the message "Please fill in all fields" appears, the URL stays on /login. Type "pass1234567890" in the '
    'Password field, click the eye icon, check the password becomes visible, click again, check it is hidden. Enter '
    'email user@example.com and password WrongPass999, click Sign In, check an error appears, the URL stays on /login. '
    'Open /chat directly, check the user is redirected to /login. Open /this-page-does-not-exist, check "404", '
    '"Oops! This page does not exist." are shown, the Logout button is not shown. Log in with valid credentials, check '
    'the URL is /chat, the top bar shows "Legally", "Chat", "Logout". Try to send an empty message, check nothing is '
    'added to the conversation. Type "What is the difference between a will and a trust?", send it, check the question '
    'appears, wait up to 30 seconds, check an AI reply appears that is longer than 50 characters and mentions "will" '
    'or "trust". Reload the page, check the user is still on /chat, still logged in. Click Logout, check the user is '
    'on /login. Open /chat, check the user is redirected back to /login.'
)
ANALYSIS = {"url": "https://legally.example/login", "page_title": "Legally",
            "elements_inventory": {"buttons": [{"selector": "#signin", "text": "Sign In"}]}}


def _words(text: str) -> list[str]:
    return text.split()


def _part_of(prompt: str) -> str:
    return re.search(r"Test description from the user[^\n]*:\n(.*?)\n\n", prompt, re.S).group(1)


class PartModel:
    """One check per sentence of the part it is given; cuts off any part longer than *cut_over* characters."""

    def __init__(self, cut_over: int | None = None, steps_per_part: int | None = None, delay: float = 0) -> None:
        self.cut_over, self.steps_per_part, self.delay, self.requests = cut_over, steps_per_part, delay, []

    async def generate_json(self, request):
        self.requests.append(request)
        await asyncio.sleep(self.delay)
        part = _part_of(request.prompt)
        if self.cut_over is not None and len(part) > self.cut_over:
            raise LLMTruncatedError("cut off")
        count = self.steps_per_part or 1
        return {"name": f"named after {part[:10]}",
                "steps": [{"action": "ASSERT_CONTAINS_TEXT", "target": "body", "value": part[:40],
                           "description": f"{i}: {part}"} for i in range(count)],
                "not_covered": []}


# ── Splitting ────────────────────────────────────────────────────────────────


def test_a_short_description_is_one_part():
    assert studio.split_description("log in as demo / secret and see Products") == [
        "log in as demo / secret and see Products"]


def test_a_long_description_is_split_into_bounded_parts_losing_nothing():
    parts = studio.split_description(LONG)
    assert len(parts) >= 2
    assert all(len(p) <= studio.PART_CHARS for p in parts)
    assert _words(" ".join(parts)) == _words(LONG)


def test_parts_never_end_inside_quotes():
    for part in studio.split_description(LONG, limit=120):
        assert part.count('"') % 2 == 0, part
    assert any('"Oops! This page does not exist."' in p for p in studio.split_description(LONG, limit=120))


def test_unbalanced_quotes_still_split():
    text = 'Type "hello. ' + "Then click Go. " * 40
    parts = studio.split_description(text, limit=100)
    assert len(parts) > 1 and _words(" ".join(parts)) == _words(text)


def test_a_part_is_halved_at_a_sentence_then_at_a_clause():
    assert studio.halve("Click A. Click B. Click C. Click D.") == ("Click A. Click B.", "Click C. Click D.")
    assert studio.halve("click A, click B, check C") in {("click A,", "click B, check C"), ("click A, click B,", "check C")}
    assert studio.halve("one") is None


# ── Drafting in parts ───────────────────────────────────────────────────────


def test_a_short_description_is_one_request_with_the_prompt_unchanged():
    model = PartModel()
    asyncio.run(studio.draft_with_model("log in and see Products", ANALYSIS, model, timeout=5))
    assert [r.prompt for r in model.requests] == [studio.build_prompt("log in and see Products", ANALYSIS)]


def test_a_long_description_is_drafted_in_parts_kept_in_order():
    model = PartModel()
    draft = asyncio.run(studio.draft_with_model(LONG, ANALYSIS, model, timeout=5))
    parts = studio.split_description(LONG)
    assert sorted(_part_of(r.prompt) for r in model.requests) == sorted(parts)
    assert [s["value"] for s in draft["steps"]] == [p[:40] for p in parts]
    assert draft["name"] == f"named after {parts[0][:10]}"
    second = next(r.prompt for r in model.requests if _part_of(r.prompt) == parts[1])
    assert f"part 2 of {len(parts)}" in second
    assert parts[0] in second  # what the test does before this part, so it continues from there


def test_parts_are_asked_at_the_same_time_not_one_after_another():
    started = time.monotonic()
    draft = asyncio.run(studio.draft_with_model(LONG, ANALYSIS, PartModel(delay=0.3), timeout=0.6))
    assert len(draft["steps"]) == len(studio.split_description(LONG))
    assert time.monotonic() - started < 0.6  # three parts in sequence would take 0.9 s


def test_a_part_the_model_cannot_finish_is_halved_until_it_can():
    draft = asyncio.run(studio.draft_with_model(LONG, ANALYSIS, PartModel(cut_over=150), timeout=5))
    drafted = [s["description"].split(": ", 1)[1] for s in draft["steps"]]
    assert all(len(d) <= 150 for d in drafted)
    assert _words(" ".join(drafted)) == _words(LONG)  # every word, in the description's order


def test_a_part_that_fails_is_listed_with_why_and_the_others_are_kept():
    class OnePartBusy(PartModel):
        async def generate_json(self, request):
            if "Logout" in _part_of(request.prompt):
                raise LLMRateLimitError("slow down")
            return await super().generate_json(request)

    parts = studio.split_description(LONG)
    draft = asyncio.run(studio.draft_with_model(LONG, ANALYSIS, OnePartBusy(), timeout=5))
    busy = [p for p in parts if "Logout" in p]
    assert len(draft["steps"]) == len(parts) - len(busy)
    notes = [n for n in draft["not_covered"] if n.startswith("Not drafted")]
    assert len(notes) == len(busy) and "busy" in notes[0] and busy[0] in notes[0]


def test_a_sentence_too_long_to_halve_raises_the_cut_off():
    with pytest.raises(LLMTruncatedError):
        asyncio.run(studio.draft_with_model("x" * 300, ANALYSIS, PartModel(cut_over=10), timeout=5))


def test_steps_past_the_limit_are_listed_not_dropped():
    model = PartModel(steps_per_part=30)
    draft = asyncio.run(studio.draft_with_model(LONG, ANALYSIS, model, timeout=5))
    total = 30 * len(studio.split_description(LONG))
    assert len(draft["steps"]) == studio.MAX_STEPS
    over = [n for n in draft["not_covered"] if "step limit" in n]
    assert len(over) == total - studio.MAX_STEPS


def test_all_parts_share_one_time_budget():
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        asyncio.run(studio.draft_with_model(LONG, ANALYSIS, PartModel(delay=2), timeout=0.3))
    assert time.monotonic() - started < 1.0


def test_a_full_length_description_fits_the_step_limit():
    # A description at the length limit asks for about 50 steps: one test must hold them
    assert studio.MAX_STEPS >= 50


# ── Why a draft failed, in words ────────────────────────────────────────────


@pytest.mark.parametrize(("error", "says"), [
    (LLMTruncatedError("cut"), "cut off"),
    (LLMResponseError("bad"), "could not read"),
    (TimeoutError(), "longer than 120 s"),
    (LLMRateLimitError("slow down"), "busy"),
    (LLMAuthenticationError("bad key"), "credentials"),
    (studio.NoStepsError("the model returned no steps"), "no steps"),
    (RuntimeError("boom"), "unexpected"),
])
def test_a_failed_draft_says_what_happened_in_words(error, says):
    message = studio.model_failure(error, timeout=120)
    assert says in message
    assert type(error).__name__ not in message
