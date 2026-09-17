# NEMO Phase 21D — Suggestion & Interruption Intelligence

## Overview

Phase 21D is the **Suggestion & Interruption Intelligence** layer of the NEMO Presence subsystem.

It operates between Phase 21C (Opportunity Detection) and a future Conversation layer:

```
Observation
    ↓
Activity (Phase 21B)
    ↓
Opportunity (Phase 21C)
    ↓
Suggestion Policy (Phase 21D) ← THIS PHASE
    ↓
[Future] Conversation Layer
    ↓
User Approval
    ↓
AgentController → UniversalDesktopAgent → Verification
```

**Phase 21C** answers: "Is there a potentially useful opportunity?"  
**Phase 21D** answers: "Should NEMO surface a suggestion about that opportunity now?"

---

## Semantic Contracts

### Opportunity ≠ Suggestion ≠ Action

| Concept | Meaning |
|---------|---------|
| `Opportunity` | A *possible* assistance opportunity detected from passive observation |
| `Suggestion` | A structured *decision* that an opportunity should be surfaced |
| `Action` | An actual operation on the user's system — **never triggered by 21D** |

A `Suggestion` is advisory data. It is **not**:
- Permission to interrupt the user
- An instruction to speak (no TTS in Phase 21D)
- An autonomous execution request
- A UI popup or notification

### requires_user_confirmation

`Suggestion.requires_user_confirmation` is always `True`, enforced in `__post_init__`. It cannot be set to `False`.

---

## IntentRouter Integration Decision

**Phase 21D operates in inferred-only mode. IntentRouter is NOT called.**

`IntentRouter` classifies on-demand text commands entered by the user. It does not maintain a live "current explicit intent" state that `PresenceEngine` can passively read.

If a user explicitly asks NEMO for help, that request flows through:
```
IntentRouter → AgentController → UniversalDesktopAgent
```

Phase 21D handles the orthogonal concern: proactive inferred suggestions from passive activity context.

`IntentSource.EXPLICIT` is reserved for future integration when the two pipelines are unified.

---

## SUGGESTION_READY Event Semantics

`SUGGESTION_READY` means:  
**"A new suggestion has passed proactive policy and is eligible to be handed to a future delivery/conversation layer."**

It does **NOT** mean:
- NEMO should speak now
- NEMO has permission to interrupt
- Any voice/TTS operation should begin
- A popup should appear

`SUGGESTION_READY` is emitted **only** when a NEW suggestion crosses the eligibility threshold. It is **never** emitted on every `PresenceEngine` loop cycle.

---

## Metric Semantics

| Metric | Meaning |
|--------|---------|
| `policy_evaluations` | Times `evaluate()` was called |
| `suggestions_created` | Suggestions that passed all policy gates |
| `suggestions_eligible` | Same as created — eligible for future delivery |
| `suggestions_suppressed` | Blocked by any policy gate |
| `suggestions_deduplicated` | Suppressed specifically by cooldown |
| `suggestions_expired` | Suggestions whose `expires_at` has passed |
| `interruption_budget_hits` | Times the hourly budget gate fired |

**Note:** `suggestions_delivered`, `suggestions_dismissed`, `suggestions_accepted` belong to the future Conversation layer. Phase 21D does not implement delivery.

---

## New Files

### `core/presence/suggestion_models.py`
Frozen `Suggestion` dataclass and enums:
- `SuggestionType` (10 values)
- `SuggestionPriority` (5 values)
- `DeliveryMode` (3 values: SILENT, TEXT, VOICE)
- `IntentSource` (2 values: INFERRED, EXPLICIT)
- `Suggestion` (frozen dataclass, 18 fields)
- `SUGGESTION_NONE` sentinel
- `MAX_SUGGESTION_CONFIDENCE = 0.90`

### `core/presence/suggestion_history.py`
Bounded thread-safe history with:
- `deque(maxlen=max_history)` — bounded eligible suggestion log
- Per-key cooldown tracking
- Repeated-dismissal escalation (`repeated_dismissal_multiplier`)
- Sliding-window hourly budget (`_eligible_ts`)
- Minimum gap tracking (`_last_eligible_ts`)

### `core/presence/suggestion_metrics.py`
Thread-safe counters for the Suggestion subsystem.

### `core/presence/suggestion_policy.py`
Deterministic policy (no LLM, no network):
- 13-gate pipeline — all gates must pass
- Pure Python, target < 5ms per evaluation

