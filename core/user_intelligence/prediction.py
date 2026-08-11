"""
core/user_intelligence/prediction.py
======================================
PredictionEngine — next-action likelihood scoring.

Design rules
------------
* NEVER executes predicted actions.
* Produces advisory signals only.
* Confidence threshold configurable.
* Deterministic scoring — same inputs → same outputs.
* No LLM. No network.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from core.user_intelligence.defaults import (
    PatternState, PREDICTION_THRESHOLD, DEFAULT_CONFIG,
)

__all__ = ["PredictionEngine", "Prediction"]


@dataclass(frozen=True)
class Prediction:
    """
    An advisory next-action prediction.

    INVARIANTS:
    * This object never triggers execution.
    * It must always include an explainable `reason`.
    * Confidence 0.0–1.0.
    """
    action:     str           # predicted next action
    confidence: float         # 0.0–1.0
    reason:     str           # explainability text
    source:     str           # 'habit', 'workflow', 'preference'
    timestamp:  float         # when this prediction was generated

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action":     self.action,
            "confidence": round(self.confidence, 4),
            "reason":     self.reason,
            "source":     self.source,
            "timestamp":  self.timestamp,
        }


class PredictionEngine:
    """
    Predicts the likely next action based on current habits and workflows.

    NEVER executes predictions.
    Returns advisory Prediction objects only.
    The AgentController and Skills remain the sole execution authorities.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._cfg       = {**DEFAULT_CONFIG, **(config or {})}
        self._threshold = float(self._cfg.get("prediction_threshold", PREDICTION_THRESHOLD))

    def predict(
        self,
        recent_commands:  List[str],
        habits:           List[Any],   # List[Habit]
        workflows:        List[Any],   # List[Workflow]
        current_hour:     Optional[int] = None,
        current_weekday:  Optional[int] = None,
    ) -> List[Prediction]:
        """
        Return a list of Prediction objects sorted by confidence descending.
        Only includes predictions above the configured threshold.
        NEVER triggers any action.
        """
        predictions: List[Prediction] = []
        now = time.time()

        # ── Score from habits ────────────────────────────────────────────────────
        for habit in habits:
            if habit.confidence < self._threshold:
                continue
            score    = habit.confidence
            reason   = habit.reason or f"You often perform '{habit.action}'."
            # Boost if time matches peak hour
            if current_hour is not None and habit.peak_hour() is not None:
                ph = habit.peak_hour()
                if ph is not None and abs(ph - current_hour) <= 1:
                    score = min(1.0, score + 0.10)
                    reason += f" (peak hour is around {ph}:00)"
            predictions.append(Prediction(
                action     = habit.action,
                confidence = round(score, 4),
                reason     = reason,
                source     = "habit",
                timestamp  = now,
            ))

        # ── Score from workflow continuations ────────────────────────────────────
        for wf in workflows:
            if wf.confidence < self._threshold:
                continue
            # Next step after recent commands
            wf_cmds  = [s.command.lower() for s in wf.steps]
            cmds_low = [c.lower() for c in recent_commands]
            for prefix_len in range(len(wf_cmds) - 1, 0, -1):
                if cmds_low[-prefix_len:] == wf_cmds[:prefix_len]:
                    next_step = wf_cmds[prefix_len]
                    reason    = (
                        f"Workflow '{wf.name}': after "
                        f"'{' → '.join(wf_cmds[:prefix_len])}', "
                        f"you typically run '{next_step}'."
                    )
                    predictions.append(Prediction(
                        action     = next_step,
                        confidence = round(wf.confidence, 4),
                        reason     = reason,
                        source     = "workflow",
                        timestamp  = now,
                    ))
                    break

        # Deduplicate (keep highest confidence per action)
        seen: Dict[str, Prediction] = {}
        for p in predictions:
            if p.action not in seen or p.confidence > seen[p.action].confidence:
                seen[p.action] = p

        result = sorted(seen.values(), key=lambda p: p.confidence, reverse=True)
        return [p for p in result if p.confidence >= self._threshold]
