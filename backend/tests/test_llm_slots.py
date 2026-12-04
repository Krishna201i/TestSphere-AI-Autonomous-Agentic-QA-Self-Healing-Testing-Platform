"""Each provider takes only so many calls at once; the rest queue (no network)."""

from __future__ import annotations

import asyncio
import logging
import time

import httpx
import pytest

from agents.llm import deadline, slots, telemetry
from agents.llm.config import LLMConfig
from agents.llm.exceptions import LLMDeadlineError, LLMTimeoutError
from agents.llm.providers.api import APIProvider
from agents.llm.schemas import LLMRequest
from tests.test_api_provider import _completion

REQUEST = LLMRequest(prompt="hello")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.delenv("LLM_CONCURRENCY", raising=False)
    slots.reset()
    yield
    slots.reset()


def _provider(label: str, handler) -> APIProvider:
    config = LLMConfig(provider="api", api_key="k", model="m", max_retries=0)
    return APIProvider(config, transport=httpx.MockTransport(handler), label=label)


async def test_no_more_than_the_limit_run_at_once(monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "groq=2")
    running = peak = 0

    async def handler(request):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.05)
        running -= 1
        return httpx.Response(200, json=_completion())

    provider = _provider("groq", handler)
    await asyncio.gather(*(provider.generate(REQUEST) for _ in range(5)))
    assert peak == 2


async def test_each_provider_has_its_own_limit(monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "gemini=1,groq=1")
    async with asyncio.timeout(1), slots.slot("gemini"):
        assert not slots.free("gemini")
        async with slots.slot("groq"):  # would wait forever if the limit were shared
            assert not slots.free("groq")


async def test_waiting_for_a_slot_respects_the_deadline(monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "groq=1")
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json=_completion())

    records = []
    monkeypatch.setattr(telemetry, "record", records.append)
    async with slots.slot("groq"):
        started = time.monotonic()
        with deadline.within(0.3), pytest.raises(LLMDeadlineError) as raised:
            await _provider("groq", handler).generate(REQUEST)
        assert time.monotonic() - started < 1
    assert isinstance(raised.value, LLMTimeoutError) and raised.value.provider == "groq"
    assert sent == []
    assert slots.free("groq")  # the timed-out wait leaked no permit
    assert records == []  # never reached the provider


async def test_a_call_cancelled_as_its_slot_opens_stays_cancelled(monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "groq=1")
    sent, records = [], []
    monkeypatch.setattr(telemetry, "record", records.append)

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json=_completion())

    sem = slots._semaphore("groq")
    await sem.acquire()
    with deadline.within(5):
        waiter = asyncio.create_task(_provider("groq", handler).generate(REQUEST))
        await asyncio.sleep(0.05)
        sem.release()  # the slot opens ...
        waiter.cancel()  # ... and the caller is cancelled before it wakes
        with pytest.raises(asyncio.CancelledError):
            await waiter
    assert sent == [] and records == []
    assert slots.free("groq")


async def test_a_call_cancelled_mid_request_frees_its_slot_and_is_recorded_as_cancelled(monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "groq=1")
    records = []
    monkeypatch.setattr(telemetry, "record", records.append)
    started = asyncio.Event()

    async def handler(request):
        started.set()
        await asyncio.sleep(5)
        return httpx.Response(200, json=_completion())

    call = asyncio.create_task(_provider("groq", handler).generate(REQUEST))
    await started.wait()
    assert not slots.free("groq")
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert slots.free("groq") and [r.outcome for r in records] == ["cancelled"]


async def test_queueing_time_is_not_latency(monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "groq=1")
    records = []
    monkeypatch.setattr(telemetry, "record", records.append)
    provider = _provider("groq", lambda request: httpx.Response(200, json=_completion()))
    async with slots.slot("groq"):
        call = asyncio.create_task(provider.generate(REQUEST))
        await asyncio.sleep(0.4)
    await call
    assert records[0].latency_ms < 300


async def test_free_says_whether_a_slot_is_open_now(monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "groq=1")
    assert slots.free("groq")
    async with slots.slot("groq"):
        assert not slots.free("groq")
    assert slots.free("groq")


async def test_try_slot_starts_a_task_holding_a_slot_or_nothing(monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "groq=1")
    gate = asyncio.Event()
    provider = _provider("groq", lambda request: httpx.Response(200, json=_completion()))

    async def call():
        await gate.wait()
        return await provider.generate(REQUEST)  # uses the slot taken for it, without queueing

    async with asyncio.timeout(2):
        task = await slots.try_slot("groq", call)
        assert task is not None and not slots.free("groq")  # taken before the task even runs
        assert await slots.try_slot("groq", call) is None  # none left: nothing started
        gate.set()
        assert (await task).content
    assert slots.free("groq")


async def test_a_task_cancelled_before_it_runs_frees_the_slot_try_slot_took(monkeypatch):
    monkeypatch.setenv("LLM_CONCURRENCY", "groq=1")
    ran = []

    async def call():
        ran.append(True)

    task = await slots.try_slot("groq", call)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)  # the release runs as the task's done callback
    assert ran == [] and slots.free("groq")


async def test_a_malformed_concurrency_setting_falls_back_to_the_default(monkeypatch, caplog):
    monkeypatch.setenv("LLM_CONCURRENCY", "groq=x,=3")
    with caplog.at_level(logging.WARNING, logger="agents.llm.slots"):
        assert slots._limit("groq") == slots.DEFAULT_CONCURRENCY == 3
    assert "groq=x" in caplog.text
