# NEMO Phase 21B - Activity and Context Intelligence

**Branch:** vision-v2 | **Builds on:** Phase 21A (Presence Foundation)

## Overview

Phase 21B transforms raw desktop observations from Phase 21A into a reliable,
evidence-based understanding of what the user is currently doing.

| Phase 21A could say | Phase 21B can say |
|---|---|
| VS Code is active. | The user is probably coding (confidence 87%). |
| PowerPoint is active. | The user is likely preparing a presentation (stable for 12m). |
| Chrome is active. | The user is researching on Stack Overflow (confidence 68%). |

Activity understanding is:
- Evidence-based: every inference is backed by signals
- Confidence-scored: never pretends certainty (max 0.95)
- Temporally aware: brief Spotify visit will not permanently switch activity from CODING
- Privacy-respecting: blocked windows contribute no signals
- Fully local: no LLM, no cloud calls, no network I/O

## Architecture

PresenceEngine._loop()
    |
    +-- [window poll]  WindowMonitor -> PresenceState
    |
    +-- [agg cadence]
        +-- ActivityUnderstanding.infer(state, events, mode)
        |       +-- extract_application_signals()
        |       +-- extract_window_title_signals()
        |       +-- compute_duration_boost()
        |       +-- compute_idle_penalty()
        |       +-- aggregate_signals()  <- deterministic local
        |       +-- EMA smoothing (alpha=0.35)
        |       +-- hysteresis guard (delta=0.15)
        |       +-- debounce (8s) + stability accrual
        |           -> ActivityHypothesis (frozen dataclass)
        |
        +-- [if type changed] -> emit ACTIVITY_CHANGED PresenceEvent
        |
        +-- TaskContextManager.build(state, hypothesis, transitions)
        |       -> TaskContext (data-only, not a command)
        |
        +-- ContextAggregator.aggregate(state, events, hypothesis)
                -> PresenceContext (enriched with activity fields)

## New Files

### core/presence/activity_models.py

ActivityType enum (16 values):
UNKNOWN, GENERAL_DESKTOP, CODING, DEBUGGING, WRITING, DOCUMENT_EDITING,
PRESENTATION, SPREADSHEET_WORK, RESEARCH, BROWSING, COMMUNICATION,
MEDIA_CONSUMPTION, FILE_MANAGEMENT, SYSTEM_CONFIGURATION, DEVELOPMENT, OTHER

ActivityHypothesis: frozen dataclass, never mutated
- activity_type, confidence [0.0, 0.95], stability [0.0, 1.0]
- duration_s, evidence (tuple), source_signals (tuple)
- application, window_title (privacy-safe)
- with_updates(**kwargs) -> new instance

ActivityHistory: bounded (maxlen=50), thread-safe
- record(hypothesis) -> ActivityTransition | None
- recent_transitions(n) -> list

### core/presence/activity_signals.py

Pure-function, deterministic signal extractors. No LLM. No network.

- extract_application_signals(app_name) -> signals
- extract_window_title_signals(title, is_blocked=False) -> signals
- compute_duration_boost(duration_s) -> (boost, evidence)
- compute_idle_penalty(idle_s, threshold_s) -> multiplier
- aggregate_signals(app_sigs, title_sigs, dur_boost, idle_mult) -> list

_APP_SIGNAL_TABLE covers 50+ apps (VS Code, JetBrains, Office, browsers, Slack, Discord, Spotify, VLC, Terminal, etc)
_TITLE_PATTERNS covers 30+ regex patterns (code extensions, debugging keywords, research sites, YouTube, Netflix, docs)

### core/presence/activity_understanding.py

ActivityUnderstanding: central inference orchestrator
- infer(state, events=[], mode=SIMPLE) -> ActivityHypothesis
- current_hypothesis() -> ActivityHypothesis | None
- recent_transitions(n) -> list
- reset() -> clears history and state
- last_inference_latency_ms property

Temporal behaviour:
- Debounce (8s): new app must be focused for 8s before type can lock in
- EMA (alpha=0.35): confidence smoothed across cycles, prevents wild swings
- Hysteresis (delta=0.15): new type must beat current by 0.15 confidence margin
- Stability: accrues at 0.02/cycle when stable, resets on type change
- Max confidence 0.95: never claims certainty

### core/presence/task_context.py

