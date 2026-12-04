"""
TestSphere-AI — LLM call telemetry.

Every model call is logged on ``testsphere.llm`` and kept in a per-provider
window of the last ``WINDOW`` calls, so latency percentiles (used to decide
when to hedge a slow call) and success rates reflect recent behaviour.
Process-wide, like the chain's bench times.
"""

from __future__ import annotations

import logging
import math
import threading
from collections import deque
from dataclasses import dataclass

logger = logging.getLogger("testsphere.llm")

WINDOW = 100
MIN_SAMPLES = 10  # successful calls needed before a percentile means anything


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


_lock = threading.Lock()
_windows: dict[str, deque[CallRecord]] = {}


def record(call: CallRecord) -> None:
    logger.info(
        "llm call provider=%s model=%s ms=%d prompt=%d reasoning=%d answer=%d finish=%s outcome=%s",
        call.provider, call.model, call.latency_ms, call.prompt_tokens,
        call.reasoning_tokens, call.answer_tokens, call.finish_reason, call.outcome,
    )
    with _lock:
        _windows.setdefault(call.provider, deque(maxlen=WINDOW)).append(call)


def _percentile(sorted_ms: list[int], pct: int) -> int:
    """Nearest-rank percentile of an ascending, non-empty list."""
    return sorted_ms[max(1, math.ceil(pct / 100 * len(sorted_ms))) - 1]


def _ok_latencies(provider: str) -> tuple[int, list[int]]:
    with _lock:
        calls = list(_windows.get(provider, ()))
    return len(calls), sorted(c.latency_ms for c in calls if c.outcome == "ok")


def p90_ms(provider: str) -> float | None:
    _, ok = _ok_latencies(provider)
    return float(_percentile(ok, 90)) if len(ok) >= MIN_SAMPLES else None


def stats() -> dict[str, dict]:
    result: dict[str, dict] = {}
    for provider in list(_windows):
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
