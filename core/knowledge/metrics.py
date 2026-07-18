"""
core/knowledge/metrics.py
==========================
KnowledgeMetrics — rolling counters and averages for the Knowledge Engine.

Design rules
------------
* Mutable — updated by KnowledgeEngine after every acquire() call.
* reset() clears all counters (useful for testing).
* to_dict() is JSON-serialisable.
* No secrets, no provider references.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict

from core.knowledge.package import KnowledgeAcquisitionReport, KnowledgePackage

__all__ = ["KnowledgeMetrics"]


@dataclass
class KnowledgeMetrics:
    """
    Rolling runtime metrics for the Knowledge Engine.

    Tracks:
    - Total requests and packages produced
    - Graph node/edge counts (cumulative)
    - Claims, evidence, conflicts, citations (cumulative)
    - Average quality, confidence, and acquisition time
    - Per-source usage counts
    """

    knowledge_requests:    int   = 0
    knowledge_packages:    int   = 0
    graph_nodes:           int   = 0     # cumulative across all packages
    graph_edges:           int   = 0     # cumulative across all packages
    total_claims:          int   = 0
    total_evidence:        int   = 0
    total_conflicts:       int   = 0
    total_citations:       int   = 0
    _quality_sum:          float = 0.0
    _confidence_sum:       float = 0.0
    _acquisition_time_sum: float = 0.0
    source_usage:          Dict[str, int] = field(default_factory=dict)

    # ── Derived properties ────────────────────────────────────────────────────

    @property
    def avg_quality(self) -> float:
        if self.knowledge_packages == 0:
            return 0.0
        return self._quality_sum / self.knowledge_packages

    @property
    def avg_confidence(self) -> float:
        if self.knowledge_packages == 0:
            return 0.0
        return self._confidence_sum / self.knowledge_packages

    @property
    def avg_acquisition_time_ms(self) -> float:
        if self.knowledge_requests == 0:
            return 0.0
        return self._acquisition_time_sum / self.knowledge_requests

    # ── Mutation ──────────────────────────────────────────────────────────────

    def record(
        self,
        package: KnowledgePackage,
        report:  KnowledgeAcquisitionReport,
    ) -> None:
        """
        Update all counters from a completed acquisition.

        Called by KnowledgeEngine after every successful acquire().

        Parameters
        ----------
        package : KnowledgePackage
            The produced package.
        report : KnowledgeAcquisitionReport
            The internal acquisition diagnostics.
        """
        self.knowledge_requests    += 1
        self.knowledge_packages    += 1
        self.total_claims          += len(package.claims)
        self.total_evidence        += len(package.supporting_evidence)
        self.total_conflicts       += len(package.conflicts)
        self.total_citations       += len(package.citations)
        self._quality_sum          += package.knowledge_quality.score
        self._confidence_sum       += package.confidence
        self._acquisition_time_sum += package.analysis_time_ms

        # Graph counters
        snap = package.graph_snapshot
        if snap:
            self.graph_nodes += snap.get("node_count", 0)
            self.graph_edges += snap.get("edge_count", 0)

        # Source usage
        for src, count in package.source_breakdown.items():
            self.source_usage[src] = self.source_usage.get(src, 0) + count

    def record_failed_request(self) -> None:
        """Record a request that did not produce a package (e.g. engine disabled)."""
        self.knowledge_requests += 1

    def reset(self) -> None:
        """Reset all counters to zero."""
        self.knowledge_requests    = 0
        self.knowledge_packages    = 0
        self.graph_nodes           = 0
        self.graph_edges           = 0
        self.total_claims          = 0
        self.total_evidence        = 0
        self.total_conflicts       = 0
        self.total_citations       = 0
        self._quality_sum          = 0.0
        self._confidence_sum       = 0.0
        self._acquisition_time_sum = 0.0
        self.source_usage          = {}

    # ── Serialization ─────────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable snapshot of current metrics."""
        return {
            "knowledge_requests":       self.knowledge_requests,
            "knowledge_packages":       self.knowledge_packages,
            "graph_nodes":              self.graph_nodes,
            "graph_edges":              self.graph_edges,
            "total_claims":             self.total_claims,
            "total_evidence":           self.total_evidence,
            "total_conflicts":          self.total_conflicts,
            "total_citations":          self.total_citations,
            "avg_quality":              round(self.avg_quality, 4),
            "avg_confidence":           round(self.avg_confidence, 4),
            "avg_acquisition_time_ms":  round(self.avg_acquisition_time_ms, 3),
            "source_usage":             dict(self.source_usage),
        }

    def __repr__(self) -> str:
        return (
            f"KnowledgeMetrics("
            f"requests={self.knowledge_requests}, "
            f"packages={self.knowledge_packages}, "
            f"claims={self.total_claims}, "
            f"avg_quality={self.avg_quality:.2f})"
        )
