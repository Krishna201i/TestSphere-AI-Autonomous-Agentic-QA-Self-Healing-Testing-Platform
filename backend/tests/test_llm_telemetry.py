"""Telemetry: every model call is logged and measured. No network."""

from __future__ import annotations

import asyncio
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from agents.llm import deadline, telemetry
from agents.llm.config import LLMConfig
from agents.llm.exceptions import LLMDeadlineError, LLMRateLimitError
from agents.llm.providers.api import APIProvider
from agents.llm.schemas import LLMRequest
from agents.llm.telemetry import CallRecord
from app import auth
from app.config import settings
from app.main import app
from app.models import PIPELINE_RUNS


@pytest.fixture(autouse=True)
def clean():
    from app.api import system

    telemetry.reset()
    system._worker_stats.update(at=None, stats=None)
    yield
    telemetry.reset()
    system._worker_stats.update(at=None, stats=None)


def _provider(handler) -> APIProvider:
    config = LLMConfig(provider="api", api_key="sk-test", model="m", max_retries=0)
    return APIProvider(config, transport=httpx.MockTransport(handler), label="groq")


def _body(**extra) -> dict:
    return {"model": "m", "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}], **extra}


def _call(provider: APIProvider):
    return asyncio.run(provider.generate(LLMRequest(prompt="hello")))


def test_every_call_is_logged_with_its_tokens(caplog):
    usage = {"prompt_tokens": 50, "completion_tokens": 20, "completion_tokens_details": {"reasoning_tokens": 700}}
    provider = _provider(lambda r: httpx.Response(200, json=_body(usage=usage)))
    with caplog.at_level(logging.INFO, logger="testsphere.llm"):
        _call(provider)
    lines = [r.getMessage() for r in caplog.records if r.name == "testsphere.llm"]
    assert len(lines) == 1
    for part in ("provider=groq", "prompt=50", "reasoning=700", "answer=20", "finish=stop", "outcome=ok"):
        assert part in lines[0]


def test_a_successful_call_writes_one_line(caplog):
    provider = _provider(lambda r: httpx.Response(200, json=_body()))
    with caplog.at_level(logging.INFO):
        caplog.clear()
        _call(provider)
    names = [r.name for r in caplog.records]
    assert [n for n in names if not n.startswith("httpx")] == ["testsphere.llm"], names


def test_a_failed_call_is_logged_with_its_error_name(caplog):
    provider = _provider(lambda r: httpx.Response(429, json={"error": {"message": "slow down"}}))
    with caplog.at_level(logging.INFO, logger="testsphere.llm"), pytest.raises(LLMRateLimitError):
        _call(provider)
    assert "outcome=LLMRateLimitError" in caplog.text


def test_a_response_without_usage_is_recorded_as_zeros(caplog):
    provider = _provider(lambda r: httpx.Response(200, json=_body()))
    with caplog.at_level(logging.INFO, logger="testsphere.llm"):
        _call(provider)
    assert "prompt=0 reasoning=0 answer=0" in caplog.text


def test_a_call_cancelled_in_flight_is_recorded_as_cancelled_not_as_a_failure(caplog):
    async def hang(request):
        await asyncio.sleep(10)

    async def run():
        task = asyncio.create_task(_provider(hang).generate(LLMRequest(prompt="hello")))
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with caplog.at_level(logging.INFO, logger="testsphere.llm"):
        asyncio.run(asyncio.wait_for(run(), 3))
    assert "outcome=cancelled" in caplog.text
    s = telemetry.stats()["groq"]
    assert s["calls"] == 1 and s["ok_rate"] is None  # sent, then abandoned: no verdict on the provider


def test_a_call_whose_deadline_runs_out_in_flight_is_not_a_provider_failure():
    async def slow(request):
        await asyncio.sleep(10)

    async def run():
        with deadline.within(0.3), pytest.raises(LLMDeadlineError):
            await _provider(slow).generate(LLMRequest(prompt="hello"))

    asyncio.run(asyncio.wait_for(run(), 3))
    s = telemetry.stats()["groq"]
    assert s["calls"] == 1 and s["ok_rate"] is None


def test_a_call_with_no_time_left_when_it_gets_its_slot_is_not_sent_or_recorded():
    sent = []

    async def run():
        with deadline.within(0.02), pytest.raises(LLMDeadlineError):
            await _provider(lambda r: sent.append(r) or httpx.Response(200, json=_body())).generate(
                LLMRequest(prompt="hello"))

    asyncio.run(run())
    assert sent == [] and telemetry.stats() == {}


def test_abandoned_calls_are_left_out_of_the_success_rate_but_bound_the_latency_from_below():
    for _ in range(9):
        telemetry.record(CallRecord("groq", "m", 100, 0, 0, 0, "stop", "ok"))
    telemetry.record(CallRecord("groq", "m", 50, 0, 0, 0, "error", "LLMProviderError"))
    telemetry.record(CallRecord("groq", "m", 4000, 0, 0, 0, "error", "LLMDeadlineError"))
    telemetry.record(CallRecord("groq", "m", 5000, 0, 0, 0, "error", "cancelled"))
    s = telemetry.stats()["groq"]
    assert s["calls"] == 12 and s["ok_rate"] == 0.9  # 9 of the 10 calls that got an answer or a failure
    assert telemetry.p90_ms("groq", 0) == s["p90_ms"] == 4000  # the provider took at least that long


def test_an_unexpected_error_is_not_recorded_as_ok(caplog):
    def boom(request):
        raise RuntimeError("bug")

    with caplog.at_level(logging.INFO, logger="testsphere.llm"), pytest.raises(RuntimeError):
        _call(_provider(boom))
    assert "outcome=RuntimeError" in caplog.text and "outcome=ok" not in caplog.text
    assert telemetry.p90_ms("groq", 0) is None


def test_stats_give_success_rate_and_latency_percentiles():
    for ms in range(1, 21):
        telemetry.record(CallRecord("groq", "m", ms * 100, 0, 0, 0, "stop", "ok"))
    telemetry.record(CallRecord("groq", "m", 50, 0, 0, 0, "stop", "LLMTimeoutError"))
    s = telemetry.stats()["groq"]
    assert s["calls"] == 21 and round(s["ok_rate"], 2) == 0.95 and s["p90_ms"] == 1800


def test_p90_needs_ten_successful_calls():
    for _ in range(9):
        telemetry.record(CallRecord("groq", "m", 100, 0, 0, 0, "stop", "ok"))
    assert telemetry.p90_ms("groq", 0) is None
    telemetry.record(CallRecord("groq", "m", 100, 0, 0, 0, "stop", "ok"))
    assert telemetry.p90_ms("groq", 0) == 100


def test_requests_fall_in_size_buckets_by_their_room_in_tokens():
    sizes = {1024: 0, 1536: 0, 1537: 1, 6144: 1, 6145: 2, 12288: 2}
    assert {size: telemetry.bucket(size) for size in sizes} == sizes


def test_each_request_size_has_its_own_p90():
    for _ in range(10):
        telemetry.record(CallRecord("groq", "m", 1000, 0, 0, 0, "stop", "ok", max_tokens=1424))
        telemetry.record(CallRecord("groq", "m", 30000, 0, 0, 0, "stop", "ok", max_tokens=5120))
    assert telemetry.p90_ms("groq", telemetry.bucket(1424)) == 1000
    assert telemetry.p90_ms("groq", telemetry.bucket(5120)) == 30000
    assert telemetry.p90_ms("groq", telemetry.bucket(12288)) is None  # too few calls of that size
    s = telemetry.stats()["groq"]  # the admin view stays per provider
    assert s["calls"] == 20 and s["p90_ms"] == 30000


def test_a_call_is_recorded_with_its_room_including_the_thinking_allowance(caplog):
    config = LLMConfig(provider="api", api_key="sk-test", model="m", max_retries=0)
    provider = APIProvider(config, transport=httpx.MockTransport(lambda r: httpx.Response(200, json=_body())),
                           label="groq", reasoning_param="reasoning_effort")
    with caplog.at_level(logging.INFO, logger="testsphere.llm"):
        asyncio.run(provider.generate(LLMRequest(prompt="hello", max_tokens=400, reasoning="low")))
    assert "max_tokens=1424" in caplog.text  # 400 for the answer + 1024 for thinking
    assert telemetry.p90_ms("groq", telemetry.bucket(1424)) is None and telemetry.stats()["groq"]["calls"] == 1


def test_signed_in_system_info_shows_provider_stats(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)
    monkeypatch.setattr(auth, "verify_token", lambda token: {"sub": "alice", "email": "a@example.com"})
    monkeypatch.setenv("LLM_PROVIDER", "chain")
    monkeypatch.setenv("GROQ_API_KEY", "gq")
    telemetry.record(CallRecord("groq", "m", 100, 0, 0, 0, "stop", "ok"))
    chain = TestClient(app).get("/api/system", headers={"Authorization": "Bearer t"}).json()["llm"]["chain"]
    assert chain[0]["name"] == "groq" and chain[0]["stats"] == {"api": telemetry.stats()["groq"]}  # no worker yet


def _count_run_reads(store, monkeypatch) -> list[int]:
    reads, find = [], store.find
    monkeypatch.setattr(store, "find", lambda collection, *a, **kw: (
        reads.append(1) if collection == PIPELINE_RUNS else None, find(collection, *a, **kw))[1])
    return reads


def test_system_info_reads_no_run_records_without_a_worker(monkeypatch, fresh_store):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)
    monkeypatch.setattr(auth, "verify_token", lambda token: {"sub": "alice", "email": "a@example.com"})
    monkeypatch.setattr(settings, "PIPELINE_EXECUTION", "inline")
    monkeypatch.setenv("LLM_PROVIDER", "chain")
    monkeypatch.setenv("GROQ_API_KEY", "gq")
    reads = _count_run_reads(fresh_store, monkeypatch)
    TestClient(app).get("/api/system", headers={"Authorization": "Bearer t"})
    assert reads == []  # the dashboard polls this every minute: each read is a database round trip


