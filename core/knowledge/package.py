"""
core/knowledge/package.py
==========================
All immutable data structures that flow through the Knowledge Core pipeline.

Exports
-------
KnowledgeState          — EvidenceItem lifecycle enum
KnowledgeProvenance     — per-claim origin record
EvidenceItem            — single normalised piece of evidence
ConfidenceSnapshot      — per-stage confidence record
KnowledgeClaim          — synthesised claim with provenance
KnowledgeQuality        — completeness assessment (separate from confidence)
KnowledgePackage        — final output of the Knowledge Engine
KnowledgeAcquisitionReport — internal diagnostics (not in to_dict)

Design rules
------------
* Every exported class is immutable (frozen dataclass or str Enum).
* to_dict() on every dataclass produces a JSON-serialisable dict.
* No secrets, API keys, provider credentials, or model names.
* No network calls, no I/O, no side effects.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Tuple

from core.knowledge.defaults import KnowledgeSource

__all__ = [
    "KnowledgeState",
    "KnowledgeProvenance",
    "EvidenceItem",
    "ConfidenceSnapshot",
    "KnowledgeClaim",
    "KnowledgeQuality",
    "KnowledgePackage",
    "KnowledgeAcquisitionReport",
]


# ══════════════════════════════════════════════════════════════════════════════
# KnowledgeState  (Improvement 3)
# ══════════════════════════════════════════════════════════════════════════════

class KnowledgeState(str, Enum):
    """
    Lifecycle position of an EvidenceItem through the processing pipeline.

    Transitions
    -----------
    RAW → NORMALIZED → EVALUATED → CONFLICT_ANALYZED → SYNTHESIZED

    Every transition is logged by its processing stage.
    Future debugging and reflection can filter items by state.
    """
    RAW               = "raw"
    NORMALIZED        = "normalized"
    EVALUATED         = "evaluated"
    CONFLICT_ANALYZED = "conflict_analyzed"
    SYNTHESIZED       = "synthesized"

    def label(self) -> str:
        return self.value.replace("_", " ").title()


# ══════════════════════════════════════════════════════════════════════════════
# KnowledgeProvenance  (Improvement 1)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class KnowledgeProvenance:
    """
    Immutable per-claim origin record.

    Attached to every KnowledgeClaim so that future Reflection can answer
    "where did this knowledge come from?" without traversing the full graph.

    Attributes
    ----------
    origin_source : KnowledgeSource
        The source type that produced the raw evidence.
    derived_from : tuple[str, ...]
        EvidenceItem.id values that contributed to this claim.
    acquisition_timestamp : float
        Unix timestamp when the evidence was first acquired.
    normalization_version : str
        Version of the EvidenceNormalizer that processed the evidence.
    evaluation_version : str
        Version of the EvidenceEvaluator that scored the evidence.
    confidence_reason : str
        Human-readable explanation for the claim's confidence value.
    """
    origin_source:          KnowledgeSource
    derived_from:           Tuple[str, ...]
    acquisition_timestamp:  float
    normalization_version:  str
    evaluation_version:     str
    confidence_reason:      str

    def __post_init__(self) -> None:
        object.__setattr__(self, "derived_from", tuple(self.derived_from))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "origin_source":          self.origin_source.value,
            "derived_from":           list(self.derived_from),
            "acquisition_timestamp":  self.acquisition_timestamp,
            "normalization_version":  self.normalization_version,
            "evaluation_version":     self.evaluation_version,
            "confidence_reason":      self.confidence_reason,
        }


# ══════════════════════════════════════════════════════════════════════════════
# EvidenceItem  (with KnowledgeState — Improvement 3)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class EvidenceItem:
    """
    A single normalised piece of evidence from one source.

    Immutable. Produced by adapters, normalised by EvidenceNormalizer,
    scored by EvidenceEvaluator, annotated by ConflictDetector.

    Attributes
    ----------
    id : str
        Unique identifier (12-char UUID fragment).
    source : KnowledgeSource
        Which source type this evidence came from.
    title : str
        Short descriptive title.
    content : str
        The evidence text.
    citation : str
        Citable reference (empty string if not available).
    timestamp : float
        Unix time when the evidence was acquired, or 0 if unknown.
    confidence : float
        Certainty score in [0.0, 1.0].
    authority_score : float
        Source authority score in [0.0, 1.0].
    recency_score : float
        How recent this evidence is in [0.0, 1.0].
    state : KnowledgeState
        Current lifecycle position of this item.
    metadata : dict
        Sanitized caller-supplied data. No secrets.
    """
    id:              str
    source:          KnowledgeSource
    title:           str
    content:         str
    citation:        str
    timestamp:       float
    confidence:      float
    authority_score: float
    recency_score:   float
    state:           KnowledgeState
    metadata:        Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadata", dict(self.metadata))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id":              self.id,
            "source":          self.source.value,
            "title":           self.title,
            "content":         self.content[:200],   # truncate for safety
            "citation":        self.citation,
            "timestamp":       self.timestamp,
            "confidence":      round(self.confidence, 4),
            "authority_score": round(self.authority_score, 4),
            "recency_score":   round(self.recency_score, 4),
            "state":           self.state.value,
        }

    @staticmethod
    def make_id() -> str:
        return str(uuid.uuid4())[:12]


# ══════════════════════════════════════════════════════════════════════════════
# ConfidenceSnapshot  (Improvement 2)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class ConfidenceSnapshot:
    """
    Per-stage confidence record used to build confidence_history.

    Each processing stage appends one snapshot so the history is traceable.

    Attributes
    ----------
    stage : str
        Pipeline stage name: "acquisition" | "evaluation" | "conflict" | "synthesis".
    value : float
        Confidence value at this stage, in [0.0, 1.0].
    reason : str
        Human-readable explanation for this confidence value.
    """
    stage:  str
    value:  float
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage":  self.stage,
            "value":  round(self.value, 4),
            "reason": self.reason,
        }


# ══════════════════════════════════════════════════════════════════════════════
# KnowledgeClaim  (with provenance — Improvement 1)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class KnowledgeClaim:
    """
    A synthesised assertion extracted from one or more EvidenceItems.

    Attributes
    ----------
    claim : str
        The claim statement.
    supporting_ids : tuple[str, ...]
        EvidenceItem.id values that support this claim.
    confidence : float
        Aggregate certainty of the claim, in [0.0, 1.0].
    source : KnowledgeSource
        Dominant source type for this claim.
    provenance : KnowledgeProvenance
        Full origin record for auditability.
    """
    claim:          str
    supporting_ids: Tuple[str, ...]
    confidence:     float
    source:         KnowledgeSource
    provenance:     KnowledgeProvenance

    def __post_init__(self) -> None:
        object.__setattr__(self, "supporting_ids", tuple(self.supporting_ids))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "claim":          self.claim,
            "supporting_ids": list(self.supporting_ids),
            "confidence":     round(self.confidence, 4),
            "source":         self.source.value,
            "provenance":     self.provenance.to_dict(),
        }


# ══════════════════════════════════════════════════════════════════════════════
# KnowledgeQuality  (with coverage_ratio — Improvement 5)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class KnowledgeQuality:
    """
    Completeness assessment for a KnowledgePackage.

    SEPARATE from confidence:
    - confidence  = certainty of what is known
    - quality     = completeness of knowledge gathered

    Example:
        confidence = 0.95   (what we found, we are sure about)
        quality    = 0.30   (only one source contributed)

    Attributes
    ----------
    score : float
        Overall completeness in [0.0, 1.0].
    coverage_ratio : float
        available_sources / required_sources in [0.0, 1.0].  (Improvement 5)
    source_count : int
        Number of distinct sources that contributed evidence.
    evidence_count : int
        Total EvidenceItems before deduplication.
    claim_count : int
        Number of KnowledgeClaims extracted.
    conflict_count : int
        Number of detected conflicts.
    missing_count : int
        Number of required sources that returned 0 items.
    reason : str
        Human-readable explanation.
    """
    score:          float
    coverage_ratio: float
    source_count:   int
    evidence_count: int
    claim_count:    int
    conflict_count: int
    missing_count:  int
    reason:         str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "score":          round(self.score, 4),
            "coverage_ratio": round(self.coverage_ratio, 4),
            "source_count":   self.source_count,
            "evidence_count": self.evidence_count,
            "claim_count":    self.claim_count,
            "conflict_count": self.conflict_count,
            "missing_count":  self.missing_count,
            "reason":         self.reason,
        }


# ══════════════════════════════════════════════════════════════════════════════
# KnowledgePackage  (with confidence_history + reflection_notes)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class KnowledgePackage:
    """
    Final immutable output of the Knowledge Engine.

    Consumed by:
    - CognitiveStrategyEngine.feedback()
    - Decision Router
    - Autonomous Planner
    - Future Reflection Engine (via reflection_notes)

    Attributes
    ----------
    package_id : str
        Unique identifier (12-char UUID fragment).
    summary : str
        One-sentence human-readable summary.
    claims : tuple[KnowledgeClaim, ...]
        Synthesised knowledge claims (max DEFAULT_MAX_CLAIMS).
    supporting_evidence : tuple[EvidenceItem, ...]
        Normalised evidence items that underpinned the claims.
    conflicts : tuple[dict, ...]
        Detected conflict descriptors (never empty if conflicts exist).
    confidence : float
        Final certainty score in [0.0, 1.0].
    confidence_history : tuple[ConfidenceSnapshot, ...]
        Per-stage confidence trail for explainability.  (Improvement 2)
    knowledge_quality : KnowledgeQuality
        Completeness assessment.
    citations : tuple[str, ...]
        Citable references (empty when no adapter supports citations).
    missing_information : tuple[str, ...]
        Descriptions of knowledge gaps.
    recommended_next_step : str
        Advisory for Decision Router / Planner.
    analysis_time_ms : float
        Wall-clock time to produce this package.
    source_breakdown : dict
        KnowledgeSource.value → item count.
    graph_snapshot : dict
        Snapshot from the internal KnowledgeGraph.
    reflection_notes : tuple[str, ...]
        Reserved for future Reflection Engine. Always () in Phase 10A. (Improvement 10)
    metadata : dict
        Caller-supplied pass-through. No secrets.
    """
    package_id:            str
    summary:               str
    claims:                Tuple[KnowledgeClaim, ...]
    supporting_evidence:   Tuple[EvidenceItem, ...]
    conflicts:             Tuple[Dict[str, Any], ...]
    confidence:            float
    confidence_history:    Tuple[ConfidenceSnapshot, ...]
    knowledge_quality:     KnowledgeQuality
    citations:             Tuple[str, ...]
    missing_information:   Tuple[str, ...]
    recommended_next_step: str
    analysis_time_ms:      float
    source_breakdown:      Dict[str, int]
    graph_snapshot:        Dict[str, Any]
    reflection_notes:      Tuple[str, ...]           # always () — Improvement 10
    metadata:              Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "claims",              tuple(self.claims))
        object.__setattr__(self, "supporting_evidence", tuple(self.supporting_evidence))
        object.__setattr__(self, "conflicts",           tuple(self.conflicts))
        object.__setattr__(self, "confidence_history",  tuple(self.confidence_history))
        object.__setattr__(self, "citations",           tuple(self.citations))
        object.__setattr__(self, "missing_information", tuple(self.missing_information))
        object.__setattr__(self, "reflection_notes",    tuple(self.reflection_notes))
        object.__setattr__(self, "source_breakdown",    dict(self.source_breakdown))
        object.__setattr__(self, "graph_snapshot",      dict(self.graph_snapshot))
        object.__setattr__(self, "metadata",            dict(self.metadata))

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable summary. No secrets."""
        return {
            "package_id":            self.package_id,
            "summary":               self.summary,
            "confidence":            round(self.confidence, 4),
            "confidence_history":    [s.to_dict() for s in self.confidence_history],
            "knowledge_quality":     self.knowledge_quality.to_dict(),
            "claims":                [c.to_dict() for c in self.claims],
            "conflicts":             list(self.conflicts),
            "citations":             list(self.citations),
            "missing_information":   list(self.missing_information),
            "recommended_next_step": self.recommended_next_step,
            "analysis_time_ms":      round(self.analysis_time_ms, 3),
            "source_breakdown":      self.source_breakdown,
            "evidence_count":        len(self.supporting_evidence),
            "reflection_notes":      list(self.reflection_notes),
        }

    @staticmethod
    def make_id() -> str:
        return str(uuid.uuid4())[:12]


