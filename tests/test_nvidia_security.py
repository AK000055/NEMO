"""
ORBIT — tests/test_nvidia_security.py
========================================
Security audit for NVIDIANIMProvider — ensures no API key leakage.

Groups:
    A  get_status() never exposes key value
    B  unavailable_reason never exposes key value
    C  __repr__ never exposes key value
    D  Exception messages sanitized — no key in raised errors
    E  NVIDIAProviderError messages sanitized
    F  Logs never contain raw key (mocked logging check)
    G  ModelDescriptor metadata cannot contain keys

Security invariant
------------------
The NVIDIA API key (nvapi-...) must NEVER appear in:
- get_status() return value (as any string)
- unavailable_reason property
- __repr__()
- Any raised LLMProviderError / NVIDIAProviderError message
- Any log.warning / log.debug call triggered by NVIDIANIMProvider
- ModelDescriptor.metadata

Run: python -m pytest tests/test_nvidia_security.py -v
"""
import os
import logging
import pytest
from unittest.mock import MagicMock, patch

from core.providers.nvidia import NVIDIANIMProvider, NVIDIAProviderError, ProviderHealthState
from core.providers.base import LLMProviderError, ProviderErrorCategory

# The fake key used throughout all security tests
FAKE_KEY = "nvapi-security-test-fake-key-1234567890abcdef"


# ── Helpers ───────────────────────────────────────────────────────────────────

def _provider_with_key(**kwargs) -> NVIDIANIMProvider:
    env_patch = {"NVIDIA_API_KEY": FAKE_KEY}
    with patch.dict(os.environ, env_patch):
        with patch("openai.OpenAI") as mock_openai:
            mock_openai.return_value = MagicMock()
            return NVIDIANIMProvider(max_retries=0, **kwargs)


def _assert_no_key_in(value, context: str):
    """Recursively verify FAKE_KEY does not appear in any string within value."""
    if isinstance(value, str):
        assert FAKE_KEY not in value, f"API key leaked in {context}: {value!r}"
    elif isinstance(value, dict):
        for k, v in value.items():
            _assert_no_key_in(v, f"{context}[{k!r}]")
    elif isinstance(value, (list, tuple, set, frozenset)):
        for i, v in enumerate(value):
            _assert_no_key_in(v, f"{context}[{i}]")


# ═══════════════════════════════════════════════════════════════════════════════
# Group A — get_status() never exposes key value
# ═══════════════════════════════════════════════════════════════════════════════

class TestStatusNoKeyLeak:
    def test_get_status_no_key_in_any_value(self):
        p = _provider_with_key()
        status = p.get_status()
        _assert_no_key_in(status, "get_status()")

    def test_get_status_api_key_configured_is_bool(self):
        p = _provider_with_key()
        status = p.get_status()
        val = status["api_key_configured"]
        assert isinstance(val, bool)
        assert val is True  # Key is set

    def test_get_status_no_password_field(self):
        p = _provider_with_key()
        status = p.get_status()
        banned = {"api_key", "key", "password", "secret", "token", "auth", "credential"}
        for k in status.keys():
            assert k.lower() not in banned or k == "api_key_configured", (
                f"Suspicious field name: {k!r}"
            )

    def test_get_status_no_nvapi_anywhere(self):
        p = _provider_with_key()
        status_str = str(p.get_status())
        # The fake key string must not appear in the string representation
        assert FAKE_KEY not in status_str

    def test_get_status_metrics_no_key(self):
        p = _provider_with_key()
        metrics = p.get_status()["metrics"]
        _assert_no_key_in(metrics, "metrics")


# ═══════════════════════════════════════════════════════════════════════════════
# Group B — unavailable_reason never exposes key value
# ═══════════════════════════════════════════════════════════════════════════════

class TestUnavailableReasonNoKey:
    def test_unavailable_reason_no_key_when_available(self):
        p = _provider_with_key()
        reason = p.unavailable_reason
        assert FAKE_KEY not in reason

    def test_unavailable_reason_no_key_when_rate_limited(self):
        p = _provider_with_key()
        p._health.state = ProviderHealthState.RATE_LIMITED
        p._health.rate_limit_until = __import__("time").monotonic() + 10
        reason = p.unavailable_reason
        assert FAKE_KEY not in reason

    def test_unavailable_reason_no_key_when_quota_exhausted(self):
        p = _provider_with_key()
        p._health.state = ProviderHealthState.QUOTA_EXHAUSTED
        reason = p.unavailable_reason
        assert FAKE_KEY not in reason


# ═══════════════════════════════════════════════════════════════════════════════
# Group C — __repr__ never exposes key value
# ═══════════════════════════════════════════════════════════════════════════════

class TestReprNoKey:
    def test_repr_no_key(self):
        p = _provider_with_key()
        r = repr(p)
        assert FAKE_KEY not in r

    def test_repr_contains_no_nvapi_prefix(self):
        p = _provider_with_key()
        r = repr(p)
        # nvapi- is a dead giveaway of a leaked key
        assert "nvapi-" not in r

    def test_str_no_key(self):
        p = _provider_with_key()
        s = str(p)
        assert FAKE_KEY not in s


