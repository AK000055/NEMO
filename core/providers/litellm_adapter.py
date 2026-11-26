"""
ORBIT — core/providers/litellm_adapter.py
=========================================
LiteLLM Integration Adapter — Phase 26C Proof of Concept.

This module implements a controlled LiteLLM adapter within NEMO's existing
LLMProvider architecture.

Architecture & Isolation (Phase 26C Decision: Option A)
--------------------------------------------------------
LiteLLM's Python SDK is not thread-safe with respect to global state
(e.g., `litellm.api_key`, `litellm.telemetry`, and global callback lists).
To guarantee absolute thread safety, credential isolation, and deterministic
behavior without mutating NEMO's synchronous caller architecture:

  1. Option A (Dedicated Serialized Worker Thread):
     All calls to LiteLLM's completion API are queued and executed on a single
     dedicated worker thread.
  2. Request-Scoped Parameters:
     `api_key`, `api_base`, `timeout`, and generation kwargs are passed
     strictly on a per-request basis to `litellm.completion()`. Global
     variables such as `litellm.api_key` are NEVER assigned.
  3. Strict Privacy:
     `litellm.telemetry = False` is set once at module import.
     External callbacks are disabled by default.
  4. Non-Interference:
     NEMO's ProviderManager retains complete ownership of provider selection,
     health scoring, and fallback. LiteLLM's internal retry loop is disabled
     (`num_retries=0`) to prevent duplicate retry amplification.
  5. Error Taxonomy:
     All LiteLLM and network exceptions are classified and mapped into NEMO's
     native `LLMProviderError` and `ProviderErrorCategory` taxonomy.
     API keys and authorization headers are sanitized from all messages.
"""
from __future__ import annotations

import logging
import os
import queue
import re
import sys
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from core.providers.base import (
    LLMProvider,
    LLMProviderError,
    ProviderErrorCategory,
)

_log = logging.getLogger("orbit.provider.litellm")

# ── Soft import & Telemetry suppression ───────────────────────────────────────

try:
    import litellm  # type: ignore[import]
    # MANDATORY: Disable telemetry and external callbacks at module import
    litellm.telemetry = False
    litellm.success_callback = []
    litellm.failure_callback = []
    litellm.callbacks = []
    _LITELLM_AVAILABLE = True
except ImportError:
    litellm = None  # type: ignore[assignment]
    _LITELLM_AVAILABLE = False


# ── Credential and Prompt Sanitization ────────────────────────────────────────

_KEY_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_-]{10,}"),
    re.compile(r"nvapi-[A-Za-z0-9_-]{10,}"),
    re.compile(r"AIza[A-Za-z0-9_-]{10,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9_.\-]+", re.IGNORECASE),
    re.compile(r"api[_-]?key=[\'\"][^\'\"]+[\'\"]", re.IGNORECASE),
    re.compile(r"key=[\'\"][^\'\"]+[\'\"]", re.IGNORECASE),
]


def _sanitize_message(text: str) -> str:
    """Sanitize error messages to ensure API keys and auth headers are never logged."""
    if not text:
        return ""
    cleaned = str(text)
    for pat in _KEY_PATTERNS:
        cleaned = pat.sub("[REDACTED_CREDENTIAL]", cleaned)
    return cleaned


# ══════════════════════════════════════════════════════════════════════════════
# Option A — Dedicated Serialized Worker Thread
# ══════════════════════════════════════════════════════════════════════════════

class _WorkerTask:
    """Represents a single serialized task submitted to the LiteLLM worker."""

    def __init__(self, func: Callable[..., Any], args: tuple = (), kwargs: Optional[dict] = None) -> None:
        self.func = func
        self.args = args
        self.kwargs = kwargs or {}
        self.result: Any = None
        self.exception: Optional[Exception] = None
        self.done_event = threading.Event()


