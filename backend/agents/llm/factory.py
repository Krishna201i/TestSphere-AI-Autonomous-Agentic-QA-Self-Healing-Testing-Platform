"""
TestSphere-AI — LLM Provider Factory

Returns the correct LLM provider based on configuration.

Usage::

    # Get a raw provider (Day 2)
    config = LLMConfig.from_env()
    provider = get_llm_provider(config)
    response = await provider.generate(request)

    # Get a full client session with retries, validation, etc. (Day 3)
    client = create_llm_client(config)
    response = await client.generate(request)

Provider selection is driven by ``LLM_PROVIDER`` env var::

    LLM_PROVIDER=mock   →  MockLLMProvider  (default, no deps)
    LLM_PROVIDER=local  →  APIProvider      (local OpenAI-compatible server, e.g. Ollama)
    LLM_PROVIDER=api    →  APIProvider      (OpenAI-compatible chat API)
    LLM_PROVIDER=chain  →  ChainProvider    (fallback chain: Gemini, NVIDIA Nemotron, NVIDIA Gemma, Groq)
"""

from __future__ import annotations

import logging

from agents.llm.client import LLMClient, LLMClientSession
from agents.llm.config import LLMConfig
from agents.llm.exceptions import LLMConfigurationError

logger = logging.getLogger(__name__)


def get_llm_provider(config: LLMConfig | None = None) -> LLMClient:
    """Create and return an LLM provider based on configuration.

    Parameters
    ----------
    config:
        LLM configuration. If ``None``, loads from environment.

    Returns
    -------
    LLMClient
        A concrete LLM provider instance.

    Raises
    ------
    LLMConfigurationError
        If the provider is unknown or not yet implemented.
    """
    if config is None:
        config = LLMConfig.from_env()

    config.validate()

    provider = config.provider

    if provider == "mock":
        from agents.llm.providers.mock import MockLLMProvider

        logger.info("Creating MockLLMProvider (model=%s)", config.model)
        return MockLLMProvider(config)

    if provider in ("api", "local"):
        # local = an OpenAI-compatible server on your machine (Ollama, vLLM, ...)
        from agents.llm.providers.api import APIProvider

        logger.info("Creating APIProvider (provider=%s, model=%s)", provider, config.model)
        return APIProvider(config, reasoning_param=config.reasoning_param)

    if provider == "chain":
        # Gemini -> NVIDIA Nemotron -> NVIDIA Gemma -> Groq (LLM_CHAIN), failing over on limits and outages
        from agents.llm.providers.chain import ChainProvider

        return ChainProvider(config)

    raise LLMConfigurationError(
        f"Unknown LLM_PROVIDER '{provider}'. "
        f"Valid providers: mock, local, api, chain.",
        provider="config",
    )


def create_llm_client(config: LLMConfig | None = None) -> LLMClientSession:
    """Create a full LLM client session with validation, retries, etc.

    This is the recommended entry point for AI agents.  It creates
    the appropriate provider via ``get_llm_provider()`` and wraps it
    in an ``LLMClientSession``.

    Parameters
    ----------
    config:
        LLM configuration. If ``None``, loads from environment.

    Returns
    -------
    LLMClientSession
        A client session wrapping the configured provider.

    Raises
    ------
    LLMConfigurationError
        If the provider is unknown or not yet implemented.

    Usage::

        client = create_llm_client()
        response = await client.generate(LLMRequest(prompt="…"))
    """
    if config is None:
        config = LLMConfig.from_env()

    provider = get_llm_provider(config)
    return LLMClientSession(provider, config)
