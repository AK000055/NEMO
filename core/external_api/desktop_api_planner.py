"""
core/external_api/desktop_api_planner.py
==========================================
NEMO Phase 22E — Desktop API Planning Integration

Integrates external API capabilities with NEMO's task planning layer.

Design:
- Provides `ApiCapabilitySelector` that evaluates whether an external API
  is the right capability for a goal vs. internal capabilities
- Returns ranked capability options with evidence and requirements
- DOES NOT modify ApplicationTaskPlanner (frozen)
- DOES NOT route every goal to an API
- Prefers internal capabilities when they satisfy the goal
- Reports ambiguity, missing credentials, or confirmation requirements

Capability selection priority:
  1. Internal desktop capabilities (if applicable)
  2. External API capabilities (if validated contract + evidence exists)
  3. Knowledge retrieval only (no action needed)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from core.external_api.api_capability_service import (
    ApiCapabilityService,
    ApiDiscoveryResult,
)
from core.external_api.contract_models import CapabilityCandidate

__all__ = [
    "CapabilityOption",
    "CapabilitySelectionResult",
    "ApiCapabilitySelector",
]

_log = logging.getLogger("orbit.external_api.desktop_api_planner")


# =============================================================================
# Candidate Field Extractors
# =============================================================================

def _candidate_catalog_id(candidate: CapabilityCandidate) -> str:
    if hasattr(candidate, "catalog_id") and getattr(candidate, "catalog_id"):
        return candidate.catalog_id
    if hasattr(candidate, "operation") and candidate.operation and candidate.operation.catalog_id:
        return candidate.operation.catalog_id
    if hasattr(candidate, "contract") and candidate.contract and candidate.contract.catalog_id:
        return candidate.contract.catalog_id
    return ""


def _candidate_evidence_trail(candidate: CapabilityCandidate) -> List[str]:
    if hasattr(candidate, "match_evidence") and getattr(candidate, "match_evidence"):
        return list(candidate.match_evidence)
    if hasattr(candidate, "evidence_trail") and getattr(candidate, "evidence_trail"):
        return list(candidate.evidence_trail)
    return []


# =============================================================================
# Capability Option & Selection Result
# =============================================================================

@dataclass
class CapabilityOption:
    """
    A ranked capability option for satisfying a goal.
    NEVER contains credentials or sensitive values.
    """

    capability_type: str  # "internal", "external_api", "knowledge_only"
    description: str
    confidence: float  # [0.0, 1.0]
    requires_confirmation: bool
    requires_credentials: bool
    evidence_summary: str  # human-readable rationale
    candidate: Optional[CapabilityCandidate] = None  # None for internal/knowledge
    discovery_result: Optional[ApiDiscoveryResult] = None  # None for non-api

    def to_dict(self) -> Dict[str, Any]:
        """Safe serialization containing no secret values."""
        return {
            "capability_type": self.capability_type,
            "description": self.description,
            "confidence": round(float(self.confidence), 4),
            "requires_confirmation": self.requires_confirmation,
            "requires_credentials": self.requires_credentials,
            "evidence_summary": self.evidence_summary,
            "candidate_operation_id": (
                self.candidate.operation.operation_id if self.candidate else None
            ),
            "candidate_catalog_id": (
                _candidate_catalog_id(self.candidate) if self.candidate else None
            ),
        }


@dataclass
class CapabilitySelectionResult:
    """
    Result of capability selection for a goal.
    NEVER contains credentials or sensitive values.
    """

    goal: str
    selected: Optional[CapabilityOption]  # best option, or None
    all_options: List[CapabilityOption]  # ranked list
    is_ambiguous: bool
    ambiguity_explanation: str
    recommended_next_step: str  # for planning/conversation layers

    def to_dict(self) -> Dict[str, Any]:
        """Safe serialization containing no secret values."""
        return {
            "goal": self.goal,
            "selected": self.selected.to_dict() if self.selected else None,
            "all_options": [opt.to_dict() for opt in self.all_options],
            "is_ambiguous": self.is_ambiguous,
            "ambiguity_explanation": self.ambiguity_explanation,
            "recommended_next_step": self.recommended_next_step,
        }


# =============================================================================
# ApiCapabilitySelector
# =============================================================================

class ApiCapabilitySelector:
    """
    Evaluates whether external API capabilities are appropriate for a goal.
    Used by the planning/conversation layer to augment capability selection.

    Does NOT replace ApplicationTaskPlanner — works alongside it.
    """

    def __init__(
        self,
        api_service: ApiCapabilityService,
        min_confidence_threshold: float = 0.40,  # higher than resolver's 0.30
    ) -> None:
        self._api_service = api_service
        self.min_confidence_threshold = min_confidence_threshold

    def evaluate_for_goal(
        self,
        goal: str,
        has_internal_capability: bool = False,  # caller signals if internal caps apply
    ) -> CapabilitySelectionResult:
        """
        Evaluate API capabilities for a goal.

        Returns CapabilitySelectionResult with ranked options.
        Returns empty options if no validated contract matches.
        Does NOT execute anything.
        """
        if not goal or not isinstance(goal, str) or not goal.strip():
            return CapabilitySelectionResult(
                goal=goal or "",
                selected=None,
                all_options=[],
                is_ambiguous=False,
                ambiguity_explanation="",
                recommended_next_step="No goal provided.",
            )

        discovery = self._api_service.discover(goal)

        # Build external API options
        api_options: List[CapabilityOption] = []
        if not discovery.insufficient_evidence and discovery.candidates:
            for cand in discovery.candidates:
                score = float(cand.score)
                if score < self.min_confidence_threshold:
                    continue

                pol = discovery.policy_results.get(cand.operation.operation_id)
                if pol is not None and not pol.policy_allowed:
                    # Policy denied operations are excluded from selection
                    continue

                req_conf = pol.requires_confirmation if pol else False
                req_cred = bool(cand.operation.security)
                evidence_trail = _candidate_evidence_trail(cand)
                evidence_summary = (
                    "; ".join(evidence_trail)
                    if evidence_trail
                    else f"Matched {cand.operation.summary or cand.operation.operation_id} (score: {score:.2f})"
                )

                option = CapabilityOption(
                    capability_type="external_api",
                    description=cand.operation.summary or cand.operation.operation_id,
                    confidence=max(0.0, min(1.0, score)),
                    requires_confirmation=req_conf,
                    requires_credentials=req_cred,
                    evidence_summary=evidence_summary,
                    candidate=cand,
                    discovery_result=discovery,
                )
                api_options.append(option)

        # Priority 1: Internal desktop capabilities take precedence when present
        if has_internal_capability:
            internal_option = CapabilityOption(
                capability_type="internal",
                description=f"Internal desktop capability for '{goal}'",
                confidence=0.95,
                requires_confirmation=False,
                requires_credentials=False,
                evidence_summary="Internal desktop capability takes priority for local actions.",
                candidate=None,
                discovery_result=None,
            )
            all_options = [internal_option] + api_options
            return CapabilitySelectionResult(
                goal=goal,
                selected=internal_option,
                all_options=all_options,
                is_ambiguous=False,
                ambiguity_explanation="",
                recommended_next_step="Proceed with internal desktop execution.",
            )

        # Priority 2: External API capabilities
        if not api_options:
            return CapabilitySelectionResult(
                goal=goal,
                selected=None,
                all_options=[],
                is_ambiguous=False,
                ambiguity_explanation="",
                recommended_next_step="No API capability found; fallback to knowledge retrieval or user clarification.",
            )

        # Check for ambiguity among API options
        is_ambiguous = discovery.is_ambiguous or (
            len(api_options) > 1
            and abs(api_options[0].confidence - api_options[1].confidence) < 0.05
        )

        if is_ambiguous:
            explanation = (
                f"Multiple API candidates match closely ("
                f"{api_options[0].candidate.operation.operation_id if api_options[0].candidate else 'op1'} vs "
                f"{api_options[1].candidate.operation.operation_id if api_options[1].candidate else 'op2'}"
                f") — clarification needed."
            )
            return CapabilitySelectionResult(
                goal=goal,
                selected=api_options[0],
                all_options=api_options,
                is_ambiguous=True,
                ambiguity_explanation=explanation,
                recommended_next_step="Clarify goal with user: multiple API capabilities match.",
            )

        selected = api_options[0]
        if selected.requires_confirmation:
            next_step = "Prompt user for confirmation before executing API call."
        elif selected.requires_credentials:
            next_step = "Verify credential availability before executing API call."
        else:
            next_step = "Execute external API operation."

        return CapabilitySelectionResult(
            goal=goal,
            selected=selected,
            all_options=api_options,
            is_ambiguous=False,
            ambiguity_explanation="",
            recommended_next_step=next_step,
        )

    def is_api_goal(
        self,
        goal: str,
    ) -> bool:
        """
        Quick check: does this goal have a matching external API capability?
        Returns False if no validated contracts or insufficient evidence.
        """
        if not goal or not isinstance(goal, str) or not goal.strip():
            return False

        discovery = self._api_service.discover(goal)
        if discovery.insufficient_evidence or not discovery.candidates:
            return False

        for cand in discovery.candidates:
            if float(cand.score) >= self.min_confidence_threshold:
                pol = discovery.policy_results.get(cand.operation.operation_id)
                if pol is None or pol.policy_allowed:
                    return True

        return False
