"""
ORBIT — core/providers/gemini.py
==================================
GeminiProvider — Google Gemini API (default provider, free tier).

Setup
-----
1. Install: pip install google-generativeai
2. Set GEMINI_API_KEY in orbit/.env or as an environment variable.
   Get a free key at: https://aistudio.google.com/app/apikey

Availability
------------
is_available() returns True only when:
  1. google-generativeai package is importable
  2. GEMINI_API_KEY environment variable is set (non-empty)

All failures are caught — this provider never crashes ORBIT at startup.
"""
from __future__ import annotations

import os
from typing import List, Dict, Optional

from core.providers.base import LLMProvider, LLMProviderError

# ── Soft import ────────────────────────────────────────────────────────────────
try:
    import google.generativeai as genai          # type: ignore[import]
    _GENAI_AVAILABLE = True
except ImportError:
    genai = None                                  # type: ignore[assignment]
    _GENAI_AVAILABLE = False

# Default summarization prompt
_SUMMARIZE_PROMPT = (
    "Summarize the following text concisely in 2-3 sentences. "
    "Return ONLY the summary, no preamble:\n\n{text}"
)


class GeminiProvider(LLMProvider):
    """
    Google Gemini provider for ORBIT.

    Uses the official google-generativeai SDK.
    Degrades gracefully when the SDK is not installed or the API key is missing.
    """

    _PROVIDER_NAME = "gemini"

    def __init__(
        self,
        model: str = "gemini-2.0-flash",
        verbose: bool = False,
    ) -> None:
        self._model    = model
        self._verbose  = verbose
        self._client: Optional[object] = None
        self._reason   = ""

        self._init_client()

    # ── Init ──────────────────────────────────────────────────────────────────

    def _init_client(self) -> None:
        """Attempt to initialise the Gemini client. Never raises."""
        try:
            if not _GENAI_AVAILABLE:
                self._reason = (
                    "google-generativeai package not installed. "
                    "Run: pip install google-generativeai"
                )
                return

            key = self._api_key()
            if not key:
                self._reason = (
                    "GEMINI_API_KEY not set — add it to orbit/.env. "
                    "Get a free key at https://aistudio.google.com/app/apikey"
                )
                return

            genai.configure(api_key=key)
            self._client = genai.GenerativeModel(self._model)

            if self._verbose:
                print(f"[LLM][Gemini] Client ready  model={self._model}")

        except Exception as exc:
            self._reason  = f"Gemini init error: {exc}"
            self._client  = None
            if self._verbose:
                print(f"[LLM][Gemini] Init failed: {exc}")

    # ── LLMProvider interface ─────────────────────────────────────────────────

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

    # ── Core methods ──────────────────────────────────────────────────────────

    def ask(self, prompt: str) -> str:
        """Single-turn prompt → response via Gemini."""
        if not self.is_available():
            raise LLMProviderError(f"Gemini unavailable: {self._reason}")
        try:
            response = self._client.generate_content(prompt)  # type: ignore[union-attr]
            return response.text.strip()
        except Exception as exc:
            raise LLMProviderError(f"Gemini ask() failed: {exc}") from exc

    def chat(self, messages: List[Dict[str, str]]) -> str:
        """
        Multi-turn conversation.
        Converts OpenAI-style message list to Gemini's format:
          system messages are prepended to the first user message.
        """
        if not self.is_available():
            raise LLMProviderError(f"Gemini unavailable: {self._reason}")
        try:
            # Separate system messages from conversation
            system_parts: list[str] = []
            history_parts: list[dict] = []

            for msg in messages:
                role    = msg.get("role", "user")
                content = msg.get("content", "")
                if role == "system":
                    system_parts.append(content)
                elif role == "user":
                    # Prepend system context to the first user turn
                    if system_parts:
                        content = "\n\n".join(system_parts) + "\n\n" + content
                        system_parts = []
                    history_parts.append({"role": "user", "parts": [content]})
                elif role == "assistant":
                    history_parts.append({"role": "model", "parts": [content]})

            if not history_parts:
                raise LLMProviderError("chat() called with no user messages")

            # Use the last user message as the prompt; everything else is history
            last_user = history_parts.pop()
            if last_user["role"] != "user":
                # Put it back and just do a plain generate
                history_parts.append(last_user)
                prompt = "\n".join(
                    p["parts"][0] for p in history_parts
                )
                response = self._client.generate_content(prompt)  # type: ignore[union-attr]
                return response.text.strip()

            chat_session = self._client.start_chat(history=history_parts)  # type: ignore[union-attr]
            response = chat_session.send_message(last_user["parts"][0])
            return response.text.strip()

        except LLMProviderError:
            raise
        except Exception as exc:
            raise LLMProviderError(f"Gemini chat() failed: {exc}") from exc

    def summarize(self, text: str) -> str:
        """Summarize *text* using Gemini."""
        return self.ask(_SUMMARIZE_PROMPT.format(text=text[:8000]))

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _api_key() -> Optional[str]:
        key = os.environ.get("GEMINI_API_KEY", "").strip()
        return key if key else None
