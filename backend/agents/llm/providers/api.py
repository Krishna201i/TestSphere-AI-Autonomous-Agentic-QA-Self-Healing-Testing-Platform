"""
TestSphere-AI — Cloud API LLM Provider

Talks to any OpenAI-compatible ``/chat/completions`` endpoint, which
covers OpenAI, Groq, OpenRouter, Gemini (OpenAI-compat endpoint) and
Anthropic (OpenAI-compat endpoint) through a single code path::

    LLM_PROVIDER=api
    LLM_API_KEY=sk-...
    LLM_MODEL=gpt-4o-mini
    LLM_BASE_URL=https://api.openai.com/v1   # optional, this is the default

The same code path serves local OpenAI-compatible servers (Ollama, vLLM,
LM Studio, llama.cpp) as ``LLM_PROVIDER=local``: no API key needed, and
``LLM_BASE_URL`` defaults to Ollama's ``http://localhost:11434/v1``::

    LLM_PROVIDER=local
    LLM_MODEL=llama3.2

HTTP failures are translated into the project's exception hierarchy so
``LLMClientSession`` can decide what to retry:

    401 / 403      →  LLMAuthenticationError   (not retried)
    429            →  LLMRateLimitError        (retried)
    5xx            →  LLMProviderError         (retried)
    other 4xx      →  LLMRequestValidationError (not retried)
    timeout        →  LLMTimeoutError          (retried)
    network error  →  LLMConnectionError       (retried)

SECURITY: the API key is only ever placed in the Authorization header.
It is never logged or included in exception messages.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time

import httpx

from agents.llm import deadline, slots, telemetry
from agents.llm.client import LLMClient
from agents.llm.config import REASONING_ALLOWANCE, LLMConfig
from agents.llm.exceptions import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMDeadlineError,
    LLMProviderError,
    LLMRateLimitError,
    LLMRequestValidationError,
    LLMResponseError,
    LLMTimeoutError,
)
from agents.llm.schemas import LLMRequest, LLMResponse, LLMUsage

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_LOCAL_BASE_URL = "http://localhost:11434/v1"  # Ollama

# Map OpenAI-style finish reasons onto the values the session understands
_FINISH_REASONS = {
    "stop": "stop",
    "length": "length",
    "content_filter": "error",
    "tool_calls": "stop",
    "function_call": "stop",
}


class APIProvider(LLMClient):
    """LLM provider for OpenAI-compatible chat-completions APIs.

    Parameters
    ----------
    config:
        LLM configuration. For ``provider="api"`` an ``api_key`` is
        required and ``base_url`` defaults to the OpenAI API; for
        ``provider="local"`` the key is optional and ``base_url`` defaults
        to a local Ollama server.
    transport:
        Optional ``httpx`` transport, used by tests to stub the network.
    """

    def __init__(
        self,
        config: LLMConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        label: str | None = None,
        extra_body: dict | None = None,
        reasoning_param: str | None = None,
    ) -> None:
        super().__init__(config)
        default = DEFAULT_LOCAL_BASE_URL if config.provider == "local" else DEFAULT_BASE_URL
        self._base_url = (config.base_url or default).rstrip("/")
        self._transport = transport
        # Name in errors and responses (a fallback chain's provider, e.g. "nvidia-gemma")
        self._label = label or config.provider
        self._extra_body = dict(extra_body or {})
        self._reasoning_param = reasoning_param

        logger.info(
            "APIProvider initialized — provider=%s, model=%s, base_url=%s",
            config.provider,
            config.model,
            self._base_url,
        )

    # ── Request building ──────────────────────────────────────

    def _build_payload(self, request: LLMRequest) -> dict:
        """Translate an ``LLMRequest`` into a chat-completions body."""
        messages: list[dict[str, str]] = []
        if request.system_instruction:
            messages.append({"role": "system", "content": request.system_instruction})
        messages.append({"role": "user", "content": request.prompt})

        payload: dict = {
            "model": self._config.model,
            "messages": messages,
            "temperature": (
                request.temperature
                if request.temperature is not None
                else self._config.temperature
            ),
            "max_tokens": self.max_tokens_for(request),
        }
        if request.response_format == "json":
            payload["response_format"] = {"type": "json_object"}
        if request.reasoning and self._reasoning_param:
            payload[self._reasoning_param] = request.reasoning
        payload.update(self._extra_body)
        return payload

    def max_tokens_for(self, request: LLMRequest) -> int:
        """The room *request* gets: its answer's ``max_tokens``, plus the thinking allowance when
        this model is sent a reasoning setting (thinking tokens count against ``max_tokens``)."""
        answer = request.max_tokens or self._config.max_tokens
        return answer + (REASONING_ALLOWANCE[request.reasoning] if request.reasoning and self._reasoning_param else 0)

    # ── Error translation ─────────────────────────────────────

    @staticmethod
    def _error_detail(response: httpx.Response) -> str:
        """Extract a short provider error message from a failed response."""
        try:
            body = response.json()
            if isinstance(body, list) and body:  # Gemini: [{"error": {...}}]
                body = body[0]
            error = body.get("error", body) if isinstance(body, dict) else body
            if isinstance(error, dict):
                return str(error.get("message", error))[:300]
            return str(error)[:300]
        except ValueError:
            return response.text[:300]

    @staticmethod
    def _rate_limit_hints(response: httpx.Response) -> tuple[float | None, bool]:
        """(seconds to wait, quota used up) from a 429: the ``Retry-After``
        header, or Google's ``retryDelay`` and quota violations (a zero limit
        or a per-day quota cannot recover within a run)."""
        retry_after: float | None = None
        with contextlib.suppress(TypeError, ValueError):
            retry_after = float(response.headers.get("retry-after", ""))
        exhausted = False
        try:
            body = response.json()
        except ValueError:
            return retry_after, exhausted
        if isinstance(body, list) and body:
            body = body[0]
        error = body.get("error") if isinstance(body, dict) else None
        if not isinstance(error, dict):
            return retry_after, exhausted
        exhausted = bool(re.search(r"\blimit: 0\b", str(error.get("message", ""))))
        for detail in error.get("details") or []:
            if not isinstance(detail, dict):
                continue
            delay = re.fullmatch(r"([\d.]+)s", str(detail.get("retryDelay", "")))
            if delay and retry_after is None:
                retry_after = float(delay.group(1))
            for violation in detail.get("violations") or []:
                if isinstance(violation, dict) and "PerDay" in str(violation.get("quotaId", "")):
                    exhausted = True
        return retry_after, exhausted

    def _raise_for_status(self, response: httpx.Response) -> None:
        """Raise the matching ``LLMError`` subclass for a non-2xx response."""
        status = response.status_code
        if status < 400:
            return

        detail = self._error_detail(response)
        message = f"API returned HTTP {status}: {detail}"

        if status in (401, 403):
            raise LLMAuthenticationError(message, provider=self._label)
        if status in (404, 410):  # a retired or misspelled model: no request to it can succeed
            raise LLMConfigurationError(message, provider=self._label)
        if status == 429:
            retry_after, exhausted = self._rate_limit_hints(response)
            raise LLMRateLimitError(message, provider=self._label,
                                    retry_after=retry_after, quota_exhausted=exhausted)
        if status >= 500:
            raise LLMProviderError(message, provider=self._label)
        raise LLMRequestValidationError(message, provider=self._label)

    def _json_mode_refused(self, response: httpx.Response, payload: dict) -> bool:
        """A 400 that blames JSON mode (``response_format``) on a request that used it."""
        if response.status_code != 400 or "response_format" not in payload:
            return False
        detail = self._error_detail(response).lower()
        return any(word in detail for word in ("response_format", "json_object", "json mode", "guided"))

    def _reasoning_refused(self, response: httpx.Response, payload: dict, param: str | None) -> bool:
        """A 400 that blames the reasoning setting (*param*) on a request that carried it."""
        if response.status_code != 400 or not param or param not in payload:
            return False
        return "reasoning" in self._error_detail(response).lower()

    # ── Response parsing ──────────────────────────────────────

    def _parse_response(self, body: dict) -> LLMResponse:
        """Convert a chat-completions body into an ``LLMResponse``."""
        try:
            choice = body["choices"][0]
            content = choice["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMResponseError(
                "API response is missing choices[0].message.content.",
                provider=self._label,
            ) from exc

        usage = body.get("usage") or {}
        finish_reason = _FINISH_REASONS.get(choice.get("finish_reason") or "stop", "stop")

        return LLMResponse(
            content=content if content is not None else "",
            model=body.get("model") or self._config.model,
            provider=self._label,
            usage=LLMUsage(
                prompt_tokens=usage.get("prompt_tokens", 0) or 0,
                completion_tokens=usage.get("completion_tokens", 0) or 0,
                reasoning_tokens=((usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0) or 0),
            ),
            finish_reason=finish_reason,
        )

    # ── Core Generate ─────────────────────────────────────────

    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Send the request to the chat-completions endpoint, measuring the call.

        Raises
        ------
        LLMAuthenticationError, LLMRateLimitError, LLMProviderError,
        LLMRequestValidationError, LLMTimeoutError, LLMConnectionError,
        LLMResponseError
            See the module docstring for the mapping.
        """
        # One slot covers the whole call (re-posts included); queueing for it is not the provider's
        # latency, and a call that never got its slot never reached the provider, so it is not recorded.
        size = self.max_tokens_for(request)
        async with slots.slot(self._label):
            left = deadline.check(self._label)  # the queue may have used the time up: then nothing is sent
            start = time.monotonic()
            outcome, result = "", None
            try:
                result = await self._generate(request, left)
                outcome = "ok"
                return result
            except asyncio.CancelledError:
                outcome = "cancelled"  # sent, then abandoned: a hedge loser, a caller's timeout
                raise
            except Exception as exc:  # LLMError or anything unexpected: never counted as a success
                outcome = type(exc).__name__
                raise
            finally:
                if outcome:
                    usage = result.usage if result else LLMUsage()
                    telemetry.record(telemetry.CallRecord(
                        self._label, self._config.model, round((time.monotonic() - start) * 1000),
                        usage.prompt_tokens, usage.reasoning_tokens, usage.completion_tokens,
                        result.finish_reason if result else "error", outcome, size))

    async def _generate(self, request: LLMRequest, left: float | None) -> LLMResponse:
        headers = {"Content-Type": "application/json"}
        if self._config.api_key:  # local servers usually need none
            headers["Authorization"] = f"Bearer {self._config.api_key}"

        param = self._reasoning_param  # as sent: a concurrent call may drop it meanwhile
        payload = self._build_payload(request)
        timeout = self._config.timeout if left is None else min(self._config.timeout, left)

        async def exchange() -> httpx.Response:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                timeout=timeout,
                transport=self._transport,
            ) as http:
                response = await http.post("/chat/completions", json=payload, headers=headers)
                if self._json_mode_refused(response, payload):
                    # Some models reject JSON mode; the prompt asks for JSON and the parser extracts it
                    logger.info("%s refused JSON mode; asking again without it", self._label)
                    payload.pop("response_format")
                    response = await http.post("/chat/completions", json=payload, headers=headers)
                if self._reasoning_refused(response, payload, param):
                    logger.info("%s refused the reasoning setting; asking again (and from now on) without it",
                                self._label)
                    payload.pop(param)
                    self._reasoning_param = None  # later calls send one request, not a refusal and a retry
                    payload["max_tokens"] = request.max_tokens or self._config.max_tokens
                    response = await http.post("/chat/completions", json=payload, headers=headers)
                return response

        try:
            # The whole exchange (every retry-POST) ends with the deadline, whatever the transport enforces.
            # Not wait_for: on 3.11 it can swallow a cancellation arriving as the exchange completes.
            async with asyncio.timeout(left):
                response = await exchange()
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise (LLMDeadlineError if left is not None and left < self._config.timeout else LLMTimeoutError)(
                f"API request timed out after {timeout:.1f}s.",
                provider=self._label,
            ) from exc
        except httpx.RequestError as exc:
            raise LLMConnectionError(
                f"Could not reach LLM API at {self._base_url}: {type(exc).__name__}",
                provider=self._label,
            ) from exc

        self._raise_for_status(response)

        try:
            body = response.json()
        except ValueError as exc:
            raise LLMResponseError(
                "API returned a non-JSON response body.",
                provider=self._label,
            ) from exc

        return self._parse_response(body)
