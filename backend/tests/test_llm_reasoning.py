"""Reasoning control: calls say how much to think, with room for it on top of the answer.

HTTP is stubbed with httpx.MockTransport: no network.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from agents.llm.config import ChainLink, LLMConfig, chain_link
from agents.llm.providers import chain as chain_mod
from agents.llm.providers.api import APIProvider
from agents.llm.providers.chain import ChainProvider
from agents.llm.schemas import LLMRequest

OK = {"model": "m", "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
      "usage": {"prompt_tokens": 1, "completion_tokens": 1}}


def provider(bodies: list[dict], replies=None, **kwargs) -> APIProvider:
    replies = list(replies or [(200, OK)])

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        status, payload = replies.pop(0) if len(replies) > 1 else replies[0]
        return httpx.Response(status, json=payload)

    config = LLMConfig(provider="api", api_key="k", model="m", max_retries=0)
    return APIProvider(config, transport=httpx.MockTransport(handler), **kwargs)


@pytest.mark.asyncio
async def test_a_reasoning_model_gets_the_effort_and_room_on_top_of_the_answer():
    bodies: list[dict] = []
    await provider(bodies, reasoning_param="reasoning_effort").generate(
        LLMRequest(prompt="p", max_tokens=1800, reasoning="low"))
    assert bodies[0]["reasoning_effort"] == "low" and bodies[0]["max_tokens"] == 1800 + 1024


@pytest.mark.asyncio
async def test_a_model_without_a_reasoning_parameter_gets_neither():
    bodies: list[dict] = []
    await provider(bodies).generate(LLMRequest(prompt="p", max_tokens=1800, reasoning="low"))
    assert "reasoning_effort" not in bodies[0] and bodies[0]["max_tokens"] == 1800


@pytest.mark.asyncio
async def test_no_reasoning_asked_sends_nothing_extra():
    bodies: list[dict] = []
    await provider(bodies, reasoning_param="reasoning_effort").generate(LLMRequest(prompt="p", max_tokens=1800))
    assert "reasoning_effort" not in bodies[0] and bodies[0]["max_tokens"] == 1800


@pytest.mark.asyncio
async def test_a_model_that_refuses_reasoning_effort_is_asked_again_without_it():
    bodies: list[dict] = []
    refusal = (400, {"error": {"message": "Unknown parameter: reasoning_effort"}})
    answer = await provider(bodies, [refusal, (200, OK)], reasoning_param="reasoning_effort").generate(
        LLMRequest(prompt="p", max_tokens=1800, reasoning="low"))
    assert answer.content == "hi" and len(bodies) == 2
    assert "reasoning_effort" not in bodies[1] and bodies[1]["max_tokens"] == 1800


@pytest.mark.asyncio
async def test_a_refusal_is_remembered_so_later_calls_send_one_request():
    bodies: list[dict] = []
    refusal = (400, {"error": {"message": "Unknown parameter: reasoning_effort"}})
    model = provider(bodies, [refusal, (200, OK)], reasoning_param="reasoning_effort")
    await model.generate(LLMRequest(prompt="p", max_tokens=1800, reasoning="low"))
    await model.generate(LLMRequest(prompt="p", max_tokens=1800, reasoning="low"))
    assert len(bodies) == 3  # the refusal, its retry, then one request
    assert "reasoning_effort" not in bodies[2] and bodies[2]["max_tokens"] == 1800


@pytest.mark.asyncio
async def test_calls_in_flight_when_reasoning_is_refused_are_each_asked_again():
    bodies: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if "reasoning_effort" in body:
            await asyncio.sleep(0.05)  # both calls are in flight when the first refusal lands
            return httpx.Response(400, json={"error": {"message": "Unknown parameter: reasoning_effort"}})
        return httpx.Response(200, json=OK)

    config = LLMConfig(provider="api", api_key="k", model="m", max_retries=0)
    model = APIProvider(config, transport=httpx.MockTransport(handler), reasoning_param="reasoning_effort")
    async with asyncio.timeout(3):
        answers = await asyncio.gather(*(model.generate(LLMRequest(prompt="p", reasoning="low")) for _ in range(2)))
    assert [a.content for a in answers] == ["hi", "hi"] and len(bodies) == 4


@pytest.mark.asyncio
async def test_the_chain_sends_reasoning_effort_only_to_gemini_and_groq(monkeypatch):
    chain_mod.reset_benches()
    for name in ("GEMINI_MODEL", "GROQ_MODEL"):
        monkeypatch.delenv(name, raising=False)
    names = ["nvidia-gemma", "nvidia-nemotron", "groq", "gemini"]
    links = [ChainLink(l.name, f"https://{l.name}.test/v1", l.model, "k", l.extra_body, l.reasoning_param)
             for l in map(chain_link, names)]
    assert {l.name: l.reasoning_param for l in links} == {
        "nvidia-gemma": None, "nvidia-nemotron": None, "groq": "reasoning_effort", "gemini": "reasoning_effort"}
    seen: dict[str, dict] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen[request.url.host] = json.loads(request.content)
        return httpx.Response(429, json={"error": {"message": "slow down"}})

    chain = ChainProvider(LLMConfig(provider="chain", model="chain", max_retries=0), links,
                          transport=httpx.MockTransport(handler))
    with pytest.raises(Exception):  # noqa: B017 - every link is limited; we only read what each was sent
        await chain.generate(LLMRequest(prompt="p", max_tokens=1800, reasoning="low"))
    assert set(seen) == {f"{n}.test" for n in names}
    for name in names:
        sent = seen[f"{name}.test"]
        wants = name in ("groq", "gemini")
        assert ("reasoning_effort" in sent) is wants and sent["max_tokens"] == (2824 if wants else 1800)
    chain_mod.reset_benches()


def test_structured_callers_ask_for_low_reasoning():
    root = Path(__file__).resolve().parents[1]
    wanted = {"app/services/test_studio.py": "low", "app/services/flow_suggest.py": "low",
              "agents/planner/planner.py": "low", "agents/explorer/explorer.py": "low",
              "agents/healer/llm_healing_evaluator.py": "low", "agents/analyzer/analyzer.py": "low",
              "app/pipeline/ai_fix.py": "medium"}
    for path, level in wanted.items():
        source = (root / path).read_text(encoding="utf-8")
        assert source.count("LLMRequest(") == 1 and f'reasoning="{level}"' in source, path
