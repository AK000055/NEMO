# NEMO — AI Desktop Assistant

> **Version 2.0.0 · Phase 20 — Autonomous Real-World Execution**  
> *Phases 1–20 complete*

NEMO is a local-first, privacy-conscious AI desktop assistant built for Windows. It combines natural-language understanding, autonomous planning, skill-based execution, and a production-grade safety layer into a single coherent pipeline.

---

## Table of Contents

1. [What NEMO Is](#1-what-nemo-is)
2. [Architecture](#2-architecture)
3. [Installation](#3-installation)
4. [First-Run Setup](#4-first-run-setup)
5. [Configuration](#5-configuration)
6. [Providers](#6-providers)
7. [NVIDIA NIM](#7-nvidia-nim)
8. [Model Registry](#8-model-registry)
9. [Model Router](#9-model-router)
10. [Voice](#10-voice)
11. [Multimodal](#11-multimodal)
12. [Agent Mode](#12-agent-mode)
13. [Skills](#13-skills)
14. [Knowledge](#14-knowledge)
15. [User Intelligence](#15-user-intelligence)
16. [Security](#16-security)
17. [Privacy](#17-privacy)
18. [CLI Commands](#18-cli-commands)
19. [Troubleshooting](#19-troubleshooting)

---

## 1. What NEMO Is

NEMO is a command-line AI assistant that runs locally on your Windows machine. You type (or speak) a request, and NEMO:

- **Understands intent** via a multi-stage NLP pipeline
- **Plans** the steps needed to fulfil your request
- **Routes** to the right provider or skill (browser, filesystem, system, vision, memory)
- **Confirms** before any destructive or dangerous operation
- **Executes** via built-in skills or an LLM-backed planner
- **Reflects** on the quality of its own response
- **Learns** your preferences and habits locally (no cloud upload)

NEMO is one pipeline, not a collection of scripts. Every request — text or voice — flows through the same `AgentController` → `IntentRouter` → `DecisionRouter` → `Skill/Planner` → `Reflection` → `UserIntelligence` chain.

---

## 2. Architecture

```
User input (text or voice)
        │
        ▼
  AgentController          ← single orchestration entry point
        │
  ┌─────┼──────────────────────────────────┐
  │     ▼                                  │
  │  Stage 1: MemoryEngine                 │
  │  Stage 2: ContextEngine                │
  │  Stage 3: IntentRouter                 │
  │  Stage 3.5: CognitiveStrategyEngine    │
  │  Stage 3.7: KnowledgeEngine            │
  │  Stage 4: Clarification gate           │
  │  Stage 5: Confirmation gate            │
  │    (destructive intents only)          │
  │  Stage 6: DecisionRouter               │
  │  Stage 7: ProviderManager              │
  │  Stage 7.5: SkillRegistry              │
  │  Stage 8: AutonomousPlanner            │
  │  Stage 9: ExecutionMonitor             │
  │  Stage 10: AgentLoop (Agent Mode)      │
  │  Stage 11: TaskAutomationEngine        │
  │  Stage 11.5: ReflectionEngine         │
  │  Stage 12: UserIntelligence            │
  └─────────────────────────────────────── ┘
        │
        ▼
     Response
```

### Core Packages

| Package | Purpose |
|---|---|
| `core/agent_controller.py` | Central pipeline orchestrator |
| `core/agent_loop.py` | Autonomous multi-step goal execution (Agent Mode) |
| `core/intent_router.py` | NL intent classification |
| `core/decision_router.py` | Route intent → engine/provider |
| `core/provider_manager.py` | Select, score, fall back across LLM providers |
| `core/skills/` | Built-in skill registry and manager |
| `core/cognitive/` | Strategy engine — decides *how* to approach a task |
| `core/knowledge/` | Knowledge acquisition, normalisation, synthesis |
| `core/reflection/` | Post-response quality evaluation |
| `core/user_intelligence/` | Local preference and habit learning |
| `core/multimodal/` | Image, document, audio, OCR pipelines |
| `core/voice_engine.py` | Voice I/O with graceful hardware degradation |
| `core/models/` | Model registry and capability descriptors |
| `core/model_routing/` | Capability-oriented model router with fallback |
| `core/production/` | Health, logging, diagnostics, release configuration |

---

## 3. Installation

### Requirements

- Python 3.11 or later
- Windows 10 or later
- (Optional) A supported LLM provider API key

### Install from source

```powershell
git clone <repo-url>
cd orbit

python -m venv .venv
.venv\Scripts\activate

pip install -r requirements.txt

# Or install as a package (gives you the 'nemo' command):
pip install -e .
```

### Verify installation

```powershell
python main.py
# or, if installed as a package:
nemo
```

---

## 4. First-Run Setup

On the first launch, NEMO:

1. Creates required directories (`data/`, `logs/`, `cache/`, `temp/`)
2. Runs a lightweight startup health check
3. Prints the NEMO startup banner with version information
4. Enters the interactive CLI

No network connection is required for first run. NEMO works in degraded mode without any LLM credentials.

### Setting up credentials

Copy the template and fill in your keys:

```powershell
copy .env.example .env
notepad .env
```

`.env` is git-ignored. Never commit it.

---

## 5. Configuration

NEMO configuration lives in `config.json` at the project root.

```json
{
  "default_llm": "gemini",
  "gemini_model": "gemini-2.0-flash",
  "ollama_model": "mistral",
  "ollama_host": "http://localhost:11434",
  "nvidia": {
    "base_url": "https://integrate.api.nvidia.com/v1",
    "default_model": "nvidia/llama-3.1-nemotron-70b-instruct"
  },
  "model_routing": {
    "mode": "auto",
    "max_fallback_attempts": 3,
    "allow_experimental": false
  },
  "cognitive": { ... },
  "knowledge_core": { ... },
  "reflection": { ... },
  "user_intelligence": { ... }
}
```

**Configuration precedence (highest → lowest):**
1. Environment variables (`NEMO_DEBUG`, `NEMO_LOG_LEVEL`, …)
2. `config.json`
3. Release defaults (`core/production/release_config.py`)

Run `nemo_config` in the CLI to validate your current configuration.

---

## 6. Providers

NEMO supports multiple LLM providers, selected via `ProviderManager`.

| Provider | Key env var | Notes |
|---|---|---|
| Gemini (Google) | `GEMINI_API_KEY` | Default provider |
| NVIDIA NIM | `NVIDIA_API_KEY` | See Section 7 |
| Ollama | None | Local inference; set `ollama_host` |
| OpenAI | `OPENAI_API_KEY` | Optional |

**Provider selection is automatic.** NEMO scores available providers by health, capability, and reliability, then selects the best match for each request.

If a provider fails, NEMO falls back to the next available provider. If no provider is available, NEMO continues in offline mode using local skills and memory.

---

## 7. NVIDIA NIM

NEMO supports NVIDIA NIM (NVIDIA Inference Microservices) as an LLM and multimodal provider.

### Setup

```powershell
# In your .env file:
NVIDIA_API_KEY=nvapi-your-key-here
```

### What NEMO supports with NVIDIA NIM

- General LLM inference via NIM-hosted models
- Nemotron reasoning models (when available)
- Specialized multimodal models (when self-hosted or available via NIM API)

### Graceful degradation

NEMO handles all NVIDIA failure modes gracefully:

| Failure | NEMO behaviour |
|---|---|
| Key absent | Falls back to next provider |
| Invalid key | Logs warning, falls back |
| Rate limit | Backs off, retries, then falls back |
| Timeout | Falls back after retry policy |
| Model unavailable | Selects different model or falls back |

**NEMO never exposes the NVIDIA key in logs, diagnostics, or exceptions.**

---

## 8. Model Registry

The `ModelRegistry` (`core/models/registry.py`) is the single source of truth for all available models.

### Model capabilities

Models are described by `ModelCapability` values:

| Capability | Description |
|---|---|
| `GENERAL_CHAT` | Standard conversational tasks |
| `REASONING` | Multi-step logical reasoning |
| `CODING` | Code generation, review, refactoring |
| `VISION` | Image understanding |
| `DOCUMENT_UNDERSTANDING` | PDF, structured document analysis |
| `SPEECH_TO_TEXT` | Voice transcription |
| `LONG_CONTEXT` | Extended context window tasks |
| `TOOL_USE` | Function calling / tool use |

### Querying the registry

```python
from core.models.registry import ModelRegistry
from core.models.descriptor import ModelCapability

registry = ModelRegistry()
vision_models = registry.list_by_capability(ModelCapability.VISION, enabled_only=True)
```

---

## 9. Model Router

The `ModelRouter` (`core/model_routing/router.py`) selects the best available model for each request based on:

- Required and preferred capabilities
- Provider health and reliability scores
- Offline / online constraints
- Experimental flag
- Fallback policy

### Routing modes

Set in `config.json` under `model_routing.mode`:

| Mode | Behaviour |
|---|---|
| `auto` | Automatic capability-based selection |
| `manual` | Use the model specified in the request |
| `quality` | Prefer highest-quality available model |
| `speed` | Prefer fastest available model |

### Fallback

The router automatically falls back through up to `max_fallback_attempts` (default: 3) alternatives before returning a no-match result.

---

## 10. Voice

NEMO supports voice input and text-to-speech output via `VoiceEngine` (`core/voice_engine.py`).

### Voice pipeline

```
Microphone → ASR → AgentController → (full NEMO pipeline) → TTS → Speaker
```

Voice input uses the **same AgentController pipeline** as text. There is no separate voice agent.

### Hardware requirements

- Microphone (for ASR)
- Speaker (for TTS, optional)
- Windows SAPI voices (for TTS)

### Graceful degradation

If any hardware component is absent, NEMO falls back gracefully:

| Component absent | Behaviour |
|---|---|
| Microphone | Voice disabled; text interaction unaffected |
| ASR | Voice disabled; text interaction unaffected |
| TTS | Voice output disabled; responses printed as text |
| All voice | Full text mode — no functionality lost |

Voice is **opt-in**. It is disabled by default in the release configuration.

---

## 11. Multimodal

NEMO's multimodal layer (`core/multimodal/`) provides pipelines for:

| Content type | Pipeline |
|---|---|
| Images | Vision understanding, OCR, description |
| Documents | PDF extraction, structure, tables, citations |
| Audio | Transcription (when model available) |
| Tables | Structured data extraction |

### Graceful degradation

All multimodal features degrade gracefully. If no vision model is configured or available, NEMO continues operating with text-only capabilities. Multimodal init failure is logged as a warning and never crashes NEMO startup.

---

## 12. Agent Mode

Agent Mode enables NEMO to autonomously execute multi-step goals.

### Usage

```
> agent_mode on
Agent Mode enabled. I will plan and execute multi-step goals autonomously.

> prepare my Python development environment
[NEMO] Planning…
  Step 1: Check if Python is installed
  Step 2: Check pip version
  Step 3: Install virtualenv
  Step 4: Create project directory
  Step 5: Create virtual environment
[NEMO] Executing plan (5 steps)…
```

### Safety guarantees

- Dangerous steps **always** require explicit confirmation
- Planning is bounded: maximum **3 replans** per goal
- Execution is bounded: maximum **20 iterations** per goal
- `agent_mode off` returns NEMO to standard single-command mode

### Disabling Agent Mode

```
> agent_mode off
Standard mode restored.
```

---

## 13. Skills

Skills are NEMO's built-in action handlers. They execute before the general planner for matched intents.

### Built-in skills

| Skill | Intents handled |
|---|---|
| `filesystem` | File read, write, list, create, move |
| `browser` | Open URLs, search, navigation |
| `system` | Volume, brightness, processes, power |
| `vision` | Screen description, OCR, element finding |
| `memory` | Store, recall, forget personal information |

### Skill commands

```
> skills                   — list all loaded skills
> skill_info filesystem    — show details for a skill
> reload_skills            — hot-reload all skills
```

### Plugin security

NEMO enforces three-tier plugin trust:

| Trust level | Description |
|---|---|
| `BUILTIN` | Shipped with NEMO; full capabilities |
| `TRUSTED` | Verified community plugins |
| `COMMUNITY` | Sandboxed; limited capabilities |

No plugin can bypass the confirmation gate, AgentController, or permission checks.

---

## 14. Knowledge

NEMO's Knowledge Engine (`core/knowledge/`) acquires, normalises, evaluates, and synthesises knowledge from multiple local sources before responding to research-type queries.

### Knowledge adapters

| Adapter | Source |
|---|---|
| `MemoryAdapter` | Long-term user memory |
| `ContextAdapter` | Current session context |
| `LocalDocumentAdapter` | Local files and documents |
| `LocalFileAdapter` | Raw filesystem files |
| `WebAdapter` | Configured web sources (offline by default) |

### Failure isolation

If any adapter fails, the failure is isolated. The other adapters continue, and the knowledge engine always returns a result (even if empty).

---

## 15. User Intelligence

NEMO's User Intelligence layer (`core/user_intelligence/`) learns your preferences and habits locally.

### What it learns

- **Preferences** — frequently used skills, providers, response styles
- **Habits** — time-of-day patterns, typical workflows
- **Workflows** — multi-step sequences you repeat

### Safety guarantees

- All learning is **local** — never uploaded
- Destructive workflows (delete, format, shutdown) **never** become stable preferences
- Sensitive patterns are **redacted** from stored profiles
- `user_reset` command clears all learned data (with confirmation)

---

## 16. Security

### Credential handling

- API keys are loaded from `.env` only (never from `config.json`)
- `.env` is git-ignored — never tracked, never committed
- All API keys are **redacted from logs** by `SecretRedactingFilter`
- Keys are **never** printed in diagnostics, doctor reports, or exceptions

### Confirmation gates

Every destructive action requires **explicit user confirmation**:

| Intent | Requires confirmation |
|---|---|
| `filesystem.delete` | ✅ Always |
| `filesystem.format` | ✅ Always |
| `system.control` (shutdown/restart) | ✅ Always |
| `process.kill` | ✅ Always |

No skill, plugin, or Agent Mode step can bypass the confirmation gate.

### Path safety

NEMO rejects paths that attempt directory traversal outside the project root.

---

## 17. Privacy

- **No telemetry** — NEMO never uploads usage data
- **No model download** — NEMO never automatically downloads models
- **No cloud sync** — User intelligence data stays on your machine
- **No voice recording** — Raw audio is never persisted to disk
- **Local-first** — All core functionality works offline

---

## 18. CLI Commands

### Standard interaction

```
> what is recursion              — knowledge query
> open chrome                    — browser skill
> set volume to 60               — system skill
> describe my screen             — vision skill
> remember that I prefer Python  — memory skill
> delete Test folder             — requires confirmation
```

### Production commands

| Command | Description |
|---|---|
| `nemo_version` | Show NEMO version and build info |
| `nemo_status` | Run health check, show subsystem table |
| `nemo_health` | Alias for `nemo_status` |
| `nemo_diagnostics` | Full diagnostics as JSON |
| `nemo_config` | Validate and show current configuration |
| `nemo_doctor` | Run full diagnostic report |
| `nemo_doctor --save` | Save diagnostic report to disk |

### Reset commands (all require confirmation)

| Command | Description |
|---|---|
| `nemo_reset_cache` | Clear the cache/ directory |
| `nemo_reset_state` | Clear session state |
| `nemo_reset_learning` | **Permanently** delete learned user data |
| `nemo_reset_config` | Restore config.json to defaults |

### Agent Mode commands

| Command | Description |
|---|---|
| `agent_mode on` | Enable autonomous multi-step execution |
| `agent_mode off` | Return to standard single-command mode |

### Skill commands

| Command | Description |
|---|---|
| `skills` | List all loaded skills |
| `skill_info <name>` | Show details for a specific skill |
| `reload_skills` | Hot-reload all skills |

### Meta commands

| Command | Description |
|---|---|
| `help` | Show help |
| `quit` / `exit` / `q` | Exit NEMO |
| `debug` | Toggle debug output |

---

## 19. Troubleshooting

### NEMO starts but has no LLM

Check that your `.env` contains a valid API key:

```powershell
# .env
GEMINI_API_KEY=AIzaSy...
```

Run `nemo_status` to see which providers are healthy.

### Voice is not working

Voice requires Windows SAPI and a connected microphone. Run `nemo_status` to check voice subsystem health. Text interaction is always available.

### A command isn't recognised

Try rephrasing. NEMO's intent router uses keyword + pattern matching with LLM fallback. If the LLM provider is unavailable, only keyword-matched intents will fire.

### NEMO is slow

Run `nemo_diagnostics` to see per-subsystem timing. The most common cause is a slow LLM provider response. Consider switching to Ollama (local) for low-latency tasks.

### Reset everything and start fresh

```
> nemo_reset_cache
> nemo_reset_state
> nemo_reset_learning
```

Each command requires confirmation. Your `.env` and `config.json` are not affected.

### Getting a full diagnostic report

```
> nemo_doctor --save
```

The report is saved to `logs/` and contains system info, subsystem health, and configuration (all credentials redacted).

---

## Developer Notes

### Running tests

```powershell
# Full suite
python -m pytest tests/ -q --tb=no

# Release candidate tests only
python -m pytest tests/test_release_candidate.py -v --tb=short

# A specific phase
python -m pytest tests/test_phase15.py -v
```

### Project layout

```
orbit/
├── core/                   # All intelligent subsystems
│   ├── production/         # Phase 15: health, logging, release config
│   ├── skills/             # Phase 7: skill registry and built-ins
│   ├── cognitive/          # Phase 9: strategy engine
│   ├── knowledge/          # Phase 10: knowledge acquisition
│   ├── document_intelligence/  # Phase 11: document processing
│   ├── reflection/         # Phase 12: quality evaluation
│   ├── user_intelligence/  # Phase 13: local preference learning
│   ├── multimodal/         # Phase 14: image/audio/document pipelines
│   ├── models/             # Model descriptors and registry
│   ├── model_routing/      # Capability-oriented model router
│   ├── computer_use/       # Phase 18: screen observation, verification, recovery
│   ├── application_agent/  # Phase 18–20: Universal Desktop Agent
│   │   ├── __init__.py     # Public API: UniversalDesktopAgent, TaskResult, analyze_goal
│   │   ├── executor.py     # ACT→OBSERVE→VERIFY→REPLAN loop (Phase 20 hardened)
│   │   ├── state.py        # Thread-safe state tracker (Phase 20 hardened)
│   │   ├── launcher.py     # App launcher with window-ready polling (Phase 20 hardened)
│   │   ├── workflow.py     # WorkflowPlanner with replan() + execute_plan() (Phase 20)
│   │   ├── task.py         # ApplicationTask, TaskStep, StepStatus
│   │   └── registry.py     # ApplicationRegistry
│   └── application_discovery/  # Phase 19: 4-source dynamic app discovery
├── modules/                # Application-level modules (browser, filesystem, system)
├── scripts/                # CLI scripts: nemo_apps.py, live_desktop_validation.py
├── tests/                  # 826+ tests across 108 test files (826 passed as of Phase 20)
├── docs/                   # Phase reports and validation documents
│   ├── phase20_report.md   # Phase 20 technical report
│   └── final_product_validation.md  # Release gate document
├── data/                   # Runtime data (git-ignored)
├── logs/                   # Log files (git-ignored)
├── config.json             # User configuration
├── .env.example            # Credential template (copy to .env)
├── pyproject.toml          # Package metadata and entry point
└── main.py                 # ORBITRuntime + interactive CLI
```

---

## 20. Universal Desktop Agent (Phase 18–20)

NEMO Phase 18–20 delivers a capability-based Universal Desktop Agent that can autonomously operate
any Windows desktop application without per-application hardcoding.

### Architecture

```
User goal (text or voice)
        │
        ▼
  AgentController
        │
  IntentRouter + CognitiveStrategyEngine
        │
  DecisionRouter → ModelRouter
        │
  UniversalDesktopAgent
        │
  GoalAnalysis + WorkflowPlanner
        │
  ApplicationRegistry (DynamicAppDiscovery × 4 sources)
        │
  TaskExecutor (ACT → OBSERVE → VERIFY → REPLAN loop)
        │
  ActionDispatcher → Adapters (GUI/COM/Accessibility/Vision)
        │
  RecoveryEngine (16-category failure taxonomy)
        │
  ApplicationStateTracker (observability)
```

### Quick Start

```bash
# List discovered applications (real Windows app scan)
python scripts/nemo_apps.py stats

# Find a specific app
python scripts/nemo_apps.py find word

# Run the mock validation demo
python scripts/live_desktop_validation.py

# Run Phase 20 test suite
python -m pytest tests/test_phase20_autonomous_execution.py -q
```

### Capabilities

| Capability | Status |
|---|---|
| Goal analysis (intent extraction) | ✅ IMPLEMENTED |
| Dynamic application discovery (4 OS sources) | ✅ IMPLEMENTED |
| Cross-application workflow planning | ✅ IMPLEMENTED |
| Workflow `replan()` after step failure | ✅ IMPLEMENTED (Phase 20) |
| Workflow `execute_plan()` with dependency gating | ✅ IMPLEMENTED (Phase 20) |
| ACT→OBSERVE→VERIFY→REPLAN executor loop | ✅ IMPLEMENTED |
| 16-category failure taxonomy (RecoveryEngine) | ✅ IMPLEMENTED (Phase 20) |
| Rich observation on failure (OCR + screenshot) | ✅ IMPLEMENTED (Phase 20) |
| State tracker observability (timing/retries/verify) | ✅ IMPLEMENTED (Phase 20) |
| Window-ready polling (real timeout loop) | ✅ IMPLEMENTED (Phase 20) |
| DynamicAppRegistry fallback in launcher | ✅ IMPLEMENTED (Phase 20) |
| AI content generation (documents, presentations) | ✅ IMPLEMENTED |
| Voice input (same pipeline, no second path) | ✅ IMPLEMENTED |
| Safety gates (no bypass, FAILSAFE=True) | ✅ IMPLEMENTED |
| Live real-application execution | ⚠️ REQUIRES --live flag |
| Browser automation (real Selenium) | ⚠️ REQUIRES webdriver setup |

### Safety Rules

NEMO's autonomous execution enforces the following invariants at all times:

- `FAILSAFE=True` — PyAutoGUI failsafe never disabled
- All actions pass through `AppPermissionGate.check()` before execution
- Dangerous actions require explicit user confirmation (cannot be bypassed)
- Model output never directly executes arbitrary shell commands
- Default validation mode is safe/mock — real execution requires `--live`
- Plugin discovery does not bypass permission checks
- Vision pipeline does not bypass permission checks
- Workflow loops do not bypass confirmation gates

### Phase 20 Changes

Phase 20 turned the architecturally capable Phase 18/19 agent into a fully validated
autonomous desktop agent:

1. **RecoveryEngine** — 16-category failure taxonomy (was 5), `context_updates` field on
   `RecoveryResult`, `_try_dismiss_dialog()`, `_get_alternative_save_path()`, extended
   `should_escalate_to_model()` for verification_failure + stale_state
2. **ApplicationStateTracker** — adds `elapsed_time_s`, `retries`, `recovery_actions`,
   `verification_status`, `final_result`, `task_id`, `record_step_start/end`,
   `record_recovery_action`, `record_verification`, `set_final_result`, thread-safe `__repr__`
3. **TaskExecutor** — fully wires state tracker (step timing, recovery, verification, final_result),
   merges `recovery.context_updates` into task context, enables rich observation on failure,
   fixes `_should_continue_after_failure` with `allow_failure` support, implements real
   `_replan()` via `WorkflowPlanner.replan()`
4. **ApplicationLauncher** — real window-ready polling loop using `launch_timeout_s`,
   `DynamicAppRegistry` fallback, `wait_for_window()` public method, improved failure messages
5. **WorkflowPlanner** — new `replan()` method (skips failed/completed apps, preserves context),
   new `execute_plan()` method (dependency gating, context threading, per-step retries)
6. **Test suite** — 160 tests in Phase 20 suite (groups A–T), adds groups Q (state tracker),
   R (16-recovery branches), S (replan + execute_plan + dependency gating), T (E2E verification)

---

*NEMO v2.0.0 — Phase 20 Autonomous Real-World Execution*
