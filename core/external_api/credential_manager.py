"""
core/external_api/credential_manager.py
=========================================
NEMO Phase 22C -- Credential Abstraction Layer (Environment Variable Backend Only)

Provides safe resolution of credentials without exposing secret values to:
  - Logs
  - Exceptions
  - LLM context
  - CredentialResolutionResult objects

Security Constraints:
  - NO enumerate_environment() method: arbitrary environment iteration is prohibited.
  - Credential values MUST NEVER appear in string representations, logs, or results.
  - Env-var backend only; no plaintext disk storage or config file embedding.
  - CREDENTIAL_POSSESSION_IS_NOT_AUTHORIZATION = True.
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from typing import Any, Dict, Optional

log = logging.getLogger("orbit.external_api.credential_manager")


# =============================================================================
# Invariant constants
# =============================================================================

CREDENTIAL_POSSESSION_IS_NOT_AUTHORIZATION: bool = True
NO_CREDENTIAL_VALUES_IN_LOGS: bool = True
NO_CREDENTIAL_VALUES_IN_EXCEPTIONS: bool = True


# =============================================================================
# CredentialReference & CredentialResolutionResult
# =============================================================================

@dataclass(frozen=True)
class CredentialReference:
    """
    Symbolic reference to an environment-variable-backed credential.

    Attributes
    ----------
    ref_name : str
        Symbolic reference name (e.g., "WEATHER_API_KEY", "OPENAI_KEY").
    scheme : str
        Auth scheme type ("api_key", "bearer", "basic", "oauth2").
    env_var_name : str
        The exact environment variable name to be read.
    """

    ref_name: str
    scheme: str
    env_var_name: str

    def __repr__(self) -> str:
        # Explicitly safe representation: only metadata, no secrets
        return (
            f"<CredentialReference ref_name={self.ref_name!r} "
            f"scheme={self.scheme!r} env_var={self.env_var_name!r}>"
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ref_name": self.ref_name,
            "scheme": self.scheme,
            "env_var_name": self.env_var_name,
        }


@dataclass(frozen=True)
class CredentialResolutionResult:
    """
    Result of resolving a credential reference.

    CRITICAL SECURITY INVARIANT:
      This object NEVER contains the actual secret value.
      It only indicates whether the credential was successfully resolved.
    """

    ref_name: str
    resolved: bool
    scheme: str
    error: Optional[str] = None

    def __repr__(self) -> str:
        # Explicitly safe representation: never contains secret values
        return (
            f"<CredentialResolutionResult ref={self.ref_name!r} "
            f"resolved={self.resolved} scheme={self.scheme!r}>"
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ref_name": self.ref_name,
            "resolved": self.resolved,
            "scheme": self.scheme,
            "error": self.error,
        }


# =============================================================================
# CredentialManager
# =============================================================================

class CredentialManager:
    """
    Thread-safe manager for environment-variable-backed credential resolution.

    Guarantees:
      - Only registered references can be resolved.
      - Environment cannot be enumerated (no enumerate_environment() method).
      - Resolution results never contain secret values.
      - Internal get_value() returns the string solely for network transport,
        never logging or leaking it.
    """

    def __init__(self) -> None:
        self._references: Dict[str, CredentialReference] = {}
        self._lock = threading.Lock()

    def register_reference(self, ref: CredentialReference) -> None:
        """
        Register a known credential reference.

        Parameters
        ----------
        ref : CredentialReference
            The reference specification.
        """
        if not isinstance(ref, CredentialReference):
            raise TypeError("ref must be an instance of CredentialReference")

        with self._lock:
            self._references[ref.ref_name] = ref

        log.debug(
            "[CRED_MGR] Registered reference ref_name=%r scheme=%r env_var=%r",
            ref.ref_name, ref.scheme, ref.env_var_name,
        )

    def unregister_reference(self, ref_name: str) -> bool:
        """Unregister a credential reference. Returns True if removed."""
        with self._lock:
            return self._references.pop(ref_name, None) is not None

    def resolve(self, ref_name: str) -> CredentialResolutionResult:
        """
        Resolve a credential reference by checking if its bound environment variable exists.

        CRITICAL: Does NOT return the credential value in the result.

        Returns
        -------
        CredentialResolutionResult
        """
        with self._lock:
            ref = self._references.get(ref_name)

        if ref is None:
            return CredentialResolutionResult(
                ref_name=ref_name,
                resolved=False,
                scheme="unknown",
                error=f"Credential reference '{ref_name}' is not registered.",
            )

        val = os.environ.get(ref.env_var_name)
        if val is not None and len(val.strip()) > 0:
            log.debug("[CRED_MGR] Credential %r resolved successfully.", ref_name)
            return CredentialResolutionResult(
                ref_name=ref_name,
                resolved=True,
                scheme=ref.scheme,
                error=None,
            )

        log.debug("[CRED_MGR] Credential %r resolution failed: env var unset.", ref_name)
        return CredentialResolutionResult(
            ref_name=ref_name,
            resolved=False,
            scheme=ref.scheme,
            error=f"Environment variable '{ref.env_var_name}' is not set or empty.",
        )

    def is_available(self, ref_name: str) -> bool:
        """Check whether a credential is registered and currently set in the environment."""
        return self.resolve(ref_name).resolved

    def get_value(self, ref_name: str) -> Optional[str]:
        """
        Retrieve the raw credential value for internal execution use ONLY.

        WARNING:
          Must NEVER be logged, included in exceptions, or passed to LLM contexts.
        """
        with self._lock:
            ref = self._references.get(ref_name)

        if ref is None:
            return None

        val = os.environ.get(ref.env_var_name)
        if val is not None and len(val.strip()) > 0:
            return val
        return None

    def registered_references(self) -> Dict[str, CredentialReference]:
        """Return a copy of registered references (metadata only)."""
        with self._lock:
            return dict(self._references)

    def __len__(self) -> int:
        with self._lock:
            return len(self._references)
