"""
TestSphere-AI — LLM Client Interface & Session

Abstract base class for LLM providers, plus the concrete
``LLMClientSession`` that wraps any provider with:

- Request validation
- Response normalization
- Retry logic (configurable, transient-only)
- Timeout handling
- Error translation

Architecture::

    Agent
      ↓
    LLMClientSession   (this module — Day 3)
      ↓
    LLMClient          (abstract provider interface)
      ↓
    MockLLMProvider / LocalLLMProvider / APIProvider
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod

from agents.llm import deadline
from agents.llm.budget import current_budget
from agents.llm.config import LLMConfig
from agents.llm.exceptions import (
    LLMBudgetExceededError,
    LLMDeadlineError,
    LLMError,
    LLMProviderError,
    LLMRateLimitError,
    LLMRequestValidationError,
    LLMResponseError,
    LLMTruncatedError,
)
from agents.llm.schemas import LLMRequest, LLMResponse

logger = logging.getLogger(__name__)

# A cut-off JSON answer is asked for again with twice its token limit, up to
# this (the smallest output limit among OpenAI-compatible models)
MAX_RETRY_TOKENS = 4096


class LLMClient(ABC):
    """Abstract LLM client.

    All LLM interactions in the system go through this interface.
    This ensures the AI layer is decoupled from any specific LLM
    provider and can be swapped or mocked during testing.

    Concrete implementations:
      - ``MockLLMProvider`` — deterministic mock (Day 2)
      - ``LocalLLMProvider`` — local model via Ollama etc. (future)
      - ``APIProvider`` — OpenAI-compatible cloud API
    """

    def __init__(self, config: LLMConfig) -> None:
        self._config = config

    @property
    def config(self) -> LLMConfig:
        """Return the LLM configuration."""
        return self._config

    @property
    def provider_name(self) -> str:
        """Return the name of this provider."""
        return self._config.provider

    @abstractmethod
    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Send a request to the LLM and return a structured response.

        This is the primary entry point that all agents use.

        Parameters
        ----------
        request:
            A structured LLM request containing the prompt,
            system instruction, and generation parameters.

        Returns
        -------
        LLMResponse
            A structured response containing the model's output,
            usage statistics, and metadata.

        Raises
        ------
        LLMProviderError
            If the provider encounters an internal error.
        LLMTimeoutError
            If the request exceeds the configured timeout.
        LLMResponseError
            If the response cannot be parsed or is invalid.
        """
        ...

    async def complete(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """Convenience method: send a text prompt and return just the content.

        Builds an ``LLMRequest`` internally and extracts the text
        content from the ``LLMResponse``.

        Parameters
        ----------
        prompt:
            The user/task prompt.
        system_prompt:
            Optional system-level instruction.
        temperature:
            Override the default temperature for this call.
        max_tokens:
            Override the default max tokens for this call.

        Returns
        -------
        str
            The model's text response content.
        """
        request = LLMRequest(
            prompt=prompt,
            system_instruction=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        response = await self.generate(request)
        return response.content


# ════════════════════════════════════════════════════════════════
#  LLMClientSession — Day 3 reusable client wrapper
# ════════════════════════════════════════════════════════════════


class LLMClientSession:
    """Reusable LLM client session that wraps a provider.

    ``LLMClientSession`` is the primary interface that future AI agents
    should use.  It sits between the agent and the underlying provider,
    adding cross-cutting concerns:

    - **Request validation** — rejects malformed requests before they
      reach the provider.
    - **Response normalization** — ensures ``provider`` and ``model``
      fields are always populated, and empty content is caught.
    - **Retry logic** — retries transient provider errors up to
      ``config.max_retries`` times.
    - **Error translation** — catches raw/unexpected exceptions and
      wraps them in ``LLMProviderError``.
    - **Logging** — safe logging of request attempts, retries, and
      errors (never logs secrets or full prompts).

    Architecture::

        Future AI Agent
              ↓
        LLMClientSession     ← you are here
              ↓
        LLMClient (provider)
              ↓
        MockLLMProvider  /  future providers

    Usage::

        from agents.llm.factory import create_llm_client

        client = create_llm_client()
        response = await client.generate(LLMRequest(prompt="…"))

    Parameters
    ----------
    provider:
        A concrete ``LLMClient`` implementation (e.g. ``MockLLMProvider``).
    config:
        Optional explicit config.  If ``None``, the provider's config
        is used.
    """

    def __init__(
        self,
        provider: LLMClient,
        config: LLMConfig | None = None,
    ) -> None:
        self._provider = provider
        self._config = config or provider.config
        logger.info(
            "LLMClientSession initialized — provider=%s, model=%s, "
            "max_retries=%d, timeout=%ds",
            self._config.provider,
            self._config.model,
            self._config.max_retries,
            self._config.timeout,
        )

    # ── Properties ────────────────────────────────────────────

    @property
    def provider(self) -> LLMClient:
        """The underlying LLM provider."""
        return self._provider

    @property
    def config(self) -> LLMConfig:
        """The active LLM configuration."""
        return self._config

    @property
    def provider_name(self) -> str:
        """Name of the configured provider."""
        return self._config.provider

    # ── Request Validation ────────────────────────────────────

    @staticmethod
    def _validate_request(request: LLMRequest) -> None:
        """Validate an LLM request before sending to the provider.

        The Pydantic model already enforces structural constraints
        (non-empty prompt, valid temperature, etc.) at construction
        time.  This method performs additional semantic checks.

        Raises
        ------
        LLMRequestValidationError
            If the request is semantically invalid.
        """
        # Pydantic validators already enforce non-empty prompt,
        # temperature range, max_tokens > 0, and valid response_format.
        # This method exists as the single point for any future
        # semantic validation that goes beyond schema constraints.
        if not request.prompt.strip():
            raise LLMRequestValidationError(
                "Request prompt must not be empty or whitespace-only.",
                provider="client",
            )

    # ── Response Normalization ────────────────────────────────

    def _normalize_response(self, response: LLMResponse) -> LLMResponse:
        """Normalize a provider response into the standard schema.

        Ensures that ``provider`` and ``model`` fields are populated
        even if the provider didn't set them, and that content is
        not empty.

        Parameters
        ----------
        response:
            The raw response from the provider.

        Returns
        -------
        LLMResponse
            The normalized response.

        Raises
        ------
        LLMResponseError
            If the response has empty or missing content, non-string
            content, or an error finish reason.
        """
        # Ensure provider field is populated
        provider = response.provider or self._config.provider
        model = response.model or self._config.model

        # Type guard: content must be a string (not None or another type)
        if response.content is None:
            raise LLMResponseError(
                "Provider returned None content.",
                provider=provider,
            )

        if not isinstance(response.content, str):
            raise LLMResponseError(
                f"Provider returned non-string content: "
                f"{type(response.content).__name__}.",
                provider=provider,
            )

        # Check for empty or whitespace-only content
        # Day 6 fix: changed 'and' to 'or' — the original condition
        # short-circuited on whitespace-only strings, silently
        # accepting them as valid responses.
        if not response.content or not response.content.strip():
            raise LLMResponseError(
                "Provider returned an empty response.",
                provider=provider,
            )

        # Check for error finish reason
        if response.finish_reason == "error":
            raise LLMResponseError(
                "Provider indicated an error finish reason.",
                provider=provider,
            )

        return LLMResponse(
            content=response.content,
            model=model,
            provider=provider,
            usage=response.usage,
            finish_reason=response.finish_reason,
        )

    # ── Generate ──────────────────────────────────────────────

    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Send a request to the LLM provider and return a normalized response.

        This is the main entry point for AI agents.  The method:

        1. Validates the request.
        2. Delegates to the configured provider (with retry logic).
        3. Normalizes the response.
        4. Translates provider errors into project-level exceptions.

        Parameters
        ----------
        request:
            A valid ``LLMRequest``.

        Returns
        -------
        LLMResponse
            A standardized, normalized response.

        Raises
        ------
        LLMRequestValidationError
            If the request is invalid.
        LLMProviderError
            If the provider fails after all retries.
        LLMTimeoutError
            If the provider times out after all retries.
        LLMResponseError
            If the response cannot be parsed or is empty.
        """
        # 1. Validate
        self._validate_request(request)
        budget = current_budget()
        if budget is not None and budget.exhausted and self._config.provider != "mock":
            raise LLMBudgetExceededError(
                f"This run's LLM token budget ({budget.limit}) is used up; continuing without the model.",
                provider=self._config.provider,
            )

        max_attempts = 1 + self._config.max_retries
        last_error: LLMError | None = None

        for attempt in range(1, max_attempts + 1):
            try:
                logger.info(
                    "LLMClientSession.generate() — attempt %d/%d, "
                    "provider=%s",
                    attempt,
                    max_attempts,
                    self._config.provider,
                )

                deadline.check(self._config.provider)  # no attempt starts past the caller's deadline

                # 2. Delegate to provider
                raw_response = await self._provider.generate(request)

                # 3. Normalize
                response = self._normalize_response(raw_response)
                if budget is not None and self._config.provider != "mock":
                    budget.charge(response.usage)

                logger.info(
                    "LLMClientSession.generate() — success on attempt "
                    "%d/%d, tokens=%d",
                    attempt,
                    max_attempts,
                    response.usage.total_tokens,
                )

                return response

            except LLMError as exc:
                if isinstance(exc, LLMDeadlineError):
                    # Out of time: stop quietly, chained from the last real failure so its cause survives
                    if last_error is not None and exc.__cause__ is None:
                        raise exc from last_error
                    raise
                last_error = exc

                if not exc.is_retryable:
                    # Permanent error — do not retry
                    logger.warning(
                        "LLMClientSession.generate() — non-retryable "
                        "error on attempt %d/%d: %s: %s",
                        attempt,
                        max_attempts,
                        type(exc).__name__,
                        exc,
                    )
                    raise

                if attempt < max_attempts:
                    logger.warning(
                        "LLMClientSession.generate() — retryable error "
                        "on attempt %d/%d: %s: %s — retrying…",
                        attempt,
                        max_attempts,
                        type(exc).__name__,
                        exc,
                    )
                    # A rate limit says how long to wait; retrying sooner fails again
                    if isinstance(exc, LLMRateLimitError) and exc.retry_after:
                        left = deadline.remaining()
                        if left is not None and exc.retry_after >= left:
                            raise  # the wait would outlast the caller's deadline
                        await asyncio.sleep(exc.retry_after)
                else:
                    logger.error(  # noqa: TRY400 - a provider's rate limit or timeout: its message is the cause
                        "LLMClientSession.generate() — retryable error "
                        "on final attempt %d/%d: %s: %s — giving up",
                        attempt,
                        max_attempts,
                        type(exc).__name__,
                        exc,
                    )

            except Exception as exc:
                # Unexpected error — wrap in LLMProviderError
                logger.exception(
                    "LLMClientSession.generate() — unexpected error "
                    "on attempt %d/%d: %s: %s",
                    attempt,
                    max_attempts,
                    type(exc).__name__,
                    exc,
                )
                raise LLMProviderError(
                    f"Unexpected provider error: {exc}",
                    provider=self._config.provider,
                ) from exc

        # All retries exhausted
        if last_error is None:  # max_retries below 0: no attempt was made
            raise LLMProviderError("No attempt was made (max_retries is negative)", provider=self._config.provider)
        raise last_error

    async def generate_json(self, request: LLMRequest) -> dict:
        """Convenience: generate a response and parse it as JSON.

        Builds on ``generate()`` with automatic JSON parsing.
        Sets ``response_format="json"`` on the request if not already set.

        Parameters
        ----------
        request:
            A valid ``LLMRequest``.  ``response_format`` will be set
            to ``"json"`` automatically.

        Returns
        -------
        dict
            The parsed JSON object from the response.

        Raises
        ------
        LLMResponseError
            If the response content is not valid JSON.
        """

        # Ensure response_format is json
        if request.response_format != "json":
            request = request.model_copy(update={"response_format": "json"})

        response = await self.generate(request)
        try:
            return _json_object(response)
        except LLMResponseError as exc:
            # One more try, telling the model what was wrong: a cut-off answer
            # (max_tokens) or stray prose often succeeds when asked again
            cut_off = isinstance(exc, LLMTruncatedError)
            why = ("Your answer was cut off before the JSON ended" if cut_off
                   else f"Your answer was not one valid JSON object ({str(exc)[:200]})")
            logger.info("Asking the model again for valid JSON: %s", why)
            update: dict[str, object] = {
                "prompt": f"{request.prompt}\n\n{why}. Answer again with ONLY one complete, valid JSON "
                          "object (shorter if needed), nothing else."}
            if cut_off and request.max_tokens:  # room to finish, not only a request to be brief
                update["max_tokens"] = min(request.max_tokens * 2, MAX_RETRY_TOKENS)
            return _json_object(await self.generate(request.model_copy(update=update)))

    async def complete(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """Convenience: send a text prompt and return just the content.

        Parameters
        ----------
        prompt:
            The user/task prompt.
        system_prompt:
            Optional system-level instruction.
        temperature:
            Override the default temperature for this call.
        max_tokens:
            Override the default max tokens for this call.

        Returns
        -------
        str
            The model's text response content.
        """
        request = LLMRequest(
            prompt=prompt,
            system_instruction=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        response = await self.generate(request)
        return response.content


def _json_object(response) -> dict:
    """The JSON object in *response* (raises ``LLMResponseError`` otherwise)."""
    import json

    from agents.llm.parser import loads_json_object

    text = response.content.strip()
    cut_off = response.finish_reason == "length"  # the token limit ended it, not the model
    if not text:
        error = LLMTruncatedError if cut_off else LLMResponseError
        raise error("Cannot parse JSON from empty response.", provider=response.provider)
    try:
        data = loads_json_object(text)
    except json.JSONDecodeError as exc:
        if cut_off:
            raise LLMTruncatedError("The answer was cut off by its token limit before the JSON ended.",
                                    provider=response.provider) from exc
        raise LLMResponseError(f"Response is not valid JSON: {exc}", provider=response.provider) from exc
    if not isinstance(data, dict):
        raise LLMResponseError(f"Expected a JSON object, got {type(data).__name__}.", provider=response.provider)
    return data
