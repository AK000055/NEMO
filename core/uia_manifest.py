"""
core/uia_manifest.py
====================
NEMO Phase 27B.2 — Multi-step UIA Operation Manifest confirmation foundation.

Provides immutable `UIAManifestStep` and `UIAOperationManifest` dataclasses for
binding multi-step UIA sequences (for example, expanding a dropdown menu and
invoking a consequential menu item) to an ordered SHA-256 fingerprint and
producing sanitized Stage 7.5 confirmation metadata without leaking secrets,
fingerprints, tokens, or raw locators.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Optional, Tuple

from core.uia_contracts import UIAContractError

_RISK_ORDER: Dict[str, int] = {
    "READ_ONLY": 0,
    "SAFE": 0,
    "LOW": 1,
    "MEDIUM": 2,
    "DANGEROUS": 3,
    "CRITICAL": 4,
}

_VALID_RISKS = frozenset(_RISK_ORDER.keys())
_CONSEQUENTIAL_RISKS = frozenset({"DANGEROUS", "CRITICAL"})


def _normalize_risk(risk_level: str) -> str:
    norm = str(risk_level or "").strip().upper()
    if norm not in _VALID_RISKS:
        raise UIAContractError(
            f"Invalid risk_level {risk_level!r}; expected one of {sorted(_VALID_RISKS)}"
        )
    return norm


@dataclass(frozen=True)
class UIAManifestStep:
    """Immutable single step within a multi-step UIAOperationManifest."""

    step_index: int
    operation_type: str
    pattern: str
    locator_summary: str
    arguments_summary: str = ""
    expected_pre_state: Optional[Dict[str, Any]] = None
    expected_post_state: Optional[Dict[str, Any]] = None
    risk_level: str = "LOW"

    def __post_init__(self) -> None:
        if isinstance(self.step_index, bool) or not isinstance(self.step_index, int) or self.step_index < 0:
            raise UIAContractError(f"step_index must be a non-negative int, got {self.step_index!r}")
        if not isinstance(self.operation_type, str) or not self.operation_type.strip():
            raise UIAContractError("UIAManifestStep.operation_type must be a non-empty string")
        if not isinstance(self.pattern, str) or not self.pattern.strip():
            raise UIAContractError("UIAManifestStep.pattern must be a non-empty string")
        if not isinstance(self.locator_summary, str) or not self.locator_summary.strip():
            raise UIAContractError("UIAManifestStep.locator_summary must be a non-empty string")
        object.__setattr__(self, "operation_type", self.operation_type.strip().lower())
        object.__setattr__(self, "pattern", self.pattern.strip().lower())
        object.__setattr__(self, "risk_level", _normalize_risk(self.risk_level))

    def to_canonical_dict(self) -> Dict[str, Any]:
        return {
            "step_index": int(self.step_index),
            "operation_type": self.operation_type,
            "pattern": self.pattern,
            "locator_summary": self.locator_summary,
            "arguments_summary": self.arguments_summary,
            "expected_pre_state": self.expected_pre_state,
            "expected_post_state": self.expected_post_state,
            "risk_level": self.risk_level,
        }


@dataclass(frozen=True)
class UIAOperationManifest:
    """
    Immutable, fingerprintable manifest for single or multi-step UIA operations.

    If ANY step in the manifest has risk_level >= DANGEROUS (e.g. an Expand
    step leading to an Invoke/Toggle step), the entire manifest carries
    `overall_risk_level >= DANGEROUS` and requires durable confirmation.
    """

    manifest_id: str
    plan_id: str
    steps: Tuple[UIAManifestStep, ...]
    overall_risk_level: str
    requires_confirmation: bool
    created_at: float = field(default_factory=time.time)
    ttl_seconds: float = 120.0

    def __post_init__(self) -> None:
        if isinstance(self.steps, list):
            object.__setattr__(self, "steps", tuple(self.steps))
        object.__setattr__(self, "overall_risk_level", _normalize_risk(self.overall_risk_level))

    @classmethod
    def create(
        cls,
        *,
        manifest_id: str,
        plan_id: str,
        steps: Iterable[UIAManifestStep],
        ttl_seconds: float = 120.0,
        created_at: Optional[float] = None,
    ) -> "UIAOperationManifest":
        step_tuple = tuple(steps)
        if not step_tuple:
            raise UIAContractError("UIAOperationManifest requires at least one step")
        max_risk = max(
            (s.risk_level for s in step_tuple),
            key=lambda r: _RISK_ORDER[r],
        )
        requires_conf = max_risk in _CONSEQUENTIAL_RISKS
        manifest = cls(
            manifest_id=manifest_id,
            plan_id=plan_id,
            steps=step_tuple,
            overall_risk_level=max_risk,
            requires_confirmation=requires_conf,
            created_at=float(time.time() if created_at is None else created_at),
            ttl_seconds=float(ttl_seconds),
        )
        manifest.validate()
        return manifest

    def validate(self) -> bool:
        """
        Validate manifest invariants fail-closed. Raises UIAContractError on invalid state.
        """
        if not isinstance(self.manifest_id, str) or not self.manifest_id.strip():
            raise UIAContractError("manifest_id must be a non-empty string")
        if not isinstance(self.plan_id, str) or not self.plan_id.strip():
            raise UIAContractError("plan_id must be a non-empty string")
        if not isinstance(self.steps, tuple) or len(self.steps) == 0:
            raise UIAContractError("UIAOperationManifest.steps must be a non-empty sequence")
        if isinstance(self.ttl_seconds, bool) or self.ttl_seconds <= 0:
            raise UIAContractError("ttl_seconds must be positive")

        highest_step_risk = "READ_ONLY"
        for expected_idx, step in enumerate(self.steps):
            if not isinstance(step, UIAManifestStep):
                raise UIAContractError(f"Step {expected_idx} is not a UIAManifestStep")
            if step.step_index != expected_idx:
                raise UIAContractError(
                    f"Manifest steps must have contiguous ordered step_index (expected {expected_idx}, got {step.step_index})"
                )
            if _RISK_ORDER[step.risk_level] > _RISK_ORDER[highest_step_risk]:
                highest_step_risk = step.risk_level

        if _RISK_ORDER[self.overall_risk_level] < _RISK_ORDER[highest_step_risk]:
            raise UIAContractError(
                f"overall_risk_level '{self.overall_risk_level}' cannot be lower than step max risk '{highest_step_risk}'"
            )

        if highest_step_risk in _CONSEQUENTIAL_RISKS and not self.requires_confirmation:
            raise UIAContractError(
                "Manifest containing DANGEROUS or CRITICAL step MUST have requires_confirmation=True"
            )
        if self.overall_risk_level in _CONSEQUENTIAL_RISKS and not self.requires_confirmation:
            raise UIAContractError(
                "Manifest with consequential overall_risk_level MUST have requires_confirmation=True"
            )
        return True

    def is_expired(self, now: Optional[float] = None) -> bool:
        """Return True when the manifest TTL has elapsed."""
        ref_now = time.time() if now is None else float(now)
        return (ref_now - float(self.created_at)) > float(self.ttl_seconds)

    def compute_fingerprint(self) -> str:
        """
        Compute ordered SHA-256 fingerprint across manifest header and ordered steps.
        Any step addition, removal, modification, or reordering invalidates the digest.
        """
        self.validate()
        payload = {
            "manifest_id": self.manifest_id,
            "plan_id": self.plan_id,
            "overall_risk_level": self.overall_risk_level,
            "requires_confirmation": bool(self.requires_confirmation),
            "steps": [s.to_canonical_dict() for s in self.steps],
        }
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def to_stage75_metadata(self) -> Dict[str, Any]:
        """
        Return sanitized confirmation UI metadata for Stage 7.5 prompts.

        SECURITY INVARIANT: Never exposes operation_fingerprint, confirmation
        tokens, binding_id, secrets, or raw locators.
        """
        self.validate()
        return {
            "manifest_id": self.manifest_id,
            "plan_id": self.plan_id,
            "step_count": len(self.steps),
            "overall_risk_level": self.overall_risk_level,
            "requires_confirmation": bool(self.requires_confirmation),
            "ttl_seconds": float(self.ttl_seconds),
            "steps": [
                {
                    "step_index": int(s.step_index),
                    "operation_type": s.operation_type,
                    "pattern": s.pattern,
                    "locator_summary": s.locator_summary,
                    "arguments_summary": s.arguments_summary,
                    "risk_level": s.risk_level,
                }
                for s in self.steps
            ],
        }


__all__ = [
    "UIAManifestStep",
    "UIAOperationManifest",
]
