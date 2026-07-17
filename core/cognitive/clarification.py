"""
core/cognitive/clarification.py
=================================
ClarificationEngine — deterministic ambiguity detection.

When confidence falls below the configured threshold, or when the input
exhibits known ambiguity patterns (pronoun-only, vague references,
conflicting signals), the engine returns requires_clarification=True
together with candidate interpretations.

No LLM, no network, no randomness.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List

from core.cognitive.defaults import (
    AMBIGUITY_TOKENS,
    DEFAULT_CLARIFICATION_THRESHOLD,
    MIN_MEANINGFUL_TOKENS,
)

__all__ = ["ClarificationEngine", "ClarificationResult"]


@dataclass
class ClarificationResult:
    """
    Output of :meth:`ClarificationEngine.check`.

    Attributes
    ----------
    needs_clarification : bool
        True when ORBIT should ask the user for more information.
    question : str
        The clarification question to present to the user.
    candidate_interpretations : list[str]
        Up to 3 plausible interpretations of the ambiguous input.
    ambiguity_type : str
        Category of ambiguity detected:
        ``"pronoun"`` | ``"too_short"`` | ``"low_confidence"`` |
        ``"destructive_no_target"`` | ``"none"``
    """
    needs_clarification:      bool
    question:                 str
    candidate_interpretations: List[str] = field(default_factory=list)
    ambiguity_type:           str        = "none"


# ── Destructive verbs that always need a clear target ─────────────────────────
_DESTRUCTIVE_VERBS = frozenset({
    "delete", "remove", "erase", "format", "destroy", "kill",
    "terminate", "drop", "wipe", "clear", "send", "call", "email",
    "message", "close", "shutdown", "restart",
})


class ClarificationEngine:
    """
    Detects when a user request is too ambiguous to act on safely.

    Checks performed (in order):

    1. **Pronoun-only** input — the entire text consists of ambiguity tokens.
    2. **Too short** — fewer than MIN_MEANINGFUL_TOKENS non-stop words.
    3. **Destructive verb + pronoun target** — e.g. "delete it", "send that".
    4. **Low confidence** — computed confidence falls below threshold.

    The first matching check wins and sets ``ambiguity_type``.

    Parameters
    ----------
    threshold : float
        Confidence below which ``needs_clarification`` is always True.
        Defaults to ``DEFAULT_CLARIFICATION_THRESHOLD`` (0.35).
    """

    def __init__(self, threshold: float = DEFAULT_CLARIFICATION_THRESHOLD) -> None:
        self._threshold = threshold

    # ── Public API ────────────────────────────────────────────────────────────

    def check(
        self,
        text:       str,
        confidence: float,
        intent:     str,
        threshold:  float | None = None,
    ) -> ClarificationResult:
        """
        Determine whether clarification is needed.

        Parameters
        ----------
        text : str
            Raw user input.
        confidence : float
            CognitiveDecision confidence from ConfidenceEngine.
        intent : str
            Intent string from IntentRouter.
        threshold : float, optional
            Override the instance-level threshold for this call.

        Returns
        -------
        ClarificationResult
        """
        thr    = threshold if threshold is not None else self._threshold
        lower  = text.strip().lower()
        tokens = [t for t in lower.split() if t.isalpha()]

        # ── Check 1: pronoun-only input ───────────────────────────────────
        if tokens and all(t in AMBIGUITY_TOKENS for t in tokens):
            return ClarificationResult(
                needs_clarification=True,
                question=self._pronoun_question(text),
                candidate_interpretations=self._pronoun_candidates(intent),
                ambiguity_type="pronoun",
            )

        # ── Check 2: too short and low confidence ────────────────────────
        meaningful = [t for t in tokens if t not in AMBIGUITY_TOKENS]
        if len(meaningful) < MIN_MEANINGFUL_TOKENS and confidence < 0.50:
            return ClarificationResult(
                needs_clarification=True,
                question=(
                    f"I'm not sure what you mean by \"{text[:60]}\". "
                    "Could you give me a bit more detail?"
                ),
                candidate_interpretations=[],
                ambiguity_type="too_short",
            )

        # ── Check 3: destructive verb + pronoun target ────────────────────
        if tokens and tokens[0] in _DESTRUCTIVE_VERBS:
            targets = [t for t in tokens[1:] if t in AMBIGUITY_TOKENS]
            if targets:
                return ClarificationResult(
                    needs_clarification=True,
                    question=(
                        f"You said \"{text[:80]}\" — what specifically "
                        f"would you like to {tokens[0]}?"
                    ),
                    candidate_interpretations=self._destructive_candidates(
                        tokens[0], intent
                    ),
                    ambiguity_type="destructive_no_target",
                )

        # ── Check 4: low confidence fallback ─────────────────────────────
        if confidence < thr:
            return ClarificationResult(
                needs_clarification=True,
                question=(
                    f"I'm not entirely sure how to interpret "
                    f"\"{text[:80]}\". Could you clarify what you'd like?"
                ),
                candidate_interpretations=self._low_conf_candidates(intent),
                ambiguity_type="low_confidence",
            )

        return ClarificationResult(
            needs_clarification=False,
            question="",
            ambiguity_type="none",
        )

    # ── Candidate builders ────────────────────────────────────────────────────

    @staticmethod
    def _pronoun_question(text: str) -> str:
        return (
            f"I'm not sure what \"{text.strip()}\" refers to. "
            "Could you be more specific about what you'd like me to do?"
        )

    @staticmethod
    def _pronoun_candidates(intent: str) -> List[str]:
        base = [
            "Perform an action on the last item you mentioned",
            "Open or display something from your recent history",
        ]
        if "browser" in intent:
            base.append("Navigate to the last URL or search query")
        elif "filesystem" in intent or "file" in intent:
            base.append("Operate on the most recently mentioned file or folder")
        elif "desktop" in intent or "system" in intent:
            base.append("Control the last application you referenced")
        return base[:3]

    @staticmethod
    def _destructive_candidates(verb: str, intent: str) -> List[str]:
        targets = []
        if "filesystem" in intent or "file" in intent:
            targets.append(f"{verb.capitalize()} the last file or folder mentioned")
        if "browser" in intent:
            targets.append(f"{verb.capitalize()} the current browser tab or window")
        if "desktop" in intent or "system" in intent:
            targets.append(f"{verb.capitalize()} the currently active application")
        if not targets:
            targets.append(f"{verb.capitalize()} a specific file, app, or item")
        return targets[:3]

    @staticmethod
    def _low_conf_candidates(intent: str) -> List[str]:
        candidates = []
        if intent not in ("unknown", "ambiguous"):
            candidates.append(f"Perform a '{intent.replace('.', ' ')}' action")
        candidates.append("Ask ORBIT a question or get information")
        candidates.append("Execute a system or desktop command")
        return candidates[:3]
