"""
core/user_intelligence/workflows.py
=====================================
WorkflowEngine — command-sequence pattern detection.

Design rules
------------
* Minimum sequence length: configurable (default 2).
* Requires minimum observations before promotion (1→3→7 lifecycle).
* Destructive actions are NEVER auto-promoted to stable workflows.
* No Levenshtein distance — uses pure prefix/subsequence matching (deterministic).
* Thread-safe via RLock.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from core.user_intelligence.defaults import (
    PatternState,
    WORKFLOW_MIN_LENGTH, WORKFLOW_MIN_OCCURRENCES, WORKFLOW_STABLE_THRESHOLD,
    DESTRUCTIVE_ACTIONS, DEFAULT_CONFIG,
)

__all__ = ["WorkflowEngine", "Workflow", "WorkflowStep"]

_SEQUENCE_WINDOW = 10  # rolling window of recent commands for sequence detection


@dataclass
class WorkflowStep:
    """A single step in a detected workflow."""
    command:   str
    intent:    str     = ""
    timestamp: float   = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {"command": self.command, "intent": self.intent, "timestamp": self.timestamp}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "WorkflowStep":
        return cls(
            command   = d.get("command", ""),
            intent    = d.get("intent", ""),
            timestamp = float(d.get("timestamp", time.time())),
        )


@dataclass
class Workflow:
    """A detected multi-step command workflow."""
    name:        str
    steps:       List[WorkflowStep]  = field(default_factory=list)
    frequency:   int                 = 0
    confidence:  float               = 0.10
    state:       PatternState        = PatternState.CANDIDATE
    last_seen:   float               = field(default_factory=time.time)
    has_destructive: bool            = False  # True if any step is destructive
    reason:      str                 = ""

    def _promote(self, cfg: Dict[str, Any]) -> None:
        """Promote state based on frequency. Never promote destructive workflows automatically."""
        if self.has_destructive:
            return  # destructive workflows require explicit user confirmation
        stable   = cfg.get("workflow_stable_threshold",   WORKFLOW_STABLE_THRESHOLD)
        verified = cfg.get("workflow_min_occurrences",    WORKFLOW_MIN_OCCURRENCES)
        if self.frequency >= stable:
            self.state = PatternState.STABLE
        elif self.frequency >= verified:
            self.state = PatternState.VERIFIED
        else:
            self.state = PatternState.CANDIDATE

    def _update_confidence(self, cfg: Dict[str, Any]) -> None:
        stable   = cfg.get("workflow_stable_threshold", WORKFLOW_STABLE_THRESHOLD)
        verified = cfg.get("workflow_min_occurrences",  WORKFLOW_MIN_OCCURRENCES)
        n        = self.frequency
        if n >= stable:
            self.confidence = min(1.0, 0.70 + (n - stable) * 0.02)
        elif n >= verified:
            self.confidence = 0.40 + (n - verified) / max(1, stable - verified) * 0.30
        else:
            self.confidence = max(0.10, n * 0.10)

    def record_occurrence(self, cfg: Dict[str, Any]) -> None:
        self.frequency  += 1
        self.last_seen   = time.time()
        self._promote(cfg)
        self._update_confidence(cfg)
        self.reason = (
            f"Sequence '{' → '.join(s.command for s in self.steps[:3])}'"
            f" observed {self.frequency} time(s)."
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name":            self.name,
            "steps":           [s.to_dict() for s in self.steps],
            "frequency":       self.frequency,
            "confidence":      round(self.confidence, 4),
            "state":           self.state.value,
            "last_seen":       self.last_seen,
            "has_destructive": self.has_destructive,
            "reason":          self.reason,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Workflow":
        wf = cls(
            name            = d.get("name", "workflow"),
            steps           = [WorkflowStep.from_dict(s) for s in d.get("steps", [])],
            frequency       = int(d.get("frequency", 0)),
            confidence      = float(d.get("confidence", 0.10)),
            state           = PatternState(d.get("state", "candidate")),
            last_seen       = float(d.get("last_seen", time.time())),
            has_destructive = bool(d.get("has_destructive", False)),
            reason          = d.get("reason", ""),
        )
        return wf


class WorkflowEngine:
    """
    Detects multi-step command-sequence workflows from observed commands.

    Uses a rolling window approach: when the suffix of the recent-command
    window matches a known workflow's step sequence, that workflow gets
    promoted. New sequences are registered when they reach min_length.

    Destructive workflows are never auto-promoted to STABLE.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._cfg:      Dict[str, Any]    = {**DEFAULT_CONFIG, **(config or {})}
        self._workflows: Dict[str, Workflow] = {}  # name → Workflow
        self._window:   List[WorkflowStep] = []    # rolling window
        self._lock      = threading.RLock()

    def observe(self, command: str, intent: str = "",
                timestamp: Optional[float] = None) -> None:
        """Record a command into the rolling window, then detect sequences."""
        if not command or not str(command).strip():
            return
        command = str(command).strip()
        ts      = timestamp if timestamp is not None else time.time()
        step    = WorkflowStep(command=command, intent=intent, timestamp=ts)
        with self._lock:
            self._window.append(step)
            if len(self._window) > _SEQUENCE_WINDOW:
                self._window.pop(0)
            self._detect_and_register()

    def _detect_and_register(self) -> None:
        """Check the rolling window for matching or new sequences."""
        cfg     = self._cfg
        min_len = cfg.get("workflow_min_length", WORKFLOW_MIN_LENGTH)
        window  = self._window
        if len(window) < min_len:
            return

        # Check if any existing workflow's step commands are a suffix of the window
        window_cmds = [s.command.lower() for s in window]
        for wf in self._workflows.values():
            wf_cmds = [s.command.lower() for s in wf.steps]
            wf_len  = len(wf_cmds)
            if len(window_cmds) >= wf_len:
                suffix = window_cmds[-wf_len:]
                if suffix == wf_cmds:
                    wf.record_occurrence(cfg)

        # Check for new candidate sequences (suffix of window of min_len)
        for length in range(min_len, min(len(window) + 1, _SEQUENCE_WINDOW + 1)):
            candidate_steps = window[-length:]
            candidate_cmds  = [s.command.lower() for s in candidate_steps]
            key = "|".join(candidate_cmds)
            if key not in self._workflows:
                # Build name deterministically from first step + length
                first_word = candidate_steps[0].command.split()[0].lower()[:12]
                name       = f"{first_word}_{length}step"
                if name in {wf.name for wf in self._workflows.values()}:
                    name = f"{first_word}_{length}step_{len(self._workflows)}"
                is_destructive = any(
                    any(d in s.command.lower() for d in DESTRUCTIVE_ACTIONS)
                    for s in candidate_steps
                )
                self._workflows[key] = Workflow(
                    name            = name,
                    steps           = list(candidate_steps),
                    has_destructive = is_destructive,
                )
                self._workflows[key].record_occurrence(cfg)

    def get_matching_workflows(
        self, recent_commands: List[str],
        min_state: PatternState = PatternState.CANDIDATE,
    ) -> List[Workflow]:
        """Return workflows whose steps match the suffix of recent_commands."""
        order = {PatternState.CANDIDATE: 0, PatternState.VERIFIED: 1, PatternState.STABLE: 2}
        min_order = order[min_state]
        cmds = [c.lower() for c in recent_commands]
        result: List[Workflow] = []
        with self._lock:
            for wf in self._workflows.values():
                if order.get(wf.state, 0) < min_order:
                    continue
                wf_cmds = [s.command.lower() for s in wf.steps]
                if len(cmds) >= len(wf_cmds):
                    if cmds[-len(wf_cmds):] == wf_cmds:
                        result.append(wf)
        return sorted(result, key=lambda w: w.confidence, reverse=True)

    def get_all_workflows(self, min_state: Optional[PatternState] = None) -> List[Workflow]:
        """Return all workflows, optionally filtered by minimum state."""
        order = {PatternState.CANDIDATE: 0, PatternState.VERIFIED: 1, PatternState.STABLE: 2}
        min_order = order.get(min_state, 0) if min_state else 0
        with self._lock:
            result = [
                wf for wf in self._workflows.values()
                if order.get(wf.state, 0) >= min_order
            ]
        return sorted(result, key=lambda w: w.confidence, reverse=True)

    def to_dict(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "workflows": {k: v.to_dict() for k, v in self._workflows.items()},
                "window":    [s.to_dict() for s in self._window],
            }

    def load_dict(self, data: Dict[str, Any]) -> None:
        with self._lock:
            for k, v in data.get("workflows", {}).items():
                try:
                    self._workflows[k] = Workflow.from_dict(v)
                except Exception:
                    pass
            self._window = [
                WorkflowStep.from_dict(s) for s in data.get("window", [])
            ]

    def reset(self) -> None:
        with self._lock:
            self._workflows.clear()
            self._window.clear()
