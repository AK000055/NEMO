"""
ORBIT — core/providers/gemini.py
==================================
GeminiProvider — Google Gemini API (default provider, free tier).

SDK Support
-----------
Supports BOTH current SDK variants (tries new first):

  1. google-genai  (NEW — recommended)
     Package : pip install google-genai
     Import  : from google import genai
     API     : genai.Client(api_key=...).models.generate_content(...)
     Response: response.text

  2. google-generativeai  (LEGACY — deprecated but still works)
     Package : pip install google-generativeai
     Import  : import google.generativeai as genai_legacy
     API     : genai_legacy.GenerativeModel(...).generate_content(...)
     Response: response.text  (or candidates[0].content.parts[0].text)

Setup
-----
1. Install: pip install google-genai
2. Set GEMINI_API_KEY in orbit/.env
   Free key: https://aistudio.google.com/app/apikey

Availability
------------
is_available() → True when:
  - At least one of the two SDKs is importable
  - GEMINI_API_KEY is set (non-empty)
  - Client initialised without error

All failures are caught — provider never crashes ORBIT at startup.
"""
from __future__ import annotations

import os
import traceback
from typing import List, Dict, Optional

from core.providers.base import LLMProvider, LLMProviderError

# ── SDK detection (new SDK takes priority) ─────────────────────────────────────

# NEW SDK: google-genai  (from google import genai)
try:
    from google import genai as _genai_new          # type: ignore[import]
    _NEW_SDK = True
except ImportError:
    _genai_new = None                               # type: ignore[assignment]
    _NEW_SDK   = False

# LEGACY SDK: google-generativeai  (import google.generativeai)
try:
    import google.generativeai as _genai_legacy     # type: ignore[import]
    _LEGACY_SDK = True
except ImportError:
    _genai_legacy = None                            # type: ignore[assignment]
    _LEGACY_SDK   = False

_ANY_SDK = _NEW_SDK or _LEGACY_SDK

_SUMMARIZE_PROMPT = (
    "Summarize the following text concisely in 2-3 sentences. "
    "Return ONLY the summary, no preamble:\n\n{text}"
)


