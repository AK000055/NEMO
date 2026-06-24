# ORBIT — System Architecture

> **Version:** 1.7.0  
> **Date:** 2026-06-03  
> **Scope:** Full system — all major modules, data flows, and extension points

---

## Table of Contents

1. [Overview](#overview)
2. [Project Layout](#project-layout)
3. [Module Responsibilities](#module-responsibilities)
4. [Execution Flow](#execution-flow)
5. [Memory Flow](#memory-flow)
6. [Planner Flow](#planner-flow)
7. [Voice Flow](#voice-flow)
8. [Vision Flow](#vision-flow)
9. [Browser Flow](#browser-flow)
10. [Data Files](#data-files)
11. [Known Limitations](#known-limitations)
12. [Future Extension Points](#future-extension-points)

---

## Overview

ORBIT is a Windows desktop AI assistant that accepts natural-language commands
(typed or spoken) and maps them to concrete operating-system actions: opening
applications, navigating the web, searching, managing files, running routines,
and controlling the screen via OCR-powered vision.

The pipeline is **strictly rule-based** (no live LLM calls required for basic
operation). An optional `LLMEngine` adds goal-refinement and structured workflow
planning when an OpenAI API key is present. The rest of the system never blocks
on an external service.

```
User input (CLI or Voice)
  └─► ORBITRuntime.run()
        ├── MemoryEngine.extract_and_store()     ← memory learning
        ├── ContextEngine.resolve_references()   ← pronoun resolution
        ├── LLMEngine.plan_workflow()            ← optional structured plan
        ├── AgentPlanner.plan()                  ← rule-based planner
        ├── NLPWorkflowParser.parse()            ← regex fallback
        ├── ContextEngine.update_from_workflow()
        ├── TaskAutomationEngine.run()           ← execution
        │     ├── BrowserAutomation
        │     ├── SystemControl
        │     ├── FileManager
        │     └── VisionSystem
        ├── ContextEngine.update_from_result()
        ├── MemoryEngine.record_behavior()
        └── RoutineEngine.record_action()
```

---

## Project Layout

```
orbit/
├── main.py                     # ORBITRuntime — unified pipeline & CLI REPL
├── config.py                   # Static config (paths, feature flags)
├── requirements.txt
├── data/                       # Runtime state (created on first run)
│   ├── memory.json             # Long-term memory (MemoryEngine)
│   ├── session.json            # Session snapshot (ContextEngine, optional)
│   ├── routines.json           # Saved routines + action log (RoutineEngine)
│   ├── plans.json              # Historical plan summaries (TaskPlanner)
│   └── voice_settings.json     # Voice preferences (VoiceEngine)
├── core/                       # Intelligence layer
│   ├── context_engine.py       # Short-term session memory
│   ├── memory_engine.py        # Long-term persistent memory
│   ├── nlp_workflow_parser.py  # Regex-based command → workflow translator
│   ├── agent_planner.py        # Registry-aware rule-based planner
│   ├── task_planner.py         # Multi-step autonomous planning engine
│   ├── goal_templates.py       # Named goal templates (e.g. "coding workspace")
│   ├── llm_engine.py           # Optional OpenAI integration
│   ├── tool_registry.py        # Canonical tool definitions + validator
│   ├── routine_engine.py       # Proactive suggestions + named routines
│   ├── voice_engine.py         # STT / TTS / wake-word / state machine
│   ├── command_processor.py    # Thin CLI command wrapper
│   ├── execution_engine.py     # Thin execution wrapper stub
│   ├── permission_engine.py    # Permission gate stub
│   └── verification_engine.py  # Post-execution verification stub
├── modules/                    # Execution layer
│   ├── task_automation.py      # Workflow dispatcher (owns module instances)
│   ├── browser_automation.py   # Selenium-based browser control
│   ├── system_control.py       # App launch, file ops, power management
│   ├── file_manager.py         # File CRUD, folder navigation
│   ├── vision.py               # Screen capture, OCR, UI interaction (V1.1)
│   ├── app_discovery.py        # Installed app index (Windows)
│   ├── ai_engine.py            # Thin AI dispatch stub
│   └── automation.py           # Automation helper stub
├── utils/                      # Shared utilities
├── docs/                       # ← you are here
└── tests/
```

---

## Module Responsibilities

### `main.py` — `ORBITRuntime`

The top-level orchestrator. Owns and wires every other subsystem.

| Responsibility | Detail |
|---|---|
| Pipeline glue | Calls each stage in correct order for every `run()` invocation |
| CLI REPL | Interactive prompt, special commands (`history`, `context`, `memories`, `voices`, …) |
| Instance ownership | Creates and holds all core/module singletons |
| Tool validation | Calls `ToolRegistry.validate_registry()` on startup |
| Debug mode | Prints `[LLM]`, `[PLANNER]`, `[CONTEXT]`, `[MEMORY]` traces when `--debug` |
| Demo mode | Built-in `--demo` workflow for quick smoke-testing |

---

### `core/context_engine.py` — `ContextEngine`

Short-term **session-scoped** memory. Resets on every new ORBIT process.

| Slot | Description |
|---|---|
| `last_app` | Most recently launched application name |
| `last_website` | Most recently opened URL |
| `last_search` | Most recent search query |
| `active_browser_url` | Current live browser URL (updated from execution results) |
| `profile_url` | Best-guess profile URL for the active site (github/linkedin/…) |
| `recent_searches` | Rolling deque of last 20 queries |
| `recent_workflows` | Rolling deque of last 20 parsed workflows |
| `history` | Full command history (up to 100 entries) |

**Key methods:**

- `resolve_references(text)` — replace pronouns (`"there"`, `"it"`, `"my profile"`) with concrete values before parsing
- `update_from_workflow(workflow)` — extract context hints from a parsed workflow before execution
- `update_from_result(result)` — record successful navigation URLs after execution
- `snapshot()` → dict passed to `AgentPlanner` and `TaskPlanner`

**Reference resolution patterns** (first match wins):

```
"my profile" / "my account"  → profile_url
"there" / "that site"        → last_website
"that app" / "last app"      → last_app
"that search"                → last_search
"it"                         → last_website ?? last_app
```

Optional JSON persistence to `data/session.json` (off by default).

---

### `core/memory_engine.py` — `MemoryEngine`

Long-term **cross-session** persistent memory backed by `data/memory.json`.

| Category | Examples |
|---|---|
| `preferences` | `favorite_browser = chrome`, `favorite_editor = code` |
| `locations` | `coding_folder = D:/Projects`, `downloads_folder = C:/Users/…/Downloads` |
| `aliases` | `"my music" → spotify`, `"work project" → D:/Work` |
| `behavior` | app launch counts, site visit counts, recent searches (up to 50) |
| `custom` | anything else |

**Semantic type system** — every stored value carries an inferred type:

```
application | browser | editor | filesystem_path | folder
website     | search_engine | string (default)
```

The type is used by `AgentPlanner` to route commands correctly without
re-classifying raw strings at query time.

**Key methods:**

- `extract_and_store(text)` — NLP pattern matching to learn from natural speech  
  (`"remember that my coding folder is D:/Projects"`, `"my editor is vscode"`, …)
- `resolve_alias(text)` → `(resolved_text, semantic_type)` — replace memory tokens inside a sub-goal
- `inject_into_context(ctx)` — merge preferences + locations into a planner context dict
- `record_behavior(event)` — track `app_launch`, `site_visit`, `search` events

**Safety filter** — blocked key/value substrings (case-insensitive):  
`password`, `api_key`, `secret`, `token`, `auth`, `credential`, `private_key`, `bearer`, `sk-`, `pk-`

---

### `core/nlp_workflow_parser.py` — `NLPWorkflowParser`

Rule-based regex parser. Last-resort fallback when AgentPlanner returns LOW
confidence.

- Converts a free-text command into a list of `{module, action, params, label}` step dicts.
- Handles compound commands joined by `"and"`, `"then"`, `","`, `"after that"`.
- Covers all domains: `browser`, `system`, `file`, `vision`, `memory`, `routine`, `unknown`.
- Emits `{module: "unknown"}` for fragments it cannot parse (filtered before execution).

---

### `core/agent_planner.py` — `AgentPlanner`

Registry-aware, rule-based goal planner. Sits **above** `NLPWorkflowParser`
and **below** `LLMEngine` in priority.

**Pipeline:**

```
goal → normalize → decompose (split on conjunctions) → per sub-goal:
  1. Memory alias resolution (MemoryEngine.resolve_alias)
  2. Intent tagging: SEARCH | OPEN | TAB | SYSTEM | FILE | UNKNOWN
  3. Entity extraction (query / URL / app-name)
  4. Registry search (ToolRegistry.search_tools)
  5. Step construction + confidence score
→ PlanResult { workflow, confidence, score, reasoning, tools_used }
```

**Confidence levels:**

| Label | Score | Action |
|---|---|---|
| `HIGH` | ≥ 0.75 | Execute immediately |
| `MEDIUM` | 0.40–0.75 | Execute immediately |
| `LOW` | < 0.40 | Fall back to NLPWorkflowParser |
| `None` | — | Fall back to NLPWorkflowParser |

**Site map** — 14 named sites (GitHub, YouTube, Gmail, ChatGPT, …) with exact URLs.  
**App alias table** — 80+ canonical app names to executable commands.  
**Memory short-circuit** — when `MemoryEngine` returns a semantic type, planner
bypasses intent classification and routes directly (e.g. `filesystem_path` →
`open_folder`).

---

### `core/task_planner.py` — `TaskPlanner`

Autonomous multi-step planning engine. Sits **above** `AgentPlanner`.

**Stages:**

1. `analyze_goal()` — classify complexity, detect destructive actions, scan memory, find routine matches
2. `generate_plan()` — produce ordered `PlanStep` list from one of 5 strategies:
   - Goal template → RoutineEngine → AgentPlanner → sub-goal decomposition → NLPParser → heuristic
3. `optimize_plan()` — deduplicate, inject memory preferences, mark non-critical steps, attach fallback alternatives
4. `validate_plan()` — safety gate for destructive actions, param completeness, registry validation
5. `execute_plan()` — step-by-step execution with retry (up to 2×) and fallback

**Safety:** any step containing a `_DESTRUCTIVE_ACTIONS` keyword is blocked
unless `confirm_destructive` callback returns `True` (default: always `False`).

**Persistence:** plan summaries appended to `data/plans.json` after every run.

---

### `core/goal_templates.py` — `GoalTemplateEngine`

Named compound-goal templates (`"setup coding workspace"`, `"research AI news"`,
`"prepare study session"`, …). Expands a single high-level goal into a sequence
of concrete sub-commands, optionally filled with memory values
(`favorite_editor`, `coding_folder`, etc.).

---

### `core/llm_engine.py` — `LLMEngine`

Optional OpenAI integration. Active only when `OPENAI_API_KEY` is set.

| Method | Description |
|---|---|
| `plan_workflow(goal, registry)` | Ask GPT to produce a structured JSON workflow (PRIMARY path) |
| `refine_goal(text)` | Ask GPT to clarify/rephrase ambiguous input (SECONDARY path) |
| `is_available()` | Returns `False` if no key or no `openai` package |

When `plan_workflow` succeeds, its output bypasses `AgentPlanner` and
`NLPWorkflowParser` entirely.

---

### `core/tool_registry.py` — `ToolRegistry` / `ORBIT_REGISTRY`

Canonical registry of every tool ORBIT can execute.

- Each `ToolDefinition` declares: module, action, description, required params,
  optional params, tags, examples.
- `search_tools(query, limit)` — keyword search over tags + description.
- `validate_parameters(tool_name, params)` — check required params are non-empty.
- `validate_registry()` — startup integrity check (called by `ORBITRuntime`).
- `ORBIT_REGISTRY` is a module-level singleton imported everywhere.

---

### `core/routine_engine.py` — `RoutineEngine`

Proactive intelligence and reusable workflow macros.

| Feature | Detail |
|---|---|
| Action logging | Every successful command is appended to `data/routines.json` action log (capped at 1 000 entries) |
| Pattern detection | `frequent_app` (≥3 launches), `frequent_site` (≥3 visits), `time_pattern`, `workflow_pattern` (repeated sequences) |
| Proactive suggestions | Text-only hints — never auto-executes |
| Named routines | Create, list, run, delete named workflow sequences |
| Recording mode | Capture live commands into a named routine (`start recording` / `stop recording`) |

**Safety:** `_FORBIDDEN_ACTIONS` (`shutdown`, `restart`, `delete_file`, …) are
rejected at both create-time and run-time.

---

### `core/voice_engine.py` — `VoiceEngine`

Realtime conversational voice interface (v2 Stability Edition).

See [Voice Flow](#voice-flow) for the full description.

---

### `modules/task_automation.py` — `TaskAutomationEngine`

Workflow dispatcher. Owns lazy-loaded singleton instances of every execution
module.

- Receives a list of step dicts, routes each to the correct module method.
- Returns a unified result dict: `{status, results, steps_passed, steps_failed, elapsed_s, …}`.
- Handles per-step errors gracefully — a failed step does not abort subsequent steps (unless critical).
- Keeps browser session alive between calls.

---

### `modules/browser_automation.py` — `BrowserAutomation`

Selenium-based Chrome/Edge browser control.

| Action | Description |
|---|---|
| `open_website(url)` | Navigate to URL |
| `google_search(query)` | Type query in Google search bar |
| `youtube_search(query)` | Navigate to YouTube, type query |
| `open_chatgpt()` | Open `chat.openai.com` |
| `open_gmail()` | Open `mail.google.com` |
| `new_tab(url)` | Open new tab, optionally navigate |
| `close_tab()` | Close current tab |
| `navigate(url)` | Low-level navigation |
| `get_current_url()` | Return active URL |

Uses `webdriver-manager` for automatic ChromeDriver management.

---

### `modules/system_control.py` — `SystemControl`

Windows OS control.

| Action | Description |
|---|---|
| `open_application(app_name)` | Launch via `subprocess`, Start Menu, or UWP `start ms-...` |
| `open_folder(path)` | Open folder in Windows Explorer |
| `shutdown / restart / sleep` | Power management (`shutdown /s /t 0`, …) |
| `take_screenshot()` | Capture screen to file |
| `get_active_window()` | Return title of focused window via `pygetwindow` |
| `list_running_processes()` | Return list of running process names |

---

### `modules/file_manager.py` — `FileManager`

Basic filesystem operations.

| Action | Description |
|---|---|
| `create_folder(folder_path)` | `os.makedirs` |
| `delete_file(file_path)` | `os.remove` |
| `move_file(src, dst)` | `shutil.move` |
| `list_directory(path)` | Return directory listing |

---

### `modules/vision.py` — `VisionSystem` (V1.1)

OCR-based screen perception and interaction.

See [Vision Flow](#vision-flow) for details.

---

### `modules/app_discovery.py` — `ApplicationDiscovery`

Indexes installed Windows applications at startup.

- Scans Start Menu `.lnk` files, `HKCU` / `HKLM` registry `App Paths`, and
  `%PATH%` executables.
- Provides fuzzy name matching for `SystemControl.open_application()`.
- `DISCOVERY` is a module-level singleton.

---

## Execution Flow

Complete trace from user input to completed action:

```
┌─────────────────────────────────────────────────────────────────────┐
│  INPUT: "open github then search AI news there"                      │
└───────────────────────────────────┬─────────────────────────────────┘
                                    │
    Step 0 ─ MemoryEngine.extract_and_store()
              ↓ no memory pattern → continue
                                    │
    Step 1 ─ ContextEngine.resolve_references()
              "there" → last_website (none yet) → unchanged
                                    │
    Step 1b ─ LLMEngine.plan_workflow()
              ↓ if API key + openai available → structured JSON workflow
              ↓ else → None → continue to Step 1c
                                    │
    Step 1c ─ LLMEngine.refine_goal()   (optional text cleanup)
                                    │
    Step 2 ─ AgentPlanner.plan(goal, context.snapshot())
              Decompose → ["open github", "search AI news https://github.com"]
              Intent: OPEN → open_website(url="https://github.com")   score=1.0
              Intent: SEARCH → google_search(query="AI news") … or
                               site-search if context gives last_website
              PlanResult(confidence="HIGH", score=0.95)
                                    │
    Step 3 ─ ContextEngine.update_from_workflow(workflow)
              last_website ← "https://github.com"
                                    │
    Step 4 ─ Filter unknown steps
                                    │
    Step 5 ─ TaskAutomationEngine.run(workflow)
              step 1: BrowserAutomation.open_website("https://github.com")
              step 2: BrowserAutomation.google_search("AI news")
              returns: {status: "success", steps_passed: 2, elapsed_s: 3.1}
                                    │
    Step 6 ─ ContextEngine.update_from_result(result)
              active_browser_url ← "https://github.com"
                                    │
    Step 7 ─ MemoryEngine.record_behavior({type: "site_visit", url: …})
                                    │
    Step 8 ─ RoutineEngine.record_action(command, steps, result)
                                    │
┌─────────────────────────────────────────────────────────────────────┐
│  OUTPUT: ✓ 2/2 steps passed in 3.1s                                 │
└─────────────────────────────────────────────────────────────────────┘
```

**Parser priority order (highest → lowest):**

1. `LLMEngine.plan_workflow()` — full structured JSON plan via OpenAI
2. `AgentPlanner.plan()` with HIGH or MEDIUM confidence
3. `NLPWorkflowParser.parse()` — regex fallback

---

## Memory Flow

Two memory systems operate in parallel and serve different time horizons.

### Short-term: `ContextEngine`

```
After parsing:
  workflow → update_from_workflow()
    if browser.open_website → last_website ← url
    if browser.youtube_search → last_website ← youtube.com, last_search ← query
    if system.open_application → last_app ← app_name

After execution:
  result → update_from_result()
    for each step_result with status=success:
      if result.url → active_browser_url ← url
    append to history deque

Before next command:
  raw_text → resolve_references()
    "there" → last_website
    "my profile" → profile_url (built from known site patterns)
    "it" → last_website ?? last_app
```

### Long-term: `MemoryEngine`

```
On every command:
  raw_text → extract_and_store()
    matches "remember that X is Y"  → remember(key=X, value=Y)
    matches "my editor is vscode"   → remember(favorite_editor, code)
    matches "set X to Y"            → remember(key=X, value=Y)
    no match → None (fall through to normal execution)

Before planning:
  memory.inject_into_context(ctx_snapshot)
    adds: favorite_browser, favorite_editor, coding_folder, … + __type keys

Before sub-goal planning:
  memory.resolve_alias(sub_goal)
    "open my music app" → "open spotify" (type=application)
    "open my coding folder" → "open D:/Projects" (type=filesystem_path)

After execution:
  memory.record_behavior({type: "app_launch", name: app})
  memory.record_behavior({type: "site_visit", url: url})
  memory.record_behavior({type: "search", query: q})
```

### Memory persistence

| Store | File | Reset on restart |
|---|---|---|
| `ContextEngine` | `data/session.json` (optional) | Yes (in-memory) |
| `MemoryEngine` | `data/memory.json` | **No** — always persisted |
| `RoutineEngine` | `data/routines.json` | **No** — always persisted |

---

## Planner Flow

The full planning hierarchy from `ORBITRuntime` down to `TaskAutomationEngine`:

```
User goal
  │
  ├─► LLMEngine.plan_workflow()              (optional, requires API key)
  │     └─ returns structured JSON workflow → skip all below → execute
  │
  ├─► AgentPlanner.plan()
  │     ├─ MemoryEngine.inject_into_context()
  │     ├─ decompose goal into sub-goals
  │     ├─ per sub-goal:
  │     │   ├─ MemoryEngine.resolve_alias()  ← alias → concrete value + type
  │     │   ├─ intent tag: SEARCH/OPEN/TAB/SYSTEM/FILE/UNKNOWN
  │     │   ├─ extract entity (query/URL/app/path)
  │     │   └─ build step + confidence score
  │     └─ returns PlanResult
  │           HIGH/MEDIUM confidence → execute
  │           LOW / None            → fall through ↓
  │
  └─► NLPWorkflowParser.parse()             (regex fallback)
        └─ returns workflow steps → execute


TaskPlanner.execute_plan()  (for compound/autonomous goals)
  │
  ├─ analyze_goal()     → GoalAnalysis (complexity, safety, memory_hints)
  ├─ generate_plan()    → List[PlanStep]
  │     strategies in priority order:
  │       1. GoalTemplateEngine (named templates)
  │       2. RoutineEngine (saved routines)
  │       3. AgentPlanner
  │       4. Sub-goal decomposition + registry lookup
  │       5. NLPWorkflowParser
  │       6. Heuristic expansion
  ├─ optimize_plan()    → deduplicate, inject memory, mark criticality, attach fallbacks
  ├─ validate_plan()    → safety gate + param checks
  └─ execute_plan()     → step-by-step with retry (2×) + fallback alternatives
        └─► TaskAutomationEngine.run()
```

---

## Voice Flow

`VoiceEngine` runs **3 daemon threads** and a **print queue** drained by the main thread.

### State machine

```
IDLE → LISTENING → PROCESSING → EXECUTING → SPEAKING → IDLE
```

### Thread architecture

```
Microphone audio (sounddevice / pyaudio)
  │
  ▼
[orbit-listener thread]
  ├─ _FasterWhisperSTT (primary)  or  _SpeechRecognitionSTT (fallback)
  ├─ VAD silence filter (vad_filter=True in whisper)
  ├─ TTS suppression gate (_is_speaking Event — mutes listener during speech)
  ├─ Post-speech cooldown (1.5 s echo settling)
  ├─ Noise / self-trigger filter (_NOISE_RE, _ORBIT_PHRASES blocklist)
  ├─ Confidence gate (< 0.40 → reject)
  ├─ Minimum token count (< 2 meaningful tokens → reject)
  └─ Wake-word detector (_WakeWordDetector, cooldown 3 s)
       → extracts remainder_command
       → enqueues to _command_queue
           │
           ▼
[orbit-dispatch thread]
  ├─ Transcript validation (_is_valid_transcript)
  ├─ Dangerous pattern check (_DANGEROUS_PATTERNS)
  │     → requires spoken confirmation within 5 s
  ├─ Interruption phrase check ("orbit stop", "cancel", …)
  │     → drain queues, reset to IDLE
  ├─ ORBITRuntime.run(command)   ← full pipeline
  └─ enqueues response text to _tts_queue
           │
           ▼
[orbit-tts thread]
  ├─ _Pyttsx3TTS (offline, default) — Windows SAPI, < 10 ms latency
  │     auto-selects female voice: Zira → Aria → any female → first available
  └─ _EdgeTTS_Backend (neural, optional) — Microsoft neural voices (requires internet)
       sets _is_speaking Event during playback
           │
           ▼
[main thread]
  └─ drain _print_queue each REPL iteration (thread-safe console)
```

### STT backends

| Backend | Package | Confidence | Notes |
|---|---|---|---|
| `faster-whisper` | `faster-whisper`, `sounddevice` | `avg_logprob` mapped to [0,1] | Primary; local, no internet |
| `speech_recognition` | `SpeechRecognition` | Not available (always 1.0) | Fallback; uses Google Web Speech |

### TTS backends

| Backend | Package | Mode | Notes |
|---|---|---|---|
| pyttsx3 | `pyttsx3` | `offline` (default) | Windows SAPI, zero internet |
| edge-tts | `edge-tts`, `pygame` | `neural` | Microsoft neural voices; requires internet |

### Wake words

Default: `["hey orbit", "orbit"]` — configurable in `data/voice_settings.json`.

### Realtime stability fixes (v2)

| Fix | Description |
|---|---|
| FIX 1 | TTS suppression — `_is_speaking` Event mutes listener during speech + 1.5 s cooldown |
| FIX 2 | Silence filter — min 2 tokens, noise-word blocklist, confidence gate |
| FIX 3 | Transcript validation — reject malformed / hallucinated fragments |
| FIX 4 | Debounce — monotonic-clock wake-word cooldown |
| FIX 5 | Console-safe log — `_print_queue` drained by main thread |
| FIX 6 | State machine — explicit `IDLE/LISTENING/PROCESSING/SPEAKING/EXECUTING` |
| FIX 7 | Interruption — "orbit stop/cancel" cancels TTS + drains queues safely |
| FIX 8 | Mic throttle — 0.3 s backoff on empty transcriptions |
| FIX 9 | Parser guardrails — command validated before reaching planner |
| FIX 10 | Female voice — auto-enumerate SAPI voices; prefer Zira → Aria |

---

## Vision Flow

`VisionSystem` (V1.1) provides OCR-based screen perception and interaction.

### Capabilities

| Capability | Method | Backend |
|---|---|---|
| Screenshot capture | `capture_screen()` | `PIL.ImageGrab` |
| Full-screen OCR | `extract_text()` | `pytesseract` |
| Region OCR | `extract_text_from_region(bbox)` | `pytesseract` |
| Text search | `find_text(query)` | pytesseract → fuzzy match |
| Text click | `click_text(query)` | OCR location → `pyautogui.click` |
| Window detection | `get_active_window()` | `pygetwindow` |
| Screen summary | `get_screen_summary()` | OCR → text chunking |
| UI element scoring | `score_ui_relevance(elements)` | Rule-based relevance ranking |
| Debug overlay | Vision debug mode | Screenshot + annotated bounding boxes |
| Safety | Self-click prevention | Blocks clicking ORBIT's own window |

### Vision execution flow

```
User: "click the Submit button"
  │
  ▼
NLPWorkflowParser → {module: "vision", action: "click_text", params: {text: "Submit"}}
  │
  ▼
TaskAutomationEngine → VisionSystem.click_text("Submit")
  │
  ├─ capture_screen()           → PIL Image
  ├─ pytesseract.image_to_data() → word positions + confidence
  ├─ fuzzy_match("Submit", words) → best match + bounding box
  ├─ safety check: is target in ORBIT's own window? → block if yes
  ├─ pyautogui.click(x, y)
  └─ return {status, matched_text, confidence, coords}
```

### V2 Vision (planned — not yet implemented)

The `VisionInterpreter` layer described in `implementation_plan.md` will wrap
`VisionSystem` without modifying it. It adds:

- Active window intelligence (identify app + task)
- Browser context intelligence (site + page type)
- Error detection (15 Python exceptions, 5 installer errors, 6 browser errors)
- `ScreenContext` dataclass replacing raw OCR dumps with structured answers

---

## Browser Flow

```
Command: "open youtube and search lo-fi music"
  │
  ▼
AgentPlanner →
  step 1: {module: "browser", action: "open_website",   params: {url: "https://youtube.com"}}
  step 2: {module: "browser", action: "youtube_search", params: {query: "lo-fi music"}}
  │
  ▼
TaskAutomationEngine.run([step1, step2])
  │
  ├─ BrowserAutomation._ensure_driver()   ← lazy Selenium Chrome init
  │     uses webdriver-manager for auto ChromeDriver
  │
  ├─ step 1: driver.get("https://youtube.com")
  │           wait for page load
  │           return {status: "success", url: "https://youtube.com"}
  │
  └─ step 2: driver.get("https://youtube.com/results?search_query=lo-fi+music")
             OR: find search box → send_keys("lo-fi music") → submit
             return {status: "success", url: current_url}

ContextEngine.update_from_result()
  active_browser_url ← "https://youtube.com/results?…"
  last_website ← "https://youtube.com"
```

**Browser session lifetime:** The `WebDriver` instance is created once per
`ORBITRuntime` instance and reused across all commands. It is destroyed when
`ORBITRuntime` is garbage-collected or the process exits.

**Chained commands across sessions:**

```
> open github
  last_website = "https://github.com"

> search my project there
  ContextEngine: "there" → "https://github.com"
  resolved: "search my project https://github.com"
  → google_search(query="my project site:github.com")
```

---

## Data Files

| File | Owner | Contents | Reset on restart |
|---|---|---|---|
| `data/memory.json` | `MemoryEngine` | Preferences, locations, aliases, behavior, custom | **No** |
| `data/session.json` | `ContextEngine` | Short-term context snapshot | Yes (written only if `persist=True`) |
| `data/routines.json` | `RoutineEngine` | Named routines + action log (≤1 000 entries) | **No** |
| `data/plans.json` | `TaskPlanner` | Historical plan summaries (≤200 entries) | **No** |
| `data/voice_settings.json` | `VoiceEngine` | Wake words, TTS mode, voice ID, mic index | **No** |

All files are JSON. `data/` is created automatically on first run.

---

## Known Limitations

### Parsing and Planning

1. **No true ambiguity resolution.** If a command maps to multiple plausible
   actions, the planner picks the highest-confidence one silently. There is no
   clarification dialog.

2. **Compound commands are split by fixed conjunctions** (`and`, `then`, `","`,
   `"after that"`). A command like `"find the file I was editing yesterday"` is
   not decomposed into sub-steps — it falls through to NLP regex which likely
   produces no match.

3. **LLM dependency.** Without an OpenAI API key, the system is fully
   rule-based. Complex or unusual natural-language phrasings that don't match
   known patterns produce `{module: "unknown"}` steps.

4. **No negative commands.** `"don't open Chrome"` or `"close everything
   except Spotify"` are not handled.

### Memory

5. **No username awareness.** Profile URLs are built with the placeholder
   `"/me"` (e.g. `github.com/me`). There is no user-identity store.

6. **`ContextEngine` is single-threaded.** Adding a concurrent front-end
   (e.g. a web server) without adding a `threading.Lock` would cause race
   conditions.

7. **No memory expiry or TTL.** `memory.json` grows indefinitely. Old or
   incorrect memories must be manually deleted with `forget <key>`.

### Voice

8. **No mid-sentence interruption of `faster-whisper`.** The engine records a
   fixed chunk (2.5 s) and then transcribes. True streaming / partial results
   are not supported.

9. **Wake-word false-positive rate** increases in noisy environments. The
   noise-word blocklist and confidence gate reduce but do not eliminate echoes.

10. **`pyttsx3` is COM-single-threaded on Windows.** A global lock prevents
    concurrent `runAndWait()` calls, but this means only one TTS phrase can play
    at a time. If the TTS queue backs up, earlier phrases are dropped.

11. **`edge-tts` neural mode has no mid-phrase cancel.** `stop()` is a no-op;
    the current phrase always finishes before interruption takes effect.

### Vision

12. **OCR accuracy depends on Tesseract version and screen DPI.** At 150 %
    scaling (common on high-DPI laptops) bounding-box coordinates may be off by
    one character width.

13. **No semantic understanding in V1.** OCR dumps raw text. Contextual
    questions like `"what error is this?"` require the planned V2
    `VisionInterpreter` layer.

14. **Click targeting uses center of bounding box.** For very wide text
    elements (e.g. full menu bars) this may miss the intended click target.

### Browser

15. **Selenium requires a matching ChromeDriver.** If Chrome auto-updates
    between ORBIT sessions, `webdriver-manager` re-downloads a matching driver
    on next launch, which requires an internet connection.

16. **Only Chrome/Chromium is tested.** Edge is partially supported via alias
    mapping but not exercised in tests.

17. **JavaScript-heavy SPAs** (e.g. Google Docs, Figma) may not be fully
    controllable via Selenium element clicks alone; ORBIT does not inject JS.

### System

18. **Windows-only.** `SystemControl`, `VisionSystem`, and `VoiceEngine` all
    use Windows-specific APIs (`pygetwindow`, Windows SAPI, `winreg`,
    `subprocess start`, UWP URIs). macOS/Linux are not supported.

19. **No privilege escalation.** Actions requiring UAC (e.g. installing
    software) silently fail or prompt the UAC dialog with no handling.

---

## Future Extension Points

The codebase is explicitly designed with the following hooks for future work.

### Vision V2 — Contextual Understanding

The `VisionInterpreter` class (planned in `docs/implementation_plan.md`) wraps
`VisionSystem` without modifying it:

```python
# New class in modules/vision.py (additive only)
class VisionInterpreter:
    def __init__(self, vision: VisionSystem): ...
    def what_is_on_screen(self) -> ScreenContext: ...
    def what_error_is_this(self) -> str: ...
    def what_app_is_active(self) -> str: ...
    def what_am_i_doing(self) -> str: ...
```

Integration point: `core/tool_registry.py` new `"vision_v2"` module entry.

### LLM Layer Expansion

`LLMEngine` is intentionally thin. Extension paths:

- Swap OpenAI for a local model (Ollama, LM Studio) by replacing
  `_call_openai()` with any completion endpoint.
- Add `explain_error(ocr_text)` method consumed by Vision V2.
- Add streaming output for long-running responses.

### Concurrent Front-ends

`ORBITRuntime.run()` is stateful but not thread-safe. To add a REST API or
WebSocket front-end:

1. Add `threading.RLock` to `ContextEngine`.
2. Move `TaskAutomationEngine` browser session to a per-request driver pool or
   use `playwright-asyncio`.
3. Expose `ORBITRuntime` via FastAPI (`uvicorn main:app`).

### Plugin / Tool Registry Extension

New tools are registered by appending `ToolDefinition` objects to
`ORBIT_REGISTRY` in `core/tool_registry.py`. The registry is module-level;
plugins can import and extend it at import time.

```python
from core.tool_registry import ORBIT_REGISTRY, ToolDefinition, ParamDef

ORBIT_REGISTRY.register(ToolDefinition(
    name="send_email",
    module="email",
    action="send",
    description="Send an email via SMTP",
    params=[ParamDef("to", required=True), ParamDef("body", required=True)],
    tags=["email", "send", "message"],
))
```

### Persistent Session (Multi-session Context)

`ContextEngine` already has `persist=True` and `_save_session()` /
`_load_session()` implemented. Enable it in `ORBITRuntime.__init__()`:

```python
self.context = ContextEngine(debug=debug, persist=True)
```

### macOS / Linux Port

The platform-specific surface is limited to four modules:

| Module | Windows API used | Replacement needed |
|---|---|---|
| `system_control.py` | `subprocess start`, `winreg`, UWP URIs | `subprocess open` / `xdg-open` |
| `vision.py` | `PIL.ImageGrab`, `pygetwindow` | `mss`, `ewmh`/`AppKit` |
| `voice_engine.py` | Windows SAPI (`pyttsx3`) | `espeak` / `say` |
| `app_discovery.py` | `winreg`, `.lnk` Start Menu | `/usr/share/applications` `.desktop` files |

All other modules (`ContextEngine`, `MemoryEngine`, `AgentPlanner`,
`NLPWorkflowParser`, `RoutineEngine`, `TaskPlanner`, `ToolRegistry`) are
pure Python with no OS dependencies.

### Routine Scheduling

`RoutineEngine` currently suggests routines based on time-of-day patterns but
never auto-executes. A scheduler integration point:

```python
# Proposed — not yet implemented
from apscheduler.schedulers.background import BackgroundScheduler

scheduler = BackgroundScheduler()
scheduler.add_job(
    lambda: runtime.routine.run_routine("morning_routine", runtime.engine),
    trigger="cron", hour=8, minute=0,
)
scheduler.start()
```

### User Identity

`ContextEngine._update_profile_url()` uses the `"me"` placeholder. A future
`UserProfile` store keyed on the Windows username (`os.getlogin()`) would enable:

```python
profile_url = f"https://github.com/{user_profile.github_username}"
```

---

*End of ORBIT Architecture Document*
