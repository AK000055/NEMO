"""
ORBIT — core/providers/nvidia.py
==================================
NVIDIAProvider — NVIDIA Build / NIM API provider.

NVIDIA NIM (Inference Microservices) provides access to optimised AI models
via an OpenAI-compatible REST API at https://integrate.api.nvidia.com/v1.

Setup
-----
1. Obtain an API key from https://build.nvidia.com
2. Set environment variable:  NVIDIA_API_KEY=nvapi-...
3. Optionally set model:      NVIDIA_MODEL=meta/llama-3.1-70b-instruct

Availability
------------
is_available() returns True when NVIDIA_API_KEY is set and the openai
package is installed (same soft-dependency as OpenAIProvider).

Soft dependency — ORBIT starts cleanly when the openai package or key
is absent. Errors are captured in unavailable_reason.

Supported models (default)
--------------------------
  meta/llama-3.1-70b-instruct  — general reasoning + coding
  nvidia/llama-3.1-nemotron-70b-instruct — advanced reasoning
  mistralai/codestral-22b-v0-1 — coding specialist
  microsoft/phi-3.5-mini-instruct — lightweight, fast

Future compatibility
--------------------
Designed for use by ProviderManager as a pluggable provider.
All NIM model selection is handled by ProviderManager.score_for_task().
"""
from __future__ import annotations

import os
from typing import Dict, List, Optional

from core.providers.base import LLMProvider, LLMProviderError

_DEFAULT_MODEL   = "meta/llama-3.1-70b-instruct"
_NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
_API_KEY_ENV     = "NVIDIA_API_KEY"


class NVIDIAProvider(LLMProvider):
    """
    NVIDIA NIM provider for ORBIT.

    Uses the OpenAI-compatible NIM API at integrate.api.nvidia.com.
    Requires ``openai`` package (soft dependency — same as OpenAIProvider).

    Attributes
    ----------
    provider_name : str
        ``"nvidia"``
    model_name : str
        Active NIM model identifier.
    """

    _PROVIDER_NAME = "nvidia"

    def __init__(
        self,
        model:   str  = _DEFAULT_MODEL,
        verbose: bool = False,
    ) -> None:
        self._model   = os.environ.get("NVIDIA_MODEL", model)
        self._verbose = verbose
        self._client  = None
        self._reason  = ""

        api_key = os.environ.get(_API_KEY_ENV, "")

        # Check package availability first
        try:
            import openai as _openai  # noqa: F401 — availability probe only
        except ImportError:
            self._reason = "openai package not installed. Run: pip install openai"
            return

        if not api_key:
            self._reason = (
                f"{_API_KEY_ENV} not set. "
                "Get a free key at https://build.nvidia.com"
            )
            return

        # Initialise the OpenAI-compatible client pointing at NIM
        try:
            import openai
            self._client = openai.OpenAI(
                base_url=_NVIDIA_BASE_URL,
                api_key=api_key,
            )
        except Exception as exc:
            self._reason = f"NVIDIA client init failed: {exc}"

    # ── Identity ──────────────────────────────────────────────────────────────

    @property
    def provider_name(self) -> str:
        return self._PROVIDER_NAME

    @property
    def model_name(self) -> str:
        return self._model

    # ── Availability ──────────────────────────────────────────────────────────

    def is_available(self) -> bool:
        """True when the NIM client is initialised and API key is present."""
        return self._client is not None

    @property
    def unavailable_reason(self) -> str:
        return "" if self.is_available() else self._reason

    # ── Core interface ────────────────────────────────────────────────────────

    def ask(self, prompt: str) -> str:
        """Single-turn prompt via NVIDIA NIM."""
        return self.chat([{"role": "user", "content": prompt}])

    def chat(self, messages: List[Dict[str, str]]) -> str:
        """Multi-turn conversation via NVIDIA NIM."""
        if not self.is_available():
            raise LLMProviderError(
                f"NVIDIAProvider unavailable: {self._reason}"
            )
        try:
            response = self._client.chat.completions.create(  # type: ignore[union-attr]
                model=self._model,
                messages=messages,
                max_tokens=1024,
            )
            content = response.choices[0].message.content
            if not content:
                raise LLMProviderError("NVIDIA NIM returned empty response.")
            return content.strip()
        except LLMProviderError:
            raise
        except Exception as exc:
            raise LLMProviderError(f"NVIDIA NIM API error: {exc}") from exc

    def summarize(self, text: str) -> str:
        """Summarise text via NVIDIA NIM."""
        return self.ask(
            f"Summarize the following text concisely in 2-3 sentences. "
            f"Return ONLY the summary:\n\n{text[:4000]}"
        )
