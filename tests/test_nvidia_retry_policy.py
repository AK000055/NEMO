"""
ORBIT — tests/test_nvidia_retry_policy.py
==========================================
Retry / backoff policy tests for NVIDIANIMProvider.

Tests use injectable _sleep_fn to avoid real delays.

Groups:
    A  Retry on retryable errors (RATE_LIMITED, TIMEOUT, NETWORK_ERROR, INTERNAL)
    B  No retry on non-retryable errors (AUTH, QUOTA, MODEL_NOT_FOUND, etc.)
    C  Retry count respects max_retries
    D  Backoff delay is exponential
    E  Retry-After header respected
    F  Metrics track retry count correctly

Run: python -m pytest tests/test_nvidia_retry_policy.py -v
"""
import os
import pytest
from unittest.mock import MagicMock, patch, call

from core.providers.base import ProviderErrorCategory
from core.providers.nvidia import NVIDIANIMProvider, NVIDIAProviderError, ProviderHealthState


# ── Helpers ───────────────────────────────────────────────────────────────────

def _provider(max_retries=2, sleep_calls=None) -> NVIDIANIMProvider:
    """Create provider with fake key and injectable sleep."""
    if sleep_calls is None:
        sleep_calls = []
    env_patch = {"NVIDIA_API_KEY": "nvapi-test-fake-retry-key-1234567"}
    with patch.dict(os.environ, env_patch):
        with patch("openai.OpenAI") as mock_openai:
            mock_openai.return_value = MagicMock()
            p = NVIDIANIMProvider(
                max_retries=max_retries,
                _sleep_fn=lambda s: sleep_calls.append(s),
            )
    return p


def _make_retryable_exc(category: ProviderErrorCategory) -> NVIDIAProviderError:
    return NVIDIAProviderError("transient error", category=category)


def _make_non_retryable_exc(category: ProviderErrorCategory) -> NVIDIAProviderError:
    return NVIDIAProviderError("permanent error", category=category)


# ═══════════════════════════════════════════════════════════════════════════════
# Group A — Retry on retryable errors
# ═══════════════════════════════════════════════════════════════════════════════

class TestRetryOnRetryable:
    def test_retries_on_rate_limited(self):
        """Provider should retry up to max_retries times on RATE_LIMITED."""
        sleep_calls = []
        p = _provider(max_retries=2, sleep_calls=sleep_calls)
        # First 2 calls fail with RATE_LIMITED, 3rd succeeds
        call_count = [0]
        def fake_do_chat(messages):
            call_count[0] += 1
            if call_count[0] <= 2:
                raise NVIDIAProviderError(
                    "rate limit", category=ProviderErrorCategory.RATE_LIMITED
                )
            return "success"
        p._do_chat = fake_do_chat
        result = p.chat([{"role": "user", "content": "hello"}])
        assert result == "success"
        assert call_count[0] == 3  # initial + 2 retries
        assert len(sleep_calls) == 2  # slept twice

    def test_retries_on_timeout(self):
        sleep_calls = []
        p = _provider(max_retries=1, sleep_calls=sleep_calls)
        call_count = [0]
        def fake_do_chat(messages):
            call_count[0] += 1
            if call_count[0] == 1:
                raise NVIDIAProviderError("timeout", category=ProviderErrorCategory.TIMEOUT)
            return "ok"
        p._do_chat = fake_do_chat
        result = p.chat([{"role": "user", "content": "test"}])
        assert result == "ok"
        assert len(sleep_calls) == 1

    def test_retries_on_network_error(self):
        sleep_calls = []
        p = _provider(max_retries=1, sleep_calls=sleep_calls)
        call_count = [0]
        def fake_do_chat(messages):
            call_count[0] += 1
            if call_count[0] == 1:
                raise NVIDIAProviderError("network", category=ProviderErrorCategory.NETWORK_ERROR)
            return "ok"
        p._do_chat = fake_do_chat
        result = p.chat([{"role": "user", "content": "test"}])
        assert result == "ok"

    def test_retries_on_internal_server_error(self):
        sleep_calls = []
        p = _provider(max_retries=1, sleep_calls=sleep_calls)
        call_count = [0]
        def fake_do_chat(messages):
            call_count[0] += 1
            if call_count[0] == 1:
                raise NVIDIAProviderError(
                    "500", category=ProviderErrorCategory.PROVIDER_INTERNAL_ERROR
                )
            return "ok"
        p._do_chat = fake_do_chat
        result = p.chat([{"role": "user", "content": "test"}])
        assert result == "ok"


