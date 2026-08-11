"""
core/user_intelligence/recommendations.py
==========================================
RecommendationEngine — explainable, non-intrusive recommendation generation.

Design rules
------------
* Recommendations are NEVER automatically displayed after every command.
* Every recommendation includes a human-readable `text` and structured `reason`.
* All recommendations are dismissible.
* Recommendations are purely informational — they never execute anything.
* No LLM. No network.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.user_intelligence.defaults import RecommendationType, PatternState, DEFAULT_CONFIG

__all__ = ["RecommendationEngine", "UserRecommendation"]


@dataclass
class UserRecommendation:
    """
    An explainable, dismissible, informational recommendation.

    INVARIANTS:
    * Never executes automatically.
    * Always includes a human-readable `text`.
    * Always includes `reason` metadata for explainability.
    * `dismissible` is always True.
    """
    text:        str                      # human-readable text
    rec_type:    RecommendationType       # HABIT, PREFERENCE, WORKFLOW, PREDICTION
    confidence:  float                    # 0.0–1.0
    action:      str                      # the suggested action (advisory only)
    reason:      str                      = ""    # structured reason
    dismissible: bool                     = True   # always True
    source:      str                      = ""    # which engine generated this
    timestamp:   float                    = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "text":        self.text,
            "type":        self.rec_type.value,
            "confidence":  round(self.confidence, 4),
            "action":      self.action,
            "reason":      self.reason,
            "dismissible": self.dismissible,
            "source":      self.source,
            "timestamp":   self.timestamp,
        }


class RecommendationEngine:
    """
    Generates explainable, non-intrusive user recommendations.

    Recommendations are NEVER automatically shown after commands.
    They are available via the programmatic API and the `user_recommendations` CLI command.
    The execution authority remains with AgentController and Skills.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._cfg   = {**DEFAULT_CONFIG, **(config or {})}
        self._limit = int(self._cfg.get("recommendation_limit", 3))
        self._dismissed: set = set()

    def get_recommendations(
        self,
        habits:       List[Any],        # List[Habit]
        workflows:    List[Any],        # List[Workflow]
        preferences:  Dict[str, Any],   # key → ExplicitPreference
        predictions:  List[Any],        # List[Prediction]
        current_hour: Optional[int] = None,
        current_weekday: Optional[int] = None,
    ) -> List[UserRecommendation]:
        """
        Generate up to `recommendation_limit` recommendations.
        Never executed automatically — advisory only.
        """
        candidates: List[UserRecommendation] = []

        # ── From habits (time-relevant first) ────────────────────────────────────
        for habit in habits:
            if habit.state == PatternState.CANDIDATE:
                continue
            if habit.confidence < 0.40:
                continue
            text = f"You usually '{habit.action}' now."
            if current_hour is not None and habit.peak_hour() is not None:
                ph = habit.peak_hour()
                if ph is not None and abs(ph - current_hour) <= 2:
                    text = f"You usually '{habit.action}' around this time."
            candidates.append(UserRecommendation(
                text       = text,
                rec_type   = RecommendationType.HABIT,
                confidence = habit.confidence,
                action     = habit.action,
                reason     = habit.reason,
                source     = "habit_engine",
            ))

        # ── From workflows ────────────────────────────────────────────────────────
        for wf in workflows:
            if wf.state == PatternState.CANDIDATE:
                continue
            steps_text = " → ".join(s.command for s in wf.steps[:4])
            text       = f"Resume your '{wf.name}' workflow? ({steps_text})"
            candidates.append(UserRecommendation(
                text       = text,
                rec_type   = RecommendationType.WORKFLOW,
                confidence = wf.confidence,
                action     = wf.steps[0].command if wf.steps else "",
                reason     = wf.reason,
                source     = "workflow_engine",
            ))

        # ── From preferences ─────────────────────────────────────────────────────
        for key, pref in preferences.items():
            if pref.state == PatternState.CANDIDATE:
                continue
            text = f"You normally use '{pref.value}' for {key.replace('_', ' ')}."
            candidates.append(UserRecommendation(
                text       = text,
                rec_type   = RecommendationType.PREFERENCE,
                confidence = pref.confidence,
                action     = pref.value,
                reason     = pref.reason or f"Observed {pref.observations} time(s).",
                source     = "preference_engine",
            ))

        # ── From predictions ─────────────────────────────────────────────────────
        for pred in predictions[:3]:
            if pred.confidence < 0.50:
                continue
            text = f"Next: '{pred.action}'? ({pred.reason})"
            candidates.append(UserRecommendation(
                text       = text,
                rec_type   = RecommendationType.PREDICTION,
                confidence = pred.confidence,
                action     = pred.action,
                reason     = pred.reason,
                source     = "prediction_engine",
            ))

        # Sort by confidence, remove dismissed, limit
        candidates.sort(key=lambda r: r.confidence, reverse=True)
        result = [
            r for r in candidates
            if r.action not in self._dismissed
        ]
        return result[: self._limit]

    def dismiss(self, action: str) -> None:
        """Mark an action as dismissed (won't appear in future recommendations)."""
        self._dismissed.add(str(action))

    def clear_dismissed(self) -> None:
        """Clear all dismissed actions."""
        self._dismissed.clear()
