"""
core/step_confirmation_presenter.py
===================================
NEMO Phase 25D-2 — Interactive, Step-Specific Confirmation Presenter

Constructs safe, human-readable confirmation requests for multi-step execution plans.
Ensures zero credentials, access tokens, auth headers, passwords, or secret fields
are ever exposed to the user or injected into execution context prompts.

SECURITY INVARIANTS:
  STEP_CONFIRMATION_SECRETS_NEVER_IN_PRESENTATION = True
  CREDENTIAL_MATERIAL_NEVER_PRESENTED = True
  UNKNOWN_FIELDS_REDACTED_CONSERVATIVELY = True
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Set

from core.external_api.confirmation_binding import compute_request_fingerprint
from core.external_api.orchestration_models import PlanStep, SideEffectClassification
from core.external_api.security_auditor import REDACTED_PLACEHOLDER, SecurityAuditor

# =============================================================================
# Security Invariants & Module Constants
# =============================================================================

STEP_CONFIRMATION_SECRETS_NEVER_IN_PRESENTATION: bool = True
CREDENTIAL_MATERIAL_NEVER_PRESENTED: bool = True
UNKNOWN_FIELDS_REDACTED_CONSERVATIVELY: bool = True

_log = logging.getLogger("orbit.step_confirmation_presenter")

# Field names that indicate sensitive credential or security data (case-insensitive)
_SECRET_FIELD_NAMES: frozenset[str] = frozenset({
    "authorization",
    "access_token",
    "refresh_token",
    "client_secret",
    "api_key",
    "password",
    "token",
    "private_key",
    "secret",
    "x-api-key",
    "x-auth-token",
    "bearer",
    "credential",
    "host",
    "x-forwarded-host",
    "x-forwarded-for",
    "api_secret",
    "apikey",
    "auth",
    "credentials",
    "cookie",
    "set-cookie",
})

_SENSITIVE_SUBSTRINGS: tuple[str, ...] = (
    "password",
    "secret",
    "token",
    "credential",
    "api_key",
    "apikey",
    "auth",
)


def sanitize_text(text: str) -> str:
    """Module-level text sanitization delegating to SecurityAuditor."""
    return SecurityAuditor().sanitize_text(text)


def _is_secret_field(key: str) -> bool:
    """Case-insensitive check for sensitive field names."""
    if not isinstance(key, str):
        return False
    k = key.lower().strip()
    if k in _SECRET_FIELD_NAMES:
        return True
    for sub in _SENSITIVE_SUBSTRINGS:
        if sub in k:
            return True
    return False


# =============================================================================
# Step Confirmation Presenter
# =============================================================================

class StepConfirmationPresenter:
    """
    Builds safe, human-readable confirmation summaries from PlanStep instances.

    Guarantees:
      - All secret parameters and body fields are replaced by '[REDACTED]'.
      - Text fields are passed through SecurityAuditor pattern sanitization.
      - Never includes credential material, bearer tokens, or sensitive values.
      - Computes deterministic operation fingerprints matching confirmation bindings.
    """

    def __init__(self, security_auditor: Optional[SecurityAuditor] = None) -> None:
        self._auditor = security_auditor or SecurityAuditor()

    def _sanitize_text(self, text: str) -> str:
        """Sanitize plain text using SecurityAuditor secret pattern regexes."""
        if not text or not isinstance(text, str):
            return ""
        return self._auditor.sanitize_text(text)

    def _redact_dict(self, d: Any) -> Any:
        """
        Recursively redact dictionary entries, replacing sensitive keys and
        pattern-matching sensitive string values with '[REDACTED]'.
        """
        if not isinstance(d, dict):
            if isinstance(d, list):
                return [self._redact_dict(item) for item in d]
            if isinstance(d, str):
                return self._sanitize_text(d)
            return d

        redacted: Dict[str, Any] = {}
        for k, v in d.items():
            key_str = str(k)
            if _is_secret_field(key_str):
                redacted[key_str] = REDACTED_PLACEHOLDER
            elif isinstance(v, dict):
                redacted[key_str] = self._redact_dict(v)
            elif isinstance(v, list):
                redacted[key_str] = [self._redact_dict(item) for item in v]
            elif isinstance(v, str):
                redacted[key_str] = self._sanitize_text(v)
            else:
                redacted[key_str] = v
        return redacted

    def _safe_summarize_params(self, params: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Return a safe dictionary copy with secret parameters redacted."""
        if not params or not isinstance(params, dict):
            return {}
        return self._redact_dict(params)

    def _safe_summarize_body(self, body: Any) -> Any:
        """
        Return a safe summary of request body payload.
        Never returns sensitive credentials or raw token values.
        """
        if body is None:
            return None
        if isinstance(body, dict):
            return self._redact_dict(body)
        if isinstance(body, list):
            return [self._redact_dict(item) for item in body]
        if isinstance(body, str):
            try:
                parsed = json.loads(body)
                if isinstance(parsed, (dict, list)):
                    return self._redact_dict(parsed)
            except Exception:
                pass
            return self._sanitize_text(body)
        return REDACTED_PLACEHOLDER

    def build_confirmation_summary(
        self,
        plan_id: str,
        step: PlanStep,
        binding_id: str,
        expires_at: float,
    ) -> Dict[str, Any]:
        """
        Return a safe, human-readable dictionary for user confirmation presentation.

        Never includes credentials, auth headers, access tokens, or secret values.
        Sensitive values are safely replaced with '[REDACTED]'.
        """
        sanitized_path = self._sanitize_text(step.path) if step.path else ""
        safe_query = self._safe_summarize_params(step.query_params)
        safe_path_params = self._safe_summarize_params(step.path_params)

        combined_params: Dict[str, Any] = {}
        if safe_path_params:
            combined_params.update(safe_path_params)
        if safe_query:
            combined_params.update(safe_query)

        safe_body = self._safe_summarize_body(step.body)

        side_effect_str = (
            step.side_effect.value
            if hasattr(step.side_effect, "value")
            else str(step.side_effect)
        )

        return {
            "plan_id": plan_id,
            "step_id": step.step_id,
            "step_index": getattr(step, "step_index", 0),
            "operation_id": step.operation_id,
            "catalog_id": getattr(step, "catalog_id", ""),
            "method": step.method.upper() if step.method else "GET",
            "path": sanitized_path,
            "parameters": combined_params,
            "query_params": safe_query,
            "path_params": safe_path_params,
            "body": safe_body,
            "body_summary": safe_body,
            "side_effect": side_effect_str,
            "binding_id": binding_id,
            "expires_at": expires_at,
        }

    def compute_step_fingerprint(self, step: PlanStep) -> str:
        """
        Recompute the deterministic operation fingerprint for a step.

        Used to validate that the step operation, path, parameters, or body
        have not been modified since confirmation was issued.
        """
        return compute_request_fingerprint(
            method=step.method,
            path=step.path,
            params=step.query_params,
            body=step.body,
        )