TaskContext (data-only dataclass, not a command):
- task_id, inferred_activity, confidence
- active_application, active_window_title
- recent_apps (bounded), recent_transitions
- session_duration_s, updated_at
- to_dict()

TaskContextManager:
- build(state, hypothesis, transitions) -> TaskContext
- current() -> TaskContext | None
- recent_contexts(n) -> list
- reset_session() -> new task_id, clear history
- history_size property

## Modified Files

### core/presence/models.py
- PresenceEventType.ACTIVITY_CHANGED added (ALL now has 9 items)
- PresenceContext extended with 5 backward-compatible fields:
  activity_type (str), activity_confidence (float), activity_evidence (List[str]),
  activity_duration_s (float), activity_stability (float)

### core/presence/metrics.py
New Phase 21B counters: activity_inferences, activity_changes,
confidence_updates, context_updates, inference_latency_ms (EWM)

### core/presence/context_aggregator.py
aggregate(state, events=None, hypothesis=None) -- hypothesis defaults to None (backward compat)

### core/presence/presence_engine.py
- Lazy-loaded _activity_understanding and _task_context_manager
- _loop() integrates activity inference, change detection, ACTIVITY_CHANGED event emission
- status() returns 4 new fields: activity_type, activity_confidence, activity_duration_s, activity_stability
- get_activity() -> ActivityHypothesis | None
- get_task_context() -> TaskContext | None

### core/presence/__init__.py
New exports: ActivityType, ActivityHypothesis, ActivityTransition, ActivityHistory,
ActivityUnderstanding, TaskContext, TaskContextManager

### main.py
presence status CLI now shows Activity, Confidence, Duration fields.

## Security and Privacy Invariants (unchanged from Phase 21A)

- SCREEN_DATA_CLOUD_UPLOAD = False (always, 3 locations)
- autonomous_actions_enabled = False (always)
- No subprocess in Presence subsystem (AST-verified by tests)
- No network/cloud imports in activity_signals (AST-verified by tests)
- No ModelRouter calls during inference (AST-verified by tests)
- No execute/open_application methods on Phase 21B classes
- Blocked window titles produce zero window signals
- Sensitive privacy level blocks ModelRouter
- ActivityHypothesis is frozen (immutable by @dataclass(frozen=True))
- Phase 21B produces no proactive actions (observation only)

## Mode Behaviour

OFF: infer() returns UNKNOWN/0.0 immediately. No signals extracted.
SIMPLE: Standard multi-signal inference. All signals active.
LIVE: Same as SIMPLE, cadence driven by ResourcePolicy.
HYPER: Higher-frequency aggregation. Same inference logic.

## Configuration

presence.activity_understanding:
  enabled: true
  debounce_s: 8.0
  ema_alpha: 0.35
  hysteresis_delta: 0.15
  stability_rate: 0.02
  max_confidence: 0.95
  idle_threshold_s: 60

presence.task_context:
  history_maxlen: 50
  app_history_size: 5

## Test Summary

tests/test_phase21b_activity_context.py - 110 tests, all pass

Groups:
A - Activity Models (18): ActivityType enum, ActivityHypothesis, ActivityHistory, transitions
B - Application Signals (10): VS Code, Office, browsers, Spotify, Slack, unknown apps
C - Window Title Signals (8): code files, debug, research, YouTube, GitHub, documents
D - Duration and Idle Signals (6): boost tiers, idle penalty curves
E - Multi-Signal Inference (13): per-app inference, idle effect, confidence range, evidence
F - Temporal Smoothing (5): stability accrual, EMA, reset, Spotify hijack prevention
G - Activity Transitions (4): detection, to_dict, multiple transitions
H - Task Context (8): creation, history, bounded app tracking, reset
I - Privacy Boundaries (4): blocked signals, title suppression, ModelRouter gate
J - Mode Behaviour (4): OFF->UNKNOWN, SIMPLE/LIVE/HYPER infer
K - PresenceContext Extension (6): 5 new fields, aggregator with/without hypothesis
L - Metrics (6): counters, EWM latency, thread-safety, reset
M - Security Invariants (7): no subprocess, no execute, no cloud, no ModelRouter
N - Performance (4): <10ms inference, <500ms bulk extraction, bounded memory
O - Phase 21A Regression (7): engine still works, exports, cloud flag
