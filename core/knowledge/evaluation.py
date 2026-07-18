"""
core/knowledge/evaluation.py
=============================
EvidenceEvaluator — 5-dimension scoring of normalised EvidenceItems.

Pipeline position: Normalize → **Evaluate** → Conflict → Synthesize

Scoring dimensions (independent):
    1. Authority    — source reliability
    2. Relevance    — content match to the goal
    3. Recency      — how fresh is the evidence
    4. Agreement    — whether multiple items agree
    5. Completeness — how much of the goal this item addresses

Design rules
------------
* Each dimension is scored independently in [0.0, 1.0].
* Unknown values remain 0.0 — never fabricate scores.
* Overall confidence = weighted average of available dimensions.
* Output items have state=EVALUATED.
* Emits one ConfidenceSnapshot("evaluation", …) per batch.
"""
from __future__ import annotations

import logging
import re
from typing import Dict, List, Tuple

from core.knowledge.defaults import (
    EVALUATION_VERSION,
    KnowledgeSource,
)
from core.knowledge.package import ConfidenceSnapshot, EvidenceItem, KnowledgeState

__all__ = ["EvidenceEvaluator"]

_log = logging.getLogger("orbit.knowledge.evaluation")

# Per-source base authority scores (conservative defaults)
_SOURCE_AUTHORITY: Dict[KnowledgeSource, float] = {
    KnowledgeSource.MEMORY:      0.70,  # user's own remembered facts
    KnowledgeSource.CONTEXT:     0.60,  # current session context
    KnowledgeSource.WEB:         0.50,  # unverified web content
    KnowledgeSource.DOCUMENT:    0.65,  # local documents
    KnowledgeSource.LOCAL_FILES: 0.55,  # raw local files
    KnowledgeSource.VISION:      0.45,  # OCR/screenshot — noisy
    KnowledgeSource.API:         0.75,  # structured API data
}

# Dimension weights for overall confidence
_WEIGHTS: Dict[str, float] = {
    "authority":    0.30,
    "relevance":    0.35,
    "recency":      0.15,
    "agreement":    0.10,
    "completeness": 0.10,
}


