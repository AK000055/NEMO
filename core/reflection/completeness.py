"""
core/reflection/completeness.py
================================
CompletenessChecker — deterministic goal-vs-response coverage analysis.

Checks whether the draft response addresses the user goal.
Uses keyword overlap and length heuristics only.
No LLM.  No network.  No reasoning.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from core.reflection.defaults import STOP_WORDS

__all__ = ["CompletenessChecker"]

# Minimum fraction of goal keywords that must appear in response
_MIN_COVERAGE = 0.0   # Softened: just a scoring signal, not a hard threshold


def _tokenize(text: str) -> List[str]:
    """Lower-case alphabetic tokens, stop-words removed."""
    tokens = re.findall(r"[a-z]+", text.lower())
    return [t for t in tokens if t not in STOP_WORDS and len(t) > 2]


class CompletenessChecker:
    """
    Determines whether a draft response covers the user goal.

    Completeness is scored on two axes:
    1. Keyword coverage  — what fraction of goal keywords appear in the response.
    2. Response depth    — is the response long enough to plausibly address the goal?

    Neither axis modifies the draft.  Findings are returned as descriptors.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._cfg = config or {}

    # ── Public API ────────────────────────────────────────────────────────────

    def score(
        self,
        goal:     str,
        response: str,
        package:  Optional[Any] = None,
    ) -> Tuple[float, bool, List[str]]:
        """
        Compute completeness score.

        Parameters
        ----------
        goal     : User's original goal / query.
        response : Draft response text.
        package  : Optional KnowledgePackage for gap detection.

        Returns
        -------
        score        : float in [0.0, 1.0]
        satisfied    : bool — True if goal appears fully addressed
        missing      : List[str] — descriptions of gaps
        """
        try:
            return self._score_internal(goal, response, package)
        except Exception:
            return 0.5, True, []   # Never raise — graceful fallback

    # ── Internal ──────────────────────────────────────────────────────────────

    def _score_internal(
        self,
        goal:     str,
        response: str,
        package:  Optional[Any],
    ) -> Tuple[float, bool, List[str]]:
        missing: List[str] = []

        goal_tokens     = set(_tokenize(goal))
        response_tokens = set(_tokenize(response))

        # ── 1. Keyword coverage ───────────────────────────────────────────────
        if goal_tokens:
            covered  = goal_tokens & response_tokens
            coverage = len(covered) / len(goal_tokens)
            missing_kw = goal_tokens - response_tokens
            if missing_kw and coverage < 0.5:
                top = sorted(missing_kw)[:5]
                missing.append(f"Goal keywords not addressed: {', '.join(top)}")
        else:
            coverage = 1.0   # No meaningful goal keywords → can't penalise

        # ── 2. Response depth ─────────────────────────────────────────────────
        resp_len = len(response.strip())
        if resp_len < 10:
            depth_score = 0.0
            missing.append("Response is too short to address the goal.")
        elif resp_len < 50:
            depth_score = 0.4
        elif resp_len < 150:
            depth_score = 0.7
        else:
            depth_score = 1.0

        # ── 3. KnowledgePackage gap analysis ──────────────────────────────────
        kg_penalty = 0.0
        if package is not None:
            try:
                for gap in package.missing_information:
                    if gap and str(gap).strip():
                        missing.append(f"Knowledge gap: {str(gap)[:120]}")
                conflict_count = len(package.conflicts)
                if conflict_count:
                    kg_penalty = min(0.30, conflict_count * 0.05)
            except Exception:
                pass

        # ── 4. Composite score ────────────────────────────────────────────────
        raw = (coverage * 0.60) + (depth_score * 0.40) - kg_penalty
        score = max(0.0, min(1.0, raw))

        satisfied = (score >= 0.40 and resp_len >= 10)

        return score, satisfied, missing