class _DedicatedWorker:
    """
    Dedicated serialized worker thread for LiteLLM calls (Option A).

    All LiteLLM execution is marshalled through this worker to prevent
    concurrent threads from corrupting or observing shared global/process state.
    """

    def __init__(self, name: str = "orbit-litellm-worker") -> None:
        self._name = name
        self._queue: queue.Queue[Optional[_WorkerTask]] = queue.Queue()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._mutex = threading.Lock()
        self._start()

    def _start(self) -> None:
        with self._mutex:
            if self._thread is None or not self._thread.is_alive():
                self._stop_event.clear()
                self._thread = threading.Thread(
                    target=self._run,
                    name=self._name,
                    daemon=True,
                )
                self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                task = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue

            if task is None:
                # Sentinel shutdown signal
                self._queue.task_done()
                break

            try:
                task.result = task.func(*task.args, **task.kwargs)
            except Exception as exc:
                task.exception = exc
            finally:
                task.done_event.set()
                self._queue.task_done()

    def execute(
        self,
        func: Callable[..., Any],
        args: tuple = (),
        kwargs: Optional[dict] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        """
        Submit a callable to the worker thread and block until it completes or times out.
        """
        if self._stop_event.is_set():
            raise LLMProviderError(
                "LiteLLM worker thread has been shut down.",
                category=ProviderErrorCategory.PROVIDER_INTERNAL_ERROR,
            )

        self._start()
        task = _WorkerTask(func, args, kwargs)
        self._queue.put(task)

        finished = task.done_event.wait(timeout=timeout)
        if not finished:
            raise LLMProviderError(
                f"LiteLLM call timed out after {timeout}s",
                category=ProviderErrorCategory.TIMEOUT,
                http_status=408,
            )

        if task.exception is not None:
            raise task.exception

        return task.result

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop_event.is_set()

    def shutdown(self, wait: bool = True, timeout: float = 5.0) -> None:
        """Cleanly terminate the worker thread."""
        self._stop_event.set()
        self._queue.put(None)
        if wait and self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)


# ══════════════════════════════════════════════════════════════════════════════
# LiteLLMAdapter — Main Adapter Class
# ══════════════════════════════════════════════════════════════════════════════

