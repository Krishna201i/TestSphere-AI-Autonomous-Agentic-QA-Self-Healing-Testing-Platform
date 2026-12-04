"""A slow provider in the chain is hedged with the next; the first answer wins (no network)."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from agents.llm import deadline, slots, telemetry
from agents.llm.config import LLMConfig
from agents.llm.exceptions import LLMDeadlineError
from agents.llm.providers import chain as chain_mod
from agents.llm.providers.api import APIProvider
from agents.llm.providers.chain import benched_for
from agents.llm.schemas import LLMRequest
from tests.test_llm_chain import GEMINI, GEMMA, GROQ, NEMOTRON, REQ, completion, make


class Slow:
    """Answers each model after its delay, with its status (200 by default); notes cancellations."""

    def __init__(self, delays: dict[str, float], statuses: dict[str, int] | None = None):
        self.delays, self.statuses = delays, statuses or {}
        self.calls: list[str] = []
        self.cancelled: list[str] = []
        self.asked_at: dict[str, float] = {}

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        self.calls.append(model)
        self.asked_at[model] = time.monotonic()
        try:
            await asyncio.sleep(self.delays.get(model, 0))
        except asyncio.CancelledError:
            self.cancelled.append(model)
            raise
        status = self.statuses.get(model, 200)
        body = completion(f"from {model}") if status == 200 else {"error": {"message": "down"}}
        return httpx.Response(status, json=body)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.delenv("LLM_CONCURRENCY", raising=False)
    chain_mod.reset_benches()
    telemetry.reset()
    slots.reset()
    yield
    chain_mod.reset_benches()
    telemetry.reset()
    slots.reset()


@pytest.fixture
def fast_hedge(monkeypatch):
    monkeypatch.setattr(chain_mod, "hedge_delay", lambda name, max_tokens: 0.1, raising=False)


async def test_a_fast_provider_is_not_hedged(monkeypatch):
    monkeypatch.setattr(chain_mod, "hedge_delay", lambda name, max_tokens: 0.5, raising=False)  # a clock-safe margin
    net = Slow({GEMMA: 0.05})
    async with asyncio.timeout(3):
        answer = await make(net).generate(REQ)
    assert answer.provider == "nvidia-gemma" and net.calls == [GEMMA]


async def test_a_slow_provider_is_hedged_and_the_faster_answer_wins(fast_hedge):
    net = Slow({GEMMA: 2, NEMOTRON: 0.1})
    started = time.monotonic()
    async with asyncio.timeout(3):
        answer = await make(net).generate(REQ)
    assert time.monotonic() - started < 0.5
    assert answer.provider == "nvidia-nemotron" and answer.content == f"from {NEMOTRON}"
    assert net.calls == [GEMMA, NEMOTRON]


async def test_the_hedge_loser_is_cancelled_not_benched(fast_hedge):
    net = Slow({GEMMA: 2, NEMOTRON: 0.1})
    async with asyncio.timeout(3):
        await make(net).generate(REQ)
    assert net.cancelled == [GEMMA]  # cancelled before the call returned
    assert benched_for("nvidia-gemma") == 0
    gemma = telemetry.stats()["nvidia-gemma"]
    assert gemma["calls"] == 1 and gemma["ok_rate"] is None  # recorded as cancelled, never as a failure


async def test_only_one_hedge_per_call(fast_hedge):
    net = Slow({GEMMA: 0.5, NEMOTRON: 1.0})
    async with asyncio.timeout(3):
        answer = await make(net).generate(REQ)
    assert answer.provider == "nvidia-gemma"
    assert net.calls == [GEMMA, NEMOTRON]  # Groq, instant, was never asked
    assert net.cancelled == [NEMOTRON]


async def test_when_both_fail_the_chain_continues_after_them(fast_hedge):
    net = Slow({GEMMA: 0.6, GROQ: 0.4}, {GEMMA: 500, NEMOTRON: 500})
    async with asyncio.timeout(3):
        answer = await make(net).generate(REQ)
    assert answer.provider == "groq"
    assert net.asked_at[NEMOTRON] - net.asked_at[GEMMA] < 0.35  # hedged while Gemma ran, not after it failed
    assert net.calls == [GEMMA, NEMOTRON, GROQ]  # slow Groq is not hedged with Gemini: one hedge per call
    assert GEMINI not in net.calls
    assert benched_for("nvidia-gemma") > 0 and benched_for("nvidia-nemotron") > 0


async def test_when_the_current_provider_fails_the_hedge_answers(fast_hedge):
    net = Slow({GEMMA: 0.4, NEMOTRON: 0.6}, {GEMMA: 500})
    async with asyncio.timeout(3):
        answer = await make(net).generate(REQ)
    assert answer.provider == "nvidia-nemotron" and net.calls == [GEMMA, NEMOTRON]
    assert benched_for("nvidia-gemma") > 0 and benched_for("nvidia-nemotron") == 0


async def test_when_the_hedge_fails_the_current_provider_answers(fast_hedge):
    net = Slow({GEMMA: 0.6, NEMOTRON: 0.1}, {NEMOTRON: 500})
    async with asyncio.timeout(3):
        answer = await make(net).generate(REQ)
    assert answer.provider == "nvidia-gemma" and net.calls == [GEMMA, NEMOTRON]  # no third provider asked
    assert benched_for("nvidia-nemotron") > 0 and benched_for("nvidia-gemma") == 0


async def test_a_deadline_running_out_mid_hedge_stops_both_and_benches_neither(fast_hedge):
    net = Slow({GEMMA: 5, NEMOTRON: 5})
    async with asyncio.timeout(3):
        with deadline.within(0.5), pytest.raises(LLMDeadlineError):
            await make(net).generate(REQ)
    assert net.calls == [GEMMA, NEMOTRON] and sorted(net.cancelled) == sorted([GEMMA, NEMOTRON])
    assert benched_for("nvidia-gemma") == benched_for("nvidia-nemotron") == 0


async def test_an_unexpected_error_mid_hedge_is_raised_and_the_other_request_cancelled(fast_hedge):
    class Broken(Slow):
        async def __call__(self, request):
            if json.loads(request.content)["model"] == NEMOTRON:
                raise RuntimeError("bug")
            return await super().__call__(request)

    net = Broken({GEMMA: 5})
    async with asyncio.timeout(3):
        with pytest.raises(RuntimeError):
            await make(net).generate(REQ)
    assert net.cancelled == [GEMMA] and benched_for("nvidia-gemma") == 0


async def test_a_failure_landing_with_the_answer_is_still_benched(fast_hedge):
    for _ in range(8):  # which of the two finished tasks is looked at first varies from run to run
        chain_mod.reset_benches()
        gate = asyncio.Event()

        async def together(request, gate=gate):
            model = json.loads(request.content)["model"]
            if model == NEMOTRON:  # the hedge is in flight: let both requests finish in the same loop pass
                asyncio.get_running_loop().call_soon(gate.set)
            await gate.wait()
            return httpx.Response(500 if model == GEMMA else 200, json=completion(f"from {model}"))

        async with asyncio.timeout(3):
            answer = await make(together).generate(REQ)
        assert answer.provider == "nvidia-nemotron" and benched_for("nvidia-gemma") > 0


async def test_an_answer_landing_with_a_deadline_error_still_wins(fast_hedge, monkeypatch):
    from agents.llm.exceptions import LLMDeadlineError

    for _ in range(8):  # which of the two finished tasks is looked at first varies from run to run
        chain_mod.reset_benches()
        gate = asyncio.Event()

        async def together(request, gate=gate):
            model = json.loads(request.content)["model"]
            if model == NEMOTRON:
                asyncio.get_running_loop().call_soon(gate.set)
            await gate.wait()
            if model == GEMMA:
                raise LLMDeadlineError("No time left before the caller's deadline.", provider="nvidia-gemma")
            return httpx.Response(200, json=completion(f"from {model}"))

        async with asyncio.timeout(3):
            answer = await make(together).generate(REQ)
        assert answer.provider == "nvidia-nemotron"  # the first valid answer wins


async def test_no_hedge_when_the_next_provider_has_no_free_slot(fast_hedge, monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "nvidia-nemotron=1")
    for name in ("groq", "gemini"):  # Nemotron, its slot full, is the only other provider
        chain_mod.bench(name, 60)
    net = Slow({GEMMA: 0.4})
    async with asyncio.timeout(3), slots.slot("nvidia-nemotron"):
        answer = await make(net).generate(REQ)
    assert answer.provider == "nvidia-gemma" and net.calls == [GEMMA]


async def test_calls_queued_for_a_slot_are_not_hedged_while_they_wait(monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "nvidia-gemma=1")
    monkeypatch.setattr(chain_mod, "hedge_delay", lambda name, max_tokens: 0.6)
    net = Slow({GEMMA: 0.3})  # each call holds Gemma's one slot 0.3 s: the third waits 0.6 s for it
    provider = make(net)
    async with asyncio.timeout(3):
        answers = await asyncio.gather(*(provider.generate(REQ) for _ in range(3)))
    assert [a.provider for a in answers] == ["nvidia-gemma"] * 3
    assert net.calls == [GEMMA] * 3 and net.cancelled == []  # three requests for three answers


async def test_a_provider_with_a_free_slot_is_asked_before_one_whose_slots_are_full(monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "nvidia-gemma=1")
    monkeypatch.setattr(chain_mod, "hedge_delay", lambda name, max_tokens: 0.5)
    net = Slow({})
    started = time.monotonic()
    async with asyncio.timeout(3), slots.slot("nvidia-gemma"):
        answer = await make(net).generate(REQ)
    assert answer.provider == "nvidia-nemotron" and net.calls == [NEMOTRON]
    assert time.monotonic() - started < 0.3  # asked at once, not after a hedge delay


async def test_the_hedge_takes_the_next_providers_slot_at_once(fast_hedge, monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "nvidia-nemotron=1")
    net = Slow({GEMMA: 2, NEMOTRON: 0.1, "competitor": 1})
    rival = APIProvider(LLMConfig(provider="api", api_key="k", model="competitor", max_retries=0),
                        transport=httpx.MockTransport(net), label="nvidia-nemotron")
    real_benched_for, asked, competing = chain_mod.benched_for, [], []

    def benched_for_with_a_rival(name):
        asked.append(name)
        if asked.count("nvidia-nemotron") == 2:  # the hedge is about to be sent: another call wants that slot now
            competing.append(asyncio.create_task(rival.generate(REQ)))
        return real_benched_for(name)

    monkeypatch.setattr(chain_mod, "benched_for", benched_for_with_a_rival)
    started = time.monotonic()
    async with asyncio.timeout(3):
        answer = await make(net).generate(REQ)
        assert answer.provider == "nvidia-nemotron" and time.monotonic() - started < 0.6
        await asyncio.gather(*competing)
    assert competing and net.calls == [GEMMA, NEMOTRON, "competitor"]  # the hedge did not queue behind it


async def test_no_hedge_when_no_other_provider_is_ready(fast_hedge):
    for name in ("nvidia-nemotron", "groq", "gemini"):
        chain_mod.bench(name, 60)
    net = Slow({GEMMA: 0.4})
    async with asyncio.timeout(3):
        answer = await make(net).generate(REQ)
    assert answer.provider == "nvidia-gemma" and net.calls == [GEMMA]


async def test_cancelling_the_call_mid_hedge_leaves_nothing_running(fast_hedge, monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "nvidia-gemma=1,nvidia-nemotron=1")
    net = Slow({GEMMA: 5, NEMOTRON: 5})
    async with asyncio.timeout(3):
        call = asyncio.create_task(make(net).generate(REQ))
        while len(net.calls) < 2:
            await asyncio.sleep(0.02)
        assert not slots.free("nvidia-gemma") and not slots.free("nvidia-nemotron")
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
    # Checked with no further yield: the chain awaited both requests before it ended
    assert sorted(net.cancelled) == sorted([GEMMA, NEMOTRON])
    assert slots.free("nvidia-gemma") and slots.free("nvidia-nemotron")
    assert asyncio.all_tasks() == {asyncio.current_task()}


def test_hedge_delay_follows_the_providers_p90_within_bounds():
    for provider, ms in (("fast", 2000), ("usual", 12000), ("slow", 90000)):
        for _ in range(telemetry.MIN_SAMPLES):
            telemetry.record(telemetry.CallRecord(provider, "m", ms, 0, 0, 0, "stop", "ok", max_tokens=1424))
    assert chain_mod.hedge_delay("fast", 1424) == chain_mod.HEDGE_MIN_S == 5.0
    assert chain_mod.hedge_delay("usual", 1424) == 12.0
    assert chain_mod.hedge_delay("slow", 1424) == chain_mod.HEDGE_MAX_S == 30.0
    assert chain_mod.hedge_delay("unknown", 1424) == chain_mod.HEDGE_DEFAULT_S == 20.0


def test_a_large_request_is_not_hedged_on_the_small_calls_latency():
    for _ in range(telemetry.MIN_SAMPLES):
        telemetry.record(telemetry.CallRecord("groq", "m", 2000, 0, 0, 0, "stop", "ok", max_tokens=1424))
    assert chain_mod.hedge_delay("groq", 1424) == chain_mod.HEDGE_MIN_S
    assert chain_mod.hedge_delay("groq", 5120) == chain_mod.HEDGE_DEFAULT_S  # no planner-sized calls seen yet


async def test_the_hedge_clock_uses_the_size_the_provider_will_send(monkeypatch):
    seen = []
    monkeypatch.setattr(chain_mod, "hedge_delay", lambda name, max_tokens: seen.append(max_tokens) or 0.5)
    async with asyncio.timeout(3):
        await make(Slow({})).generate(LLMRequest(prompt="hi", max_tokens=400))
    assert seen == [400]
