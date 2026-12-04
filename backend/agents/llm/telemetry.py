"""
TestSphere-AI — LLM call telemetry.

Every model call is logged on ``testsphere.llm`` and kept in a window of the
last ``WINDOW`` calls per provider and request size, so latency percentiles
(used to decide when to hedge a slow call) and success rates reflect recent
behaviour.  A size bucket comes from the request's room in tokens (answer plus
thinking allowance): a 400-token step and a 12288-token fix take very
different times, so each size has its own p90.  Process-wide, like the
chain's bench times.
"""

from __future__ import annotations

import bisect
import logging
import math
import threading
from collections import deque
from dataclasses import dataclass

logger = logging.getLogger("testsphere.llm")

WINDOW = 100
MIN_SAMPLES = 10  # successful calls needed before a percentile means anything
BUCKETS = (1536, 6144)  # largest max_tokens of the small and medium sizes; larger is the third


def bucket(max_tokens: int) -> int:
    """The size bucket (0, 1 or 2) of a request with room for *max_tokens* tokens."""
    return bisect.bisect_left(BUCKETS, max_tokens)


@dataclass(frozen=True)
class CallRecord:
    provider: str
    model: str
    latency_ms: int
    prompt_tokens: int
    reasoning_tokens: int
    answer_tokens: int
    finish_reason: str
    outcome: str  # "ok" or the exception class name
    max_tokens: int = 0  # the room the request gave: answer plus thinking allowance


_lock = threading.Lock()
_windows: dict[tuple[str, int], deque[CallRecord]] = {}  # (provider, size bucket) -> its last calls


def record(call: CallRecord) -> None:
    logger.info(
        "llm call provider=%s model=%s ms=%d prompt=%d reasoning=%d answer=%d max_tokens=%d finish=%s outcome=%s",
        call.provider, call.model, call.latency_ms, call.prompt_tokens, call.reasoning_tokens,
        call.answer_tokens, call.max_tokens, call.finish_reason, call.outcome,
    )
    with _lock:
        _windows.setdefault((call.provider, bucket(call.max_tokens)), deque(maxlen=WINDOW)).append(call)


def _percentile(sorted_ms: list[int], pct: int) -> int:
    """Nearest-rank percentile of an ascending, non-empty list."""
    return sorted_ms[max(1, math.ceil(pct / 100 * len(sorted_ms))) - 1]


def _ok_latencies(provider: str, size: int | None = None) -> tuple[int, list[int]]:
    """(calls, ascending latencies of the successful ones) of *provider*, of one size or all."""
    with _lock:
        calls = [c for (name, b), window in _windows.items() if name == provider and size in (None, b)
                 for c in window]
    return len(calls), sorted(c.latency_ms for c in calls if c.outcome == "ok")


def p90_ms(provider: str, size: int) -> float | None:
    """*provider*'s p90 latency for requests of size bucket *size*, once it has enough of them."""
    _, ok = _ok_latencies(provider, size)
    return float(_percentile(ok, 90)) if len(ok) >= MIN_SAMPLES else None


def stats() -> dict[str, dict]:
    """Per provider, over every request size (the admin view)."""
    with _lock:
        providers = sorted({name for name, _ in _windows})
    result: dict[str, dict] = {}
    for provider in providers:
        total, ok = _ok_latencies(provider)
        enough = len(ok) >= MIN_SAMPLES
        result[provider] = {
            "calls": total,
            "ok_rate": len(ok) / total if total else 0.0,
            "p50_ms": _percentile(ok, 50) if enough else None,
            "p90_ms": _percentile(ok, 90) if enough else None,
        }
    return result


def reset() -> None:
    with _lock:
        _windows.clear()
