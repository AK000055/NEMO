"""
ORBIT — core/model_routing/result.py
======================================
ModelRoutingResult — immutable typed routing decision.
FallbackCandidate  — ordered fallback option.
RejectedCandidate  — rejected candidate with sanitized reason.

Design rules
------------
* All dataclasses are frozen — immutable after construction.
* Rejection reasons are sanitized — no API keys or auth data.
* Failure results via ModelRoutingResult.failure() static factory.
* Fallback candidates are ordered (ordering matters for routing).
* No duplicate providers+models in fallback_candidates.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from core.models.descriptor import ModelDescriptor


def _sanitize_reason(reason: str) -> str:
    """Redact any credential-looking strings from a reason string."""
    reason = re.sub(r"nvapi-[A-Za-z0-9_\-]{8,}", "nvapi-[REDACTED]", reason)
    reason = re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "sk-[REDACTED]", reason)
    reason = re.sub(r"Bearer\s+[A-Za-z0-9_\-\.]{8,}", "Bearer [REDACTED]", reason)
    return reason


@dataclass(frozen=True)
class FallbackCandidate:
    """
    An ordered fallback option if the primary selection fails.

    Attributes
    ----------
    provider : str
    model_id : str
    score    : float  — routing score [0.0, 1.0]
    rank     : int    — position in fallback queue (1 = first fallback)
    """
    provider: str
    model_id: str
    score:    float
    rank:     int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rank":     self.rank,
            "provider": self.provider,
            "model_id": self.model_id,
            "score":    round(self.score, 4),
        }


@dataclass(frozen=True)
class RejectedCandidate:
    """
    A model evaluated but rejected by a hard filter.

    Attributes
    ----------
    provider         : str
    model_id         : str
    rejection_reason : str — sanitized (no secrets)
    """
    provider:         str
    model_id:         str
    rejection_reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider":         self.provider,
            "model_id":         self.model_id,
            "rejection_reason": _sanitize_reason(self.rejection_reason),
        }


@dataclass(frozen=True)
class ModelRoutingResult:
    """
    Immutable result of a model routing decision.

    Use ModelRoutingResult.failure() to create a failed result.
    """
    success:              bool
    provider:             Optional[str]
    model_id:             Optional[str]
    descriptor:           Optional["ModelDescriptor"]
    score:                float
    reason:               str
    fallback_candidates:  Tuple[FallbackCandidate, ...]  = ()
    rejected_candidates:  Tuple[RejectedCandidate, ...]  = ()
    policy_name:          str                            = "default"
    routing_latency_s:    float                          = 0.0
    request_id:           str                            = ""
    timestamp:            float                          = field(default_factory=time.time)

    @staticmethod
    def failure(
        reason:              str,
        request_id:          str = "",
        routing_latency_s:   float = 0.0,
        rejected_candidates: Tuple[RejectedCandidate, ...] = (),
        policy_name:         str = "default",
    ) -> "ModelRoutingResult":
        """Create a failed routing result."""
        return ModelRoutingResult(
            success              = False,
            provider             = None,
            model_id             = None,
            descriptor           = None,
            score                = 0.0,
            reason               = _sanitize_reason(reason),
            fallback_candidates  = (),
            rejected_candidates  = rejected_candidates,
            policy_name          = policy_name,
            routing_latency_s    = routing_latency_s,
            request_id           = request_id,
            timestamp            = time.time(),
        )

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable summary."""
        return {
            "success":             self.success,
            "provider":            self.provider,
            "model_id":            self.model_id,
            "score":               round(self.score, 4),
            "reason":              self.reason,
            "policy_name":         self.policy_name,
            "routing_latency_ms":  round(self.routing_latency_s * 1000, 2),
            "request_id":          self.request_id,
            "timestamp":           self.timestamp,
            "fallback_candidates": [f.to_dict() for f in self.fallback_candidates],
            "rejected_candidates": [r.to_dict() for r in self.rejected_candidates],
        }

    def __repr__(self) -> str:
        if self.success:
            return (
                f"<ModelRoutingResult SUCCESS "
                f"provider={self.provider!r} model={self.model_id!r} "
                f"score={self.score:.3f}>"
            )
        return f"<ModelRoutingResult FAILURE reason={self.reason!r}>"
