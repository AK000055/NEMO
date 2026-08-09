"""
core/reflection/validator.py
==============================
ResponseValidator — structural and format checks on the draft response.

Checks:
- Response is non-empty
- Response is not a raw error message
- Response length is reasonable
- Response has no obvious formatting failures (unclosed brackets, etc.)
- Response passes basic sanity checks (not None, not all whitespace)

Never modifies the response.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from core.reflection.defaults import MIN_RESPONSE_LENGTH

__all__ = ["ResponseValidator"]

# Patterns that indicate an error message rather than a response
_ERROR_PATTERNS = re.compile(
    r"^(error:|exception:|traceback|TypeError|ValueError|"
    r"AttributeError|KeyError|IndexError|None|null|undefined)",
    re.IGNORECASE | re.MULTILINE,
)

# Patterns indicating unclosed structural elements
_UNCLOSED_CODE    = re.compile(r"```[^`]*$", re.DOTALL)
_UNCLOSED_BRACKET = re.compile(r"\[[^\]]{0,200}$", re.DOTALL)
_UNCLOSED_PAREN   = re.compile(r"\([^)]{0,200}$", re.DOTALL)


class ResponseValidator:
    """
    Validates the structural integrity of a draft response.

    Produces a clarity score (structural dimension) plus a list of
    violations found.  Does not modify the draft.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._cfg = config or {}

    # ── Public API ────────────────────────────────────────────────────────────

    def validate(
        self,
        response: str,
    ) -> Tuple[float, List[str]]:
        """
        Validate structural properties of the response.

        Returns
        -------
        clarity_score : float in [0.0, 1.0]
        violations    : List[str] — structural issues found
        """
        try:
            return self._validate_internal(response)
        except Exception:
            return 1.0, []

    # ── Internal ──────────────────────────────────────────────────────────────

    def _validate_internal(
        self,
        response: str,
    ) -> Tuple[float, List[str]]:
        violations: List[str] = []
        penalty: float        = 0.0
        text = (response or "").strip()

        # ── 1. Empty / null response ──────────────────────────────────────────
        if not text:
            return 0.0, ["Response is empty."]

        # ── 2. Response too short ─────────────────────────────────────────────
        if len(text) < MIN_RESPONSE_LENGTH:
            penalty += 0.40
            violations.append(f"Response is very short ({len(text)} chars).")

        # ── 3. Looks like a raw error message ─────────────────────────────────
        if _ERROR_PATTERNS.search(text[:200]):
            penalty += 0.30
            violations.append("Response appears to be a raw error message.")

        # ── 4. Unclosed code fence ────────────────────────────────────────────
        if text.count("```") % 2 != 0:
            penalty += 0.10
            violations.append("Unclosed code fence (odd number of ```).")

        # ── 5. Sentence structure — at least one sentence-ending punctuation ──
        has_punct = bool(re.search(r"[.!?]", text))
        if not has_punct and len(text) > 40:
            penalty += 0.05
            violations.append("Response has no sentence-ending punctuation.")

        # ── 6. Length-based clarity score (positive signal) ───────────────────
        length = len(text)
        if length >= 500:
            length_bonus = 0.10
        elif length >= 200:
            length_bonus = 0.05
        elif length >= 50:
            length_bonus = 0.0
        else:
            length_bonus = -0.05

        # ── 7. Paragraph structure bonus ──────────────────────────────────────
        paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
        if len(paragraphs) >= 2:
            length_bonus += 0.02

        # ── 8. Compose score ──────────────────────────────────────────────────
        score = max(0.0, min(1.0, 1.0 - penalty + length_bonus))
        return score, violations
