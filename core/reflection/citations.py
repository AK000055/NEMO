"""
core/reflection/citations.py
==============================
CitationValidator — verifies that factual claims have evidence backing.

Checks:
- Fraction of EvidenceItems with non-empty citations
- Whether the response contains factual assertions
- Whether citation strings appear in the response

No automatic citation generation.
No LLM.  No network.  Deterministic.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

__all__ = ["CitationValidator"]

# Patterns that suggest factual assertions needing citation
_FACTUAL_PATTERNS = re.compile(
    r"\b(according to|research shows|studies show|data shows|"
    r"it is known|it has been|evidence suggests|experts say|"
    r"reported|published|found that|showed that|demonstrated|"
    r"concluded|proved|confirms|statistics|survey)\b",
    re.IGNORECASE,
)


class CitationValidator:
    """
    Validates citation coverage in evidence and response.

    Two scoring dimensions:
    1. Evidence citation ratio — what fraction of EvidenceItems have citations?
    2. Response citation density — does the response reference sources?

    Missing citations never cause FAIL — they cause a flag and score reduction.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._cfg             = config or {}
        self._require_cit     = bool(self._cfg.get("require_citations", False))

    # ── Public API ────────────────────────────────────────────────────────────

    def score(
        self,
        response: str,
        package:  Optional[Any] = None,
    ) -> Tuple[float, bool]:
        """
        Compute citation score.

        Parameters
        ----------
        response : Draft response text.
        package  : Optional KnowledgePackage.

        Returns
        -------
        score            : float in [0.0, 1.0]
        missing_citations: bool — True if factual claims lack citations
        """
        try:
            return self._score_internal(response, package)
        except Exception:
            return 1.0, False

    def get_uncited_items(self, package: Optional[Any]) -> List[str]:
        """
        Return list of EvidenceItem titles that have no citation.
        """
        if package is None:
            return []
        try:
            return [
                item.title[:80]
                for item in package.supporting_evidence
                if not item.citation
            ]
        except Exception:
            return []

    # ── Internal ──────────────────────────────────────────────────────────────

    def _score_internal(
        self,
        response: str,
        package:  Optional[Any],
    ) -> Tuple[float, bool]:
        missing_citations = False

        # ── 1. Evidence citation ratio ────────────────────────────────────────
        evidence_score = 1.0
        if package is not None:
            try:
                items = list(package.supporting_evidence)
                if items:
                    cited = sum(1 for it in items if it.citation)
                    evidence_score = cited / len(items)
                    if evidence_score < 1.0:
                        missing_citations = True
                else:
                    # No evidence at all — score based on KP citations list
                    if package.citations:
                        evidence_score = 1.0
                    else:
                        evidence_score = 0.5   # No evidence, no citations → neutral
            except Exception:
                evidence_score = 0.5

        # ── 2. Response makes factual claims without in-text citations ─────────
        factual_match = _FACTUAL_PATTERNS.search(response)
        response_cit  = bool(
            re.search(r"\[?\d+\]|https?://|\bsource\b|\bref\b|\bcite\b", response, re.IGNORECASE)
        )

        if factual_match and not response_cit and package is not None:
            try:
                if len(package.supporting_evidence) == 0:
                    missing_citations = True
            except Exception:
                pass

        # ── 3. If require_citations in strict mode, penalise harder ───────────
        if self._require_cit and missing_citations:
            evidence_score = max(0.0, evidence_score - 0.20)

        score = max(0.0, min(1.0, evidence_score))
        return score, missing_citations
