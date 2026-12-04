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

from agents.llm.exceptions import LLMTimeoutError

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
    if left is not None and left <= 0:
        raise LLMTimeoutError("No time left before the caller's deadline.", provider=provider)
    return left
