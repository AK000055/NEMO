# Phase 21C — Opportunity Detection & Proactive Intelligence Foundation

## Purpose

Phase 21C adds the third layer of the NEMO desktop intelligence pipeline:

```
21A PresenceEngine         "What is happening on the desktop?"
    |
21B ActivityUnderstanding  "What is the user probably doing?"
    |
21C OpportunityDetector    "Is there a possibly useful reason for NEMO to assist?"
    |
Opportunity                (advisory data -- NOT an action)
    |
[Future] Conversation / Suggestion Layer
```

The output of Phase 21C is an **Opportunity** -- a structured, immutable data
object that represents a *possibility* of assistance.  It is never an action,
a command, or a factual claim about user intent.

---

## Architecture

All Phase 21C code lives in `core/presence/`:

| File | Responsibility |
|---|---|
| `opportunity_models.py` | Enums and frozen `Opportunity` dataclass |
| `opportunity_rules.py` | Stateless deterministic rule functions |
| `opportunity_history.py` | Bounded thread-safe cooldown/history |
| `opportunity_metrics.py` | Thread-safe detection counters |
| `opportunity_detector.py` | Orchestrator: mode policy, rules, cooldown |

`PresenceEngine` integrates `OpportunityDetector` in its observation loop
(no new thread -- uses the existing `nemo-presence` daemon thread cadence).

---

## Opportunity Model

`Opportunity` is a frozen (immutable) dataclass.

Key fields:

| Field | Type | Description |
|---|---|---|
| `opportunity_type` | `OpportunityType` | Possible category of assistance |
| `confidence` | `float` | Probabilistic estimate in [0.0, 0.95] |
| `priority` | `OpportunityPriority` | Advisory priority for suggestion layer |
| `reason` | `str` | Human-readable description (privacy-safe) |
| `supporting_evidence` | `Tuple[str, ...]` | Observational signals that raised confidence |
| `activity_type` | `ActivityType` | Activity at detection time |
| `task_id` | `str` | Task context ID at detection time |
| `expires_at` | `float` | When this opportunity becomes stale |
| `cooldown_key` | `str` | Key for deduplication/cooldown |
| `interruptibility` | `Interruptibility` | Advisory for the future notification layer |
| `source` | `OpportunitySource` | Which signal category produced this |

The `OPPORTUNITY_NONE` sentinel is returned when no opportunity is detected.

### OpportunityType values

- `NONE` -- safe default
- `POSSIBLE_DEBUGGING_HELP`
- `POSSIBLE_RESEARCH_HELP`
- `POSSIBLE_WRITING_HELP`
- `POSSIBLE_DOCUMENT_HELP`
- `POSSIBLE_PRESENTATION_HELP`
- `POSSIBLE_SPREADSHEET_HELP`
- `POSSIBLE_WORKFLOW_HELP`
- `POSSIBLE_REPEATED_ACTION`
- `POSSIBLE_BLOCKER`
- `POSSIBLE_CONTEXT_SWITCH`
- `POSSIBLE_TASK_RESUMPTION`
- `POSSIBLE_PRODUCTIVITY_ASSIST`
- `USER_EXPLICIT_REQUEST`

---

## Semantic Contract

> An Opportunity is a POSSIBILITY, not a fact.

Permitted language:
- *possible*, *likely*, *potential*, *evidence*, *confidence*, *opportunity*

Forbidden language (unless user explicitly requested):
- *definitely needs help*, *user is stuck*, *user wants X*, *user intends to do X*

The `confidence` score is a probabilistic estimate, never a certainty.
It is capped at `MAX_OPPORTUNITY_CONFIDENCE = 0.95`.

`supporting_evidence` is a list of observational signals.
Evidence raises probability -- it does not prove intent.

---

## Scoring

Opportunity confidence is deliberately lower than activity confidence. This
prevents the false equivalence:

```
CODING confidence = 0.90
!=
POSSIBLE_DEBUGGING_HELP confidence = 0.90
```

