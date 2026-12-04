"""
A caller's deadline, carried in a context variable down through the session's
retries, the fallback chain and each HTTP call: no layer waits past it, and no
retry starts that cannot finish.  Tasks started inside inherit it.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Iterator
from contextvars import ContextVar

from agents.llm.exceptions import LLMDeadlineError

# Below this much time left a request cannot usefully start: the OS clock ticks
# coarsely (15.6 ms on Windows), so timers fire early and "a few ms left" is spent.
MIN_USEFUL_S = 0.05

_deadline: ContextVar[float | None] = ContextVar("llm_deadline", default=None)


@contextlib.contextmanager
def within(seconds: float) -> Iterator[None]:
    """Bound everything below by *seconds* from now; a nested call can only shorten it."""
    end = time.monotonic() + seconds
    current = _deadline.get()
    token = _deadline.set(end if current is None else min(current, end))
    try:
        yield
    finally:
        _deadline.reset(token)


def remaining() -> float | None:
    """Seconds left (may be negative), or None when there is no deadline."""
    end = _deadline.get()
    return None if end is None else end - time.monotonic()


def check(provider: str) -> float | None:
    """The seconds left; raises ``LLMTimeoutError`` when none are."""
    left = remaining()
    if left is not None and left <= MIN_USEFUL_S:
        raise LLMDeadlineError("No time left before the caller's deadline.", provider=provider)
    return left
