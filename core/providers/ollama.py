"""
ORBIT — core/providers/ollama.py
==================================
OllamaProvider — local Ollama inference (optional provider).

This provider is OPTIONAL and NOT in the default fallback chain.
It is activated only when:
  • config.json sets "default_llm": "ollama", or
  • The user types: set llm ollama

Setup
-----
1. Install Ollama from https://ollama.com
2. Start the server: ollama serve
3. Pull a model: ollama pull llama3.2

Availability
------------
is_available() returns True only when the Ollama REST API responds
at http://localhost:11434 (or OLLAMA_HOST) within 2 seconds.

No SDK dependency — uses the standard library `urllib.request`.
This ensures ORBIT starts cleanly even when Ollama is not installed.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import List, Dict, Optional

from core.providers.base import LLMProvider, LLMProviderError

_SUMMARIZE_PROMPT = (
    "Summarize the following text concisely in 2-3 sentences. "
    "Return ONLY the summary:\n\n{text}"
)

_AVAILABILITY_TIMEOUT = 2   # seconds — fast probe at startup


class OllamaProvider(LLMProvider):
    """
    Local Ollama provider for ORBIT.

    Uses raw HTTP to the Ollama REST API — no Python SDK needed.
    is_available() does a lightweight GET /api/tags with a 2-second timeout;
    ORBIT startup is never blocked by an unreachable Ollama server.
    """

    _PROVIDER_NAME = "ollama"

    def __init__(
        self,
        model: str = "llama3.2",
        host: str = "http://localhost:11434",
        verbose: bool = False,
    ) -> None:
        # Allow env-var override of host
        self._host    = os.environ.get("OLLAMA_HOST", host).rstrip("/")
        self._model   = model
        self._verbose = verbose
        self._reason  = ""
        self._available: Optional[bool] = None   # lazy-checked

        # Probe once at init (non-blocking — 2 s timeout)
        self._check_availability()

    # ── Availability probe ────────────────────────────────────────────────────

    def _check_availability(self) -> None:
        """Probe the Ollama server. Never raises."""
        try:
            req = urllib.request.Request(
                f"{self._host}/api/tags",
                headers={"Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=_AVAILABILITY_TIMEOUT):
                self._available = True
                self._reason    = ""
                if self._verbose:
                    print(f"[LLM][Ollama] Server ready  host={self._host}  model={self._model}")
        except Exception as exc:
            self._available = False
            self._reason = (
                f"Ollama server not reachable at {self._host}. "
                f"Start it with: ollama serve  (error: {exc})"
            )
            if self._verbose:
                print(f"[LLM][Ollama] Server unavailable: {exc}")

    # ── LLMProvider interface ─────────────────────────────────────────────────

    @property
    def provider_name(self) -> str:
        return self._PROVIDER_NAME

    @property
    def model_name(self) -> str:
        return self._model

    def is_available(self) -> bool:
        return bool(self._available)

    @property
    def unavailable_reason(self) -> str:
        return self._reason

    # ── Core methods ──────────────────────────────────────────────────────────

    def ask(self, prompt: str) -> str:
        """Single-turn prompt via Ollama /api/generate."""
        if not self.is_available():
            raise LLMProviderError(f"Ollama unavailable: {self._reason}")
        return self._generate(prompt)

    def chat(self, messages: List[Dict[str, str]]) -> str:
        """Multi-turn chat via Ollama /api/chat."""
        if not self.is_available():
            raise LLMProviderError(f"Ollama unavailable: {self._reason}")
        try:
            payload = json.dumps({
                "model":    self._model,
                "messages": messages,
                "stream":   False,
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{self._host}/api/chat",
                data    = payload,
                headers = {"Content-Type": "application/json"},
                method  = "POST",
            )
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["message"]["content"].strip()
        except LLMProviderError:
            raise
        except Exception as exc:
            raise LLMProviderError(f"Ollama chat() failed: {exc}") from exc

    def summarize(self, text: str) -> str:
        """Summarize *text* using Ollama /api/generate."""
        return self._generate(_SUMMARIZE_PROMPT.format(text=text[:8000]))

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _generate(self, prompt: str) -> str:
        """POST to /api/generate (non-streaming)."""
        try:
            payload = json.dumps({
                "model":  self._model,
                "prompt": prompt,
                "stream": False,
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{self._host}/api/generate",
                data    = payload,
                headers = {"Content-Type": "application/json"},
                method  = "POST",
            )
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data.get("response", "").strip()
        except Exception as exc:
            raise LLMProviderError(f"Ollama generate failed: {exc}") from exc
