"""
ORBIT — core/decision_router.py
================================
Decision Router: the second component of the ORBIT Brain (Phase 2).

Receives an :class:`~core.intent_router.IntentResult` from the Intent Router
and determines:

  1. Which ORBIT **engine** (subsystem) should handle the request.
  2. Which **LLM provider** (if any) should be used for this request.
  3. Whether the **AgentPlanner** should be invoked.

Architecture
------------
The Decision Router sits between the Intent Router and the AgentPlanner:

    User command
      └─ IntentRouter.classify()     →  IntentResult
           └─ DecisionRouter.decide()  →  DecisionResult
                └─ (existing) LLM → AgentPlanner → NLPParser → TaskAutomationEngine

The router is purely advisory in Phase 2 — it attaches a :class:`DecisionResult`
to the result metadata but does not yet change which execution branch runs.
Future phases will wire DecisionResult into actual dispatch logic.

Design rules
------------
* Never duplicate provider logic — re-use LLMEngine via ``is_available()``.
* Centralized ENGINE_REGISTRY — no hardcoded engine strings elsewhere.
* ``decide()`` never raises. Graceful degradation when LLM is unavailable.
* Zero circular imports — LLMEngine injected at construction time.
* No startup side-effects (no network calls, no file I/O).

Usage
-----
  from core.decision_router import DecisionRouter, DecisionResult, ENGINE_REGISTRY

  dr = DecisionRouter(llm=llm_engine, verbose=True)
  result = dr.decide(intent_result)

  print(result.engine)           # "browser"
  print(result.provider)         # "gemini"
  print(result.planner_required) # False
  print(result.confidence)       # 0.95
  print(result.reason)           # "Browser search maps to browser engine; no planner needed."

Integration
-----------
  In ORBITRuntime.run():
      _decision = self.decision_router.decide(_intent_result)
      self.decision_history.append(_decision)
      result["decision_engine"]    = _decision.engine
      result["decision_provider"]  = _decision.provider
      result["planner_required"]   = _decision.planner_required

  In main.py CLI:
      decision_debug <command>   — full breakdown: intent + engine + provider + planner
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from core.llm_engine import LLMEngine
    from core.intent_router import IntentResult

# ── Logger ────────────────────────────────────────────────────────────────────
_log = logging.getLogger("orbit.decision_router")


# ══════════════════════════════════════════════════════════════════════════════
# Engine registry  (centralized — no hardcoded strings anywhere else)
# ══════════════════════════════════════════════════════════════════════════════

ENGINE_REGISTRY: Dict[str, str] = {
    # name          description
    "browser":      "Web browser automation (search, open, navigate)",
    "desktop":      "Desktop OS control (apps, windows, settings)",
    "filesystem":   "File and directory operations",
    "vision":       "Screen capture, OCR, and visual click",
    "memory":       "Long-term memory store and retrieval",
    "context":      "Situational awareness and context queries",
    "automation":   "Multi-step workflow / macro execution",
    "calendar":     "Calendar and scheduling operations",
    "communication":"Email, chat, and messaging",
    "media":        "Media playback and control",
    "system":       "OS power / volume / brightness controls",
    "uia":          "Native Windows UI Automation (accessibility tree inspection and control)",
    "llm":          "Direct LLM conversation (knowledge, coding, chat)",
    "planner":      "Multi-step planning via AgentPlanner",
    "unknown":      "No engine could be determined",
}

# Sentinel — returned when no engine matches
_ENGINE_UNKNOWN = "unknown"

# Provider sentinel — no LLM needed for this request
_PROVIDER_NONE = "none"

# ── Intent → Engine mapping (single source of truth) ─────────────────────────
# Maps every intent key from INTENT_REGISTRY to an engine name.
_INTENT_TO_ENGINE: Dict[str, str] = {
    "browser.search":      "browser",
    "browser.open":        "browser",
    "desktop.open":        "desktop",
    "desktop.close":       "desktop",
    "desktop.settings":    "desktop",
    "filesystem":          "filesystem",
    "vision.describe":     "vision",
    "vision.find":         "vision",
    "vision.click":        "vision",
    "memory.query":        "memory",
    "context.query":       "context",
    "automation.workflow": "automation",
    "uia.discover_windows":   "uia",
    "uia.inspect_window":     "uia",
    "uia.inspect_element":    "uia",
    "uia.set_focus":          "uia",
    "uia.invoke_element":     "uia",
    "uia.set_value":          "uia",
    "uia.scroll_vertical":    "uia",
    "uia.scroll_horizontal":  "uia",
    "uia.set_scroll_percent": "uia",
    "uia.scroll_into_view":   "uia",
    "uia.get_scroll_state":   "uia",
    "uia.expand":             "uia",
    "uia.collapse":           "uia",
    "uia.toggle_expand":      "uia",
    "uia.get_expand_state":   "uia",
    "uia.get_toggle_state":   "uia",
    "uia.toggle":             "uia",
    "uia.set_toggle_state":   "uia",
    "uia.execute_manifest":   "uia",
    "uia.find_virtualized_item": "uia",
    "uia.realize_virtualized_item": "uia",
    "uia.get_selection":        "uia",
    "uia.get_selection_capabilities": "uia",
    "uia.select_item":          "uia",
    "uia.add_to_selection":     "uia",
    "uia.remove_from_selection": "uia",
    "uia.select_combobox_item": "uia",
    "uia.find_menu_items":      "uia",
    "uia.navigate_menu_path":   "uia",
    "uia.activate_menu_item":   "uia",
    "calendar":            "calendar",
    "communication":       "communication",
    "media":               "media",
    "system.control":      "system",
    "coding":              "llm",
    "knowledge.question":  "llm",
    "general.chat":        "llm",
    "unknown":             "unknown",
    "ambiguous":           "planner",   # ambiguous → let AgentPlanner decide
}

# ── Intent → provider preference ─────────────────────────────────────────────
# When an engine needs LLM assistance, which provider is preferred?
# "auto" = use whatever is available (LLMEngine decides).
# "none" = no LLM needed.
_INTENT_TO_PROVIDER: Dict[str, str] = {
    "browser.search":      "none",
    "browser.open":        "none",
    "desktop.open":        "none",
    "desktop.close":       "none",
    "desktop.settings":    "none",
    "filesystem":          "none",
    "vision.describe":     "auto",   # vision engines can use LLM for description
    "vision.find":         "none",
    "vision.click":        "none",
    "memory.query":        "none",
    "context.query":       "auto",
    "automation.workflow": "auto",
    "uia.discover_windows":   "none",
    "uia.inspect_window":     "none",
    "uia.inspect_element":    "none",
    "uia.set_focus":          "none",
    "uia.invoke_element":     "none",
    "uia.set_value":          "none",
    "uia.scroll_vertical":    "none",
    "uia.scroll_horizontal":  "none",
    "uia.set_scroll_percent": "none",
    "uia.scroll_into_view":   "none",
    "uia.get_scroll_state":   "none",
    "uia.expand":             "none",
    "uia.collapse":           "none",
    "uia.toggle_expand":      "none",
    "uia.get_expand_state":   "none",
    "uia.get_toggle_state":   "none",
    "uia.toggle":             "none",
    "uia.set_toggle_state":   "none",
    "uia.execute_manifest":   "none",
    "uia.find_virtualized_item": "none",
    "uia.realize_virtualized_item": "none",
    "uia.get_selection":        "none",
    "uia.get_selection_capabilities": "none",
    "uia.select_item":          "none",
    "uia.add_to_selection":     "none",
    "uia.remove_from_selection": "none",
    "uia.select_combobox_item": "none",
    "uia.find_menu_items":      "none",
    "uia.navigate_menu_path":   "none",
    "uia.activate_menu_item":   "none",
    "calendar":            "none",
    "communication":       "none",
    "media":               "none",
    "system.control":      "none",
    "coding":              "auto",
    "knowledge.question":  "auto",
    "general.chat":        "auto",
    "unknown":             "none",
    "ambiguous":           "auto",
}

# ── Intent → planner_required ─────────────────────────────────────────────────
# True when AgentPlanner should be invoked for this intent.
_INTENT_PLANNER_REQUIRED: Dict[str, bool] = {
    "browser.search":      False,
    "browser.open":        False,
    "desktop.open":        False,
    "desktop.close":       False,
    "desktop.settings":    False,
    "filesystem":          True,    # file ops may need multi-step planning
    "vision.describe":     False,
    "vision.find":         False,
    "vision.click":        False,
    "memory.query":        False,
    "context.query":       False,
    "automation.workflow": True,    # multi-step → always plan
    "uia.discover_windows":   False,
    "uia.inspect_window":     False,
    "uia.inspect_element":    False,
    "uia.set_focus":          False,
    "uia.invoke_element":     False,
    "uia.set_value":          False,
    "uia.scroll_vertical":    False,
    "uia.scroll_horizontal":  False,
    "uia.set_scroll_percent": False,
    "uia.scroll_into_view":   False,
    "uia.get_scroll_state":   False,
    "uia.expand":             False,
    "uia.collapse":           False,
    "uia.toggle_expand":      False,
    "uia.get_expand_state":   False,
    "uia.get_toggle_state":   False,
    "uia.toggle":             False,
    "uia.set_toggle_state":   False,
    "uia.execute_manifest":   False,
    "uia.find_virtualized_item": False,
    "uia.realize_virtualized_item": False,
    "uia.get_selection":        False,
    "uia.get_selection_capabilities": False,
    "uia.select_item":          False,
    "uia.add_to_selection":     False,
    "uia.remove_from_selection": False,
    "uia.select_combobox_item": False,
    "uia.find_menu_items":      False,
    "uia.navigate_menu_path":   False,
    "uia.activate_menu_item":   False,
    "calendar":            True,
    "communication":       True,
    "media":               False,
    "system.control":      False,
    "coding":              False,
    "knowledge.question":  False,
    "general.chat":        False,
    "unknown":             True,    # unknown → let planner try
    "ambiguous":           True,    # ambiguous → always plan
}


# ══════════════════════════════════════════════════════════════════════════════
# DecisionResult dataclass
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class DecisionResult:
    """
    Output of :meth:`DecisionRouter.decide`.

    Attributes
    ----------
    engine : str
        Which ORBIT subsystem should handle this request.
        One of the keys in :data:`ENGINE_REGISTRY`.
    provider : str
        Which LLM provider to use, or ``"none"`` if no LLM is needed,
        or ``"auto"`` if the LLMEngine should pick the best available.
        When the preferred provider is unavailable, this field reflects
        the actual provider that will be used (or ``"none"``).
    planner_required : bool
        Whether the AgentPlanner should be invoked for this request.
    confidence : float
        Router confidence in [0.0, 1.0].
    reason : str
        Human-readable explanation of why these decisions were made.
    metadata : Dict[str, Any]
        Arbitrary extra data reserved for future routing logic.
    decision_time_ms : float
        Wall-clock time in milliseconds for this decision call.
    """

    engine:           str
    provider:         str
    planner_required: bool
    confidence:       float
    reason:           str
    metadata:         Dict[str, Any] = field(default_factory=dict)
    decision_time_ms: float          = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadata", dict(self.metadata))

    def __repr__(self) -> str:          # pragma: no cover
        return (
            f"DecisionResult("
            f"engine={self.engine!r}, "
            f"provider={self.provider!r}, "
            f"planner_required={self.planner_required}, "
            f"confidence={self.confidence:.2f}, "
            f"time={self.decision_time_ms:.1f}ms)"
        )


# ══════════════════════════════════════════════════════════════════════════════
# Provider resolution helpers
# ══════════════════════════════════════════════════════════════════════════════

def _resolve_provider(
    preferred: str,
    llm: Optional["LLMEngine"],
) -> str:
    """
    Resolve the final provider string given the *preferred* value and the
    current LLM state.

    Rules
    -----
    * ``"none"``  → stays ``"none"`` (no LLM needed).
    * ``"auto"``  → returns the active provider name if available, else ``"none"``.
    * Named provider (``"gemini"`` etc.) → returns that name if LLM is active and
      matches, otherwise falls back to whatever is available (graceful degradation).
    """
    if preferred == _PROVIDER_NONE:
        return _PROVIDER_NONE

    if llm is None or not llm.is_available():
        return _PROVIDER_NONE

    active = llm._provider.provider_name if llm._provider else _PROVIDER_NONE

    if preferred == "auto":
        return active

    # Named preference — check if it matches the active provider
    if active == preferred:
        return preferred

    # Fallback: preferred not available, use whatever is active
    return active


# ══════════════════════════════════════════════════════════════════════════════
# DecisionRouter
# ══════════════════════════════════════════════════════════════════════════════

class DecisionRouter:
    """
    Phase 2 of the ORBIT Brain — maps an :class:`~core.intent_router.IntentResult`
    to a concrete :class:`DecisionResult` describing engine, provider, and
    planning requirements.

    Parameters
    ----------
    llm : LLMEngine, optional
        The shared :class:`~core.llm_engine.LLMEngine` instance from
        :class:`ORBITRuntime`.  Used only to check provider availability;
        never used to make new API calls.
    verbose : bool
        Print ``[DECISION]`` log lines to stdout for every decision.

    Thread safety
    -------------
    :meth:`decide` is stateless and safe to call concurrently.
    """

    def __init__(
        self,
        llm:     Optional["LLMEngine"] = None,
        verbose: bool = False,
    ) -> None:
        self._llm     = llm
        self._verbose = verbose

    # ── Public API ────────────────────────────────────────────────────────────

    def decide(self, intent_result: "IntentResult") -> DecisionResult:
        """
        Map an :class:`~core.intent_router.IntentResult` to a
        :class:`DecisionResult`.

        Always returns a valid result.  Never raises.

        Parameters
        ----------
        intent_result : IntentResult
            Classification output from the Intent Router.

        Returns
        -------
        DecisionResult
        """
        t0 = time.perf_counter()
        try:
            result = self._decide_internal(intent_result)
        except Exception as exc:
            _log.warning("[DECISION] Unexpected error in decide(): %s", exc)
            result = self._fallback(
                intent_result.intent if intent_result else "unknown",
                f"Decision error: {exc}",
            )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        object.__setattr__(result, "decision_time_ms", round(elapsed_ms, 2))
        self._log(intent_result, result)
        return result

    # ── Internal logic ────────────────────────────────────────────────────────

    def _decide_internal(self, intent_result: "IntentResult") -> DecisionResult:
        """Core mapping logic — called by decide()."""
        intent = intent_result.intent if intent_result else "unknown"
        confidence = intent_result.confidence if intent_result else 0.0

        # Look up engine, preferred provider, and planner flag
        engine           = _INTENT_TO_ENGINE.get(intent, _ENGINE_UNKNOWN)
        preferred_prov   = _INTENT_TO_PROVIDER.get(intent, _PROVIDER_NONE)
        planner_required = _INTENT_PLANNER_REQUIRED.get(intent, True)

        # Resolve actual provider (handles LLM unavailability gracefully)
        actual_provider  = _resolve_provider(preferred_prov, self._llm)

        # Build reason string
        reason_parts: List[str] = []

        if engine == _ENGINE_UNKNOWN:
            reason_parts.append(f"Intent {intent!r} has no engine mapping.")
            planner_required = True   # unknown → always plan
        else:
            reason_parts.append(f"Intent {intent!r} maps to {engine!r} engine.")

        if planner_required:
            reason_parts.append("AgentPlanner invocation required.")
        else:
            reason_parts.append("AgentPlanner not required.")

        if preferred_prov == _PROVIDER_NONE:
            reason_parts.append("No LLM provider needed for this intent.")
        elif actual_provider == _PROVIDER_NONE:
            reason_parts.append(
                f"Preferred provider {preferred_prov!r} unavailable; LLM skipped."
            )
        else:
            reason_parts.append(f"Using LLM provider {actual_provider!r}.")

        # Decision confidence = intent confidence scaled slightly by mapping certainty
        # Perfect mapping (intent known) → keep confidence; unknown → reduce
        decision_confidence = confidence if engine != _ENGINE_UNKNOWN else confidence * 0.6

        return DecisionResult(
            engine=engine,
            provider=actual_provider,
            planner_required=planner_required,
            confidence=round(decision_confidence, 4),
            reason=" ".join(reason_parts),
            metadata={
                "intent":           intent,
                "intent_method":    intent_result.method    if intent_result else "",
                "intent_source":    intent_result.source    if intent_result else "",
                "intent_entities":  intent_result.entities  if intent_result else [],
                "preferred_provider": preferred_prov,
            },
            decision_time_ms=0.0,   # timing set by decide()
        )

    def _fallback(self, intent: str, reason: str) -> DecisionResult:
        """Emergency fallback — returned when _decide_internal raises."""
        return DecisionResult(
            engine=_ENGINE_UNKNOWN,
            provider=_PROVIDER_NONE,
            planner_required=True,
            confidence=0.0,
            reason=reason,
            metadata={"intent": intent, "fallback": True},
            decision_time_ms=0.0,
        )

    # ── Logging ───────────────────────────────────────────────────────────────

    def _log(
        self,
        intent_result: Optional["IntentResult"],
        decision: DecisionResult,
    ) -> None:
        """Emit a structured [DECISION] log line."""
        intent = intent_result.intent if intent_result else "unknown"
        msg = (
            f"[DECISION] Intent: {intent}  "
            f"Engine: {decision.engine}  "
            f"Provider: {decision.provider}  "
            f"Planner: {decision.planner_required}  "
            f"Conf: {decision.confidence:.2f}  "
            f"Time: {decision.decision_time_ms:.1f}ms"
        )
        _log.info(msg)
        if self._verbose:
            print(f"  {msg}")

    def __repr__(self) -> str:          # pragma: no cover
        llm_state = "llm=available" if (
            self._llm and self._llm.is_available()
        ) else "llm=unavailable"
        return f"DecisionRouter({llm_state}, engines={len(ENGINE_REGISTRY)})"
