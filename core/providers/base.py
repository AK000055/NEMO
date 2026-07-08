"""
ORBIT — core/providers/base.py
================================
Abstract base class for all LLM providers.

Every provider must implement:
    ask(prompt)           → str   — single-turn prompt/response
    chat(messages)        → str   — multi-turn conversation
    summarize(text)       → str   — summarize long text

And declare:
    provider_name         → str   — unique lowercase identifier
    model_name            → str   — active model identifier
    is_available()        → bool  — True when the provider can accept requests
    unavailable_reason    → str   — human-readable explanation when unavailable

Error taxonomy
--------------
LLMProviderError is the single base exception raised by all providers.
The optional `category` field carries a ProviderErrorCategory for callers
that need to distinguish error classes (e.g. retry-on-rate-limit logic).
Existing code that catches LLMProviderError without inspecting `category`
is fully backward-compatible.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from enum import Enum, auto
from typing import List, Dict, Any, Optional


# ══════════════════════════════════════════════════════════════════════════════
# ProviderErrorCategory — typed error taxonomy (Phase 8A)
# ══════════════════════════════════════════════════════════════════════════════

class ProviderErrorCategory(Enum):
    """
    Typed category for LLMProviderError.

    Consumers may inspect ``LLMProviderError.category`` to decide on retry
    strategy, user-facing messages, or escalation.  The ``UNKNOWN_ERROR``
    value is used when the error cannot be classified more specifically.

    Retry guidance
    --------------
    Retryable (transient):
        RATE_LIMITED, TIMEOUT, NETWORK_ERROR, PROVIDER_INTERNAL_ERROR
    Non-retryable (permanent until configuration changes):
        AUTHENTICATION_ERROR, QUOTA_EXHAUSTED, MODEL_UNAVAILABLE,
        INVALID_REQUEST, MALFORMED_RESPONSE, SDK_UNAVAILABLE, UNKNOWN_ERROR
    """
    # Authentication / authorization failures
    AUTHENTICATION_ERROR    = auto()   # HTTP 401 / 403 — invalid or missing key
    # Quota / rate limiting
    RATE_LIMITED            = auto()   # HTTP 429 — transient, retry with backoff
    QUOTA_EXHAUSTED         = auto()   # HTTP 429 with permanent quota signal
    # Model / endpoint availability
    MODEL_UNAVAILABLE       = auto()   # HTTP 404 — model does not exist / not accessible
    # Network / transport
    TIMEOUT                 = auto()   # Request or connection timed out
    NETWORK_ERROR           = auto()   # DNS / connection failure
    # Request problems
    INVALID_REQUEST         = auto()   # HTTP 400 — malformed parameters
    MALFORMED_RESPONSE      = auto()   # Unexpected response schema
    # Server-side problems (retryable)
    PROVIDER_INTERNAL_ERROR = auto()   # HTTP 500 / 502 / 503
    # Local environment
    SDK_UNAVAILABLE         = auto()   # Required SDK package not installed
    # Fallback
    UNKNOWN_ERROR           = auto()   # Cannot be classified more specifically


# ══════════════════════════════════════════════════════════════════════════════
# LLMProvider — abstract base class
# ══════════════════════════════════════════════════════════════════════════════

class LLMProvider(ABC):
    """
    Abstract base class for ORBIT LLM providers.

    Contract
    --------
    * ``is_available()`` must never raise — it is called at startup.
    * ``ask()``, ``chat()``, ``summarize()`` should catch all exceptions
      internally and raise ``LLMProviderError`` on failure so callers
      can handle it uniformly.
    * All __init__ implementations must be exception-safe.
    """

    # ── Identity ──────────────────────────────────────────────────────────────

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Unique lowercase identifier, e.g. 'gemini', 'ollama'."""

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Active model identifier, e.g. 'gemini-2.0-flash'."""

    # ── Availability ──────────────────────────────────────────────────────────

    @abstractmethod
    def is_available(self) -> bool:
        """
        Return True when the provider is configured and ready to serve requests.
        Must never raise an exception.
        """

    @property
    def unavailable_reason(self) -> str:
        """
        Human-readable explanation of why the provider is unavailable.
        Returns empty string when available.
        Override in subclasses to provide specific guidance.
        """
        return "" if self.is_available() else "Provider is not available."

    # ── Core interface ────────────────────────────────────────────────────────

    @abstractmethod
    def ask(self, prompt: str) -> str:
        """
        Single-turn prompt → response.

        Args:
            prompt: Plain-text user prompt.

        Returns:
            Model response as a string.

        Raises:
            LLMProviderError: On API/network/parsing failure.
        """

    @abstractmethod
    def chat(self, messages: List[Dict[str, str]]) -> str:
        """
        Multi-turn conversation.

        Args:
            messages: List of dicts with 'role' ('system'|'user'|'assistant')
                      and 'content' keys — same format as OpenAI chat API.

        Returns:
            Model response as a string.

        Raises:
            LLMProviderError: On API/network/parsing failure.
        """

    @abstractmethod
    def summarize(self, text: str) -> str:
        """
        Summarize long text into a concise paragraph.

        Args:
            text: Text to summarize.

        Returns:
            Concise summary string.

        Raises:
            LLMProviderError: On API/network/parsing failure.
        """

    # ── Helpers ───────────────────────────────────────────────────────────────

    def __repr__(self) -> str:
        status = "ready" if self.is_available() else "unavailable"
        return f"<{self.__class__.__name__} model={self.model_name!r} status={status}>"


# ══════════════════════════════════════════════════════════════════════════════
# LLMProviderError — base exception (backward compatible)
# ══════════════════════════════════════════════════════════════════════════════

class LLMProviderError(Exception):
    """
    Raised by provider methods on API/network/parsing failure.

    Backward-compatible extension: the optional ``category`` field carries
    a ``ProviderErrorCategory`` value.  Existing code that catches
    ``LLMProviderError`` without inspecting ``category`` is unaffected.

    Attributes
    ----------
    category : ProviderErrorCategory
        Error category for routing/retry logic.  Defaults to UNKNOWN_ERROR.
    http_status : Optional[int]
        HTTP status code if the error originated from an HTTP response.
    retryable : bool
        Whether the caller should attempt a retry.
    """

    _RETRYABLE_CATEGORIES = frozenset({
        ProviderErrorCategory.RATE_LIMITED,
        ProviderErrorCategory.TIMEOUT,
        ProviderErrorCategory.NETWORK_ERROR,
        ProviderErrorCategory.PROVIDER_INTERNAL_ERROR,
    })

    def __init__(
        self,
        message: str,
        *,
        category: ProviderErrorCategory = ProviderErrorCategory.UNKNOWN_ERROR,
        http_status: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.category:    ProviderErrorCategory = category
        self.http_status: Optional[int]         = http_status
        self.retryable:   bool = category in self._RETRYABLE_CATEGORIES