Rules apply a scaling factor (typically 0.60-0.80 of activity confidence) plus
optional bonuses for strong evidence. The overall confidence is then checked
against the mode-dependent floor.

### Mode floors

| Mode | Confidence floor |
|---|---|
| OFF | N/A (no detection) |
| SIMPLE | 0.75 (conservative) |
| LIVE | 0.50 (standard) |
| HYPER | 0.35 (sensitive, but bounded) |

---

## Detection Rules (conservative by design)

Each rule is a **pure function** -- no I/O, no state, no side effects.

| Rule | Required conditions |
|---|---|
| `evaluate_debugging_help` | DEBUGGING/DEVELOPMENT, conf >= 0.55, stability >= 0.35, duration >= 120s |
| `evaluate_research_help` | RESEARCH/BROWSING, conf >= 0.50, duration >= 180s, >= 2 transitions |
| `evaluate_writing_help` | WRITING, conf >= 0.55, stability >= 0.35, duration >= 90s |
| `evaluate_document_help` | DOCUMENT_EDITING, conf >= 0.55, duration >= 120s |
| `evaluate_spreadsheet_help` | SPREADSHEET_WORK, conf >= 0.55, duration >= 120s |
| `evaluate_workflow_help` | >= 3 distinct apps, >= 5 transitions (300s window) |
| `evaluate_context_switch` | >= 3 transitions in 60s, stability < 0.35 |
| `evaluate_productivity_assist` | productive activity, conf >= 0.65, stability >= 0.40, duration >= 150s |

---

## Negative / Silence Rules

The detector is **conservative** -- false positives are worse than missing a
weak opportunity.

Global silence conditions (apply to all rules):
- `PresenceMode.OFF` -- no opportunities
- `PrivacyLevel.BLOCKED` -- no opportunities
- `UserActivityState.IDLE` and `idle_duration_s > 60` -- suppressed
- `confidence < floor` -- suppressed
- `stability < 0.20` -- suppressed
- `duration_s < 90` -- suppressed

Activity-specific silence:
- `PRESENTATION` -- all unsolicited productivity assistance suppressed
- `MEDIA_CONSUMPTION` -- all productivity assistance suppressed
- Browser open alone (no transitions) -- no research signal

---

## Cooldown & Deduplication

`OpportunityHistory` tracks cooldown keys (activity + opportunity type).

| Scenario | Default cooldown |
|---|---|
| Same opportunity (re-detected) | 5 minutes |
| Dismissed by user | 15 minutes |

All cooldown values are **configurable** via `opportunity_detection` config key.
They are NOT hardcoded throughout the codebase.

---

## Interruption Intelligence

`Interruptibility` is advisory metadata for the **future** Conversation layer.
It is NOT permission to interrupt the user.

| Activity | Interruptibility |
|---|---|
| PRESENTATION | NEVER |
| MEDIA_CONSUMPTION | LOW |
| COMMUNICATION | LOW |
| CODING / DEBUGGING | NORMAL |
| WRITING / DOCUMENT_EDITING | NORMAL |
| USER_EXPLICIT_REQUEST | HIGH |

---

## Presence Modes

| Mode | Behaviour |
|---|---|
| OFF | No detection. OPPORTUNITY_NONE always returned. |
| SIMPLE | High confidence floor (0.75). Low-frequency detection only. |
| LIVE | Standard detection (floor 0.50). |
| HYPER | Lower floor (0.35). More sensitive but preserves all safety invariants. |

HYPER does NOT bypass privacy, permission, cooldowns, or safety policies.

---

## Privacy

Phase 21C maintains all Phase 21A/21B privacy invariants:

- `SCREEN_DATA_CLOUD_UPLOAD = False` (always)
- No raw screen pixels read
- No cloud/network calls
- No external API calls
- `PrivacyLevel.BLOCKED` context -- immediate suppression
- Only already privacy-filtered context is used
- No file content access
- No browser content scraping