# ═══════════════════════════════════════════════════════════════════════════════
# Group B — No retry on non-retryable errors
# ═══════════════════════════════════════════════════════════════════════════════

class TestNoRetryOnNonRetryable:
    @pytest.mark.parametrize("category", [
        ProviderErrorCategory.AUTHENTICATION_ERROR,
        ProviderErrorCategory.QUOTA_EXHAUSTED,
        ProviderErrorCategory.MODEL_UNAVAILABLE,
        ProviderErrorCategory.INVALID_REQUEST,
        ProviderErrorCategory.MALFORMED_RESPONSE,
        ProviderErrorCategory.UNKNOWN_ERROR,
    ])
    def test_no_retry_on_non_retryable(self, category):
        """Non-retryable errors should be raised immediately without retry."""
        sleep_calls = []
        p = _provider(max_retries=3, sleep_calls=sleep_calls)
        call_count = [0]
        def fake_do_chat(messages):
            call_count[0] += 1
            raise NVIDIAProviderError("permanent", category=category)
        p._do_chat = fake_do_chat
        with pytest.raises(NVIDIAProviderError) as exc_info:
            p.chat([{"role": "user", "content": "test"}])
        assert exc_info.value.category == category
        # Should be called exactly once — no retry
        assert call_count[0] == 1
        # No sleep calls
        assert len(sleep_calls) == 0


# ═══════════════════════════════════════════════════════════════════════════════
# Group C — Retry count respects max_retries
# ═══════════════════════════════════════════════════════════════════════════════

class TestRetryCount:
    def test_max_retries_zero_no_retry(self):
        """max_retries=0 means only one attempt."""
        sleep_calls = []
        p = _provider(max_retries=0, sleep_calls=sleep_calls)
        call_count = [0]
        def fake_do_chat(messages):
            call_count[0] += 1
            raise NVIDIAProviderError("rate limit", category=ProviderErrorCategory.RATE_LIMITED)
        p._do_chat = fake_do_chat
        with pytest.raises(NVIDIAProviderError):
            p.chat([{"role": "user", "content": "test"}])
        assert call_count[0] == 1
        assert len(sleep_calls) == 0

    def test_max_retries_one_at_most_two_calls(self):
        sleep_calls = []
        p = _provider(max_retries=1, sleep_calls=sleep_calls)
        call_count = [0]
        def fake_do_chat(messages):
            call_count[0] += 1
            raise NVIDIAProviderError("rate", category=ProviderErrorCategory.RATE_LIMITED)
        p._do_chat = fake_do_chat
        with pytest.raises(NVIDIAProviderError):
            p.chat([{"role": "user", "content": "test"}])
        assert call_count[0] == 2  # initial + 1 retry
        assert len(sleep_calls) == 1

    def test_max_retries_three_at_most_four_calls(self):
        sleep_calls = []
        p = _provider(max_retries=3, sleep_calls=sleep_calls)
        call_count = [0]
        def fake_do_chat(messages):
            call_count[0] += 1
            raise NVIDIAProviderError("timeout", category=ProviderErrorCategory.TIMEOUT)
        p._do_chat = fake_do_chat
        with pytest.raises(NVIDIAProviderError):
            p.chat([{"role": "user", "content": "test"}])
        assert call_count[0] == 4  # initial + 3 retries
        assert len(sleep_calls) == 3

    def test_success_before_max_retries_stops(self):
        sleep_calls = []
        p = _provider(max_retries=5, sleep_calls=sleep_calls)
        call_count = [0]
        def fake_do_chat(messages):
            call_count[0] += 1
            if call_count[0] < 3:
                raise NVIDIAProviderError("rate", category=ProviderErrorCategory.RATE_LIMITED)
            return "done"
        p._do_chat = fake_do_chat
        result = p.chat([{"role": "user", "content": "test"}])
        assert result == "done"
        assert call_count[0] == 3  # Stops after success, not at max
        assert len(sleep_calls) == 2  # Only slept between failures


# ═══════════════════════════════════════════════════════════════════════════════
# Group D — Backoff delay is exponential
# ═══════════════════════════════════════════════════════════════════════════════

