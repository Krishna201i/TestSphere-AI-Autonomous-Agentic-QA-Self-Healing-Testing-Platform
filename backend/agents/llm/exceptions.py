"""
TestSphere-AI — LLM Exception Hierarchy

Custom exceptions for the LLM client layer.
These allow agents to distinguish between configuration problems,
transient API failures, and permanent errors.

SECURITY: Exception messages MUST NOT contain API keys or tokens.
"""

from __future__ import annotations


class LLMError(Exception):
    """Base exception for all LLM client errors.

    All LLM-related exceptions inherit from this class so that
    callers can catch broad or specific error categories.
    """

    def __init__(self, message: str, *, provider: str = "unknown") -> None:
        self.provider = provider
        super().__init__(message)

    @property
    def is_retryable(self) -> bool:
        """Whether this error category is potentially transient.

        Subclasses override this to indicate whether the error
        warrants a retry attempt.  By default, errors are NOT
        retryable — only explicitly transient categories return True.
        """
        return False


class LLMConfigurationError(LLMError):
    """Raised when LLM configuration is missing or invalid.

    Examples:
        - Unknown provider name
        - Invalid model name
        - Missing required configuration

    This error should NOT be retried — it requires a config fix.
    """


class LLMAuthenticationError(LLMError):
    """Raised when the LLM provider rejects the credentials.

    Typically maps to HTTP 401 or 403 responses from API providers.
    This error should NOT be retried — it requires a credential fix.

    Note: Not raised by the mock provider.
    """


class LLMRequestValidationError(LLMError):
    """Raised when a request fails validation before reaching the provider.

    Examples:
        - Empty or missing prompt
        - Invalid temperature value
        - Invalid max_tokens value
        - Unsupported response format

    This error should NOT be retried — it requires fixing the request.
    """


class LLMTimeoutError(LLMError):
    """Raised when an LLM request exceeds the configured timeout.

    The request took longer than ``LLMConfig.timeout`` seconds.
    May be retried if retries are configured.
    """

    @property
    def is_retryable(self) -> bool:
        return True


class LLMDeadlineError(LLMTimeoutError):
    """The caller's deadline ran out (not the provider's timeout).

    Never retried and never held against a provider: the budget was the
    caller's.  The decision rests on this type, not on comparing clocks.
    """

    @property
    def is_retryable(self) -> bool:
        return False


class LLMRateLimitError(LLMError):
    """Raised when the LLM provider returns a rate-limit response.

    Typically maps to HTTP 429 from API providers.
    May be retried with backoff.

    Note: Can be simulated by the mock provider for testing.

    Not retried when the quota is used up (a zero limit, or a daily one) or
    the provider asks to wait longer than ``MAX_RETRY_AFTER_S``: a retry
    then only fails again and delays the fallback.
    """

    MAX_RETRY_AFTER_S = 30.0

    def __init__(
        self,
        message: str,
        *,
        provider: str = "unknown",
        retry_after: float | None = None,
        quota_exhausted: bool = False,
    ) -> None:
        super().__init__(message, provider=provider)
        self.retry_after = retry_after
        self.quota_exhausted = quota_exhausted

    @property
    def is_retryable(self) -> bool:
        if self.quota_exhausted:
            return False
        return self.retry_after is None or self.retry_after <= self.MAX_RETRY_AFTER_S


class LLMConnectionError(LLMError):
    """Raised when the client cannot reach the LLM provider.

    Covers DNS failures, TCP connection refused, TLS errors, etc.
    May be retried if retries are configured.

    Note: Not raised by the mock provider under normal use.
    """

    @property
    def is_retryable(self) -> bool:
        return True


class LLMProviderError(LLMError):
    """Raised for unexpected provider-side errors.

    Typically maps to HTTP 5xx responses or internal provider errors.
    May be retried if retries are configured.

    The mock provider can simulate this for testing error-handling paths.
    """

    @property
    def is_retryable(self) -> bool:
        return True


class LLMBudgetExceededError(LLMError):
    """Raised when the token budget of the current run is used up.

    Not retried: the caller should continue without the model (the
    rule-based path), as it does for any other model failure.
    """


class LLMResponseError(LLMError):
    """Raised when the LLM response cannot be parsed or validated.

    Examples:
        - Empty response body
        - Malformed JSON when structured output was expected
        - Response does not match the expected Pydantic schema
    """


class LLMTruncatedError(LLMResponseError):
    """Raised when the answer was cut off by its token limit before the JSON ended.

    A subclass of ``LLMResponseError``, so existing handlers still catch it; a
    caller that can ask for less at a time (fewer steps, a shorter part) can
    catch this one alone.
    """


class LLMParsingError(LLMResponseError):
    """Raised when the LLM response content cannot be parsed as JSON.

    This is a subclass of ``LLMResponseError`` so existing handlers
    that catch ``LLMResponseError`` will still work.

    Examples:
        - Malformed JSON syntax
        - Response is plain text when JSON was expected
        - JSON array when a JSON object was expected
    """


class LLMSchemaValidationError(LLMResponseError):
    """Raised when parsed LLM response data does not match the expected schema.

    This is a subclass of ``LLMResponseError`` so existing handlers
    that catch ``LLMResponseError`` will still work.

    Examples:
        - Missing required fields in the response
        - Incorrect field types
        - Response structure does not match the Pydantic model
    """