---

## Security

- No `execute()`, `run_action()`, `open_application()` in any Phase 21C class
- No subprocess module usage
- No `shell=True`
- No `ModelRouter` calls
- No keyboard/mouse automation
- No autonomous execution triggered by opportunity

---

## Task Isolation

Every `Opportunity` carries the `task_id` from the `TaskContext` at detection
time. Cooldown keys include context keys where needed.

When the task session resets (mode change, session restart), old cooldown keys
expire naturally and do not leak into the new session.

---

## Relationship with Phase 21A (PresenceEngine)

21C is a consumer of 21A data. It does NOT:
- Create a second PresenceEngine
- Create a new observation thread
- Duplicate window/screen monitoring

It uses:
- `PresenceState.mode` -- mode gate
- `PresenceState.privacy_level` -- privacy gate
- `PresenceState.user_activity` -- idle suppression
- `PresenceState.idle_duration_s` -- idle duration check

It adds:
- `PresenceEventType.OPPORTUNITY_DETECTED` -- emitted on non-NONE results
- `PresenceEngine.get_opportunity()` -- public API

---

## Relationship with Phase 21B (ActivityUnderstanding)

21C is a consumer of 21B data. It does NOT:
- Duplicate activity inference
- Modify `ActivityHypothesis`
- Run its own signal-weight computation

It uses:
- `ActivityHypothesis.activity_type` -- rule routing
- `ActivityHypothesis.confidence` -- confidence scaling input
- `ActivityHypothesis.stability` -- stability guard
- `ActivityHypothesis.duration_s` -- duration guard
- `ActivityHypothesis.evidence` -- supporting evidence passthrough
- `TaskContext.recent_transitions` -- pattern detection
- `TaskContext.recent_apps` -- workflow detection

---

## Relationship with User Intelligence

User Intelligence is an **advisory-only** signal source. 21C:

- Does NOT call LearningEngine to learn
- Does NOT modify UserProfile
- Does NOT create duplicate habit/workflow models
- Does NOT treat learned patterns as proof of current intent

---

## Why Opportunity != Action

```
Opportunity              -->   advisory data, human review required
    |
Conversation / Approval  -->   user decides
    |
AgentController          -->   validated request
    |
UniversalDesktopAgent    -->   safe, permissioned execution
    |
Verification             -->   confirmation
```

An Opportunity never directly triggers any action.

---

## Configuration Reference

```python
opportunity_detection = {
    "enabled": True,
    "min_confidence": 0.50,
    "simple_mode_min_confidence": 0.75,
    "hyper_mode_confidence_reduction": 0.15,
    "cooldown_seconds": 300,           # 5 minutes
    "dismissed_cooldown_seconds": 900, # 15 minutes
    "max_history": 100,
    "max_opportunities_per_window": 3,
    "min_activity_duration_s": 90.0,
    "min_stability": 0.20,
    "idle_suppression_threshold_s": 60.0,
}
```

---

## CLI / Status

`PresenceEngine.status()` now includes:

```json
"opportunity": {
    "type": "POSSIBLE_DEBUGGING_HELP",
    "confidence": 0.63,
    "priority": "MEDIUM",
    "interruptibility": "NORMAL"
}
```

No notification, TTS, voice, or popup is emitted in Phase 21C.

---

## Performance

- Target: < 5ms average detection latency
- All rules are pure Python (no I/O, no network, no disk)
- No LLM calls
- Detection runs in the existing `nemo-presence` daemon thread
- History uses `collections.deque(maxlen=100)` -- no unbounded growth

---

## Tests

`tests/test_phase21c_opportunity_detection.py` -- 144 tests covering:
- Groups A through AG (all 33 spec groups)
- 12 adversarial scenarios
- Thread safety, cooldown, expiry, metrics, event integration
- Cloud/subprocess/execution security assertions

---

*Phase 21C -- Opportunity Detection & Proactive Intelligence Foundation*
*NEMO Architecture*