# ══════════════════════════════════════════════════════════════════════════════
# KnowledgeAcquisitionReport  (Improvement 8 — internal only)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class KnowledgeAcquisitionReport:
    """
    Internal diagnostics produced by KnowledgeEngine.acquire().

    NOT included in KnowledgePackage.to_dict().
    Consumed by KnowledgeMetrics.record_acquisition() and verbose logging.

    Attributes
    ----------
    requested_sources : List[KnowledgeSource]
        All sources the engine attempted to use.
    successful_sources : List[KnowledgeSource]
        Sources that returned at least one EvidenceItem.
    unsupported_sources : List[KnowledgeSource]
        Sources with no Phase 10A adapter.
    failed_sources : List[KnowledgeSource]
        Sources whose adapter raised an exception.
    total_time_ms : float
        Wall-clock acquisition time in milliseconds.
    evidence_generated : int
        Total EvidenceItems returned (pre-normalization).
    """
    requested_sources:   List[KnowledgeSource]
    successful_sources:  List[KnowledgeSource]
    unsupported_sources: List[KnowledgeSource]
    failed_sources:      List[KnowledgeSource]
    total_time_ms:       float
    evidence_generated:  int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "requested_sources":   [s.value for s in self.requested_sources],
            "successful_sources":  [s.value for s in self.successful_sources],
            "unsupported_sources": [s.value for s in self.unsupported_sources],
            "failed_sources":      [s.value for s in self.failed_sources],
            "total_time_ms":       round(self.total_time_ms, 3),
            "evidence_generated":  self.evidence_generated,
        }
