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
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import List, Dict, Any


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


class LLMProviderError(Exception):
    """Raised by provider methods on API/network/parsing failure."""
