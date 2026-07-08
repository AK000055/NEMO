"""
ORBIT — tests/test_nvidia_error_handling.py
=============================================
Error taxonomy and classification tests for NVIDIANIMProvider.

Groups:
    A  ProviderErrorCategory enum — all expected categories exist
    B  NVIDIAProviderError — subclass, category, http_status, retryable
    C  LLMProviderError backward compatibility — catchable as base
    D  Error classification from openai SDK exceptions
    E  Retryable vs non-retryable categories
    F  Sanitize message — no key leakage

Run: python -m pytest tests/test_nvidia_error_handling.py -v
"""
import os
import pytest
from unittest.mock import MagicMock, patch

from core.providers.base import LLMProvider, LLMProviderError, ProviderErrorCategory
from core.providers.nvidia import NVIDIANIMProvider, NVIDIAProviderError, ProviderHealthState


# ── Helpers ───────────────────────────────────────────────────────────────────

def _provider_with_fake_key(model="test/model", **kwargs) -> NVIDIANIMProvider:
    env_patch = {"NVIDIA_API_KEY": "nvapi-test-fake-key-sanitize-test"}
    with patch.dict(os.environ, env_patch):
        with patch("openai.OpenAI") as mock_openai:
            mock_openai.return_value = MagicMock()
            return NVIDIANIMProvider(model=model, max_retries=0, **kwargs)


# ═══════════════════════════════════════════════════════════════════════════════
# Group A — ProviderErrorCategory enum
# ═══════════════════════════════════════════════════════════════════════════════

class TestProviderErrorCategory:
    _EXPECTED = [
        "AUTHENTICATION_ERROR", "RATE_LIMITED", "QUOTA_EXHAUSTED",
        "MODEL_UNAVAILABLE", "TIMEOUT", "NETWORK_ERROR",
        "INVALID_REQUEST", "MALFORMED_RESPONSE", "PROVIDER_INTERNAL_ERROR",
        "SDK_UNAVAILABLE", "UNKNOWN_ERROR",
    ]

    @pytest.mark.parametrize("name", _EXPECTED)
    def test_category_exists(self, name):
        assert hasattr(ProviderErrorCategory, name)

    def test_all_values_unique(self):
        vals = [c.value for c in ProviderErrorCategory]
        assert len(vals) == len(set(vals))

    def test_minimum_count(self):
        assert len(ProviderErrorCategory) >= 11

    def test_members_are_enum(self):
        assert isinstance(ProviderErrorCategory.RATE_LIMITED, ProviderErrorCategory)


# ═══════════════════════════════════════════════════════════════════════════════
# Group B — NVIDIAProviderError
# ═══════════════════════════════════════════════════════════════════════════════

class TestNVIDIAProviderError:
    def test_is_llm_provider_error_subclass(self):
        assert issubclass(NVIDIAProviderError, LLMProviderError)

    def test_is_exception_subclass(self):
        assert issubclass(NVIDIAProviderError, Exception)

    def test_default_category_unknown(self):
        exc = NVIDIAProviderError("test")
        assert exc.category == ProviderErrorCategory.UNKNOWN_ERROR

    def test_custom_category(self):
        exc = NVIDIAProviderError(
            "rate limit",
            category=ProviderErrorCategory.RATE_LIMITED,
        )
        assert exc.category == ProviderErrorCategory.RATE_LIMITED

    def test_http_status_stored(self):
        exc = NVIDIAProviderError(
            "auth error",
            category=ProviderErrorCategory.AUTHENTICATION_ERROR,
            http_status=401,
        )
        assert exc.http_status == 401

    def test_http_status_default_none(self):
        exc = NVIDIAProviderError("test")
        assert exc.http_status is None

    def test_retryable_true_for_rate_limited(self):
        exc = NVIDIAProviderError(
            "429", category=ProviderErrorCategory.RATE_LIMITED
        )
        assert exc.retryable is True

    def test_retryable_false_for_auth(self):
        exc = NVIDIAProviderError(
            "401", category=ProviderErrorCategory.AUTHENTICATION_ERROR
        )
        assert exc.retryable is False

    def test_message_accessible(self):
        exc = NVIDIAProviderError("my message")
        assert str(exc) == "my message"

    def test_can_raise_and_catch_as_base(self):
        with pytest.raises(LLMProviderError):
            raise NVIDIAProviderError("test", category=ProviderErrorCategory.TIMEOUT)


