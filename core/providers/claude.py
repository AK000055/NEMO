"""
ORBIT — core/providers/claude.py
===================================
ClaudeProvider — Anthropic Claude (stub, activates with ANTHROPIC_API_KEY).

This provider is NOT active by default.
To enable: set ANTHROPIC_API_KEY in orbit/.env or the environment.

No paid API required for ORBIT to function — this stub exists so that
Claude can be added later without any code changes.
"""
from __future__ import annotations

import os
from typing import List, Dict, Optional

from core.providers.base import LLMProvider, LLMProviderError

# ── Soft import ────────────────────────────────────────────────────────────────
try:
    import anthropic as _anthropic      # type: ignore[import]
    _ANTHROPIC_AVAILABLE = True
except ImportError:
    _anthropic = None                   # type: ignore[assignment]
    _ANTHROPIC_AVAILABLE = False


class ClaudeProvider(LLMProvider):
    """
    Anthropic Claude provider for ORBIT.

    Not active by default. Activates automatically when ANTHROPIC_API_KEY is set.
    Uses claude-3-5-haiku-20241022 (lowest cost Claude 3.5 model) by default.
    """

    _PROVIDER_NAME = "claude"

    def __init__(
        self,
        model: str = "claude-3-5-haiku-20241022",
        verbose: bool = False,
    ) -> None:
        self._model   = model
        self._verbose = verbose
        self._client: Optional[object] = None
        self._reason  = ""

        self._init_client()

    def _init_client(self) -> None:
        """Attempt to initialise the Anthropic client. Never raises."""
        try:
            if not _ANTHROPIC_AVAILABLE:
                self._reason = (
                    "anthropic package not installed. "
                    "Run: pip install anthropic"
                )
                return

            key = self._api_key()
            if not key:
                self._reason = (
                    "ANTHROPIC_API_KEY not set — add it to orbit/.env. "
                    "Get a key at https://console.anthropic.com/settings/keys"
                )
                return

            self._client = _anthropic.Anthropic(api_key=key)
            if self._verbose:
                print(f"[LLM][Claude] Client ready  model={self._model}")

        except Exception as exc:
            self._reason = f"Claude init error: {exc}"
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
            raise LLMProviderError(f"Claude unavailable: {self._reason}")
        try:
            message = self._client.messages.create(  # type: ignore[union-attr]
                model      = self._model,
                max_tokens = 1024,
                messages   = [{"role": "user", "content": prompt}],
            )
            return message.content[0].text.strip()
        except Exception as exc:
            raise LLMProviderError(f"Claude ask() failed: {exc}") from exc

    def chat(self, messages: List[Dict[str, str]]) -> str:
        if not self.is_available():
            raise LLMProviderError(f"Claude unavailable: {self._reason}")
        try:
            # Separate system prompt from conversation
            system_prompt = ""
            conversation  = []
            for msg in messages:
                if msg.get("role") == "system":
                    system_prompt = msg.get("content", "")
                else:
                    conversation.append(msg)

            kwargs: dict = {
                "model":      self._model,
                "max_tokens": 1024,
                "messages":   conversation,
            }
            if system_prompt:
                kwargs["system"] = system_prompt

            message = self._client.messages.create(**kwargs)  # type: ignore[union-attr]
            return message.content[0].text.strip()
        except LLMProviderError:
            raise
        except Exception as exc:
            raise LLMProviderError(f"Claude chat() failed: {exc}") from exc

    def summarize(self, text: str) -> str:
        prompt = (
            "Summarize the following text concisely in 2-3 sentences. "
            f"Return ONLY the summary:\n\n{text[:8000]}"
        )
        return self.ask(prompt)

    @staticmethod
    def _api_key() -> Optional[str]:
        key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        return key if key else None