class EvidenceEvaluator:
    """
    Scores normalised EvidenceItems across 5 independent dimensions.

    Usage
    -----
    >>> evaluator = EvidenceEvaluator()
    >>> scored, snapshot = evaluator.evaluate(items, goal="Compare NVIDIA and Gemini")
    """

    def evaluate(
        self,
        items: List[EvidenceItem],
        goal:  str = "",
    ) -> Tuple[List[EvidenceItem], ConfidenceSnapshot]:
        """
        Score a batch of normalised EvidenceItems.

        Parameters
        ----------
        items : List[EvidenceItem]
            Items with state=NORMALIZED.
        goal : str
            Original goal text used for relevance scoring.

        Returns
        -------
        (scored_items, snapshot)
            scored_items : List[EvidenceItem] with state=EVALUATED and updated
                           confidence based on 5-dimension scoring.
            snapshot     : ConfidenceSnapshot for the evaluation stage.
        """
        if not items:
            snap = ConfidenceSnapshot(
                stage  = "evaluation",
                value  = 0.0,
                reason = "No items to evaluate",
            )
            return [], snap

        goal_tokens = _tokenize(goal)
        scored: List[EvidenceItem] = []

        for item in items:
            new_item = self._score_item(item, goal_tokens, items)
            scored.append(new_item)

        avg_conf = sum(i.confidence for i in scored) / len(scored) if scored else 0.0
        snap = ConfidenceSnapshot(
            stage  = "evaluation",
            value  = round(avg_conf, 4),
            reason = (
                f"Average of {len(scored)} items across "
                "authority/relevance/recency/agreement/completeness dimensions"
            ),
        )
        return scored, snap

    # ── Internal scoring ─────────────────────────────────────────────────────

    def _score_item(
        self,
        item:        EvidenceItem,
        goal_tokens: List[str],
        all_items:   List[EvidenceItem],
    ) -> EvidenceItem:
        """Score one item across all 5 dimensions and rebuild it."""
        auth  = self._authority_score(item)
        rel   = self._relevance_score(item, goal_tokens)
        rec   = item.recency_score          # already set by adapter
        agr   = self._agreement_score(item, all_items)
        comp  = self._completeness_score(item, goal_tokens)

        # Weighted overall confidence
        conf = (
            auth  * _WEIGHTS["authority"]    +
            rel   * _WEIGHTS["relevance"]    +
            rec   * _WEIGHTS["recency"]      +
            agr   * _WEIGHTS["agreement"]    +
            comp  * _WEIGHTS["completeness"]
        )
        conf = max(0.0, min(1.0, conf))

        meta = dict(item.metadata)
        meta["evaluation_version"] = EVALUATION_VERSION
        meta["eval_authority"]     = round(auth, 4)
        meta["eval_relevance"]     = round(rel,  4)
        meta["eval_recency"]       = round(rec,  4)
        meta["eval_agreement"]     = round(agr,  4)
        meta["eval_completeness"]  = round(comp, 4)

        return EvidenceItem(
            id              = item.id,
            source          = item.source,
            title           = item.title,
            content         = item.content,
            citation        = item.citation,
            timestamp       = item.timestamp,
            confidence      = conf,
            authority_score = auth,
            recency_score   = rec,
            state           = KnowledgeState.EVALUATED,
            metadata        = meta,
        )

    def _authority_score(self, item: EvidenceItem) -> float:
        """
        Base authority from source type, boosted by existing authority_score.
        """
        base = _SOURCE_AUTHORITY.get(item.source, 0.40)
        # blend: 70% source-base + 30% adapter-set authority_score
        blended = base * 0.70 + item.authority_score * 0.30
        return max(0.0, min(1.0, blended))

    def _relevance_score(
        self,
        item:        EvidenceItem,
        goal_tokens: List[str],
    ) -> float:
        """
        Token overlap between item content and goal.
        Returns 0.5 when goal is empty (neutral — we cannot judge relevance).
        """
        if not goal_tokens:
            return 0.50
        content_tokens = _tokenize(item.content + " " + item.title)
        if not content_tokens:
            return 0.0
        overlap = len(set(goal_tokens) & set(content_tokens))
        return min(1.0, overlap / max(len(goal_tokens), 1))

    def _agreement_score(
        self,
        item:      EvidenceItem,
        all_items: List[EvidenceItem],
    ) -> float:
        """
        Measure how well this item agrees with other items from different sources.
        Returns 0.5 when there is only one item (neutral).
        """
        others = [i for i in all_items if i.id != item.id]
        if not others:
            return 0.50  # only item — neutral

        item_tokens = _tokenize(item.content)
        agreements  = 0
        for other in others:
            other_tokens = _tokenize(other.content)
            if not item_tokens or not other_tokens:
                continue
            jaccard = _jaccard(item_tokens, other_tokens)
            if jaccard >= 0.15:  # weak agreement threshold
                agreements += 1

        return min(1.0, agreements / max(len(others), 1))

    def _completeness_score(
        self,
        item:        EvidenceItem,
        goal_tokens: List[str],
    ) -> float:
        """
        Estimate how completely this item addresses the goal.
        Heuristic: length of content relative to goal length, capped at 1.0.
        """
        if not goal_tokens:
            return 0.50
        content_len = len(item.content.split())
        goal_len    = max(len(goal_tokens), 1)
        # Diminishing returns beyond 5× goal length
        ratio = min(content_len / (goal_len * 5), 1.0)
        return ratio


# ── Helpers ──────────────────────────────────────────────────────────────────

def _tokenize(text: str) -> List[str]:
    """Lowercase word tokenization ignoring punctuation."""
    return re.findall(r"[a-z0-9]+", text.lower()) if text else []


def _jaccard(a: List[str], b: List[str]) -> float:
    """Jaccard similarity between two token lists."""
    sa, sb = set(a), set(b)
    union = len(sa | sb)
    if union == 0:
        return 0.0
    return len(sa & sb) / union