**Policy gates (AND conditions):**
1. OFF mode → SUGGESTION_NONE
2. Disabled in config → SUGGESTION_NONE
3. BLOCKED privacy → SUGGESTION_NONE
4. Opportunity is NONE → SUGGESTION_NONE
5. Confidence < `inferred_min_confidence` (0.75) → SUGGESTION_NONE
6. IDLE user above threshold → SUGGESTION_NONE
7. PRESENTATION activity → SUGGESTION_NONE
8. MEDIA_CONSUMPTION activity → SUGGESTION_NONE
9. UNKNOWN activity → SUGGESTION_NONE
10. Low stability (< 0.25) or short duration → SUGGESTION_NONE
11. Hourly budget exhausted → SUGGESTION_NONE
12. Minimum gap not elapsed → SUGGESTION_NONE
13. Cooldown active for key → SUGGESTION_NONE

### `core/presence/interruption_policy.py`
Computes advisory `Interruptibility` for a candidate `Suggestion`.

**Separation of concerns:**
- `SuggestionPolicy` decides: *"Should this become a suggestion?"*
- `InterruptionPolicy` decides: *"How interruptible is the context?"*

These are never merged.

### `core/presence/suggestion_engine.py`
Orchestrator. Single entry point: `evaluate(opportunity, task_ctx, state) → Suggestion`.

---

## Modified Files

| File | Change |
|------|--------|
| `core/presence/models.py` | Added `SUGGESTION_READY` to `PresenceEventType`; ALL count 10→11 |
| `core/presence/presence_engine.py` | Added `_suggestion_engine`, `_get_suggestion_engine()`, `get_suggestion()`, extended `status()`, integrated into `_loop()` |
| `core/presence/__init__.py` | Phase 21D exports |
| `tests/test_phase21_presence_foundation.py` | Event type count 10→11 |
| `conftest.py` | Added `test_decision_router.py` and `test_execution_monitor.py` to `collect_ignore` |

---

## Configuration Defaults

```python
suggestion_policy = {
    "enabled": True,
    "max_proactive_suggestions_per_hour": 6,
    "minimum_gap_seconds": 300,
    "dismissal_cooldown_seconds": 900,
    "repeated_dismissal_multiplier": 2.0,
    "max_history": 100,
    "inferred_min_confidence": 0.75,
    "explicit_request_priority": "HIGH",
    "min_stability_window_s": 30.0,
    "idle_suppression_threshold_s": 60.0,
}
```

---

## Safety Invariants

All Phase 21A/21B/21C invariants are preserved:

- `autonomous_actions_enabled = False` (always)
- No subprocess usage
- No LLM calls in steady-state policy evaluation
- No network / cloud calls
- No screen capture
- No execute() / open_application()
- OFF mode → no detection, no suggestions
- BLOCKED privacy → no output
- `requires_user_confirmation = True` (always enforced)
- No new daemon threads (runs in existing `nemo-presence` thread)

---

## Test Coverage

**197 tests** in `tests/test_phase21d_suggestion_interruption.py`, groups A–AI.

Includes all 14 mandated adversarial scenarios:
1. Low-confidence coding does not produce suggestion
2. Single .py title does not meet confidence threshold
3. Spotify/media does not produce productivity suggestion
4. Rapid app switching (low stability) suppressed
5. Presentation activity suppresses inferred suggestions
6. Media consumption suppresses productivity
7. Idle user suppressed
8. Low confidence < 0.75 always suppressed
9. Repeated dismissal escalates cooldown
10. Global hourly budget (6/hour) enforced
11. Task switch: stale suggestion tied to new task_id
12. HYPER mode does NOT bypass safety gates
13. Explicit request gets HIGH interruptibility
14. BLOCKED privacy suppresses all suggestion types

---

## Future Integration Points

- **Conversation Layer**: consume `SUGGESTION_READY` events, call `PRESENCE_ENGINE.get_suggestion()`, transform to natural language via ModelRouter, request user confirmation
- **IntentRouter integration**: when a user command matches explicit help request, the IntentRouter result could be consumed by SuggestionEngine to set `IntentSource.EXPLICIT`
- **Delivery metrics**: `suggestions_delivered`, `suggestions_dismissed`, `suggestions_accepted` to be tracked by the Conversation layer