def test_system_info_reads_the_workers_stats_once_a_minute(monkeypatch, fresh_store):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)
    monkeypatch.setattr(auth, "verify_token", lambda token: {"sub": "alice", "email": "a@example.com"})
    monkeypatch.setattr(settings, "PIPELINE_EXECUTION", "worker")
    monkeypatch.setenv("LLM_PROVIDER", "chain")
    monkeypatch.setenv("GROQ_API_KEY", "gq")
    reads = _count_run_reads(fresh_store, monkeypatch)
    client = TestClient(app)
    for _ in range(3):
        client.get("/api/system", headers={"Authorization": "Bearer t"})
    assert len(reads) == 1


def test_system_info_shows_the_workers_stats_from_its_last_heartbeat(monkeypatch, fresh_store):
    monkeypatch.setattr(settings, "PIPELINE_EXECUTION", "worker")
    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)
    monkeypatch.setattr(auth, "verify_token", lambda token: {"sub": "alice", "email": "a@example.com"})
    monkeypatch.setenv("LLM_PROVIDER", "chain")
    monkeypatch.setenv("GROQ_API_KEY", "gq")
    worker_groq = {"calls": 40, "ok_rate": 0.95, "p50_ms": 3000, "p90_ms": 9000}
    fresh_store.insert(PIPELINE_RUNS, status="done", heartbeat_at="2026-12-04T10:00:00+00:00",
                       llm_stats={"groq": {"calls": 1, "ok_rate": 1.0, "p50_ms": None, "p90_ms": None}})
    fresh_store.insert(PIPELINE_RUNS, status="running", heartbeat_at="2026-12-04T11:00:00+00:00",
                       llm_stats={"groq": worker_groq})
    fresh_store.insert(PIPELINE_RUNS, status="queued")
    chain = TestClient(app).get("/api/system", headers={"Authorization": "Bearer t"}).json()["llm"]["chain"]
    assert chain[0]["stats"] == {"api": None, "worker": worker_groq}  # the latest heartbeat's
