"""A caller's deadline bounds every retry, provider and request below it (no network)."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from agents.llm import deadline
from agents.llm.client import LLMClient, LLMClientSession
from agents.llm.config import LLMConfig
from agents.llm.exceptions import LLMDeadlineError, LLMRateLimitError, LLMTimeoutError
from agents.llm.providers import chain as chain_mod
from agents.llm.providers.api import APIProvider
from agents.llm.providers.chain import ChainProvider, benched_for
from agents.llm.schemas import LLMRequest
from tests.test_api_provider import _completion
from tests.test_llm_chain import LINKS

REQUEST = LLMRequest(prompt="hello")


def _session(handler, **overrides) -> LLMClientSession:
    config = LLMConfig(provider="api", api_key="k", model="m", **{"max_retries": 0, **overrides})
    return LLMClientSession(APIProvider(config, transport=httpx.MockTransport(handler)), config)


def test_within_only_ever_shortens_the_deadline():
    with deadline.within(10):
        with deadline.within(60):
            assert deadline.remaining() <= 10
        assert deadline.remaining() <= 10
    assert deadline.remaining() is None


async def test_a_spent_deadline_fails_before_any_request():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=_completion())

    with deadline.within(0), pytest.raises(LLMTimeoutError):
        await _session(handler).generate(REQUEST)
    assert seen == []


async def test_the_http_timeout_is_the_time_left():
    async def handler(request):
        await asyncio.sleep(5)
        return httpx.Response(200, json=_completion())

    started = time.monotonic()
    with deadline.within(0.5), pytest.raises(LLMTimeoutError):
        await _session(handler).generate(REQUEST)
    assert time.monotonic() - started < 1.5


class _SlowTimeouts(LLMClient):
    """Each attempt runs up to a second (never past the deadline), then times out."""

    def __init__(self):
        super().__init__(LLMConfig(provider="api", api_key="k", model="m", max_retries=2))
        self.attempts = 0

    async def generate(self, request):
        self.attempts += 1
        await asyncio.sleep(min(1.0, deadline.remaining() or 1.0))
        raise LLMTimeoutError("slow", provider="slow")


async def test_no_retry_starts_after_the_deadline():
    provider = _SlowTimeouts()
    started = time.monotonic()
    with deadline.within(1.5), pytest.raises(LLMTimeoutError):
        await LLMClientSession(provider).generate(REQUEST)
    assert time.monotonic() - started < 1.5 + 0.3
    assert provider.attempts <= 2


async def test_a_rate_limit_wait_longer_than_the_time_left_raises_now():
    def handler(request):
        return httpx.Response(429, headers={"retry-after": "30"}, json={"error": {"message": "slow down"}})

    started = time.monotonic()
    with deadline.within(5), pytest.raises(LLMRateLimitError):
        await _session(handler, max_retries=2).generate(REQUEST)
    assert time.monotonic() - started < 1.0


@pytest.fixture
def clean_benches():
    chain_mod.reset_benches()
    yield
    chain_mod.reset_benches()


async def test_the_chain_stops_trying_providers_when_time_is_up(clean_benches):
    models = []

    async def handler(request):
        models.append(request.url.host)
        await asyncio.sleep(5)
        return httpx.Response(200, json=_completion())

    chain = ChainProvider(LLMConfig(provider="chain", max_retries=0), LINKS, transport=httpx.MockTransport(handler))
    with deadline.within(0.3), pytest.raises(LLMTimeoutError):
        await chain.generate(REQUEST)
    assert models == ["nvidia.test"]


async def test_a_spent_deadline_does_not_bench_the_provider(clean_benches):
    async def handler(request):
        await asyncio.sleep(5)
        return httpx.Response(200, json=_completion())

    chain = ChainProvider(LLMConfig(provider="chain", max_retries=0), LINKS, transport=httpx.MockTransport(handler))
    with deadline.within(0.2), pytest.raises(LLMTimeoutError):
        await chain.generate(REQUEST)
    assert benched_for("nvidia-gemma") == 0


async def test_tasks_started_inside_inherit_the_deadline():
    async def handler(request):
        await asyncio.sleep(5)
        return httpx.Response(200, json=_completion())

    session = _session(handler)
    started = time.monotonic()
    with deadline.within(0.5):
        results = await asyncio.gather(session.generate(REQUEST), session.generate(REQUEST), return_exceptions=True)
    assert all(isinstance(r, LLMTimeoutError) for r in results)
    assert time.monotonic() - started < 1.5


async def test_a_spent_deadline_ends_the_retries_quietly_and_keeps_the_real_cause(caplog):
    provider = _SlowTimeouts()
    with caplog.at_level("INFO"), deadline.within(1.2), pytest.raises(LLMDeadlineError) as caught:
        await LLMClientSession(provider).generate(REQUEST)
    assert isinstance(caught.value.__cause__, LLMTimeoutError)
    assert not isinstance(caught.value.__cause__, LLMDeadlineError)
    assert str(caught.value.__cause__) == "slow"
    # the first real timeout is logged as a retry; running out of time is not, and nothing says "giving up"
    noisy = [r for r in caplog.records if "No time left" in r.getMessage() or "giving up" in r.getMessage()]
    assert noisy == []
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


async def test_a_cancel_accepted_as_the_response_arrives_is_never_swallowed():
    """On 3.11 asyncio.wait_for returns the result when a cancel lands as the exchange completes."""
    provider = APIProvider(LLMConfig(provider="api", api_key="k", model="m", max_retries=0),
                           transport=httpx.MockTransport(lambda request: httpx.Response(200, json=_completion())))
    swallowed = []
    async with asyncio.timeout(10):
        for ticks in range(60):  # cancel after 0, 1, 2 ... loop passes: one of them is the moment it completes
            with deadline.within(5):
                call = asyncio.create_task(provider.generate(REQUEST))
            for _ in range(ticks):
                await asyncio.sleep(0)
            if not call.cancel():
                break  # finished before the cancel: later ticks only finish earlier
            try:
                await call
                swallowed.append(ticks)
            except asyncio.CancelledError:
                pass
    assert swallowed == []
