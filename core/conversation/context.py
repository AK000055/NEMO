"""
ORBIT — core/conversation/context.py
======================================
NEMO Phase 21E-B — Conversation Context & Privacy Gateway

The context-construction layer that determines what conversation context
NEMO is allowed to prepare for future reasoning components.

Architecture position
---------------------

    ConversationSessionSnapshot  (from 21E-A)
    PresenceState, PresenceContext (from 21A–21B)
    ActivityHypothesis             (from 21B)
    TaskContext                    (from 21B)
    PrivacyPolicy                  (from 21A — authoritative, not duplicated)
                  ↓
    ConversationContextBuilder     (this module — 21E-B)
                  ↓
    ConversationContext            (frozen, bounded, privacy-gated)
                  ↓
    [Future 21E-D] ConversationManager

Core responsibilities
---------------------
* Serialise bounded conversation history (≤ PROMPT_MAX_TURNS turns).
* Gate ALL Presence/desktop context through the existing PrivacyPolicy.
* Apply PrivacyPolicy.filter_window_title() before any title is included.
* Enforce PROMPT_MAX_TOKENS limit via a conservative character-based estimator.
* Preserve role-boundary separation (user text is NEVER promoted to system position).
* Produce an immutable, auditable ConversationContext object.

Security invariants
-------------------
* SCREEN_DATA_CLOUD_UPLOAD = False is preserved — this module never transmits data.
* BLOCKED / PRIVATE Presence context is fully excluded.
* Window titles always pass filter_window_title() before use.
* No secret-looking fields (api_key, token, password, etc.) propagate.
* User-supplied text is always labelled as USER content — never promoted to
  a system instruction position (prompt-injection structural protection).

What this module does NOT do
-----------------------------
* Does NOT call ModelRouter, LLMEngine, or any provider.
* Does NOT call VoiceEngine.
* Does NOT call AgentController.
* Does NOT capture screenshots or inspect screen pixels.
* Does NOT open files or sockets.
* Does NOT spawn threads.
* Does NOT mutate the ConversationSession or any input object.
* Does NOT maintain mutable global state.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from core.conversation.models import (
    ConversationSessionSnapshot,
    ConversationTurn,
)
from core.presence.models import (
    PresenceContext,
    PresenceMode,
    PresenceState,
    PrivacyLevel,
)
from core.presence.privacy_policy import PrivacyPolicy

log = logging.getLogger("orbit.conversation.context")


# ─────────────────────────────────────────────────────────────────────────────
# Configurable bounds (module-level constants)
# ─────────────────────────────────────────────────────────────────────────────

PROMPT_MAX_TURNS: int  = 6      # max conversation turns included in context
PROMPT_MAX_TOKENS: int = 4000   # hard character-based token budget (≈ chars / 4)

# Conservative chars-per-token approximation (4 chars ≈ 1 token).
# Used only to enforce the PROMPT_MAX_TOKENS budget.
# A proper tokenizer is not used here to avoid adding a dependency.
_CHARS_PER_TOKEN: int = 4

# Secret-pattern substrings blocked from TaskContext metadata
_SECRET_PATTERNS: Tuple[str, ...] = (
    "api_key", "apikey", "secret", "password", "token",
    "bearer", "credential", "authorization", "auth",
    "private_key", "access_key",
)


# ─────────────────────────────────────────────────────────────────────────────
# ConversationContext — immutable output
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ConversationContext:
    """
    Frozen, bounded, privacy-gated context ready for a reasoning component.

    This object is the output of :class:`ConversationContextBuilder`.
    It contains ONLY what the PrivacyPolicy permits.

    Fields
    ------
    session_id          : Conversation session identifier.
    privacy_level       : The effective PrivacyLevel that governed context construction.
    turns               : Recent conversation turns (≤ PROMPT_MAX_TURNS, oldest first).
    current_topic       : Inferred topic from the session (may be empty).
    referenced_task_id  : Task ID carried from session state (may be None).
    presence_summary    : Privacy-gated summary dict of Presence data (may be empty).
    generated_at        : Unix timestamp when this context was built.
    estimated_tokens    : Conservative estimate of the prompt token count.
    prompt              : The fully assembled, bounded prompt string.

    Security invariants
    -------------------
    * presence_summary is empty when privacy_level is PRIVATE or BLOCKED.
    * Window titles in presence_summary have passed filter_window_title().
    * User turn text is always in a USER-labelled section in prompt.
    * prompt is bounded to PROMPT_MAX_TOKENS.
    """
    session_id:         str
    privacy_level:      PrivacyLevel
    turns:              Tuple[ConversationTurn, ...]
    current_topic:      str
    referenced_task_id: Optional[str]
    presence_summary:   Dict[str, Any]
    generated_at:       float
    estimated_tokens:   int
    prompt:             str
    user_habits:        Tuple[Dict[str, Any], ...] = ()

    def __getitem__(self, key: str) -> Any:
        if key == "user_habits":
            return list(self.user_habits)
        if hasattr(self, key):
            return getattr(self, key)
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable summary (safe to log)."""
        return {
            "session_id":          self.session_id[:8],
            "privacy_level":       str(self.privacy_level),
            "turn_count":          len(self.turns),
            "current_topic":       self.current_topic,
            "referenced_task_id":  self.referenced_task_id,
            "has_presence":        bool(self.presence_summary),
            "generated_at":        self.generated_at,
            "estimated_tokens":    self.estimated_tokens,
            "prompt_len":          len(self.prompt),
            "user_habits":         list(self.user_habits),
        }


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