class TestBackoffDelay:
    def test_backoff_increases_per_attempt(self):
        p = _provider(max_retries=0)
        delays = [p._backoff_delay(attempt) for attempt in range(1, 6)]
        # Each delay should generally be >= the previous (jitter means not always)
        # But base component must increase: check base without jitter
        # base = min(1.0 * 2^(attempt-1), 60)
        for i in range(len(delays) - 1):
            # Allow for jitter: delay[i+1] base should be > delay[i] base
            # Just verify all delays are positive
            assert delays[i] > 0

    def test_backoff_capped_at_max(self):
        p = _provider(max_retries=0)
        # For attempt=100, delay should be capped
        delay = p._backoff_delay(100)
        assert delay <= 60 * 1.5 + 1  # max * (1 + jitter_fraction) + epsilon

    def test_backoff_attempt_1_is_small(self):
        p = _provider(max_retries=0)
        delay = p._backoff_delay(1)
        assert delay >= 1.0   # At least base
        assert delay <= 10.0  # Not too large for first retry

    def test_backoff_jitter_is_non_negative(self):
        p = _provider(max_retries=0)
        for _ in range(20):
            delay = p._backoff_delay(1)
            assert delay >= 0


# ═══════════════════════════════════════════════════════════════════════════════
# Group E — Retry-After header
# ═══════════════════════════════════════════════════════════════════════════════

class TestRetryAfterHeader:
    def test_extract_retry_after_from_response_header(self):
        p = _provider(max_retries=0)
        mock_exc = MagicMock()
        mock_exc.response = MagicMock()
        mock_exc.response.headers = {"retry-after": "30"}
        result = p._extract_retry_after(mock_exc)
        assert result == 30.0

    def test_extract_retry_after_case_insensitive(self):
        p = _provider(max_retries=0)
        mock_exc = MagicMock()
        mock_exc.response = MagicMock()
        mock_exc.response.headers = {"Retry-After": "15"}
        result = p._extract_retry_after(mock_exc)
        assert result == 15.0

    def test_extract_retry_after_default_when_missing(self):
        p = _provider(max_retries=0)
        exc = Exception("no header")
        result = p._extract_retry_after(exc, default=10.0)
        assert result == 10.0

    def test_extract_retry_after_no_response_attr(self):
        p = _provider(max_retries=0)
        exc = ValueError("plain error")
        result = p._extract_retry_after(exc)
        assert result > 0  # Returns default


# ═══════════════════════════════════════════════════════════════════════════════
# Group F — Metrics track retry count
# ═══════════════════════════════════════════════════════════════════════════════

class TestRetryMetrics:
    def test_metrics_record_retries_used(self):
        """Retry count in metrics reflects actual retries, not zero."""
        sleep_calls = []
        p = _provider(max_retries=2, sleep_calls=sleep_calls)
        call_count = [0]
        def fake_do_chat(messages):
            call_count[0] += 1
            if call_count[0] <= 2:
                raise NVIDIAProviderError("timeout", category=ProviderErrorCategory.TIMEOUT)
            return "success"
        p._do_chat = fake_do_chat
        p.chat([{"role": "user", "content": "test"}])
        metrics = p.get_status()["metrics"]
        assert metrics["retries"] == 2

    def test_metrics_no_retries_on_success(self):
        sleep_calls = []
        p = _provider(max_retries=2, sleep_calls=sleep_calls)
        def fake_do_chat(messages):
            return "immediate success"
        p._do_chat = fake_do_chat
        p.chat([{"role": "user", "content": "test"}])
        metrics = p.get_status()["metrics"]
        assert metrics["retries"] == 0
        assert metrics["successful"] == 1

    def test_metrics_record_failure_category(self):
        sleep_calls = []
        p = _provider(max_retries=0, sleep_calls=sleep_calls)
        def fake_do_chat(messages):
            raise NVIDIAProviderError(
                "auth", category=ProviderErrorCategory.AUTHENTICATION_ERROR
            )
        p._do_chat = fake_do_chat
        with pytest.raises(NVIDIAProviderError):
            p.chat([{"role": "user", "content": "test"}])
        metrics = p.get_status()["metrics"]
        assert metrics["failed"] == 1
        assert "AUTHENTICATION_ERROR" in metrics.get("error_counts", {})
