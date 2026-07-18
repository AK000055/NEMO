"""
core/knowledge/request.py
==========================
KnowledgeRequest — immutable, provider-independent knowledge acquisition request.

Design rules
------------
* Fully serialisable.
* No secrets, no models, no provider names.
* No network calls, no I/O.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Tuple

from core.knowledge.defaults import KnowledgeSource

__all__ = ["KnowledgeRequest"]


@dataclass(frozen=True)
class KnowledgeRequest:
    """
    Immutable, provider-independent specification of a knowledge acquisition task.

    Created by KnowledgeEngine.acquire() from the raw goal text and intent.
    Passed to each SourceAdapter.

    Attributes
    ----------
    request_id : str
        Unique identifier (12-char UUID fragment).
    goal : str
        Original user request text.
    sub_questions : tuple[str, ...]
        Decomposed sub-questions produced by KnowledgePlanner.
    required_sources : tuple[KnowledgeSource, ...]
        Sources that MUST contribute evidence (missing → MISSING conflict).
    optional_sources : tuple[KnowledgeSource, ...]
        Sources to try but whose absence is acceptable.
    max_sources : int
        Maximum number of source types to use (default: 5).
    requires_recency : bool
        True when recent evidence is preferred over historical.
    requires_multiple_sources : bool
        True when at least 2 sources should contribute.
    requires_citations : bool
        True when citable references are needed.
    requires_conflict_detection : bool
        True when ConflictDetector should run.
    requires_validation : bool
        True when evidence completeness is mandatory.
    metadata : dict
        Caller-supplied pass-through.  No secrets.
    """
    request_id:                  str
    goal:                        str
    sub_questions:               Tuple[str, ...]
    required_sources:            Tuple[KnowledgeSource, ...]
    optional_sources:            Tuple[KnowledgeSource, ...]
    max_sources:                 int
    requires_recency:            bool
    requires_multiple_sources:   bool
    requires_citations:          bool
    requires_conflict_detection: bool
    requires_validation:         bool
    metadata:                    Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "sub_questions",    tuple(self.sub_questions))
        object.__setattr__(self, "required_sources", tuple(self.required_sources))
        object.__setattr__(self, "optional_sources", tuple(self.optional_sources))
        object.__setattr__(self, "metadata",         dict(self.metadata))

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable dict. No secrets."""
        return {
            "request_id":                  self.request_id,
            "goal":                        self.goal,
            "sub_questions":               list(self.sub_questions),
            "required_sources":            [s.value for s in self.required_sources],
            "optional_sources":            [s.value for s in self.optional_sources],
            "max_sources":                 self.max_sources,
            "requires_recency":            self.requires_recency,
            "requires_multiple_sources":   self.requires_multiple_sources,
            "requires_citations":          self.requires_citations,
            "requires_conflict_detection": self.requires_conflict_detection,
            "requires_validation":         self.requires_validation,
        }

    def __repr__(self) -> str:
        return (
            f"KnowledgeRequest("
            f"id={self.request_id!r}, "
            f"goal={self.goal[:40]!r}, "
            f"sources={[s.value for s in self.required_sources + self.optional_sources]})"
        )

    @staticmethod
    def make_id() -> str:
        return str(uuid.uuid4())[:12]
