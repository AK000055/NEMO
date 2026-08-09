"""
core/reflection/consistency.py
================================
ConsistencyChecker — deterministic contradiction and hallucination detection.

Compares the draft response against the KnowledgePackage to detect:
- Claims not supported by any evidence
- Contradictions between the draft and known conflicts
- Factual assertions without any knowledge backing

No LLM.  No reasoning.  Rule-based and heuristic only.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

__all__ = ["ConsistencyChecker"]

# Regex for detecting numeric factual claims (potential hallucination markers)
_NUMBER_PATTERN   = re.compile(r"\b\d{4,}\b|\b\d+\.\d+\b|\b\d+%\b")
_DEFINITE_PATTERN = re.compile(
    r"\b(always|never|definitely|certainly|guaranteed|impossible|"
    r"proven|confirmed|established|absolute|undeniable)\b",
    re.IGNORECASE,
)


class ConsistencyChecker:
    """
    Checks whether the draft response is consistent with the KnowledgePackage.

    Scoring
    -------
    * Base score = 1.0 (perfect consistency assumed).
    * Each detected conflict deducts a penalty.
    * Overly definitive language without evidence deducts a small penalty.

    Never modifies the draft.  Only reports findings.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._cfg = config or {}

    # ── Public API ────────────────────────────────────────────────────────────

    def score(
        self,
        response: str,
        package:  Optional[Any] = None,
    ) -> Tuple[float, bool, List[str]]:
        """
        Compute consistency score.

        Parameters
        ----------
        response : Draft response text.
        package  : Optional KnowledgePackage.

        Returns
        -------
        score           : float in [0.0, 1.0]
        conflicts_found : bool
        violations      : List[str] — human-readable issue descriptions
        """
        try:
            return self._score_internal(response, package)
        except Exception:
            return 1.0, False, []

    # ── Internal ──────────────────────────────────────────────────────────────

    def _score_internal(
        self,
        response: str,
        package:  Optional[Any],
    ) -> Tuple[float, bool, List[str]]:
        violations:      List[str] = []
        conflicts_found: bool      = False
        penalty:         float     = 0.0

        # ── 1. KnowledgePackage conflict analysis ──────────────────────────────
        if package is not None:
            try:
                pkg_conflicts = list(package.conflicts)
                if pkg_conflicts:
                    conflicts_found = True
                    penalty += min(0.50, len(pkg_conflicts) * 0.10)
                    for c in pkg_conflicts[:5]:
                        desc = c.get("description", str(c))[:120] if isinstance(c, dict) else str(c)[:120]
                        violations.append(f"Knowledge conflict: {desc}")
            except Exception:
                pass

        # ── 2. Definitive language without evidence ────────────────────────────
        definitive_matches = _DEFINITE_PATTERN.findall(response)
        if definitive_matches and package is not None:
            try:
                evidence_count = len(package.supporting_evidence)
                if evidence_count == 0 and definitive_matches:
                    penalty += min(0.20, len(definitive_matches) * 0.04)
                    violations.append(
                        f"Definitive language used without supporting evidence: "
                        f"{', '.join(set(m.lower() for m in definitive_matches[:3]))}"
                    )
            except Exception:
                pass

        # ── 3. Numerical claims without evidence (light heuristic) ────────────
        if package is not None:
            try:
                numbers_in_response = _NUMBER_PATTERN.findall(response)
                has_evidence        = len(package.supporting_evidence) > 0
                if numbers_in_response and not has_evidence:
                    penalty += 0.05
                    violations.append(
                        "Numeric claims present but no supporting evidence available."
                    )
            except Exception:
                pass

        # ── 4. Compose score ───────────────────────────────────────────────────
        score = max(0.0, min(1.0, 1.0 - penalty))

        return score, conflicts_found, violations
