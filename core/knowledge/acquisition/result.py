"""
core/knowledge/acquisition/result.py
======================================
AcquisitionResult — structured output of AcquisitionManager.run().

Immutable. Carries the merged EvidenceItems plus full acquisition diagnostics.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

from core.knowledge.package  import EvidenceItem, KnowledgeAcquisitionReport
from core.knowledge.defaults import KnowledgeSource

__all__ = ["AcquisitionResult"]


@dataclass(frozen=True)
class AcquisitionResult:
    """
    Immutable output of a single AcquisitionManager.run() call.

    Attributes
    ----------
    result_id : str
        Unique 12-char identifier for this acquisition run.
    items : tuple[EvidenceItem, ...]
        All EvidenceItems gathered across all successful adapters.
    report : KnowledgeAcquisitionReport
        Structured report with source-level success/failure accounting.
    adapter_timings : dict[str, float]
        Wall-clock time per adapter in milliseconds.
    adapter_failures : dict[str, str]
        Adapter name → error message for each failed adapter.
    adapter_evidence_counts : dict[str, int]
        Evidence items produced per adapter.
    parallel_used : bool
        True if parallel execution was used.
    total_time_ms : float
        Total wall-clock time for the full acquisition run.
    """
    result_id:               str
    items:                   Tuple[EvidenceItem, ...]
    report:                  KnowledgeAcquisitionReport
    adapter_timings:         Dict[str, float]
    adapter_failures:        Dict[str, str]
    adapter_evidence_counts: Dict[str, int]
    parallel_used:           bool
    total_time_ms:           float

    def __post_init__(self) -> None:
        # Coerce mutable containers to ensure immutability
        object.__setattr__(self, "items",                   tuple(self.items))
        object.__setattr__(self, "adapter_timings",         dict(self.adapter_timings))
        object.__setattr__(self, "adapter_failures",        dict(self.adapter_failures))
        object.__setattr__(self, "adapter_evidence_counts", dict(self.adapter_evidence_counts))

    # ── Convenience helpers ───────────────────────────────────────────────────

    def items_list(self) -> List[EvidenceItem]:
        """Return items as a mutable list (for pipeline compatibility)."""
        return list(self.items)

    @property
    def success_count(self) -> int:
        """Number of adapters that produced at least one item."""
        return sum(1 for v in self.adapter_evidence_counts.values() if v > 0)

    @property
    def failure_count(self) -> int:
        """Number of adapters that failed."""
        return len(self.adapter_failures)

    @property
    def total_evidence(self) -> int:
        """Total evidence items across all adapters."""
        return len(self.items)

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable summary for CLI and logging."""
        return {
            "result_id":               self.result_id,
            "total_evidence":          self.total_evidence,
            "parallel_used":           self.parallel_used,
            "total_time_ms":           round(self.total_time_ms, 3),
            "adapter_timings":         {k: round(v, 3) for k, v in self.adapter_timings.items()},
            "adapter_failures":        dict(self.adapter_failures),
            "adapter_evidence_counts": dict(self.adapter_evidence_counts),
            "success_count":           self.success_count,
            "failure_count":           self.failure_count,
        }

    @staticmethod
    def make_id() -> str:
        return str(uuid.uuid4())[:12]

    @staticmethod
    def empty(total_time_ms: float = 0.0) -> "AcquisitionResult":
        """Return a minimal empty result for failure/disabled cases."""
        return AcquisitionResult(
            result_id               = AcquisitionResult.make_id(),
            items                   = (),
            report                  = KnowledgeAcquisitionReport(
                requested_sources   = [],
                successful_sources  = [],
                unsupported_sources = [],
                failed_sources      = [],
                total_time_ms       = total_time_ms,
                evidence_generated  = 0,
            ),
            adapter_timings         = {},
            adapter_failures        = {},
            adapter_evidence_counts = {},
            parallel_used           = False,
            total_time_ms           = total_time_ms,
        )
