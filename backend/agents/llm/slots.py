"""
Per-provider concurrency slots: each provider takes only so many calls at once
(``LLM_CONCURRENCY="gemini=3,groq=4"``), so parallel work queues here instead of
drawing 429s.  One semaphore per provider per event loop, made on first use.

Hedging needs two more things from here: when a request starts to hold its slot
(``on_hold``: the hedge clock starts then, since time queued is not the provider
being slow), and a slot taken at once or not at all (``try_slot``).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import os
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TypeVar

from agents.llm import deadline
from agents.llm.exceptions import LLMDeadlineError

logger = logging.getLogger(__name__)

DEFAULT_CONCURRENCY = 3

T = TypeVar("T")

# Resolved once the request started in a context carrying it holds its slot
on_hold: contextvars.ContextVar[asyncio.Future | None] = contextvars.ContextVar("llm_slot_on_hold", default=None)
# The provider whose slot ``try_slot`` already took for this task
_taken: contextvars.ContextVar[str | None] = contextvars.ContextVar("llm_slot_taken", default=None)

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


async def try_slot(provider: str, call: Callable[[], Awaitable[T]]) -> asyncio.Task[T] | None:
    """Start ``call()`` as a task holding one of *provider*'s slots, taken now, never waiting;
    None (and nothing started) when none is open.  The task's own ``slot(provider)`` uses it,
    and it is freed when the task ends, even one cancelled before it ran."""
    sem = _semaphore(provider)
    if sem.locked():
        return None
    await sem.acquire()  # does not suspend while a slot is open, so nothing can take it first
    context = contextvars.copy_context()
    context.run(_taken.set, provider)
    task = asyncio.create_task(call(), context=context)
    task.add_done_callback(lambda _: sem.release())
    return task


@contextlib.asynccontextmanager
async def slot(provider: str) -> AsyncIterator[None]:
    """Hold one of *provider*'s slots; the wait ends with the caller's deadline."""
    if _taken.get() == provider:  # try_slot took it for this task, and frees it when the task ends
        _taken.set(None)
        yield
        return
    sem = _semaphore(provider)
    left = deadline.remaining()
    try:
        # Not wait_for: on 3.11 it can swallow a cancellation arriving as the slot opens
        async with asyncio.timeout(None if left is None else max(left, 0)):
            await sem.acquire()
    except TimeoutError as exc:
        raise LLMDeadlineError("The caller's deadline ran out waiting for a free slot.",
                               provider=provider) from exc
    held = on_hold.get()
    if held is not None and not held.done():
        held.set_result(None)
    try:
        yield
    finally:
        sem.release()