class LiteLLMAdapter(LLMProvider):
    """
    Adapter bridging NEMO's LLMProvider interface to the LiteLLM library.

    Supports:
      - Cloud pilot: OpenAI (e.g. gpt-4o-mini)
      - Local pilot: Ollama (e.g. llama3.2 via http://localhost:11434)
      - Request-scoped credentials (never mutates process-global variables)
      - Option A serialized execution thread
      - Full error taxonomy classification
      - Token usage and metadata preservation
      - Streaming chunk delivery
    """

    _DEFAULT_MODELS = {
        "openai": "gpt-4o-mini",
        "ollama": "llama3.2",
        "claude": "claude-3-5-haiku-20241022",
        "gemini": "gemini-2.0-flash",
    }

    def __init__(
        self,
        backend: str = "openai",
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        api_base: Optional[str] = None,
        timeout: float = 30.0,
        provider_name: Optional[str] = None,
        worker: Optional[_DedicatedWorker] = None,
        litellm_client: Optional[Any] = None,
        verbose: bool = False,
        **extra_kwargs: Any,
    ) -> None:
        self._backend = (backend or "openai").lower().strip()
        self._model = (model or self._DEFAULT_MODELS.get(self._backend, "gpt-4o-mini")).strip()
        self._explicit_api_key = api_key
        self._explicit_api_base = api_base
        self._timeout = float(timeout)
        self._provider_name_override = provider_name
        self._verbose = verbose
        self._extra_kwargs = extra_kwargs

        # Test double injection support
        self._injected_litellm = litellm_client

        # Worker instance (Option A: dedicated serialized thread)
        self._worker = worker or _DedicatedWorker(name=f"orbit-litellm-{self._backend}")

        # Metadata preservation
        self._last_token_usage: Dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        self._last_response_metadata: Dict[str, Any] = {}

    # ── Identity ──────────────────────────────────────────────────────────────

    @property
    def provider_name(self) -> str:
        if self._provider_name_override:
            return self._provider_name_override
        return f"litellm-{self._backend}"

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def backend(self) -> str:
        return self._backend

    # ── Availability ──────────────────────────────────────────────────────────

    def is_available(self) -> bool:
        """
        Return True when LiteLLM is importable (or injected) and necessary
        backend configuration (e.g. API key or host) is present.
        Must never raise an exception.
        """
        try:
            if not self._is_litellm_ready():
                return False

            if self._backend == "openai":
                return bool(self._resolve_api_key())
            elif self._backend == "claude":
                return bool(self._resolve_api_key())
            elif self._backend == "ollama":
                # Ollama does not require an API key; host must be non-empty
                return bool(self._resolve_api_base())
            elif self._backend == "gemini":
                return bool(self._resolve_api_key())
            return True
        except Exception:
            return False

    @property
    def unavailable_reason(self) -> str:
        if self.is_available():
            return ""
        if not self._is_litellm_ready():
            return (
                "litellm package is not installed. "
                "Run: pip install litellm==1.110.2"
            )
        if self._backend in ("openai", "claude", "gemini"):
            key_name = {
                "openai": "OPENAI_API_KEY",
                "claude": "ANTHROPIC_API_KEY",
                "gemini": "GEMINI_API_KEY",
            }.get(self._backend, "API_KEY")
            return f"{key_name} is not configured for backend {self._backend!r}."
        if self._backend == "ollama" and not self._resolve_api_base():
            return "Ollama host/api_base is not configured."
        return f"LiteLLM adapter for backend {self._backend!r} is unavailable."

    # ── Core Interface ────────────────────────────────────────────────────────

    def ask(self, prompt: str) -> str:
        """Single-turn prompt → response text."""
        return self.chat([{"role": "user", "content": prompt}])

    def chat(self, messages: List[Dict[str, str]]) -> str:
        """
        Multi-turn conversation.

        Maps NEMO messages to LiteLLM, executes via the dedicated Option A worker,
        preserves token usage and response metadata, and maps exceptions.
        """
        if not self._is_litellm_ready():
            raise LLMProviderError(
                "litellm package is not installed.",
                category=ProviderErrorCategory.SDK_UNAVAILABLE,
            )

        formatted_messages = self._map_messages(messages)
        call_kwargs = self._build_call_kwargs(formatted_messages, stream=False)

        try:
            # Route execution sequentially through the Option A worker thread
            response = self._worker.execute(
                self._dispatch_litellm_call,
                args=(),
                kwargs={"call_kwargs": call_kwargs},
                timeout=self._timeout + 2.0,  # worker grace timeout
            )
            return self._extract_response(response)
        except Exception as exc:
            classified = self._classify_exception(exc)
            _log.warning(
                "[LITELLM][%s] Call failed: %s (category=%s)",
                self.provider_name,
                _sanitize_message(str(classified)),
                classified.category.name,
            )
            raise classified from exc

    def summarize(self, text: str) -> str:
        """Summarize text concisely in 2-3 sentences."""
        prompt = (
            "Summarize the following text concisely in 2-3 sentences. "
            f"Return ONLY the summary:\n\n{text[:8000]}"
        )
        return self.ask(prompt)

    def chat_stream(self, messages: List[Dict[str, str]]) -> Iterator[str]:
        """
        Stream response chunks.
        Yields text deltas in order; raises LLMProviderError on failure or timeout.
        """
        if not self._is_litellm_ready():
            raise LLMProviderError(
                "litellm package is not installed.",
                category=ProviderErrorCategory.SDK_UNAVAILABLE,
            )

        formatted_messages = self._map_messages(messages)
        call_kwargs = self._build_call_kwargs(formatted_messages, stream=True)

        try:
            # Initiate streaming response via worker
            response_stream = self._worker.execute(
                self._dispatch_litellm_call,
                args=(),
                kwargs={"call_kwargs": call_kwargs},
                timeout=self._timeout + 2.0,
            )

            for chunk in response_stream:
                content = self._extract_chunk_content(chunk)
                if content:
                    yield content
        except Exception as exc:
            classified = self._classify_exception(exc)
            _log.warning(
                "[LITELLM][%s] Streaming failed: %s",
                self.provider_name,
                _sanitize_message(str(classified)),
            )
            raise classified from exc

    # ── Inspection & Diagnostics ──────────────────────────────────────────────

    def get_last_token_usage(self) -> Dict[str, int]:
        """Return token usage metadata from the most recent request."""
        return dict(self._last_token_usage)

    def get_last_response_metadata(self) -> Dict[str, Any]:
        """Return response metadata (id, model, finish_reason) from most recent request."""
        return dict(self._last_response_metadata)

    def get_status(self) -> Dict[str, Any]:
        """Diagnostic status dictionary. NEVER contains credentials."""
        return {
            "provider": self.provider_name,
            "backend": self._backend,
            "model": self._model,
            "is_available": self.is_available(),
            "unavailable_reason": self.unavailable_reason,
            "timeout_seconds": self._timeout,
            "worker_alive": self.is_worker_alive(),
            "last_token_usage": self.get_last_token_usage(),
            "last_response_metadata": self.get_last_response_metadata(),
        }

    def shutdown(self, wait: bool = True, timeout: float = 5.0) -> None:
        """Cleanly shut down the dedicated worker thread."""
        self._worker.shutdown(wait=wait, timeout=timeout)

    def is_worker_alive(self) -> bool:
        """Check if the dedicated worker thread is active."""
        return self._worker.is_alive()

    # ── Internal Helpers ──────────────────────────────────────────────────────

    def _is_litellm_ready(self) -> bool:
        return self._injected_litellm is not None or _LITELLM_AVAILABLE

    def _get_litellm_module(self) -> Any:
        if self._injected_litellm is not None:
            return self._injected_litellm
        return litellm

    def _resolve_api_key(self) -> Optional[str]:
        if self._explicit_api_key:
            return self._explicit_api_key
        if self._backend == "openai":
            key = os.environ.get("OPENAI_API_KEY", "").strip()
            return key or None
        elif self._backend == "claude":
            key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
            return key or None
        elif self._backend == "gemini":
            key = os.environ.get("GEMINI_API_KEY", "").strip()
            return key or None
        return None

    def _resolve_api_base(self) -> Optional[str]:
        if self._explicit_api_base:
            return self._explicit_api_base
        if self._backend == "ollama":
            return os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
        return None

    def _resolve_model_identifier(self) -> str:
        """Map backend + model name to LiteLLM's expected model string."""
        if self._backend == "ollama":
            if self._model.startswith("ollama/") or self._model.startswith("ollama_chat/"):
                return self._model
            return f"ollama_chat/{self._model}"
        elif self._backend == "openai":
            # LiteLLM accepts standard OpenAI models directly or with openai/ prefix
            return self._model
        elif self._backend == "claude":
            if self._model.startswith("claude/") or self._model.startswith("anthropic/"):
                return self._model
            return f"anthropic/{self._model}"
        elif self._backend == "gemini":
            if self._model.startswith("gemini/"):
                return self._model
            return f"gemini/{self._model}"
        return self._model

    def _map_messages(self, messages: List[Dict[str, str]]) -> List[Dict[str, str]]:
        """Validate and format messages into OpenAI/LiteLLM chat format."""
        if not messages:
            raise LLMProviderError(
                "Request messages list cannot be empty",
                category=ProviderErrorCategory.INVALID_REQUEST,
            )

        valid_roles = {"system", "user", "assistant"}
        cleaned: List[Dict[str, str]] = []
        for idx, msg in enumerate(messages):
            if not isinstance(msg, dict):
                raise LLMProviderError(
                    f"Message at index {idx} must be a dictionary",
                    category=ProviderErrorCategory.INVALID_REQUEST,
                )
            role = msg.get("role", "user")
            if role not in valid_roles:
                role = "user"
            content = msg.get("content", "")
            cleaned.append({"role": role, "content": str(content)})
        return cleaned

    def _build_call_kwargs(self, messages: List[Dict[str, str]], stream: bool = False) -> Dict[str, Any]:
        """Construct request-scoped parameters for litellm.completion()."""
        kwargs: Dict[str, Any] = {
            "model": self._resolve_model_identifier(),
            "messages": messages,
            "timeout": float(self._timeout),
            "stream": stream,
            "num_retries": 0,  # CRITICAL: Prevent duplicate retries; NEMO owns retries/fallback
        }

        # Request-scoped credentials (never global)
        key = self._resolve_api_key()
        if key:
            kwargs["api_key"] = key

        base = self._resolve_api_base()
        if base:
            kwargs["api_base"] = base

        # Standard sampling defaults if not overridden
        kwargs["temperature"] = self._extra_kwargs.get("temperature", 0.7)
        kwargs["max_tokens"] = self._extra_kwargs.get("max_tokens", 1024)

        for k, v in self._extra_kwargs.items():
            if k not in kwargs:
                kwargs[k] = v

        return kwargs

    def _dispatch_litellm_call(self, call_kwargs: Dict[str, Any]) -> Any:
        """Direct execution of completion function (invoked strictly within worker thread)."""
        mod = self._get_litellm_module()
        if hasattr(mod, "completion"):
            return mod.completion(**call_kwargs)
        raise LLMProviderError(
            "LiteLLM module does not expose completion()",
            category=ProviderErrorCategory.SDK_UNAVAILABLE,
        )

    def _extract_response(self, response: Any) -> str:
        """Extract text content and record token usage and response metadata."""
        if response is None:
            raise LLMProviderError(
                "LiteLLM returned null response",
                category=ProviderErrorCategory.MALFORMED_RESPONSE,
            )

        # 1. Extract text content
        content = ""
        choices = getattr(response, "choices", None)
        if isinstance(response, dict) and "choices" in response:
            choices = response["choices"]

        if choices and len(choices) > 0:
            first_choice = choices[0]
            if hasattr(first_choice, "message"):
                msg = first_choice.message
                content = getattr(msg, "content", "") or ""
            elif isinstance(first_choice, dict) and "message" in first_choice:
                content = first_choice["message"].get("content", "") or ""
        else:
            raise LLMProviderError(
                "LiteLLM response contains no choices",
                category=ProviderErrorCategory.MALFORMED_RESPONSE,
            )

        # 2. Extract and preserve token usage
        usage = getattr(response, "usage", None)
        if isinstance(response, dict) and "usage" in response:
            usage = response["usage"]

        if usage is not None:
            if hasattr(usage, "prompt_tokens"):
                self._last_token_usage = {
                    "prompt_tokens": getattr(usage, "prompt_tokens", 0) or 0,
                    "completion_tokens": getattr(usage, "completion_tokens", 0) or 0,
                    "total_tokens": getattr(usage, "total_tokens", 0) or 0,
                }
            elif isinstance(usage, dict):
                self._last_token_usage = {
                    "prompt_tokens": usage.get("prompt_tokens", 0) or 0,
                    "completion_tokens": usage.get("completion_tokens", 0) or 0,
                    "total_tokens": usage.get("total_tokens", 0) or 0,
                }

        # 3. Extract and preserve metadata
        finish_reason = None
        if choices and len(choices) > 0:
            fc = choices[0]
            finish_reason = getattr(fc, "finish_reason", None) or (
                fc.get("finish_reason") if isinstance(fc, dict) else None
            )

        resp_model = getattr(response, "model", None) or (
            response.get("model") if isinstance(response, dict) else None
        )
        resp_id = getattr(response, "id", None) or (
            response.get("id") if isinstance(response, dict) else None
        )

        self._last_response_metadata = {
            "provider": self.provider_name,
            "backend": self._backend,
            "model": resp_model or self._model,
            "id": resp_id,
            "finish_reason": finish_reason,
            "timestamp": time.time(),
        }

        return str(content).strip()

    def _extract_chunk_content(self, chunk: Any) -> str:
        """Extract incremental delta from a streaming chunk."""
        if chunk is None:
            return ""
        choices = getattr(chunk, "choices", None)
        if isinstance(chunk, dict) and "choices" in chunk:
            choices = chunk["choices"]
        if choices and len(choices) > 0:
            fc = choices[0]
            delta = getattr(fc, "delta", None) or (fc.get("delta") if isinstance(fc, dict) else None)
            if delta is not None:
                if hasattr(delta, "content"):
                    return getattr(delta, "content", "") or ""
                elif isinstance(delta, dict):
                    return delta.get("content", "") or ""
        return ""

    def _classify_exception(self, exc: Exception) -> LLMProviderError:
        """
        Map any LiteLLM, HTTP, or SDK exception into NEMO's LLMProviderError.
        Always sanitizes exception text before surfacing.
        """
        if isinstance(exc, LLMProviderError):
            return exc

        exc_name = type(exc).__name__
        raw_msg = str(exc)
        safe_msg = _sanitize_message(raw_msg)
        status_code: Optional[int] = getattr(exc, "status_code", None)
        if status_code is None:
            status_code = getattr(exc, "code", None)

        # 1. Authentication / Authorization
        if (
            status_code in (401, 403)
            or "AuthenticationError" in exc_name
            or "PermissionDenied" in exc_name
            or "401" in safe_msg
            or "403" in safe_msg
            or "unauthorized" in safe_msg.lower()
            or "invalid api key" in safe_msg.lower()
        ):
            return LLMProviderError(
                f"LiteLLM authentication failed for backend {self._backend!r}: {safe_msg}",
                category=ProviderErrorCategory.AUTHENTICATION_ERROR,
                http_status=status_code or 401,
            )

        # 2. Rate limiting & Quota
        if (
            status_code == 429
            or "RateLimit" in exc_name
            or "429" in safe_msg
            or "rate limit" in safe_msg.lower()
            or "ratelimit" in safe_msg.lower()
        ):
            if "insufficient_quota" in safe_msg.lower() or "quota" in safe_msg.lower():
                return LLMProviderError(
                    f"LiteLLM quota exhausted for backend {self._backend!r}: {safe_msg}",
                    category=ProviderErrorCategory.QUOTA_EXHAUSTED,
                    http_status=429,
                )
            return LLMProviderError(
                f"LiteLLM rate limit reached for backend {self._backend!r}: {safe_msg}",
                category=ProviderErrorCategory.RATE_LIMITED,
                http_status=429,
            )

        # 3. Timeout
        if (
            status_code == 408
            or "Timeout" in exc_name
            or "timed out" in safe_msg.lower()
        ):
            return LLMProviderError(
                f"LiteLLM request timed out: {safe_msg}",
                category=ProviderErrorCategory.TIMEOUT,
                http_status=status_code or 408,
            )

        # 4. Network / Connectivity
        if (
            "APIConnectionError" in exc_name
            or "ConnectionRefused" in exc_name
            or "ConnectError" in exc_name
            or "network" in safe_msg.lower()
            or "connection" in safe_msg.lower()
        ):
            return LLMProviderError(
                f"LiteLLM network/connection failed: {safe_msg}",
                category=ProviderErrorCategory.NETWORK_ERROR,
            )

        # 5. Model unavailable
        if (
            status_code == 404
            or "NotFoundError" in exc_name
            or "model_not_found" in safe_msg.lower()
        ):
            return LLMProviderError(
                f"LiteLLM model not found ({self._model!r}): {safe_msg}",
                category=ProviderErrorCategory.MODEL_UNAVAILABLE,
                http_status=404,
            )

        # 6. Invalid request / Context window
        if (
            status_code == 400
            or "BadRequest" in exc_name
            or "ContextWindowExceeded" in exc_name
            or "invalid_request" in safe_msg.lower()
        ):
            return LLMProviderError(
                f"LiteLLM invalid request: {safe_msg}",
                category=ProviderErrorCategory.INVALID_REQUEST,
                http_status=400,
            )

        # 7. Internal server error
        if (
            (status_code is not None and status_code >= 500)
            or "InternalServerError" in exc_name
            or "ServiceUnavailable" in exc_name
        ):
            return LLMProviderError(
                f"LiteLLM provider internal error: {safe_msg}",
                category=ProviderErrorCategory.PROVIDER_INTERNAL_ERROR,
                http_status=status_code or 500,
            )

        # Fallback
        return LLMProviderError(
            f"LiteLLM error ({exc_name}): {safe_msg}",
            category=ProviderErrorCategory.UNKNOWN_ERROR,
            http_status=status_code,
        )
