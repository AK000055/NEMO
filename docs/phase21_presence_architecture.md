# NEMO Phase 21A — Presence Foundation Architecture

**Branch:** `vision-v2`
**Status:** Complete

---

## Overview

Phase 21A establishes the foundational Presence subsystem that allows NEMO to
remain present while the user works, observe desktop context locally, maintain
lightweight activity state, and expose the infrastructure required for future
Live/Hyper conversational and proactive behaviour.

This phase implements the **OBSERVE** step only.

```
Desktop
  -> WindowMonitor       (active app/window — wraps existing WindowManager)
  -> PrivacyPolicy       (classify + filter context)
  -> ActivityTracker     (idle/active state)
  -> ContextAggregator   (combine signals into PresenceContext snapshot)
  -> EventMonitor        (publish normalised events to subscribers)
  -> PresenceState       (canonical snapshot — queried by CLI/future phases)
```

---

## Files Created

| File | Purpose |
|------|---------|
| `core/presence/models.py` | Enums, dataclasses, voice command registry |
| `core/presence/privacy_policy.py` | Privacy firewall — SCREEN_DATA_CLOUD_UPLOAD = False |
| `core/presence/resource_policy.py` | CPU-adaptive observation throttle |
| `core/presence/window_monitor.py` | Active window polling (wraps WindowManager) |
| `core/presence/screen_monitor.py` | Screen capture infrastructure (disabled Phase 21A) |
| `core/presence/activity_tracker.py` | Idle/active state via ctypes GetLastInputInfo |
| `core/presence/event_monitor.py` | Thread-safe event bus |
| `core/presence/context_aggregator.py` | Produces PresenceContext snapshots |
| `core/presence/metrics.py` | Lightweight thread-safe counters |
| `core/presence/presence_engine.py` | Central orchestrator — single daemon thread |
| `core/presence/__init__.py` | Public API + PRESENCE_ENGINE singleton |

## Files Modified

| File | Change |
|------|--------|
| `core/intent_router.py` | Added `presence.mode_switch` + `presence.status` intents |
| `main.py` | Attached `PresenceEngine` to `ORBITRuntime` as `self.presence` |
| `config.json` | Added `"presence"` configuration section |

---

## Modes

| Mode | Observation | Window Poll | Idle Check | Screen Capture |
|------|-------------|-------------|------------|----------------|
| OFF | None | — | — | Never |
| SIMPLE | Lightweight | 2s | 5s | Never (Phase 21A) |
| LIVE | Responsive | 1s | 3s | Never (Phase 21A) |
| HYPER | High-freq | 0.5s | 2s | Never (Phase 21A) |

Under **HIGH_LOAD** (CPU > 70%) all intervals are doubled.
Under **VERY_HIGH_LOAD** (CPU > 85%) all intervals are quadrupled.
Screen capture intervals are always zero in Phase 21A.

---

## Voice Commands (canonical)

| Target Mode | Commands |
|------------|----------|
| OFF | "nemo turn off", "turn off", "go offline" |
| SIMPLE | "switch to simple mode", "go simple", "simple mode" |
| LIVE | "switch to live mode", "go live", "live mode" |
| HYPER | "switch to hyper mode", "go hyper", "hyper mode" |
| Status | "presence status", "nemo status", "what mode" |

Commands are classified by `IntentRouter` with confidence 0.97–0.99, placed
at the top of the rule table to prevent ambiguity with system.control rules.

---

## Privacy Architecture

```
Context source (app, window_title)
  -> PrivacyPolicy.classify()
       |
       +-- SAFE      -> flows to ContextAggregator, can reach ModelRouter
       +-- SENSITIVE -> local-only, NOT forwarded to ModelRouter
       +-- PRIVATE   -> local-only, NOT forwarded to ModelRouter
       +-- BLOCKED   -> title replaced with [Protected Window], never forwarded
```

### Module invariant (never changed at runtime)
```python
SCREEN_DATA_CLOUD_UPLOAD: bool = False
```

### Default excluded patterns (extensible via config)
- Password managers: keepass, bitwarden, 1password, lastpass, dashlane…
- Authentication dialogs: "sign in", "log in", "password", "passphrase"
- Private browsing: "incognito", "inprivate", "private window"
- Credential fields: "api key", "secret key", "access token", "private key"
- Banking: "banking", "transaction", "payment"

---

## Security Invariants

1. **Presence cannot execute actions** — `PresenceEngine` has no `execute()`,
   `open_application()`, `launch()`, or similar method.
2. **Presence cannot call cloud providers directly** — no Gemini/OpenAI/NVIDIA
   imports. Future AI must flow: Presence → Privacy Policy → ModelRouter.
3. **SCREEN_DATA_CLOUD_UPLOAD = False** — module constant in three locations:
   `privacy_policy.py`, `screen_monitor.py`, `__init__.py`.
4. **OFF mode is immediate** — `set_mode(OFF)` signals the stop event and
   the background thread exits within one poll cycle (≤ 0.5s).
5. **autonomous_actions_enabled = False** — hardcoded in `PresenceEngine`,
   never settable from config in Phase 21A.
6. **No continuous recording** — no screenshot archive, no audio capture.
7. **UniversalDesktopAgent remains sole execution layer** — Presence only
   observes; it never calls AgentController directly.
8. **ModelRouter is sole AI gateway** — Presence → Privacy Policy →
   ModelRouter; never direct provider calls.

---

## Runtime Architecture

```
ORBITRuntime
  self.presence = PRESENCE_ENGINE   (PresenceEngine singleton)

PRESENCE_ENGINE
  background thread: nemo-presence  (daemon=True)
  |
  +-- WindowMonitor   (polls active window at throttle.window_poll_s)
  +-- PrivacyPolicy   (classifies each window title)
  +-- ActivityTracker (tracks idle time via ctypes or event-based fallback)
  +-- EventMonitor    (thread-safe event bus; 50-event ring buffer)
  +-- ContextAggregator (aggregates every throttle.context_agg_s)
```

### Default mode at startup
`OFF` — observation requires explicit user activation:
```
"switch to simple mode"
"go live"
"go hyper"
```

---

## CLI Commands

| Command | Action |
|---------|--------|
| `presence status` | Show current mode, application, activity, privacy |
| `switch to simple mode` | Enable SIMPLE observation |
| `switch to live mode` | Enable LIVE observation |
| `switch to hyper mode` | Enable HYPER observation |
| `nemo turn off` | Disable all observation (return to OFF) |

---

## Test Coverage

**122 tests** in `tests/test_phase21_presence_foundation.py`:

| Group | Tests | Subject |
|-------|-------|---------|
| A | 15 | Models, enums, dataclasses, voice registry |
| B | 16 | Privacy policy — BLOCKED/SAFE classification |
| C | 10 | Resource policy — throttle and load adaptation |
| D | 8 | Window monitor — app inference, debounce |
| E | 8 | Activity tracker — idle/active state |
| F | 8 | Event monitor — pub/sub, thread safety |
| G | 7 | Context aggregator — snapshot production |
| H | 15 | Presence engine — mode transitions, thread |
| I | 15 | Security invariants — no execution, no cloud |
| J | 8 | Voice/intent routing |
| K | 6 | Performance — init time, bulk classify |
| L | 6 | Config integration |

All 122 tests pass. 0 failures.

---

## Hardware Target

Intel Core i5-13420H · 16 GB DDR5-5200 · Intel UHD Graphics (no discrete GPU)

NEMO coexists with Chrome, VS Code, Word, PowerPoint, Excel, Spotify.
Observation thread uses ≤ 0.1% CPU in SIMPLE mode at normal load.
