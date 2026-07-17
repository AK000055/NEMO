"""
ORBIT — core/providers/nvidia.py
==================================
NVIDIANIMProvider — Production-quality NVIDIA NIM provider adapter.

NVIDIA NIM (Inference Microservices) provides access to optimised AI models
via an OpenAI-compatible REST API at https://integrate.api.nvidia.com/v1.

Verified API facts (Phase 8A)
------------------------------
- Base URL:    https://integrate.api.nvidia.com/v1
- Auth:        Authorization: Bearer nvapi-...
- Endpoint:    /chat/completions  (OpenAI-compatible schema)
- SDK:         openai>=1.0  (reuses existing ORBIT dependency)
- HTTP errors: 400 (bad request), 401/403 (auth), 429 (rate limit), 500/502/503 (server)
- Error body:  {"error": {"code": N, "message": "...", "type": "..."}}
- Free tier:   ~40 RPM (model-dependent, no official SLA)
- Streaming:   Supported by API but NOT implemented in Phase 8A

Setup
-----
1. Get a free API key:  https://build.nvidia.com
2. Set environment variable:  NVIDIA_API_KEY=nvapi-...
3. Optional model override:   NVIDIA_MODEL=deepseek-ai/deepseek-r1

Config (config.json / nvidia section)
--------------------------------------
{
  "nvidia": {
    "enabled": true,
    "base_url": "https://integrate.api.nvidia.com/v1",
    "default_model": "meta/llama-3.1-70b-instruct",
    "timeout_seconds": 30,
    "max_retries": 2
  }
}

Security contract
-----------------
- API key is ONLY read from NVIDIA_API_KEY environment variable.
- API key is NEVER returned from get_status(), logged, or serialized.
- get_status() returns "api_key_configured": True/False — never the key value.
- Exception messages are sanitized before propagation.
- Tests MUST use fake keys only (e.g. "nvapi-test-fake-key").

Soft dependency
---------------
ORBIT starts cleanly when the openai package or NVIDIA_API_KEY is absent.
Missing package/key captures a human-readable reason in unavailable_reason.

Health state semantics
-----------------------
READY           → is_available() = True   (client initialised, key present)
DEGRADED        → is_available() = True   (recent failures but still serving)
CONFIGURED      → is_available() = False  (key present but not yet validated)
RATE_LIMITED    → is_available() = False  (temporarily)
QUOTA_EXHAUSTED → is_available() = False
UNAVAILABLE     → is_available() = False  (auth failure, SDK missing, no key)

Health state is cached with a configurable TTL to avoid blocking network
probes on every is_available() call.
"""
from __future__ import annotations

import logging
import math
import os
import random
import time
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Callable, Dict, List, Optional

from core.providers.base import LLMProvider, LLMProviderError, ProviderErrorCategory

_log = logging.getLogger("orbit.provider.nvidia")

# ── Constants ─────────────────────────────────────────────────────────────────

_PROVIDER_NAME   = "nvidia"
_NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
_API_KEY_ENV     = "NVIDIA_API_KEY"
_MODEL_ENV       = "NVIDIA_MODEL"
_DEFAULT_MODEL   = "meta/llama-3.1-70b-instruct"
_DEFAULT_TIMEOUT = 30
_DEFAULT_RETRIES = 2
_HEALTH_TTL_S    = 60.0   # cache health state for 60 seconds

# Exponential backoff parameters
_BACKOFF_BASE    = 1.0    # seconds
_BACKOFF_MAX     = 60.0   # seconds
_BACKOFF_JITTER  = 0.5    # fraction of computed delay added as jitter


# ══════════════════════════════════════════════════════════════════════════════
# ProviderHealthState — NVIDIA provider health
# ══════════════════════════════════════════════════════════════════════════════

class ProviderHealthState(Enum):
    """
    Lifecycle health state for NVIDIANIMProvider.

    READY           — client initialised, recent requests succeeding
    DEGRADED        — client initialised but recent failure(s) detected
    CONFIGURED      — key present, SDK available, client not yet exercised
    RATE_LIMITED    — HTTP 429 received; will recover after backoff
    QUOTA_EXHAUSTED — quota permanently depleted until next reset
    UNAVAILABLE     — auth failure, SDK missing, or API key absent
    """
    READY           = auto()
    DEGRADED        = auto()
    CONFIGURED      = auto()
    RATE_LIMITED    = auto()
    QUOTA_EXHAUSTED = auto()
    UNAVAILABLE     = auto()


