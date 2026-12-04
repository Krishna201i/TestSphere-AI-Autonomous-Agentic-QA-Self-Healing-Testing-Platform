"""
TestSphere-AI — Fallback chain of LLM providers (``LLM_PROVIDER=chain``).

Asks the providers of ``LLM_CHAIN`` in order (default: Gemini, NVIDIA
Nemotron, NVIDIA Kimi, Groq) and moves on when one cannot answer::

    LLM_PROVIDER=chain
    NVIDIA_API_KEY=nvapi-...        # or NVIDIA_KIMI_API_KEY / NVIDIA_NEMOTRON_API_KEY
    GROQ_API_KEY=gsk_...
    GEMINI_API_KEY=...

A provider that fails is *benched* for a while, process-wide, so the rest of
the work (the remaining calls of a pipeline run, the next Test Studio draft)
goes straight to the next provider instead of hitting the same limit again:

    rate limit (429)      benched for the provider's Retry-After (60 s without one),
                          1 hour when its quota is used up (a daily or zero limit)
    bad key (401/403)     benched 1 hour, logged as a warning: check the key
    5xx, timeout, network benched 30 s
    other 4xx, bad answer not benched: the next provider answers this request

When every provider is benched they are all tried anyway, in order: a bench
is a guess about when a provider recovers, never a reason to give up.

A provider still silent past its usual latency (its p90 for requests of that
size, bounded; counted from when the request holds its slot) is *hedged*: the
next ready provider is asked too if it has a slot free right then, the first
answer wins and the other request is cancelled (not benched).  At most one
hedge per pass through the chain, since it spends tokens twice; the session
retries a failed pass, so one session call can hedge up to 1 + max_retries times.
Each answer carries the provider that gave it in ``LLMResponse.provider``.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import time

from agents.llm import deadline, slots, telemetry
from agents.llm.client import LLMClient
from agents.llm.config import ChainLink, LLMConfig, chain_links
from agents.llm.exceptions import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMDeadlineError,
    LLMError,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from agents.llm.schemas import LLMRequest, LLMResponse

logger = logging.getLogger(__name__)

RATE_LIMIT_BENCH_S = 60.0
QUOTA_BENCH_S = 3600.0
AUTH_BENCH_S = 3600.0
OUTAGE_BENCH_S = 30.0

HEDGE_DEFAULT_S = 20.0  # before a provider has enough calls for a p90
HEDGE_MIN_S = 5.0
HEDGE_MAX_S = 30.0

# provider name -> monotonic time it may be asked again (shared by every client in the process)
_benched_until: dict[str, float] = {}
_lock = threading.Lock()


def bench(name: str, seconds: float) -> None:
    with _lock:
        _benched_until[name] = max(_benched_until.get(name, 0.0), time.monotonic() + seconds)


def benched_for(name: str) -> float:
    """Seconds until *name* is asked again (0 when it is available)."""
    with _lock:
        return max(0.0, _benched_until.get(name, 0.0) - time.monotonic())


def reset_benches() -> None:
    """Forget every bench (tests; an operator who fixed a key)."""
    with _lock:
        _benched_until.clear()


def bench_seconds(exc: LLMError) -> float:
    """How long a provider that raised *exc* is left out (0: only for this request)."""
    if isinstance(exc, LLMRateLimitError):
        if exc.quota_exhausted:
            return QUOTA_BENCH_S
        return max(exc.retry_after or RATE_LIMIT_BENCH_S, 1.0)
    if isinstance(exc, (LLMAuthenticationError, LLMConfigurationError)):  # needs a config change
        return AUTH_BENCH_S
    if isinstance(exc, (LLMProviderError, LLMTimeoutError, LLMConnectionError)):
        return OUTAGE_BENCH_S
    return 0.0


def hedge_delay(name: str, max_tokens: int) -> float:
    """Seconds to wait on *name*, for a request with room for *max_tokens*, before asking the next one too."""
    p90 = telemetry.p90_ms(name, telemetry.bucket(max_tokens))
    return HEDGE_DEFAULT_S if p90 is None else min(max(p90 / 1000, HEDGE_MIN_S), HEDGE_MAX_S)


class ChainProvider(LLMClient):
    """An ``LLMClient`` that answers with the first provider of the chain that can."""

    def __init__(self, config: LLMConfig, links: list[ChainLink] | None = None, *, transport=None) -> None:
        super().__init__(config)
        from agents.llm.providers.api import APIProvider

        links = chain_links() if links is None else links
        if not links:
            raise LLMConfigurationError("The LLM fallback chain has no provider with an API key.", provider="chain")
        self._links = [
            (link.name, APIProvider(
                LLMConfig(provider="api", api_key=link.api_key, model=link.model, base_url=link.base_url,
                          temperature=config.temperature, max_tokens=config.max_tokens, timeout=config.timeout,
                          max_retries=0),
                transport=transport, label=link.name, extra_body=dict(link.extra_body),
                reasoning_param=link.reasoning_param))
            for link in links
        ]
        logger.info("LLM fallback chain: %s", " -> ".join(f"{link.name} ({link.model})" for link in links))

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self._links]

    async def generate(self, request: LLMRequest) -> LLMResponse:
        ready = [(n, p) for n, p in self._links if benched_for(n) == 0]
        # A provider with a free slot first (chain order otherwise): it answers while a full one would queue
        ready.sort(key=lambda link: not slots.free(link[0]))
        order = ready or self._links  # all benched: try them anyway
        failures: list[tuple[str, LLMError]] = []
        i, hedged = 0, False
        while i < len(order):
            deadline.check("chain")
            spare = order[i + 1] if not hedged and i + 1 < len(order) else None
            response, failed, asked = await self._ask(request, order[i], spare)
            failures += failed
            if response is not None:
                if failures:
                    logger.info("LLM chain: %s answered after %s failed", response.provider,
                                ", ".join(n for n, _ in failures))
                return response
            hedged = hedged or asked == 2
            i += asked
        raise self._all_failed(failures)

    async def _ask(self, request: LLMRequest, link, spare) -> tuple[LLMResponse | None, list, int]:
        """Ask *link*, and *spare* too if *link* is still silent past its usual latency.

        Returns the first answer (or None), the failures in chain order and how many
        links were asked.  No request outlives this call: the rest are cancelled and awaited.
        """
        held = asyncio.get_running_loop().create_future()
        context = contextvars.copy_context()
        context.run(slots.on_hold.set, held)
        first = asyncio.create_task(link[1].generate(request), context=context)
        names = {first: link[0]}
        failed: dict[str, LLMError] = {}
        try:
            if spare:  # the hedge clock starts once the request holds its slot: queueing is not slowness
                await asyncio.wait({first, held}, return_when=asyncio.FIRST_COMPLETED)
            done, pending = await asyncio.wait(
                {first}, timeout=hedge_delay(link[0], link[1].max_tokens_for(request)) if spare else None)
            if not done and benched_for(spare[0]) == 0:
                deadline.check("chain")
                # Only with a slot open now: a hedge that queues would be sent late, or never
                if hedge := await slots.try_slot(spare[0], lambda: spare[1].generate(request)):
                    pending.add(hedge)
                    names[hedge] = spare[0]
            while True:
                # A provider failure beside an answer is still benched; an answer beats a deadline or a bug
                for task in sorted(done, key=self._settle_order):
                    exc = task.exception()
                    if exc is None:
                        return task.result(), self._in_order(names, failed), len(names)
                    if isinstance(exc, LLMDeadlineError) or not isinstance(exc, LLMError):
                        raise exc  # the caller's budget ran out (or a bug): no bench, no further links
                    self._note_failure(names[task], exc)
                    failed[names[task]] = exc
                if not pending:
                    return None, self._in_order(names, failed), len(names)
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in names:
                task.cancel()
            # return_exceptions absorbs only the children's cancellation, never this task's own
            await asyncio.gather(*names, return_exceptions=True)

    @staticmethod
    def _settle_order(task: asyncio.Task) -> int:
        """0: a provider's failure (bench it), 1: an answer, 2: the caller's deadline or a bug."""
        exc = task.exception()
        if exc is None:
            return 1
        return 0 if isinstance(exc, LLMError) and not isinstance(exc, LLMDeadlineError) else 2

    @staticmethod
    def _in_order(names: dict, failed: dict[str, LLMError]) -> list[tuple[str, LLMError]]:
        return [(name, failed[name]) for name in names.values() if name in failed]

    @staticmethod
    def _note_failure(name: str, exc: LLMError) -> None:
        seconds = bench_seconds(exc)
        if seconds:
            bench(name, seconds)
        level = logging.WARNING if isinstance(exc, (LLMAuthenticationError, LLMConfigurationError)) else logging.INFO
        logger.log(level, "LLM provider %s failed (%s: %s)%s; trying the next one", name,
                   type(exc).__name__, str(exc)[:200], f", benched {seconds:.0f}s" if seconds else "")

    @staticmethod
    def _all_failed(failures: list[tuple[str, LLMError]]) -> LLMError:
        summary = "; ".join(f"{name}: {type(exc).__name__}" for name, exc in failures)
        message = f"Every LLM provider in the chain failed ({summary})."
        if failures and all(isinstance(exc, LLMRateLimitError) for _, exc in failures):
            # The session may wait for the soonest one and try again
            waits = [exc.retry_after for _, exc in failures if exc.retry_after]
            return LLMRateLimitError(message, provider="chain", retry_after=min(waits) if waits else None,
                                     quota_exhausted=all(exc.quota_exhausted for _, exc in failures))
        if failures and all(isinstance(exc, LLMAuthenticationError) for _, exc in failures):
            return LLMAuthenticationError(message, provider="chain")
        return LLMProviderError(message, provider="chain")