# ═══════════════════════════════════════════════════════════════════════════════
# Group D — Exception messages sanitized
# ═══════════════════════════════════════════════════════════════════════════════

class TestExceptionMessagesSanitized:
    def test_ask_exception_no_key_in_message(self):
        p = _provider_with_key()
        p._client.chat.completions.create.side_effect = Exception(
            f"Connection failed for key={FAKE_KEY}"
        )
        try:
            p.ask("test")
        except (NVIDIAProviderError, LLMProviderError) as exc:
            assert FAKE_KEY not in str(exc), f"Key leaked in exception: {exc}"

    def test_client_init_failure_no_key_in_reason(self):
        """If client init fails, _reason must not contain the key value."""
        env_patch = {"NVIDIA_API_KEY": FAKE_KEY}
        with patch.dict(os.environ, env_patch):
            with patch("openai.OpenAI", side_effect=Exception(f"init error with {FAKE_KEY}")):
                p = NVIDIANIMProvider()
        assert FAKE_KEY not in p._reason, f"Key leaked in _reason: {p._reason}"
        assert FAKE_KEY not in p.unavailable_reason

    def test_nvidia_provider_error_message_sanitizable(self):
        """NVIDIAProviderError messages can carry sanitized content."""
        exc = NVIDIAProviderError(
            "API error: Authorization redacted",
            category=ProviderErrorCategory.AUTHENTICATION_ERROR,
        )
        assert FAKE_KEY not in str(exc)


# ═══════════════════════════════════════════════════════════════════════════════
# Group E — Sanitize message function
# ═══════════════════════════════════════════════════════════════════════════════

class TestSanitizeFunction:
    def test_sanitize_removes_nvapi_token(self):
        msg = f"Error: key={FAKE_KEY}"
        result = NVIDIANIMProvider._sanitize_message(msg)
        assert FAKE_KEY not in result

    def test_sanitize_handles_auth_header(self):
        msg = f"Authorization: Bearer {FAKE_KEY}"
        result = NVIDIANIMProvider._sanitize_message(msg)
        assert FAKE_KEY not in result
        assert "REDACTED" in result

    def test_sanitize_safe_message_unchanged(self):
        msg = "model=meta/llama-3.1-70b-instruct timeout=30"
        result = NVIDIANIMProvider._sanitize_message(msg)
        assert result == msg

    def test_sanitize_returns_string(self):
        result = NVIDIANIMProvider._sanitize_message("")
        assert isinstance(result, str)


# ═══════════════════════════════════════════════════════════════════════════════
# Group F — Logging never contains raw key
# ═══════════════════════════════════════════════════════════════════════════════

class TestLoggingNoKey:
    def test_warning_log_no_key_on_init_failure(self):
        """Log messages emitted during init must not contain the API key."""
        log_messages = []

        class CapturingHandler(logging.Handler):
            def emit(self, record):
                log_messages.append(record.getMessage())

        logger = logging.getLogger("orbit.provider.nvidia")
        handler = CapturingHandler()
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)

        try:
            env_patch = {"NVIDIA_API_KEY": FAKE_KEY}
            with patch.dict(os.environ, env_patch):
                with patch("openai.OpenAI", side_effect=Exception("init_fail")):
                    NVIDIANIMProvider()
        finally:
            logger.removeHandler(handler)

        for msg in log_messages:
            assert FAKE_KEY not in msg, f"Key leaked in log: {msg!r}"


# ═══════════════════════════════════════════════════════════════════════════════
# Group G — ModelDescriptor metadata security
# ═══════════════════════════════════════════════════════════════════════════════

class TestModelDescriptorSecurity:
    def test_builtin_models_no_api_keys_in_metadata(self):
        from core.models.builtin_models import _NVIDIA_MODELS, _GEMINI_MODELS, _OLLAMA_MODELS
        all_models = _NVIDIA_MODELS + _GEMINI_MODELS + _OLLAMA_MODELS
        sensitive_keys = {
            "api_key", "apikey", "key", "secret", "password",
            "token", "auth", "credential", "nvapi",
        }
        for descriptor in all_models:
            for k in descriptor.metadata:
                assert k.lower() not in sensitive_keys, (
                    f"Suspicious metadata key {k!r} in {descriptor.model_id}"
                )
            for v in descriptor.metadata.values():
                if isinstance(v, str):
                    assert "nvapi-" not in v, (
                        f"Possible key value in metadata of {descriptor.model_id}"
                    )

    def test_model_registry_list_no_api_keys(self):
        from core.models import ModelRegistry
        from core.models.builtin_models import register_builtin_models
        r = ModelRegistry()
        register_builtin_models(r)
        for d in r.list_models():
            for v in d.metadata.values():
                if isinstance(v, str):
                    assert "nvapi-" not in v
