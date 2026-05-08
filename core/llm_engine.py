"""
ORBIT — core/llm_engine.py
===========================
Optional LLM intelligence layer for refining vague user input into
structured, planner-ready goals.

Sits BEFORE AgentPlanner in the pipeline:

    User input
      → LLMEngine.refine_goal()    ← converts vague → precise (optional)
      → AgentPlanner.plan()
      → NLPWorkflowParser fallback

Design principles
-----------------
  * Fully optional — system works identically when LLM is unavailable.
  * Never crashes the host process (all exceptions caught internally).
  * Zero side-effects on AgentPlanner, ToolRegistry, or any module.
  * Uses the official OpenAI Python SDK (pip install openai).

Availability conditions
-----------------------
  LLMEngine.is_available() returns True only when ALL of:
    1. openai package is installed
    2. OPENAI_API_KEY environment variable is set (non-empty)

Usage
-----
    from core.llm_engine import LLMEngine

    llm = LLMEngine()
    if llm.is_available():
        refined = llm.refine_goal("open something to learn python")
        # → "search python tutorial and open it"
"""
from __future__ import annotations

import os
from typing import Optional

# ── Soft import — LLMEngine degrades gracefully if openai is absent ───────────
try:
    from openai import OpenAI
    _OPENAI_AVAILABLE = True
except ImportError:
    OpenAI = None          # type: ignore[assignment,misc]
    _OPENAI_AVAILABLE = False

# ── Prompt templates ──────────────────────────────────────────────────────────
_SYSTEM_PROMPT = (
    "You convert vague user commands into clear, short, executable goals "
    "for an AI desktop assistant. "
    "The assistant can: search the web, open websites, open applications, "
    "manage browser tabs, create/delete/move files, shutdown or restart the system. "
    "Rules:\n"
    "- Return ONLY the improved command, nothing else.\n"
    "- Keep it short and actionable (max 15 words).\n"
    "- Use plain English — no JSON, no bullet points.\n"
    "- If the input is already clear and specific, return it unchanged.\n"
    "- Never add explanations or apologies."
)

_USER_PROMPT_TEMPLATE = 'User input: "{input}"\n\nReturn ONLY the improved command.'

# ── Fallback: commands that are already direct → skip LLM ────────────────────
# These prefixes indicate the user already knows exactly what they want.
_DIRECT_PREFIXES = (
    "open ", "search ", "find ", "close ", "new tab", "create ",
    "delete ", "move ", "list ", "shutdown", "restart", "sleep",
    "go to ", "navigate ", "visit ", "launch ", "start ",
)


# ══════════════════════════════════════════════════════════════════════════════
class LLMEngine:
    """
    Optional LLM layer that refines vague user input into structured goals.

    Usage
    -----
        llm = LLMEngine()                    # default model: gpt-4o-mini
        refined = llm.refine_goal("open something to learn python")
        # → "search python tutorial and open it"  (or None on failure)

    The engine is a no-op when OpenAI is not installed or no API key is set.
    """

    def __init__(self, model: str = "gpt-4o-mini", verbose: bool = False) -> None:
        """
        Args:
            model:   OpenAI chat model to use (default: gpt-4o-mini — fast + cheap).
            verbose: If True, print [LLM] debug lines.
        """
        self.model   = model
        self.verbose = verbose
        self._client: Optional[OpenAI] = None   # lazy-initialised

        if _OPENAI_AVAILABLE and self._api_key():
            try:
                self._client = OpenAI(api_key=self._api_key())
            except Exception as exc:
                # Malformed key or network issue — degrade silently
                if self.verbose:
                    print(f"[LLM] Init failed: {exc}")
                self._client = None

    # ── Public API ────────────────────────────────────────────────────────────

    def is_available(self) -> bool:
        """
        Return True when the LLM is ready to accept requests.

        Conditions checked:
          1. openai package is installed
          2. OPENAI_API_KEY env var is non-empty
          3. OpenAI client was initialised without error
        """
        return self._client is not None

    def refine_goal(self, user_input: str) -> Optional[str]:
        """
        Use the LLM to convert a vague command into a precise, planner-ready goal.

        Args:
            user_input: Raw (reference-resolved) user command.

        Returns:
            Refined command string, or None if LLM is unavailable / fails.
            A None return means the caller should use the original input.

        Examples
        --------
            "open something to learn python"  →  "search python tutorial and open it"
            "find something about AI"         →  "search AI latest news on google"
            "show me a coding tutorial"       →  "search coding tutorial on youtube"
            "open github"                     →  "open github"  (already direct)
        """
        if not self.is_available():
            return None

        if not user_input or not user_input.strip():
            return None

        # Skip LLM for commands that are already clear and direct
        norm = user_input.strip().lower()
        if any(norm.startswith(p) for p in _DIRECT_PREFIXES):
            if self.verbose:
                print(f"[LLM] Input already direct — skipping refinement.")
            return None

        try:
            response = self._client.chat.completions.create(  # type: ignore[union-attr]
                model   = self.model,
                messages = [
                    {"role": "system",  "content": _SYSTEM_PROMPT},
                    {"role": "user",    "content": _USER_PROMPT_TEMPLATE.format(
                        input=user_input.strip()
                    )},
                ],
                max_tokens  = 60,
                temperature = 0.2,   # low randomness — we want consistent output
            )

            refined = response.choices[0].message.content
            if refined:
                refined = refined.strip().strip('"').strip("'")

            if not refined:
                return None

            if self.verbose:
                print(f'[LLM] refined: "{refined}"')

            return refined

        except Exception as exc:
            # Network error, rate limit, invalid key, etc. — degrade silently
            if self.verbose:
                print(f"[LLM] refine_goal failed: {exc}")
            return None

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _api_key() -> Optional[str]:
        """Return the OpenAI API key from the environment, or None if unset."""
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        return key if key else None

    def __repr__(self) -> str:
        status = "ready" if self.is_available() else "unavailable"
        return f"<LLMEngine model={self.model!r} status={status}>"