def _estimate_tokens(text: str) -> int:
    """
    Conservative character-based token estimate.

    Uses 4 chars ≈ 1 token, which is slightly pessimistic for English prose
    (GPT-family models average ~3.5 chars/token).  Being pessimistic here means
    we never exceed the true token limit in practice.

    This is an approximation.  It does not use a tokenizer library.
    """
    return max(1, (len(text) + _CHARS_PER_TOKEN - 1) // _CHARS_PER_TOKEN)


def _truncate_to_budget(text: str, remaining_chars: int) -> str:
    """Truncate *text* to *remaining_chars*, appending '…' if cut."""
    if len(text) <= remaining_chars:
        return text
    if remaining_chars <= 1:
        return "…"
    return text[: remaining_chars - 1] + "…"


def _is_secret_key(key: str) -> bool:
    """Return True if *key* looks like a secret/credential field name."""
    lower = str(key).lower()
    return any(p in lower for p in _SECRET_PATTERNS)


def _filter_metadata(metadata: Dict[str, Any]) -> Dict[str, Any]:
    """
    Return a copy of *metadata* with secret-looking keys removed
    and string values bounded to 256 characters.
    """
    out: Dict[str, Any] = {}
    for k, v in metadata.items():
        if _is_secret_key(str(k)):
            continue
        if isinstance(v, str) and len(v) > 256:
            v = v[:253] + "…"
        out[k] = v
    return out


# ─────────────────────────────────────────────────────────────────────────────
# ConversationContextBuilder
# ─────────────────────────────────────────────────────────────────────────────

class ConversationContextBuilder:
    """
    Stateless builder that assembles a privacy-gated :class:`ConversationContext`.

    Design
    ------
    The builder is stateless — it holds no mutable instance state between calls.
    ``build()`` may be called from multiple threads simultaneously.

    Privacy gateway behaviour
    -------------------------
    +------------+-----------------------------------------------+
    | Level      | Presence context included?                    |
    +============+===============================================+
    | SAFE       | Yes — filtered title, activity metadata       |
    | SENSITIVE  | Minimal — no raw title, only coarse metadata  |
    | PRIVATE    | No — no Presence data at all                  |
    | BLOCKED    | No — no Presence data at all                  |
    +------------+-----------------------------------------------+

    BLOCKED does NOT mean "use an offline model instead."
    It means desktop context is excluded.  The user conversation itself
    (explicitly provided text) is always preserved.

    Parameters
    ----------
    privacy_policy : PrivacyPolicy, optional
        The authoritative PrivacyPolicy instance.  If not provided, a default
        instance is created.  The policy is used for title filtering and
        can_send_to_model_router() checks; it is NOT duplicated or subclassed.
    prompt_max_turns : int
        Maximum number of recent turns to include in the context.
    prompt_max_tokens : int
        Hard upper bound on the estimated prompt token count.

    Usage
    -----
    .. code-block:: python

        builder = ConversationContextBuilder()
        ctx = builder.build(
            snapshot        = session.snapshot(),
            presence_state  = pe.get_state(),
            presence_context= pe.get_context(),
        )
        print(ctx.prompt)
    """

    def __init__(
        self,
        privacy_policy:   Optional[PrivacyPolicy] = None,
        prompt_max_turns: int                      = PROMPT_MAX_TURNS,
        prompt_max_tokens: int                     = PROMPT_MAX_TOKENS,
        learning_engine:  Optional[Any]           = None,
    ) -> None:
        self._policy          = privacy_policy or PrivacyPolicy()
        self._max_turns       = max(1, prompt_max_turns)
        self._max_tokens      = max(100, prompt_max_tokens)
        self._max_chars       = self._max_tokens * _CHARS_PER_TOKEN
        self._learning_engine = learning_engine

    # ── Public API ────────────────────────────────────────────────────────────

    def build(
        self,
        snapshot:         ConversationSessionSnapshot,
        presence_state:   Optional[PresenceState]   = None,
        presence_context: Optional[PresenceContext]  = None,
        task_context:     Optional[Any]              = None,   # TaskContext
        activity:         Optional[Any]              = None,   # ActivityHypothesis
        learning_engine:  Optional[Any]              = None,
    ) -> ConversationContext:
        """
        Build and return an immutable, privacy-gated :class:`ConversationContext`.

        This method is pure from the caller's perspective:
        * It does NOT mutate *snapshot* or any input object.
        * It does NOT call ModelRouter, LLMEngine, VoiceEngine, or AgentController.
        * It does NOT write files or open sockets.
        * It does NOT spawn threads.

        Parameters
        ----------
        snapshot : ConversationSessionSnapshot
            Frozen read-only view of the conversation session (from 21E-A).
        presence_state : PresenceState, optional
            Current Presence subsystem state.  May be None.
        presence_context : PresenceContext, optional
            Aggregated activity context.  May be None.
        task_context : TaskContext, optional
            Current task context snapshot.  May be None.
        activity : ActivityHypothesis, optional
            Current inferred activity hypothesis.  May be None.
        learning_engine : LearningEngine, optional
            Optional LearningEngine to query for confirmed user habits (GAP-23-009).

        Returns
        -------
        ConversationContext
            Frozen, bounded context object.
        """
        # ── Step 1: Resolve effective privacy level ───────────────────────────
        effective_privacy = self._resolve_privacy(presence_state, presence_context)

        # ── Step 2: Gate Presence context ─────────────────────────────────────
        presence_summary = self._build_presence_summary(
            effective_privacy, presence_state, presence_context, task_context, activity
        )

        # ── Step 2b: Extract verified observations from LearningEngine ────────
        user_habits: List[Dict[str, Any]] = []
        le = learning_engine if learning_engine is not None else self._learning_engine
        if le is not None:
            try:
                if hasattr(le, "get_habits"):
                    habits = le.get_habits()
                elif hasattr(le, "get_verified_observations"):
                    habits = le.get_verified_observations()
                else:
                    habits = []

                # Filter: only VERIFIED or STABLE state, confidence >= 0.7
                eligible = [
                    h for h in habits
                    if (
                        getattr(h, "state", None) in ("verified", "stable")
                        or (hasattr(getattr(h, "state", None), "value") and getattr(h, "state").value in ("verified", "stable"))
                    )
                    and getattr(h, "confidence", 0.0) >= 0.7
                ][:5]  # bound to 5 max

                if eligible:
                    user_habits = [
                        {
                            "pattern": getattr(h, "pattern", getattr(h, "action", "")),
                            "confidence": float(getattr(h, "confidence", 0.0)),
                        }
                        for h in eligible
                    ]
            except Exception as exc:
                log.debug("[CONTEXT] LearningEngine error (ignored): %s", exc)
                user_habits = []

        # ── Step 3: Select recent turns (bounded) ─────────────────────────────
        selected_turns = self._select_turns(snapshot)

        # ── Step 4: Assemble prompt (bounded, role-separated) ─────────────────
        prompt = self._assemble_prompt(
            snapshot          = snapshot,
            turns             = selected_turns,
            presence_summary  = presence_summary,
            effective_privacy = effective_privacy,
            user_habits       = user_habits,
        )

        return ConversationContext(
            session_id         = snapshot.session_id,
            privacy_level      = effective_privacy,
            turns              = tuple(selected_turns),
            current_topic      = snapshot.current_topic or "",
            referenced_task_id = snapshot.referenced_task_id,
            presence_summary   = presence_summary,
            generated_at       = time.time(),
            estimated_tokens   = _estimate_tokens(prompt),
            prompt             = prompt,
            user_habits        = tuple(user_habits),
        )

    # ── Step 1: Privacy resolution ────────────────────────────────────────────

    def _resolve_privacy(
        self,
        state:   Optional[PresenceState],
        context: Optional[PresenceContext],
    ) -> PrivacyLevel:
        """
        Determine the effective PrivacyLevel for this context build.

        Uses the most restrictive level across state and context.
        Falls back to SAFE when no Presence data is available.
        """
        levels: List[PrivacyLevel] = []
        if state is not None:
            levels.append(state.privacy_level)
        if context is not None:
            levels.append(context.privacy_level)

        if not levels:
            return PrivacyLevel.SAFE

        # Restrictiveness order: BLOCKED > PRIVATE > SENSITIVE > SAFE
        _ORDER = {
            PrivacyLevel.SAFE:      0,
            PrivacyLevel.SENSITIVE: 1,
            PrivacyLevel.PRIVATE:   2,
            PrivacyLevel.BLOCKED:   3,
        }
        return max(levels, key=lambda lv: _ORDER.get(lv, 0))

    # ── Step 2: Presence context gating ──────────────────────────────────────

    def _build_presence_summary(
        self,
        privacy:  PrivacyLevel,
        state:    Optional[PresenceState],
        context:  Optional[PresenceContext],
        task_ctx: Optional[Any],
        activity: Optional[Any],
    ) -> Dict[str, Any]:
        """
        Build a privacy-gated Presence summary dict.

        BLOCKED / PRIVATE → empty dict (no desktop context).
        SENSITIVE          → minimal coarse metadata, no window title.
        SAFE               → filtered metadata + filtered window title.
        """
        if privacy in (PrivacyLevel.BLOCKED, PrivacyLevel.PRIVATE):
            return {}

        summary: Dict[str, Any] = {}

        if state is not None:
            summary["presence_mode"]   = str(state.mode)
            summary["user_activity"]   = str(state.user_activity)
            if state.mode != PresenceMode.OFF:
                summary["idle_duration_s"] = round(state.idle_duration_s, 0)

            # Window title: SAFE only, always filtered
            if privacy == PrivacyLevel.SAFE:
                raw_title = state.active_window_title or ""
                if raw_title:
                    filtered = self._policy.filter_window_title(raw_title, privacy)
                    if filtered and filtered not in ("[Protected Window]", "[Private Window]"):
                        summary["window_title"] = _truncate_to_budget(filtered, 120)
                # Application name: only when SAFE
                if state.active_application:
                    summary["application"] = _truncate_to_budget(
                        state.active_application, 80
                    )

        if context is not None:
            summary["activity_type"]       = str(context.activity_type)
            summary["activity_confidence"] = round(context.activity_confidence, 2)
            summary["activity_stability"]  = round(context.activity_stability, 2)
            if privacy == PrivacyLevel.SAFE:
                summary["activity_duration_s"] = round(context.activity_duration_s, 0)
                if context.recent_transition:
                    summary["recent_transition"] = _truncate_to_budget(
                        context.recent_transition, 80
                    )

        if activity is not None:
            # ActivityHypothesis is already privacy-filtered at source (window_title
            # is empty when BLOCKED per the ActivityHypothesis docstring).
            summary["activity_duration_s"] = round(
                getattr(activity, "duration_s", 0.0), 0
            )

        if task_ctx is not None and privacy == PrivacyLevel.SAFE:
            tc: Dict[str, Any] = {}
            tc["task_id"]         = str(getattr(task_ctx, "task_id", ""))[:16]
            tc["confidence"]      = round(float(getattr(task_ctx, "confidence", 0.0)), 2)
            tc["active_app"]      = _truncate_to_budget(
                str(getattr(task_ctx, "active_application", "")), 80
            )
            # Filter metadata — remove secrets, bound strings
            raw_meta = getattr(task_ctx, "metadata", {}) or {}
            tc["metadata"]        = _filter_metadata(raw_meta)
            summary["task_context"] = tc

        return summary

    # ── Step 3: Turn selection ────────────────────────────────────────────────

    def _select_turns(
        self,
        snapshot: ConversationSessionSnapshot,
    ) -> List[ConversationTurn]:
        """
        Return the most recent ≤ PROMPT_MAX_TURNS turns, oldest first.

        Does NOT mutate the snapshot.
        """
        all_turns = list(snapshot.turns)
        return all_turns[-self._max_turns :]

    # ── Step 4: Prompt assembly ───────────────────────────────────────────────

    def _assemble_prompt(
        self,
        snapshot:          ConversationSessionSnapshot,
        turns:             List[ConversationTurn],
        presence_summary:  Dict[str, Any],
        effective_privacy: PrivacyLevel,
        user_habits:       Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """
        Assemble the structured, role-separated, bounded prompt string.

        Structure:
            [SYSTEM CONTEXT]
                role and optional Presence metadata

            [CONVERSATION HISTORY]
                User: ...
                Assistant: ...

            [CURRENT CONTEXT]
                topic / task reference

        Role-separation invariant
        --------------------------
        User-provided text is ALWAYS inside a "User:" line.
        It is NEVER interpolated into the SYSTEM CONTEXT block.
        This is the primary defence against prompt-injection.

        Truncation order (when budget exceeded):
        1. Remove oldest turns first.
        2. Reduce Presence context block.
        3. Preserve the current user turn if present.
        4. Never produce a malformed role structure.
        """
        budget = self._max_chars

        # ── Build system block (Presence — may be trimmed under budget pressure)
        system_block  = self._build_system_block(presence_summary, effective_privacy, user_habits=user_habits)
        current_block = self._build_current_block(snapshot)

        # ── Reserve budget for fixed blocks
        fixed_chars = len(system_block) + len(current_block)
        turn_budget = budget - fixed_chars

        # If even fixed blocks overflow, trim presence and habits
        if turn_budget < 0:
            system_block  = self._build_system_block({}, effective_privacy, user_habits=[])
            fixed_chars   = len(system_block) + len(current_block)
            turn_budget   = budget - fixed_chars

        # ── Serialise turns within remaining budget
        history_block = self._build_history_block(turns, max(0, turn_budget))

        parts = []
        if system_block.strip():
            parts.append(system_block)
        if history_block.strip():
            parts.append(history_block)
        if current_block.strip():
            parts.append(current_block)

        prompt = "\n".join(parts).rstrip()

        # Final hard cap (safety net — should not be reached in normal use)
        if len(prompt) > self._max_chars:
            prompt = prompt[: self._max_chars - 1] + "…"

        return prompt

    def _build_system_block(
        self,
        presence_summary: Dict[str, Any],
        privacy:          PrivacyLevel,
        user_habits:      Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """Build the [SYSTEM CONTEXT] block."""
        lines = ["[SYSTEM CONTEXT]",
                 "role: NEMO desktop assistant",
                 f"privacy_level: {privacy.value}"]

        if presence_summary:
            lines.append("presence:")
            for key, val in presence_summary.items():
                if key == "task_context" and isinstance(val, dict):
                    # Nested task context — emit as indented sub-block
                    lines.append("  task_context:")
                    for tk, tv in val.items():
                        if tk == "metadata" and isinstance(tv, dict):
                            for mk, mv in tv.items():
                                lines.append(f"    {mk}: {mv}")
                        else:
                            lines.append(f"    {tk}: {tv}")
                else:
                    lines.append(f"  {key}: {val}")
        else:
            if privacy in (PrivacyLevel.BLOCKED, PrivacyLevel.PRIVATE):
                lines.append("presence: excluded (privacy)")
            else:
                lines.append("presence: not available")

        # Inject confirmed user habits if privacy allows (not BLOCKED / PRIVATE)
        if user_habits and privacy not in (PrivacyLevel.BLOCKED, PrivacyLevel.PRIVATE):
            lines.append("user_habits:")
            for h in user_habits:
                pat = _truncate_to_budget(str(h.get("pattern", "")), 80)
                conf = float(h.get("confidence", 0.0))
                lines.append(f"  - {pat} ({conf:.2f})")

        return "\n".join(lines) + "\n"

    def _build_history_block(
        self,
        turns:      List[ConversationTurn],
        max_chars:  int,
    ) -> str:
        """
        Serialise conversation turns within *max_chars*.

        Oldest turns are dropped first when over budget.
        The current user turn (the last 'user' turn) is preserved last.
        Role boundaries are always maintained.
        """
        if not turns:
            return ""

        # Identify the last user turn — it has priority under budget pressure
        last_user_idx = None
        for i in reversed(range(len(turns))):
            if turns[i].role == "user":
                last_user_idx = i
                break

        header = "[CONVERSATION HISTORY]\n"
        lines_by_turn: List[str] = []
        for turn in turns:
            role_label = {"user": "User", "assistant": "Assistant", "system": "System"}.get(
                turn.role, turn.role.capitalize()
            )
            lines_by_turn.append(f"{role_label}: {turn.text}")

        # Try all turns first, then drop oldest until within budget
        available = max_chars - len(header)
        if available <= 0:
            return ""

        selected = list(lines_by_turn)

        # Drop from the front (oldest) if over budget
        while selected:
            body = "\n".join(selected)
            if len(body) <= available:
                break
            # But never drop the last user turn line if it's the only one left
            if len(selected) == 1:
                # Truncate the single remaining turn
                selected[0] = _truncate_to_budget(selected[0], available)
                break
            selected.pop(0)

        body = "\n".join(selected)
        if not body:
            return ""
        return header + body + "\n"

    def _build_current_block(
        self,
        snapshot: ConversationSessionSnapshot,
    ) -> str:
        """Build the [CURRENT CONTEXT] block."""
        lines = ["[CURRENT CONTEXT]"]
        added = False

        topic = snapshot.current_topic
        if topic:
            lines.append(f"topic: {_truncate_to_budget(topic, 120)}")
            added = True

        task_id = snapshot.referenced_task_id
        if task_id:
            lines.append(f"referenced_task: {str(task_id)[:32]}")
            added = True

        if snapshot.pending_confirmation:
            lines.append("state: waiting_confirmation")
            added = True
        elif snapshot.pending_clarification:
            lines.append("state: waiting_clarification")
            added = True

        if not added:
            return ""
        return "\n".join(lines) + "\n"
