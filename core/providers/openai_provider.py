"""
ORBIT — core/providers/openai_provider.py
==========================================
OpenAIProvider — architecture stub (pre-wired, activates with OPENAI_API_KEY).

This provider is NOT active by default.
To enable: set OPENAI_API_KEY in orbit/.env or the environment.

No paid API required for ORBIT to function — this stub exists so that
Claude/OpenAI can be added later without any code changes.
"""
from __future__ import annotations

import os
from typing import List, Dict, Optional

from core.providers.base import LLMProvider, LLMProviderError

# ── Soft import ────────────────────────────────────────────────────────────────
try:
    from openai import OpenAI as _OpenAI    # type: ignore[import]
    _OPENAI_AVAILABLE = True
except ImportError:
    _OpenAI = None                           # type: ignore[assignment,misc]
    _OPENAI_AVAILABLE = False


class OpenAIProvider(LLMProvider):
    """
    OpenAI provider for ORBIT.

    Not active by default. Activates automatically when OPENAI_API_KEY is set.
    """

    _PROVIDER_NAME = "openai"

    def __init__(
        self,
        model: str = "gpt-4o-mini",
        verbose: bool = False,
    ) -> None:
        self._model   = model
        self._verbose = verbose
        self._client: Optional[object] = None
        self._reason  = ""

        self._init_client()

    def _init_client(self) -> None:
        """Attempt to initialise the OpenAI client. Never raises."""
        try:
            if not _OPENAI_AVAILABLE:
                self._reason = (
                    "openai package not installed. "
                    "Run: pip install openai"
                )
                return

            key = self._api_key()
            if not key:
                self._reason = (
                    "OPENAI_API_KEY not set — add it to orbit/.env. "
                    "Get a key at https://platform.openai.com/api-keys"
                )
                return

            self._client = _OpenAI(api_key=key)
            if self._verbose:
                print(f"[LLM][OpenAI] Client ready  model={self._model}")

        except Exception as exc:
            self._reason = f"OpenAI init error: {exc}"
            self._client = None

    @property
    def provider_name(self) -> str:
        return self._PROVIDER_NAME

    @property
    def model_name(self) -> str:
        return self._model

    def is_available(self) -> bool:
        return self._client is not None

    @property
    def unavailable_reason(self) -> str:
        return self._reason

    def ask(self, prompt: str) -> str:
        if not self.is_available():
            raise LLMProviderError(f"OpenAI unavailable: {self._reason}")
        try:
            response = self._client.chat.completions.create(  # type: ignore[union-attr]
                model    = self._model,
                messages = [{"role": "user", "content": prompt}],
                max_tokens  = 1024,
                temperature = 0.7,
            )
            return response.choices[0].message.content.strip()
        except Exception as exc:
            raise LLMProviderError(f"OpenAI ask() failed: {exc}") from exc

    def chat(self, messages: List[Dict[str, str]]) -> str:
        if not self.is_available():
            raise LLMProviderError(f"OpenAI unavailable: {self._reason}")
        try:
            response = self._client.chat.completions.create(  # type: ignore[union-attr]
                model    = self._model,
                messages = messages,
                max_tokens  = 1024,
                temperature = 0.7,
            )
            return response.choices[0].message.content.strip()
        except Exception as exc:
            raise LLMProviderError(f"OpenAI chat() failed: {exc}") from exc

    def summarize(self, text: str) -> str:
        prompt = (
            "Summarize the following text concisely in 2-3 sentences. "
            f"Return ONLY the summary:\n\n{text[:8000]}"
        )
        return self.ask(prompt)

    @staticmethod
    def _api_key() -> Optional[str]:
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        return key if key else None