# ══════════════════════════════════════════════════════════════════════════════
# NVIDIAProviderError — typed provider error
# ══════════════════════════════════════════════════════════════════════════════

class NVIDIAProviderError(LLMProviderError):
    """
    Typed subclass of LLMProviderError for NVIDIA NIM failures.

    Fully backward-compatible: callers catching LLMProviderError work unchanged.

    Additional attributes
    ---------------------
    category    : ProviderErrorCategory — error class for retry/routing logic
    http_status : Optional[int]         — HTTP status code (if available)
    retryable   : bool                  — whether a retry is appropriate
    """
    # __init__ is inherited from LLMProviderError — no change needed


# ══════════════════════════════════════════════════════════════════════════════
# HealthCache — lightweight health-state cache
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class _HealthCache:
    """Internal health-state cache with TTL."""
    state:            ProviderHealthState = ProviderHealthState.CONFIGURED
    last_updated:     float               = 0.0
    last_error_cat:   Optional[ProviderErrorCategory] = None
    rate_limit_until: float               = 0.0   # epoch timestamp

    def is_stale(self, ttl: float = _HEALTH_TTL_S) -> bool:
        return (time.monotonic() - self.last_updated) >= ttl

    def update(
        self,
        state: ProviderHealthState,
        error_cat: Optional[ProviderErrorCategory] = None,
    ) -> None:
        self.state          = state
        self.last_updated   = time.monotonic()
        self.last_error_cat = error_cat

    def age_seconds(self) -> float:
        return time.monotonic() - self.last_updated


# ══════════════════════════════════════════════════════════════════════════════
# Metrics — per-provider request counters
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class _ProviderMetrics:
    """Cumulative metrics for the NVIDIA provider adapter."""
    total_requests:    int   = 0
    successful:        int   = 0
    failed:            int   = 0
    retries:           int   = 0
    total_latency_s:   float = 0.0
    error_counts:      Dict[str, int] = field(default_factory=dict)
    model_requests:    Dict[str, int] = field(default_factory=dict)
    model_successes:   Dict[str, int] = field(default_factory=dict)

    def record(
        self,
        model: str,
        success: bool,
        latency_s: float,
        retries_used: int = 0,
        error_category: Optional[ProviderErrorCategory] = None,
    ) -> None:
        self.total_requests  += 1
        self.total_latency_s += latency_s
        self.retries         += retries_used
        self.model_requests[model]  = self.model_requests.get(model, 0) + 1
        if success:
            self.successful += 1
            self.model_successes[model] = self.model_successes.get(model, 0) + 1
        else:
            self.failed += 1
            if error_category is not None:
                key = error_category.name
                self.error_counts[key] = self.error_counts.get(key, 0) + 1

    def to_dict(self) -> Dict[str, Any]:
        avg_lat = (
            self.total_latency_s / self.total_requests
            if self.total_requests > 0 else 0.0
        )
        return {
            "total_requests":  self.total_requests,
            "successful":      self.successful,
            "failed":          self.failed,
            "retries":         self.retries,
            "avg_latency_s":   round(avg_lat, 3),
            "error_counts":    dict(self.error_counts),
            "model_requests":  dict(self.model_requests),
            "model_successes": dict(self.model_successes),
        }


# ══════════════════════════════════════════════════════════════════════════════
# NVIDIANIMProvider — main adapter class
# ══════════════════════════════════════════════════════════════════════════════

