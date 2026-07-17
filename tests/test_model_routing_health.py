"""
tests/test_model_routing_health.py
=====================================
Tests for ProviderEligibilityAdapter — all health states mapped correctly.
No provider-specific branching validated.
"""
import pytest
from unittest.mock import MagicMock, PropertyMock
from core.model_routing.eligibility import (
    ProviderEligibilityAdapter,
    EligibilityStatus,
    _HEALTH_STATE_MAP,
)


def _make_provider(health_state: str = "READY", is_available: bool = True) -> MagicMock:
    """Build a mock provider with a given health_state and is_available()."""
    p = MagicMock()
    p.is_available.return_value = is_available
    p.get_status.return_value   = {"health_state": health_state}
    return p


class TestEligibilityStatusMethods:
    def test_eligible_is_eligible(self):
        assert EligibilityStatus.ELIGIBLE.is_eligible() is True

    def test_eligible_degraded_is_eligible(self):
        assert EligibilityStatus.ELIGIBLE_DEGRADED.is_eligible() is True

    def test_excluded_rate_limited_is_excluded(self):
        assert EligibilityStatus.EXCLUDED_RATE_LIMITED.is_excluded() is True

    def test_excluded_quota_is_excluded(self):
        assert EligibilityStatus.EXCLUDED_QUOTA.is_excluded() is True

    def test_excluded_unavailable_is_excluded(self):
        assert EligibilityStatus.EXCLUDED_UNAVAILABLE.is_excluded() is True


class TestHealthStateMap:
    def test_all_expected_states_mapped(self):
        for state in ("READY", "DEGRADED", "CONFIGURED", "RATE_LIMITED",
                      "QUOTA_EXHAUSTED", "UNAVAILABLE"):
            assert state in _HEALTH_STATE_MAP, f"Missing state: {state}"

    def test_ready_maps_to_eligible(self):
        assert _HEALTH_STATE_MAP["READY"] == EligibilityStatus.ELIGIBLE

    def test_degraded_maps_to_eligible_degraded(self):
        assert _HEALTH_STATE_MAP["DEGRADED"] == EligibilityStatus.ELIGIBLE_DEGRADED

    def test_configured_maps_to_eligible(self):
        assert _HEALTH_STATE_MAP["CONFIGURED"] == EligibilityStatus.ELIGIBLE

    def test_rate_limited_maps_to_excluded(self):
        assert _HEALTH_STATE_MAP["RATE_LIMITED"] == EligibilityStatus.EXCLUDED_RATE_LIMITED

    def test_quota_exhausted_maps_to_excluded(self):
        assert _HEALTH_STATE_MAP["QUOTA_EXHAUSTED"] == EligibilityStatus.EXCLUDED_QUOTA

    def test_unavailable_maps_to_excluded(self):
        assert _HEALTH_STATE_MAP["UNAVAILABLE"] == EligibilityStatus.EXCLUDED_UNAVAILABLE


class TestProviderEligibilityAdapter:
    def setup_method(self):
        self.adapter = ProviderEligibilityAdapter()

    def test_none_provider_returns_unavailable(self):
        status = self.adapter.get_eligibility("any", None)
        assert status == EligibilityStatus.EXCLUDED_UNAVAILABLE

    def test_ready_provider_returns_eligible(self):
        p = _make_provider("READY", True)
        assert self.adapter.get_eligibility("nvidia", p) == EligibilityStatus.ELIGIBLE

    def test_degraded_provider_returns_eligible_degraded(self):
        p = _make_provider("DEGRADED", True)
        assert self.adapter.get_eligibility("nvidia", p) == EligibilityStatus.ELIGIBLE_DEGRADED

    def test_rate_limited_returns_excluded_rate_limited(self):
        p = _make_provider("RATE_LIMITED", False)
        assert self.adapter.get_eligibility("nvidia", p) == EligibilityStatus.EXCLUDED_RATE_LIMITED

    def test_quota_exhausted_returns_excluded_quota(self):
        p = _make_provider("QUOTA_EXHAUSTED", False)
        assert self.adapter.get_eligibility("nvidia", p) == EligibilityStatus.EXCLUDED_QUOTA

    def test_unavailable_returns_excluded_unavailable(self):
        p = _make_provider("UNAVAILABLE", False)
        assert self.adapter.get_eligibility("nvidia", p) == EligibilityStatus.EXCLUDED_UNAVAILABLE

    def test_no_provider_specific_branching(self):
        """All providers are queried identically — verify adapter handles any name."""
        for provider_name in ("nvidia", "gemini", "ollama", "openai", "claude", "unknown_future"):
            p = _make_provider("READY", True)
            status = self.adapter.get_eligibility(provider_name, p)
            assert status == EligibilityStatus.ELIGIBLE

    def test_fallback_to_is_available_when_no_get_status(self):
        """Provider without get_status() falls back to is_available()."""
        p = MagicMock(spec=[])  # no attributes
        p.is_available = MagicMock(return_value=True)
        status = self.adapter.get_eligibility("gemini", p)
        assert status == EligibilityStatus.ELIGIBLE

    def test_fallback_to_is_available_false(self):
        p = MagicMock(spec=[])
        p.is_available = MagicMock(return_value=False)
        status = self.adapter.get_eligibility("gemini", p)
        assert status == EligibilityStatus.EXCLUDED_UNAVAILABLE

    def test_unknown_health_state_falls_back_to_is_available(self):
        p = MagicMock()
        p.is_available.return_value = True
        p.get_status.return_value   = {"health_state": "SOME_UNKNOWN_STATE"}
        status = self.adapter.get_eligibility("future", p)
        assert status == EligibilityStatus.ELIGIBLE

    def test_get_status_raising_falls_back_to_is_available(self):
        p = MagicMock()
        p.is_available.return_value = True
        p.get_status.side_effect    = RuntimeError("network error")
        status = self.adapter.get_eligibility("nvidia", p)
        assert status == EligibilityStatus.ELIGIBLE

    def test_is_available_raising_returns_unavailable(self):
        p = MagicMock(spec=[])
        p.is_available = MagicMock(side_effect=RuntimeError("crash"))
        status = self.adapter.get_eligibility("gemini", p)
        assert status == EligibilityStatus.EXCLUDED_UNAVAILABLE

    def test_batch_eligibility_all_providers(self):
        providers = {
            "gemini": _make_provider("READY",     True),
            "nvidia": _make_provider("DEGRADED",  True),
            "ollama": _make_provider("UNAVAILABLE", False),
        }
        result = self.adapter.batch_eligibility(providers)
        assert result["gemini"] == EligibilityStatus.ELIGIBLE
        assert result["nvidia"] == EligibilityStatus.ELIGIBLE_DEGRADED
        assert result["ollama"] == EligibilityStatus.EXCLUDED_UNAVAILABLE

    def test_batch_eligibility_empty_dict(self):
        result = self.adapter.batch_eligibility({})
        assert result == {}

    def test_configured_with_is_available_true_is_eligible(self):
        """CONFIGURED state defers to is_available() — which is True here."""
        p = _make_provider("CONFIGURED", True)
        assert self.adapter.get_eligibility("gemini", p) == EligibilityStatus.ELIGIBLE
