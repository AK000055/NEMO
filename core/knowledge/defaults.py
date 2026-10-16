"""
core/knowledge/defaults.py
===========================
KnowledgeSource enum, SourceCapabilities, and all compile-time
constants used by the Knowledge Core pipeline.

Design rules
------------
* No network I/O, no provider credentials, no secrets.
* SOURCE_CAPABILITIES is a static registry — future adapters
  add entries here, not in engine.py.
* All thresholds are conservative defaults overridden by config.json.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Dict

__all__ = [
    "KnowledgeSource",
    "SourceCapabilities",
    "SOURCE_CAPABILITIES",
    # Thresholds
    "DEFAULT_QUALITY_THRESHOLD",
    "DEFAULT_MIN_CONFIDENCE",
    "DEFAULT_MAX_CLAIMS",
    "DEFAULT_DUPLICATE_THRESHOLD",
    "DEFAULT_OUTDATED_RECENCY",
    "NORMALIZATION_VERSION",
    "EVALUATION_VERSION",
    # Keyword tables
    "CONTRADICTION_PAIRS",
    "DECOMPOSITION_PATTERNS",
    "SENSITIVE_KEYS",
]


# ══════════════════════════════════════════════════════════════════════════════
# KnowledgeSource
# ══════════════════════════════════════════════════════════════════════════════

class KnowledgeSource(str, Enum):
    """
    Provider-independent source taxonomy.

    Only MEMORY and CONTEXT are implemented in Phase 10A.
    All other sources are explicitly unsupported until Phase 10B.
    """
    MEMORY      = "memory"
    CONTEXT     = "context"
    WEB         = "web"          # Phase 10B
    DOCUMENT    = "document"     # Phase 10B
    LOCAL_FILES = "local_files"  # Phase 10B
    VISION      = "vision"       # Phase 10B
    API         = "api"          # Phase 10B

    def label(self) -> str:
        return self.value.replace("_", " ").title()

    def is_supported(self) -> bool:
        """Return True if this source has a Phase 10A or 10B adapter."""
        return self in (
            KnowledgeSource.MEMORY,
            KnowledgeSource.CONTEXT,
            KnowledgeSource.DOCUMENT,
            KnowledgeSource.LOCAL_FILES,
            KnowledgeSource.API,
        )


# ══════════════════════════════════════════════════════════════════════════════
# SourceCapabilities  (Improvement 4)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class SourceCapabilities:
    """
    Static capability metadata for a KnowledgeSource.

    Attributes
    ----------
    supports_recency : bool
        Source can distinguish recent vs. stale evidence.
    supports_citations : bool
        Source provides citable references.
    supports_conflict_analysis : bool
        Source is suitable for multi-source conflict checking.
    supports_incremental_updates : bool
        Evidence from this source can be updated incrementally.
    """
    supports_recency:             bool
    supports_citations:           bool
    supports_conflict_analysis:   bool
    supports_incremental_updates: bool

    def to_dict(self) -> Dict[str, bool]:
        return {
            "supports_recency":             self.supports_recency,
            "supports_citations":           self.supports_citations,
            "supports_conflict_analysis":   self.supports_conflict_analysis,
            "supports_incremental_updates": self.supports_incremental_updates,
        }


# Static registry — Phase 10B adapters add entries here.
SOURCE_CAPABILITIES: Dict[KnowledgeSource, SourceCapabilities] = {
    KnowledgeSource.MEMORY:      SourceCapabilities(True,  False, True,  True),
    KnowledgeSource.CONTEXT:     SourceCapabilities(True,  False, False, False),
    KnowledgeSource.WEB:         SourceCapabilities(True,  True,  True,  False),
    KnowledgeSource.DOCUMENT:    SourceCapabilities(False, True,  True,  False),
    KnowledgeSource.LOCAL_FILES: SourceCapabilities(False, False, False, False),
    KnowledgeSource.VISION:      SourceCapabilities(True,  False, False, False),
    KnowledgeSource.API:         SourceCapabilities(True,  True,  False, True),
}


# ══════════════════════════════════════════════════════════════════════════════
# Processing constants
# ══════════════════════════════════════════════════════════════════════════════

#: Overall quality below this → CognitiveFeedback.action = "research_later"
DEFAULT_QUALITY_THRESHOLD: float = 0.30

#: Evidence items below this confidence are filtered from synthesis output.
DEFAULT_MIN_CONFIDENCE: float = 0.20

#: Maximum KnowledgeClaims in one KnowledgePackage.
DEFAULT_MAX_CLAIMS: int = 10

#: Jaccard token similarity at or above this → DUPLICATE conflict.
DEFAULT_DUPLICATE_THRESHOLD: float = 0.80

#: Recency score below this → OUTDATED conflict.
DEFAULT_OUTDATED_RECENCY: float = 0.20

#: Version strings stamped on every EvidenceItem during processing.
NORMALIZATION_VERSION: str = "1.0"
EVALUATION_VERSION:    str = "1.0"


# ══════════════════════════════════════════════════════════════════════════════
# Sensitive key set — mirrors MemoryEngine._is_sensitive() pattern
# ══════════════════════════════════════════════════════════════════════════════

SENSITIVE_KEYS: frozenset = frozenset({
    "password", "passwd", "api_key", "apikey", "secret", "token",
    "auth", "credential", "private_key", "access_key", "client_secret",
    "authorization", "bearer", "key", "pass",
})


# ══════════════════════════════════════════════════════════════════════════════
# Contradiction keyword pairs
# ══════════════════════════════════════════════════════════════════════════════

#: Pairs of antonym tokens used by ConflictDetector for contradiction detection.
#: If claim A contains word[0] and claim B contains word[1] (or vice versa),
#: they are flagged as a potential contradiction.
CONTRADICTION_PAIRS: tuple = (
    ("yes", "no"),
    ("true", "false"),
    ("enable", "disable"),
    ("enabled", "disabled"),
    ("support", "unsupport"),
    ("supports", "not supports"),
    ("available", "unavailable"),
    ("exists", "not exists"),
    ("found", "not found"),
    ("present", "absent"),
    ("success", "failure"),
    ("works", "fails"),
    ("correct", "incorrect"),
    ("valid", "invalid"),
    ("allows", "blocks"),
    ("allowed", "blocked"),
    ("faster", "slower"),
    ("better", "worse"),
    ("higher", "lower"),
    ("increase", "decrease"),
)


# ══════════════════════════════════════════════════════════════════════════════
# KnowledgePlanner decomposition patterns
# ══════════════════════════════════════════════════════════════════════════════

#: Ordered list of (trigger_keywords, sub_question_templates).
#: KnowledgePlanner scans these in order — first match wins.
#: Templates use {goal} as a placeholder for the original request text.
DECOMPOSITION_PATTERNS: tuple = (
    # compare X and Y
    (
        ("compare", "versus", " vs ", "difference between", "pros and cons"),
        (
            "What are the key capabilities and strengths of the first option?",
            "What are the key capabilities and strengths of the second option?",
            "What are the main differences and trade-offs between them?",
            "Which option is recommended and why?",
        ),
    ),
    # how to / steps
    (
        ("how to", "how do i", "how can i", "steps to", "guide to", "tutorial"),
        (
            "What are the prerequisites and requirements?",
            "What are the step-by-step actions needed?",
            "How can the result be verified or tested?",
        ),
    ),
    # build / create / implement / develop
    (
        ("build", "create", "implement", "develop", "make", "write", "design"),
        (
            "What are the requirements and constraints?",
            "What is the recommended architecture or design?",
            "What are the implementation steps?",
            "How should the result be tested or validated?",
        ),
    ),
    # find / search / locate
    (
        ("find", "search", "locate", "look for", "discover", "identify"),
        (
            "What are the exact criteria or characteristics to look for?",
            "Which sources or locations are most likely to have this information?",
        ),
    ),
    # explain / describe / what is
    (
        ("explain", "describe", "what is", "what are", "define", "definition of"),
        (
            "What is the precise definition or description?",
            "What are the main use cases or applications?",
        ),
    ),
    # why / reason / cause
    (
        ("why", "reason", "cause", "because", "explain why"),
        (
            "What is the root cause or primary reason?",
            "What are the broader implications or consequences?",
        ),
    ),
    # analyse / evaluate / assess / review
    (
        ("analyse", "analyze", "evaluate", "assess", "review", "audit", "check"),
        (
            "What are the key dimensions to evaluate?",
            "What evidence supports each dimension?",
            "What is the overall assessment and recommendation?",
        ),
    ),
)
