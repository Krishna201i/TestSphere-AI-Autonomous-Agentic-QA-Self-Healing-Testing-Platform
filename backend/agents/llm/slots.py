"""
Per-provider concurrency slots: each provider takes only so many calls at once
(``LLM_CONCURRENCY="gemini=3,groq=4"``), so parallel work queues here instead of
drawing 429s.  One semaphore per provider per event loop, made on first use.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import weakref
from collections.abc import AsyncIterator

from agents.llm import deadline
from agents.llm.exceptions import LLMDeadlineError

logger = logging.getLogger(__name__)

DEFAULT_CONCURRENCY = 3

_slots: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Semaphore]] = (
    weakref.WeakKeyDictionary()
)


def reset() -> None:
    """Forget every semaphore, so the next call re-reads the environment (tests)."""
    _slots.clear()


def _limit(provider: str) -> int:
    raw = os.getenv("LLM_CONCURRENCY", "")
    for part in filter(None, (p.strip() for p in raw.split(","))):
        name, _, value = part.partition("=")
        if name.strip() != provider:
            continue
        try:
            limit = int(value)
        except ValueError:
            limit = 0
        if limit >= 1:
            return limit
        logger.warning("LLM_CONCURRENCY entry %r is not 'name=positive number'; using %d",
                       part, DEFAULT_CONCURRENCY)
    return DEFAULT_CONCURRENCY


def _semaphore(provider: str) -> asyncio.Semaphore:
    per_loop = _slots.setdefault(asyncio.get_running_loop(), {})
    if provider not in per_loop:
        per_loop[provider] = asyncio.Semaphore(_limit(provider))
    return per_loop[provider]


def free(provider: str) -> bool:
    """A slot is open right now (hedging asks before sending a second call)."""
    return not _semaphore(provider).locked()


@contextlib.asynccontextmanager
async def slot(provider: str) -> AsyncIterator[None]:
    """Hold one of *provider*'s slots; the wait ends with the caller's deadline."""
    sem = _semaphore(provider)
    left = deadline.remaining()
    try:
        # Not wait_for: on 3.11 it can swallow a cancellation arriving as the slot opens
        async with asyncio.timeout(None if left is None else max(left, 0)):
            await sem.acquire()
    except TimeoutError as exc:
        raise LLMDeadlineError("The caller's deadline ran out waiting for a free slot.",
                               provider=provider) from exc
    try:
        yield
    finally:
        sem.release()
