"""
ORBIT — core/model_routing/eligibility.py
==========================================
ProviderEligibilityAdapter — normalizes provider health state without
inspecting provider-specific internals.

Design rules
------------
* NO provider-specific branching (no 'if provider == "nvidia"').
* All providers queried via the same public interface:
    - provider.is_available()               → bool (MUST NEVER RAISE)
    - provider.get_status()["health_state"] → str (optional; falls back to is_available)
* EligibilityStatus.ELIGIBLE_DEGRADED allows selection but applies a score penalty.
* EligibilityStatus.EXCLUDED_RATE_LIMITED excludes from primary; may be used as delayed fallback.
* EXCLUDED_QUOTA and EXCLUDED_UNAVAILABLE are never selected.
"""
from __future__ import annotations

import logging
from enum import Enum, auto
from typing import Any, Dict, Optional

_log = logging.getLogger("orbit.model_routing.eligibility")


class EligibilityStatus(Enum):
    """
    Normalized eligibility status for a provider instance.
    Used by SelectionPolicy to decide whether a candidate may be considered.
    """
    ELIGIBLE               = auto()  # Ready and healthy
    ELIGIBLE_DEGRADED      = auto()  # Available but with recent failures (score penalty)
    EXCLUDED_RATE_LIMITED  = auto()  # HTTP 429 — transient, excluded from primary
    EXCLUDED_QUOTA         = auto()  # Quota exhausted — permanent until reset
    EXCLUDED_UNAVAILABLE   = auto()  # Not configured / auth failure / SDK missing

    def is_eligible(self) -> bool:
        """Return True if this provider can be selected (primary or degraded)."""
        return self in (EligibilityStatus.ELIGIBLE, EligibilityStatus.ELIGIBLE_DEGRADED)

    def is_excluded(self) -> bool:
        """Return True if this provider must never be selected."""
        return not self.is_eligible()


# Map health_state strings (from get_status() dict) → EligibilityStatus
_HEALTH_STATE_MAP: Dict[str, EligibilityStatus] = {
    "READY":           EligibilityStatus.ELIGIBLE,
    "DEGRADED":        EligibilityStatus.ELIGIBLE_DEGRADED,
    "CONFIGURED":      EligibilityStatus.ELIGIBLE,       # is_available() is authoritative
    "RATE_LIMITED":    EligibilityStatus.EXCLUDED_RATE_LIMITED,
    "QUOTA_EXHAUSTED": EligibilityStatus.EXCLUDED_QUOTA,
    "UNAVAILABLE":     EligibilityStatus.EXCLUDED_UNAVAILABLE,
}


class ProviderEligibilityAdapter:
    """
    Normalizes provider health state to EligibilityStatus.

    Works with ANY provider that implements the LLMProvider interface.
    No provider-specific imports or branching.

    Usage::

        adapter = ProviderEligibilityAdapter()
        status = adapter.get_eligibility("nvidia", nvidia_provider_instance)
        if status.is_eligible(): ...
    """

    def get_eligibility(
        self,
        provider_name:     str,
        provider_instance: Optional[Any],
    ) -> EligibilityStatus:
        """
        Determine the eligibility status of a provider instance.

        Priority:
        1. If provider_instance is None → EXCLUDED_UNAVAILABLE
        2. If provider has get_status() and 'health_state' key → use map
        3. Fall back to is_available() → ELIGIBLE or EXCLUDED_UNAVAILABLE
        """
        if provider_instance is None:
            return EligibilityStatus.EXCLUDED_UNAVAILABLE

        # Try to get health_state from get_status() without crashing
        health_state_str: Optional[str] = None
        try:
            if hasattr(provider_instance, "get_status"):
                status_dict = provider_instance.get_status()
                if isinstance(status_dict, dict):
                    health_state_str = status_dict.get("health_state")
        except Exception as exc:
            _log.debug(
                "[ELIGIBILITY] get_status() failed for %r: %s",
                provider_name, exc,
            )

        if health_state_str is not None:
            eligibility = _HEALTH_STATE_MAP.get(health_state_str.upper())
            if eligibility is not None:
                _log.debug(
                    "[ELIGIBILITY] %r health_state=%r → %s",
                    provider_name, health_state_str, eligibility.name,
                )
                return eligibility
            _log.debug(
                "[ELIGIBILITY] %r unknown health_state=%r — falling back to is_available()",
                provider_name, health_state_str,
            )

        # Fall back to is_available() — MUST NEVER RAISE per LLMProvider contract
        try:
            available = provider_instance.is_available()
        except Exception as exc:
            _log.warning(
                "[ELIGIBILITY] is_available() raised for %r: %s — treating as UNAVAILABLE",
                provider_name, exc,
            )
            return EligibilityStatus.EXCLUDED_UNAVAILABLE

        if available:
            _log.debug("[ELIGIBILITY] %r is_available()=True → ELIGIBLE", provider_name)
            return EligibilityStatus.ELIGIBLE
        else:
            _log.debug("[ELIGIBILITY] %r is_available()=False → EXCLUDED_UNAVAILABLE", provider_name)
            return EligibilityStatus.EXCLUDED_UNAVAILABLE

    def batch_eligibility(
        self,
        providers: Dict[str, Any],
    ) -> Dict[str, EligibilityStatus]:
        """
        Compute eligibility for all providers in a name→instance dict.

        Returns:
            Dict mapping provider_name → EligibilityStatus.
        """
        return {
            name: self.get_eligibility(name, instance)
            for name, instance in providers.items()
        }