# ══════════════════════════════════════════════════════════════════════════════
class GeminiProvider(LLMProvider):
    """
    Google Gemini provider for ORBIT.

    Supports google-genai (new) and google-generativeai (legacy) SDKs.
    Degrades gracefully when no SDK is installed or the API key is missing.
    """

    _PROVIDER_NAME = "gemini"

    def __init__(
        self,
        model: str = "gemini-2.0-flash-lite",
        verbose: bool = False,
    ) -> None:
        self._model   = model
        self._verbose = verbose
        self._reason  = ""
        self._sdk     = "none"   # "new" | "legacy" | "none"

        # New-SDK client (genai.Client)
        self._new_client: Optional[object] = None
        # Legacy-SDK model object (GenerativeModel)
        self._legacy_model_obj: Optional[object] = None

        self._init_client()

    # ── Initialisation ────────────────────────────────────────────────────────

    def _init_client(self) -> None:
        """Attempt to initialise a Gemini client. Never raises."""
        try:
            if not _ANY_SDK:
                self._reason = (
                    "No Gemini SDK installed. "
                    "Run: pip install google-genai"
                )
                return

            key = self._api_key()
            if not key:
                self._reason = (
                    "GEMINI_API_KEY not set — add it to orbit/.env. "
                    "Free key: https://aistudio.google.com/app/apikey"
                )
                return

            # Try NEW SDK first
            if _NEW_SDK:
                try:
                    self._new_client = _genai_new.Client(api_key=key)
                    self._sdk = "new"
                    if self._verbose:
                        print(f"[LLM][Gemini] New SDK ready  model={self._model}")
                    return
                except Exception as exc:
                    if self._verbose:
                        print(f"[LLM][Gemini] New SDK init failed: {exc}")
                    # Fall through to legacy

            # Try LEGACY SDK
            if _LEGACY_SDK:
                try:
                    _genai_legacy.configure(api_key=key)
                    self._legacy_model_obj = _genai_legacy.GenerativeModel(self._model)
                    self._sdk = "legacy"
                    if self._verbose:
                        print(f"[LLM][Gemini] Legacy SDK ready  model={self._model}")
                    return
                except Exception as exc:
                    if self._verbose:
                        print(f"[LLM][Gemini] Legacy SDK init failed: {exc}")

            self._reason = "Both Gemini SDK variants failed to initialise."

        except Exception as exc:
            self._reason = f"Gemini init error: {exc}"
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
        return self._sdk != "none" and (
            self._new_client is not None
            or self._legacy_model_obj is not None
        )

    @property
    def unavailable_reason(self) -> str:
        return self._reason

    # ── Core methods ──────────────────────────────────────────────────────────

    def ask(self, prompt: str) -> str:
        """Single-turn prompt → response text."""
        if not self.is_available():
            raise LLMProviderError(f"Gemini unavailable: {self._reason}")
        if self._sdk == "new":
            return self._ask_new(prompt)
        return self._ask_legacy(prompt)

    def chat(self, messages: List[Dict[str, str]]) -> str:
        """
        Multi-turn conversation.
        Converts OpenAI-style message list for Gemini.
        """
        if not self.is_available():
            raise LLMProviderError(f"Gemini unavailable: {self._reason}")
        # Flatten messages into a single prompt for maximum compatibility
        prompt = self._messages_to_prompt(messages)
        return self.ask(prompt)

    def summarize(self, text: str) -> str:
        """Summarize *text* using Gemini."""
        return self.ask(_SUMMARIZE_PROMPT.format(text=text[:8000]))

    # ── NEW SDK implementation ────────────────────────────────────────────────

    def _ask_new(self, prompt: str) -> str:
        """
        Generate content using the new google-genai SDK.

        API:
            client.models.generate_content(model=..., contents=...)
            response.text  →  str
        """
        try:
            response = self._new_client.models.generate_content(  # type: ignore[union-attr]
                model    = self._model,
                contents = prompt,
            )
            return self._extract_text_new(response, prompt)
        except LLMProviderError:
            raise
        except Exception as exc:
            exc_str = str(exc)
            # Detect 429 quota exhaustion — common on free tier
            if "429" in exc_str or "RESOURCE_EXHAUSTED" in exc_str:
                raise LLMProviderError(
                    f"Gemini quota exhausted (429 RESOURCE_EXHAUSTED).\n"
                    f"The free-tier daily quota for '{self._model}' is used up.\n"
                    f"Options:\n"
                    f"  1. Wait until quota resets (usually midnight Pacific).\n"
                    f"  2. Try model 'gemini-2.0-flash-lite' (different quota bucket).\n"
                    f"  3. Use Ollama locally: set llm ollama\n"
                    f"  4. Upgrade to paid API tier.\n"
                    f"Rate-limit detail: {exc_str[:300]}"
                ) from exc
            raise LLMProviderError(
                f"Gemini (new SDK) generate failed: {exc}\n"
                f"{traceback.format_exc()}"
            ) from exc

    def _extract_text_new(self, response: object, prompt: str) -> str:
        """
        Extract text from a new-SDK GenerateContentResponse.

        Tries in order:
          1. response.text                          (convenience property)
          2. response.candidates[0].content.parts[0].text
          3. response.candidates[0].content.parts joined
        """
        # 1. Convenience property
        text = getattr(response, "text", None)
        if text is not None and str(text).strip():
            return str(text).strip()

        # 2 & 3. Walk candidates
        candidates = getattr(response, "candidates", None)
        if candidates:
            for candidate in candidates:
                content = getattr(candidate, "content", None)
                if content is None:
                    continue
                parts = getattr(content, "parts", None)
                if not parts:
                    continue
                texts = [
                    getattr(p, "text", None)
                    for p in parts
                    if getattr(p, "text", None)
                ]
                if texts:
                    return " ".join(texts).strip()

        # 4. Check prompt_feedback for blocks
        feedback = getattr(response, "prompt_feedback", None)
        block    = getattr(feedback, "block_reason", None) if feedback else None
        if block:
            raise LLMProviderError(
                f"Gemini blocked the request. block_reason={block}. "
                f"Try a different prompt."
            )

        raise LLMProviderError(
            f"Gemini returned no text. "
            f"response type={type(response).__name__}  "
            f"repr={repr(response)[:300]}"
        )

    # ── LEGACY SDK implementation ─────────────────────────────────────────────

    def _ask_legacy(self, prompt: str) -> str:
        """
        Generate content using the legacy google-generativeai SDK.

        API:
            GenerativeModel(...).generate_content(prompt)
            response.text  →  str
        """
        try:
            response = self._legacy_model_obj.generate_content(prompt)  # type: ignore[union-attr]
            return self._extract_text_legacy(response)
        except LLMProviderError:
            raise
        except Exception as exc:
            raise LLMProviderError(
                f"Gemini (legacy SDK) generate failed: {exc}\n"
                f"{traceback.format_exc()}"
            ) from exc

    def _extract_text_legacy(self, response: object) -> str:
        """
        Extract text from a legacy-SDK GenerateContentResponse.

        Tries:
          1. response.text
          2. response.candidates[0].content.parts[0].text
        """
        # 1. Convenience property
        try:
            text = response.text  # type: ignore[union-attr]
            if text and str(text).strip():
                return str(text).strip()
        except (AttributeError, ValueError):
            pass

        # 2. Walk candidates
        candidates = getattr(response, "candidates", None)
        if candidates:
            for candidate in candidates:
                content = getattr(candidate, "content", None)
                if content is None:
                    continue
                parts = getattr(content, "parts", None)
                if not parts:
                    continue
                texts = [
                    getattr(p, "text", None)
                    for p in parts
                    if getattr(p, "text", None)
                ]
                if texts:
                    return " ".join(texts).strip()

        raise LLMProviderError(
            f"Gemini (legacy) returned no text. "
            f"repr={repr(response)[:300]}"
        )

    # ── Chat helper ───────────────────────────────────────────────────────────

    @staticmethod
    def _messages_to_prompt(messages: List[Dict[str, str]]) -> str:
        """
        Flatten OpenAI-style messages into a single prompt string.

        System messages are prepended. This is the most reliable approach
        when using the generate_content endpoint directly.
        """
        system_parts: list[str] = []
        user_parts:   list[str] = []

        for msg in messages:
            role    = msg.get("role", "user")
            content = msg.get("content", "").strip()
            if not content:
                continue
            if role == "system":
                system_parts.append(content)
            elif role == "assistant":
                user_parts.append(f"[Previous response]: {content}")
            else:
                user_parts.append(content)

        parts: list[str] = []
        if system_parts:
            parts.append("\n".join(system_parts))
        if user_parts:
            parts.append("\n".join(user_parts))

        return "\n\n".join(parts) if parts else ""

    # ── Helpers ───────────────────────────────────────────────────────────────

    def debug_info(self) -> dict:
        """
        Return a diagnostic dict — used by llm_debug command.
        Never raises.
        """
        return {
            "provider":    self._PROVIDER_NAME,
            "model":       self._model,
            "sdk":         self._sdk,
            "new_sdk_available":    _NEW_SDK,
            "legacy_sdk_available": _LEGACY_SDK,
            "api_key_set": bool(self._api_key()),
            "is_available": self.is_available(),
            "reason":      self._reason,
            "new_client":  repr(self._new_client),
            "legacy_model_obj": repr(self._legacy_model_obj),
        }

    @staticmethod
    def _api_key() -> Optional[str]:
        key = os.environ.get("GEMINI_API_KEY", "").strip()
        return key if key else None
