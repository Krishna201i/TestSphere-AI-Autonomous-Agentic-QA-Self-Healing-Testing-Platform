"""The provider check asks each model the way the chain does, and an empty reply is not an answer."""

from __future__ import annotations

from agents.llm import check as check_mod
from agents.llm.config import ChainLink
from agents.llm.schemas import LLMResponse

KIMI = ChainLink("nvidia-kimi", "https://nvidia.test/v1", "moonshotai/kimi-k3.1-pro", "k", reasoning_param="reasoning_effort")


def fake_provider(reply: str, seen: dict):
    class Provider:
        def __init__(self, config, *, label, extra_body=None, reasoning_param=None):
            seen.update(reasoning_param=reasoning_param)

        async def generate(self, request):
            seen.update(reasoning=request.reasoning)
            return LLMResponse(content=reply, model="m", provider="nvidia-kimi")

    return Provider


async def test_a_thinking_model_is_asked_with_room_to_think(monkeypatch, capsys):
    seen: dict = {}
    monkeypatch.setattr(check_mod, "chain_links", lambda configured_only=False: [KIMI])
    monkeypatch.setattr(check_mod, "APIProvider", fake_provider("ok", seen))
    assert await check_mod.check() == 0
    # Without its reasoning setting, Kimi spent the 20 tokens thinking and answered nothing
    assert seen == {"reasoning_param": "reasoning_effort", "reasoning": "low"}
    assert "ok in" in capsys.readouterr().out


async def test_an_empty_reply_is_reported_as_a_failure(monkeypatch, capsys):
    monkeypatch.setattr(check_mod, "chain_links", lambda configured_only=False: [KIMI])
    monkeypatch.setattr(check_mod, "APIProvider", fake_provider("  ", {}))
    assert await check_mod.check() == 1
    out = capsys.readouterr().out
    assert "FAILED" in out and "empty" in out and "0 provider(s) answered." in out