class NVIDIANIMProvider(LLMProvider):
    """
    Production-quality NVIDIA NIM provider for ORBIT.

    Uses the OpenAI-compatible NIM REST API at integrate.api.nvidia.com.
    Requires ``openai`` package (soft dependency — ORBIT starts without it).

    Retry policy
    ------------
    Transient errors (RATE_LIMITED, TIMEOUT, NETWORK_ERROR,
    PROVIDER_INTERNAL_ERROR) are retried up to ``max_retries`` times with
    exponential backoff + jitter.  Non-retryable errors raise immediately.

    The sleep mechanism is injectable via ``_sleep_fn`` for deterministic
    unit testing without real delays.

    Thread safety
    -------------
    The health cache and metrics are updated from the calling thread.
    ORBIT's current architecture does not share provider instances across
    threads, so no additional locking is applied.  If concurrent access
    is introduced, wrap ``_health`` and ``_metrics`` updates in a lock.
    """

    _PROVIDER_NAME = _PROVIDER_NAME

    def __init__(
        self,
        model:       str            = _DEFAULT_MODEL,
        verbose:     bool           = False,
        timeout:     int            = _DEFAULT_TIMEOUT,
        max_retries: int            = _DEFAULT_RETRIES,
        base_url:    str            = _NVIDIA_BASE_URL,
        _sleep_fn:   Optional[Callable[[float], None]] = None,
    ) -> None:
        """
        Initialise the NVIDIA NIM provider.

        Parameters
        ----------
        model        : Model ID override.  NVIDIA_MODEL env var takes priority.
        verbose      : Enable debug logging.
        timeout      : HTTP request timeout in seconds.
        max_retries  : Maximum retry attempts for transient failures.
        base_url     : NIM API base URL (override for self-hosted NIM).
        _sleep_fn    : Injectable sleep function for testing (default: time.sleep).
        """
        # NVIDIA_MODEL env var takes priority over constructor argument
        self._model      = os.environ.get(_MODEL_ENV, model) or _DEFAULT_MODEL
        self._verbose    = verbose
        self._timeout    = max(1, timeout)
        self._max_retries = max(0, max_retries)
        self._base_url   = base_url or _NVIDIA_BASE_URL
        self._sleep_fn   = _sleep_fn or time.sleep

        self._client: Optional[Any] = None
        self._reason  = ""
        self._health  = _HealthCache()
        self._metrics = _ProviderMetrics()

        # Read API key — NEVER store in an attribute that appears in repr/str
        api_key = os.environ.get(_API_KEY_ENV, "")
        self._api_key_configured = bool(api_key)

        # Check SDK availability first
        try:
            import openai as _openai  # noqa: F401 — availability probe only
        except ImportError:
            self._reason = (
                "openai package not installed. "
                "Run: pip install openai"
            )
            self._health.update(ProviderHealthState.UNAVAILABLE,
                                ProviderErrorCategory.SDK_UNAVAILABLE)
            _log.warning("NVIDIANIMProvider: %s", self._reason)
            return

        if not api_key:
            self._reason = (
                f"{_API_KEY_ENV} not set. "
                "Get a free key at https://build.nvidia.com"
            )
            self._health.update(ProviderHealthState.UNAVAILABLE,
                                ProviderErrorCategory.AUTHENTICATION_ERROR)
            return

        # Initialise OpenAI-compatible client pointing at NIM
        try:
            import openai
            self._client = openai.OpenAI(
                base_url=self._base_url,
                api_key=api_key,
                timeout=float(self._timeout),
            )
            self._health.update(ProviderHealthState.CONFIGURED)
            if self._verbose:
                _log.debug(
                    "NVIDIANIMProvider ready: model=%s base_url=%s",
                    self._model, self._base_url,
                )
        except Exception as exc:
            # Never include the raw API key in the error message
            self._reason = f"NVIDIA client init failed: {type(exc).__name__}"
            self._health.update(ProviderHealthState.UNAVAILABLE,
                                ProviderErrorCategory.UNKNOWN_ERROR)
            _log.warning("NVIDIANIMProvider init error: %s", self._reason)

    # ── Identity ──────────────────────────────────────────────────────────────

    @property
    def provider_name(self) -> str:
        return self._PROVIDER_NAME

    @property
    def model_name(self) -> str:
        return self._model

    # Alias used by some callers
    @property
    def model(self) -> str:
        return self._model

    # ── Availability ──────────────────────────────────────────────────────────

    def is_available(self) -> bool:
        """
        True when the provider is initialised and not in a terminal failure state.

        Does NOT perform network probes — uses cached health state.

        Returns True for: READY, DEGRADED, CONFIGURED
        Returns False for: UNAVAILABLE, RATE_LIMITED, QUOTA_EXHAUSTED
        """
        if getattr(self, '_client', None) is None:
            return False
        health = getattr(self, '_health', None)
        if health is None:
            return False
        state = health.state
        return state in (
            ProviderHealthState.READY,
            ProviderHealthState.DEGRADED,
            ProviderHealthState.CONFIGURED,
        )

    @property
    def unavailable_reason(self) -> str:
        """Human-readable reason why the provider is unavailable."""
        if self.is_available():
            return ""
        health = getattr(self, '_health', None)
        if health is not None:
            state = health.state
            if state == ProviderHealthState.RATE_LIMITED:
                remaining = max(0.0, health.rate_limit_until - time.monotonic())
                return f"Rate limited — retry in {remaining:.0f}s"
            if state == ProviderHealthState.QUOTA_EXHAUSTED:
                return "API quota exhausted — check your NVIDIA account"
        return getattr(self, '_reason', '') or "NVIDIA NIM provider is unavailable"

    # ── Adapter-specific methods ───────────────────────────────────────────────

    def set_model(self, model_id: str) -> None:
        """
        Switch the active NIM model (runtime only — not persisted to config).

        Parameters
        ----------
        model_id : Verified NVIDIA NIM model ID, e.g. 'deepseek-ai/deepseek-r1'.
        """
        if not model_id or not model_id.strip():
            raise ValueError("model_id must be a non-empty string")
        self._model = model_id.strip()
        _log.info("NVIDIANIMProvider: model switched to %r", self._model)

    def get_health_state(self) -> ProviderHealthState:
        """Return the current cached health state."""
        return self._health.state

    def get_status(self) -> Dict[str, Any]:
        """
        Structured diagnostic status — NEVER exposes the API key.

        Returns
        -------
        dict with keys:
            provider, model, health_state, is_available,
            api_key_configured, base_url, timeout_s, max_retries,
            last_error_category, health_cache_age_s,
            unavailable_reason, metrics
        """
        return {
            "provider":            self._PROVIDER_NAME,
            "model":               self._model,
            "health_state":        self._health.state.name,
            "is_available":        self.is_available(),
            # Never expose the key value — boolean only
            "api_key_configured":  self._api_key_configured,
            "base_url":            self._base_url,
            "timeout_s":           self._timeout,
            "max_retries":         self._max_retries,
            "last_error_category": (
                self._health.last_error_cat.name
                if self._health.last_error_cat else None
            ),
            "health_cache_age_s":  round(self._health.age_seconds(), 1),
            "unavailable_reason":  self.unavailable_reason,
            "metrics":             self._metrics.to_dict(),
        }

    # ── Core interface ────────────────────────────────────────────────────────

    def ask(self, prompt: str) -> str:
        """Single-turn prompt via NVIDIA NIM (delegates to chat)."""
        return self.chat([{"role": "user", "content": prompt}])

    def chat(self, messages: List[Dict[str, str]]) -> str:
        """
        Multi-turn conversation via NVIDIA NIM chat/completions.

        Retries transient failures up to ``max_retries`` times with
        exponential backoff + jitter.

        Parameters
        ----------
        messages : OpenAI-format list of {"role": ..., "content": ...} dicts.

        Returns
        -------
        str : Assistant response text.

        Raises
        ------
        NVIDIAProviderError : On all API/network/parsing failures after retries.
        """
        if not self.is_available():
            raise NVIDIAProviderError(
                f"NVIDIANIMProvider unavailable: {self.unavailable_reason}",
                category=ProviderErrorCategory.UNKNOWN_ERROR,
            )

        last_exc: Optional[NVIDIAProviderError] = None
        retries_used = 0
        t_start = time.monotonic()

        for attempt in range(self._max_retries + 1):
            if attempt > 0:
                delay = self._backoff_delay(attempt)
                self._sleep_fn(delay)
                retries_used += 1

            try:
                result = self._do_chat(messages)
                latency = time.monotonic() - t_start
                self._metrics.record(self._model, True, latency, retries_used)
                # Successful request — promote state to READY
                self._health.update(ProviderHealthState.READY)
                return result

            except NVIDIAProviderError as exc:
                last_exc = exc
                if not exc.retryable or attempt >= self._max_retries:
                    # Update metrics and health before raising
                    latency = time.monotonic() - t_start
                    self._metrics.record(
                        self._model, False, latency, retries_used, exc.category
                    )
                    self._update_health_on_failure(exc)
                    raise
                # Retryable — log and continue
                _log.warning(
                    "NVIDIANIMProvider: %s (attempt %d/%d, will retry)",
                    exc.category.name, attempt + 1, self._max_retries + 1,
                )

        # Should not reach here but satisfy type checker
        latency = time.monotonic() - t_start
        if last_exc:
            self._metrics.record(
                self._model, False, latency, retries_used,
                last_exc.category,
            )
            self._update_health_on_failure(last_exc)
            raise last_exc
        raise NVIDIAProviderError(
            "Unexpected retry loop exit",
            category=ProviderErrorCategory.UNKNOWN_ERROR,
        )

    def summarize(self, text: str) -> str:
        """Summarise text using a targeted NIM prompt (max 4000 chars of input)."""
        return self.ask(
            "Summarize the following text concisely in 2-3 sentences. "
            f"Return ONLY the summary:\n\n{text[:4000]}"
        )

    # ── Private helpers ───────────────────────────────────────────────────────

    def _do_chat(self, messages: List[Dict[str, str]]) -> str:
        """
        Execute one chat completion request.

        Translates HTTP / SDK errors into typed NVIDIAProviderError.
        Authorization headers and key values are NEVER included in error messages.
        """
        try:
            response = self._client.chat.completions.create(  # type: ignore[union-attr]
                model=self._model,
                messages=messages,
                max_tokens=1024,
                timeout=float(self._timeout),
            )
        except Exception as exc:
            raise self._classify_exception(exc) from exc

        # Validate response structure
        try:
            choices = response.choices
            if not choices:
                raise NVIDIAProviderError(
                    "NVIDIA NIM returned no choices in response",
                    category=ProviderErrorCategory.MALFORMED_RESPONSE,
                )
            content = choices[0].message.content
            if not content:
                raise NVIDIAProviderError(
                    "NVIDIA NIM returned empty content",
                    category=ProviderErrorCategory.MALFORMED_RESPONSE,
                )
            return content.strip()
        except NVIDIAProviderError:
            raise
        except Exception as exc:
            raise NVIDIAProviderError(
                f"NVIDIA NIM response parsing failed: {type(exc).__name__}",
                category=ProviderErrorCategory.MALFORMED_RESPONSE,
            ) from exc

    def _classify_exception(self, exc: Exception) -> NVIDIAProviderError:
        """
        Translate an openai SDK / network exception into a typed NVIDIAProviderError.

        Authorization headers and API key values are sanitized from messages
        before they are included in the raised exception.
        """
        exc_type = type(exc).__name__
        # Sanitize: never include the raw exception str if it may contain secrets
        safe_msg = self._sanitize_message(str(exc))

        # Try to extract HTTP status from openai SDK exception attributes
        http_status: Optional[int] = getattr(exc, "status_code", None)
        if http_status is None:
            http_status = getattr(exc, "code", None)

        # --- openai SDK typed exceptions (openai >= 1.0) ---
        # These module-level checks avoid hard ImportError when SDK is absent
        try:
            import openai as _oai
            if isinstance(exc, _oai.AuthenticationError):
                return NVIDIAProviderError(
                    "NVIDIA API authentication failed — check NVIDIA_API_KEY",
                    category=ProviderErrorCategory.AUTHENTICATION_ERROR,
                    http_status=http_status or 401,
                )
            if isinstance(exc, _oai.PermissionDeniedError):
                return NVIDIAProviderError(
                    "NVIDIA API access denied — account may lack required permissions",
                    category=ProviderErrorCategory.AUTHENTICATION_ERROR,
                    http_status=http_status or 403,
                )
            if isinstance(exc, _oai.NotFoundError):
                return NVIDIAProviderError(
                    f"NVIDIA NIM model not found: {self._model!r}",
                    category=ProviderErrorCategory.MODEL_UNAVAILABLE,
                    http_status=http_status or 404,
                )
            if isinstance(exc, _oai.RateLimitError):
                # Record rate-limit recovery time (Retry-After header if available)
                retry_after = self._extract_retry_after(exc)
                self._health.rate_limit_until = time.monotonic() + retry_after
                return NVIDIAProviderError(
                    f"NVIDIA NIM rate limited — retry in {retry_after:.0f}s",
                    category=ProviderErrorCategory.RATE_LIMITED,
                    http_status=http_status or 429,
                )
            if isinstance(exc, _oai.BadRequestError):
                return NVIDIAProviderError(
                    f"NVIDIA NIM invalid request: {safe_msg}",
                    category=ProviderErrorCategory.INVALID_REQUEST,
                    http_status=http_status or 400,
                )
            if isinstance(exc, _oai.InternalServerError):
                return NVIDIAProviderError(
                    f"NVIDIA NIM server error ({http_status or 500}): transient",
                    category=ProviderErrorCategory.PROVIDER_INTERNAL_ERROR,
                    http_status=http_status or 500,
                )
            if isinstance(exc, _oai.APITimeoutError):
                return NVIDIAProviderError(
                    f"NVIDIA NIM request timed out after {self._timeout}s",
                    category=ProviderErrorCategory.TIMEOUT,
                )
            if isinstance(exc, _oai.APIConnectionError):
                return NVIDIAProviderError(
                    "NVIDIA NIM network error — check internet connectivity",
                    category=ProviderErrorCategory.NETWORK_ERROR,
                )
            if isinstance(exc, _oai.APIStatusError):
                # Catch remaining HTTP status errors by status code
                status = http_status or getattr(exc, "status_code", 0)
                if status in (502, 503, 504):
                    return NVIDIAProviderError(
                        f"NVIDIA NIM gateway error ({status}): transient",
                        category=ProviderErrorCategory.PROVIDER_INTERNAL_ERROR,
                        http_status=status,
                    )
                if status in (401, 403):
                    return NVIDIAProviderError(
                        "NVIDIA API authentication/authorization error",
                        category=ProviderErrorCategory.AUTHENTICATION_ERROR,
                        http_status=status,
                    )
                return NVIDIAProviderError(
                    f"NVIDIA NIM API error ({status}): {safe_msg}",
                    category=ProviderErrorCategory.UNKNOWN_ERROR,
                    http_status=status,
                )
        except ImportError:
            pass  # SDK not available — fall through to generic handling

        # Network / timeout errors from stdlib
        import socket
        if isinstance(exc, (TimeoutError, socket.timeout)):
            return NVIDIAProviderError(
                f"NVIDIA NIM request timed out after {self._timeout}s",
                category=ProviderErrorCategory.TIMEOUT,
            )
        if isinstance(exc, (ConnectionError, OSError, socket.error)):
            return NVIDIAProviderError(
                "NVIDIA NIM network error — check internet connectivity",
                category=ProviderErrorCategory.NETWORK_ERROR,
            )

        # Generic fallback
        return NVIDIAProviderError(
            f"NVIDIA NIM unexpected error: {exc_type}",
            category=ProviderErrorCategory.UNKNOWN_ERROR,
        )

    @staticmethod
    def _extract_retry_after(exc: Exception, default: float = 10.0) -> float:
        """
        Extract Retry-After seconds from a rate-limit exception.

        Tries the openai SDK ``response.headers`` attribute.
        Falls back to ``default`` if not available.
        """
        try:
            headers = getattr(exc, "response", None) and exc.response.headers  # type: ignore
            if headers:
                val = headers.get("retry-after") or headers.get("Retry-After")
                if val:
                    return float(val)
        except Exception:
            pass
        return default

    def _backoff_delay(self, attempt: int) -> float:
        """
        Compute exponential backoff delay for retry attempt ``attempt`` (1-indexed).

        Formula: min(base * 2^(attempt-1), max) + uniform jitter
        """
        base_delay = min(
            _BACKOFF_BASE * (2 ** (attempt - 1)),
            _BACKOFF_MAX,
        )
        jitter = base_delay * _BACKOFF_JITTER * random.random()
        return base_delay + jitter

    def _update_health_on_failure(self, exc: NVIDIAProviderError) -> None:
        """Update health state after a terminal (non-retried) failure."""
        cat = exc.category
        if cat == ProviderErrorCategory.RATE_LIMITED:
            self._health.update(ProviderHealthState.RATE_LIMITED, cat)
        elif cat == ProviderErrorCategory.QUOTA_EXHAUSTED:
            self._health.update(ProviderHealthState.QUOTA_EXHAUSTED, cat)
        elif cat in (
            ProviderErrorCategory.AUTHENTICATION_ERROR,
            ProviderErrorCategory.SDK_UNAVAILABLE,
        ):
            self._health.update(ProviderHealthState.UNAVAILABLE, cat)
        else:
            self._health.update(ProviderHealthState.DEGRADED, cat)

    @staticmethod
    def _sanitize_message(message: str) -> str:
        """
        Remove potential secret values from exception message strings.

        Redacts strings that look like nvapi-... keys and Authorization headers.
        """
        import re
        # Redact nvapi-... tokens
        message = re.sub(r"nvapi-[A-Za-z0-9_\-]{10,}", "nvapi-[REDACTED]", message)
        # Redact Authorization header values
        message = re.sub(
            r"(Authorization:\s*Bearer\s+)\S+",
            r"\1[REDACTED]",
            message,
            flags=re.IGNORECASE,
        )
        return message

    def __repr__(self) -> str:
        status = self._health.state.name
        return (
            f"<NVIDIANIMProvider model={self._model!r} "
            f"state={status} available={self.is_available()}>"
        )


# ── Backward-compatible alias ─────────────────────────────────────────────────
# Existing code that imports NVIDIAProvider (from the Phase 8A stub) continues
# to work without modification.
NVIDIAProvider = NVIDIANIMProvider