# ═══════════════════════════════════════════════════════════════════════════════
# Group C — LLMProviderError backward compatibility
# ═══════════════════════════════════════════════════════════════════════════════

class TestLLMProviderErrorBackwardCompat:
    def test_existing_code_catch_works(self):
        """Existing code catching LLMProviderError continues to work."""
        caught = False
        try:
            raise NVIDIAProviderError("test error")
        except LLMProviderError:
            caught = True
        assert caught

    def test_existing_code_no_category_inspection(self):
        """Code that never uses .category is unaffected."""
        try:
            raise LLMProviderError("legacy error")
        except LLMProviderError as exc:
            msg = str(exc)
            assert msg == "legacy error"

    def test_llm_provider_error_default_category(self):
        exc = LLMProviderError("test")
        assert exc.category == ProviderErrorCategory.UNKNOWN_ERROR

    def test_llm_provider_error_retryable_attr_exists(self):
        exc = LLMProviderError("test")
        assert isinstance(exc.retryable, bool)


# ═══════════════════════════════════════════════════════════════════════════════
# Group D — Error classification from openai SDK exceptions
# ═══════════════════════════════════════════════════════════════════════════════

class TestErrorClassification:
    """Test that _classify_exception maps SDK errors to correct categories."""

    def _classify(self, exc: Exception) -> NVIDIAProviderError:
        p = _provider_with_fake_key()
        return p._classify_exception(exc)

    def test_authentication_error_classification(self):
        try:
            import openai
            mock_exc = openai.AuthenticationError(
                message="Invalid API key",
                response=MagicMock(status_code=401, headers={}),
                body={},
            )
        except Exception:
            pytest.skip("openai SDK not available or AuthenticationError signature changed")
        result = self._classify(mock_exc)
        assert result.category == ProviderErrorCategory.AUTHENTICATION_ERROR
        assert result.retryable is False

    def test_rate_limit_error_classification(self):
        try:
            import openai
            mock_exc = openai.RateLimitError(
                message="Too many requests",
                response=MagicMock(status_code=429, headers={}),
                body={},
            )
        except Exception:
            pytest.skip("openai SDK not available or RateLimitError signature changed")
        result = self._classify(mock_exc)
        assert result.category == ProviderErrorCategory.RATE_LIMITED
        assert result.retryable is True

    def test_not_found_error_classification(self):
        try:
            import openai
            mock_exc = openai.NotFoundError(
                message="Model not found",
                response=MagicMock(status_code=404, headers={}),
                body={},
            )
        except Exception:
            pytest.skip("openai SDK not available")
        result = self._classify(mock_exc)
        assert result.category == ProviderErrorCategory.MODEL_UNAVAILABLE
        assert result.retryable is False

    def test_timeout_classification(self):
        try:
            import openai
            mock_exc = openai.APITimeoutError(request=MagicMock())
        except Exception:
            pytest.skip("openai SDK not available")
        result = self._classify(mock_exc)
        assert result.category == ProviderErrorCategory.TIMEOUT
        assert result.retryable is True

    def test_connection_error_classification(self):
        try:
            import openai
            mock_exc = openai.APIConnectionError(request=MagicMock())
        except Exception:
            pytest.skip("openai SDK not available")
        result = self._classify(mock_exc)
        assert result.category == ProviderErrorCategory.NETWORK_ERROR
        assert result.retryable is True

    def test_internal_server_error_classification(self):
        try:
            import openai
            mock_exc = openai.InternalServerError(
                message="Internal server error",
                response=MagicMock(status_code=500, headers={}),
                body={},
            )
        except Exception:
            pytest.skip("openai SDK not available")
        result = self._classify(mock_exc)
        assert result.category == ProviderErrorCategory.PROVIDER_INTERNAL_ERROR
        assert result.retryable is True

    def test_generic_exception_fallback(self):
        exc = RuntimeError("unexpected failure")
        result = self._classify(exc)
        assert isinstance(result, NVIDIAProviderError)
        assert result.category == ProviderErrorCategory.UNKNOWN_ERROR

    def test_timeout_error_stdlib(self):
        exc = TimeoutError("connection timed out")
        result = self._classify(exc)
        assert result.category in (
            ProviderErrorCategory.TIMEOUT, ProviderErrorCategory.NETWORK_ERROR,
            ProviderErrorCategory.UNKNOWN_ERROR,
        )

    def test_connection_error_stdlib(self):
        exc = ConnectionError("connection refused")
        result = self._classify(exc)
        assert result.category in (
            ProviderErrorCategory.NETWORK_ERROR, ProviderErrorCategory.UNKNOWN_ERROR,
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Group E — Retryable categories
# ═══════════════════════════════════════════════════════════════════════════════

class TestRetryableCategories:
    _RETRYABLE = [
        ProviderErrorCategory.RATE_LIMITED,
        ProviderErrorCategory.TIMEOUT,
        ProviderErrorCategory.NETWORK_ERROR,
        ProviderErrorCategory.PROVIDER_INTERNAL_ERROR,
    ]
    _NON_RETRYABLE = [
        ProviderErrorCategory.AUTHENTICATION_ERROR,
        ProviderErrorCategory.QUOTA_EXHAUSTED,
        ProviderErrorCategory.MODEL_UNAVAILABLE,
        ProviderErrorCategory.INVALID_REQUEST,
        ProviderErrorCategory.MALFORMED_RESPONSE,
        ProviderErrorCategory.SDK_UNAVAILABLE,
        ProviderErrorCategory.UNKNOWN_ERROR,
    ]

    @pytest.mark.parametrize("cat", _RETRYABLE)
    def test_retryable_categories(self, cat):
        exc = NVIDIAProviderError("test", category=cat)
        assert exc.retryable is True, f"{cat.name} should be retryable"

    @pytest.mark.parametrize("cat", _NON_RETRYABLE)
    def test_non_retryable_categories(self, cat):
        exc = NVIDIAProviderError("test", category=cat)
        assert exc.retryable is False, f"{cat.name} should not be retryable"


# ═══════════════════════════════════════════════════════════════════════════════
# Group F — Message sanitization
# ═══════════════════════════════════════════════════════════════════════════════

class TestSanitizeMessage:
    def _sanitize(self, msg: str) -> str:
        return NVIDIANIMProvider._sanitize_message(msg)

    def test_redacts_nvapi_token(self):
        msg = "Error: Authorization: Bearer nvapi-abc123defghij"
        result = self._sanitize(msg)
        assert "nvapi-abc123defghij" not in result
        assert "REDACTED" in result

    def test_redacts_authorization_header(self):
        msg = "Authorization: Bearer nvapi-secretkeyvalue1234"
        result = self._sanitize(msg)
        assert "nvapi-secretkeyvalue1234" not in result

    def test_safe_message_unchanged(self):
        msg = "Model not found: meta/llama-3.1-70b-instruct"
        result = self._sanitize(msg)
        assert result == msg

    def test_empty_message_unchanged(self):
        assert self._sanitize("") == ""

    def test_multiple_keys_all_redacted(self):
        msg = "key1=nvapi-aaa111bbbccc key2=nvapi-xxx999yyyzzz"
        result = self._sanitize(msg)
        assert "nvapi-aaa111bbbccc" not in result
        assert "nvapi-xxx999yyyzzz" not in result
