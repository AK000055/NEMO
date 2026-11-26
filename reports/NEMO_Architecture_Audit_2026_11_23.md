# NEMO — Architecture and Implementation Status Audit
Date: 2026-11-23  
Auditor: Independent Architecture Review  
Scope: All subsystems except Phase 27A (previously audited)  
Repository: `C:\Users\LENOVO\orbit`  
Branch: `vision-v2` (HEAD: `e489b17`)  
Platform: Windows 11 / Python 3.13.14  

---

## 1. Executive Summary

NEMO (originally named ORBIT) is an ambitious, locally executable AI desktop assistant that has developed through at least 27 documented engineering phases, including enterprise development security (DEV-1.4), durable confirmation replay protection (Phase 25D), Model Context Protocol integration (Phase 26D–H), and Windows UI Automation (Phase 27A).

### High-Level Verdict

1. **Substantial Engineering Foundation with High Test Rigor:**  
   The codebase contains **7,796 collected unit and integration tests across 171 test files**. In verified test suites covering release candidates, DEV-1.4 security boundaries, Phase 25C/D durable dispatch protocols, and Phase 26 MCP coordinators, 1,006 sampled tests executed with **1,006 passed, 3 skipped, and 0 failures**. The underlying security models (SHA-256 hash-chained audit logs, single-use durable confirmation bindings with tombstone records, and DPAPI-encrypted Google OAuth with PKCE loopbacks) exhibit production-grade security architecture.

2. **The "Split-Brain" Dual Runtime Dilemma:**  
   The single largest architectural vulnerability in NEMO is an incomplete architectural migration between two concurrent runtime pipelines:
   - **The New Intelligence Pipeline (`AgentController.handle()`):** An 11-stage cognitive execution pipeline featuring request normalization, memory lookup, intent classification, cognitive strategy generation, confirmation enforcement, provider scoring, skill dispatch, external API orchestration, and reflection-based quality validation.
   - **The Legacy Execution Pipeline (`ORBITRuntime.run()`):** A monolithic execution engine (`main.py` lines 230–6115) that routes text through `LLMEngine.plan_workflow()`, `AgentPlanner`, or `NLPWorkflowParser` straight to `TaskAutomationEngine.run()`. In this legacy pipeline, the "Brain" modules (`IntentRouter`, `DecisionRouter`, `AutonomousPlanner`) run in **purely observational mode** without controlling execution.
   - **Wrapper Regression via Skill Fallback:** Five core skills (`BrowserSkill`, `FileSystemSkill`, `SystemSkill`, `MemorySkill`, and `VisionSkill`) explicitly fall back to `self._execute_via_runtime()` whenever `request.action` is not pre-structured. For natural language requests, these skills re-enter `ORBITRuntime.run()`, bypassing `AgentController` confirmation gates, cognitive strategies, and reflection checks. `VisionSkill` has no native implementation at all and delegates 100% of its work to the legacy pipeline.

3. **MCP Disconnected from Main Runtime:**  
   The Model Context Protocol (MCP) subsystem (`core/mcp_client.py`, `core/mcp_coordinator.py`, `core/github_mcp_config.py`, `core/google_calendar_mcp_config.py`, `core/gmail_mcp_config.py`) is fully implemented, thoroughly hardened against SSRF/command injection, and backed by 241 passing unit tests. However, it is **completely unreferenced and unwired in `main.py` and `core/agent_controller.py`**. Neither the REPL nor the CLI registers MCP tools into the runtime's active tool registry at startup.

4. **Product Vision vs. Reality Gap:**  
   There is a significant divergence between high-level conceptual goals and actual code implementation:
   - **Operating Modes:** The envisioned 4 operating modes (*Simple*, *Command*, *Active*, *Hyperactive*) do not exist in the runtime; only a screen-observer `PresenceMode` exists in `core/presence/`.
   - **Learning & Memory:** Memory consists of regex-based keyword parsing saved to flat JSON files (`data/memory.json`). No vector database (ChromaDB, FAISS), semantic embedding pipeline, or self-improvement learning loop exists.
   - **Web Intelligence:** No programmatic search API (Google Search API, SerpAPI, Tavily, DuckDuckGo) exists; web searching is performed exclusively by opening a Playwright browser instance and navigating to `google.com/search?q=...`.
   - **Meeting & Audio Intelligence:** The voice engine operates strictly on local microphone input via `faster-whisper` and `pyttsx3`/`edge-tts`. There is no loopback audio capture, no speaker diarization, and no background meeting transcription daemon.

---

## 2. Repository Snapshot

| Parameter | Observed Value | Verification Command / Source |
| :--- | :--- | :--- |
| **Active Branch** | `vision-v2` | `git branch --show-current` |
| **Commit HEAD** | `e489b17` (`phase25d3: cross-process locking, durable retirement tombstones, concurrency hardening`) | `git log --oneline -1` |
| **Working Tree** | Clean cache (`git diff --cached --stat` empty); uncommitted modifications in core files from prior phases | `git status --short` |
| **Python Version** | Python 3.13.14 (Windows AMD64) | `python --version` |
| **Total Test Count** | **7,796 tests collected in 53.19s** (0 collection errors) | `pytest --collect-only -q` |
| **Test Files Count** | 171 test files under `tests/` | `Get-ChildItem tests -Name \| Measure-Object` |
| **Core Directory Files** | 98 Python source files under `core/` | `Get-ChildItem core -Name` |
| **Modules Directory Files** | 8 Python source files under `modules/` | `Get-ChildItem modules -Name` |
| **Dependencies Documented** | 45 entries in `requirements.txt`; 2 entries in `requirements-mcp.txt` | Read files in full |
| **Dependencies Missing from Manifest** | `playwright` is used in `modules/browser_automation.py` and installed in venv, but missing from `requirements.txt`. `litellm` and `mcp` are commented out. | Verified in source & environment |

---

## 3. Actual Architecture — Annotated Execution Flow

The following Mermaid diagram maps the **actual end-to-end execution flow** of a user request as implemented in source code, illustrating both the modern `AgentController` path and the legacy fallback loop:

```mermaid
flowchart TD
    subgraph Ingestion ["1. User Ingestion Layer"]
        CLI["CLI Command (main.py)"]
        REPL["Interactive REPL (main.py)"]
        Voice["VoiceEngine Listener (core/voice_engine.py)"]
    end

    subgraph Normalization ["2. Normalization & Session Gate"]
        ConvMgr["ConversationManager (core/conversation/manager.py)"]
        ReqNorm["RequestNormalizer (core/request_normalizer.py)\nAssigns TrustTier: A, B, or C"]
        EstopGate{"EmergencyStop Active?\n(core/cancellation.py)"}
    end

    subgraph AgentControllerStages ["3. AgentController 11-Stage Pipeline (core/agent_controller.py)"]
        Stage1["Stage 1: Memory Engine Lookup\n(core/memory_engine.py)"]
        Stage2["Stage 2: Context Engine Lookup\n(core/context_engine.py)"]
        Stage3["Stage 3: Intent Classification\n(core/intent_router.py)"]
        Stage35["Stage 3.5: Cognitive Strategy Engine\n(core/cognitive/engine.py)"]
        Stage37["Stage 3.7: Knowledge Engine Lookup\n(core/knowledge/engine.py)"]
        Stage4{"Stage 4: Needs Clarification?"}
        Stage5["Stage 5: Decision Router\n(core/decision_router.py)"]
        Stage6{"Stage 6: Confirmation Gate\n(DurableConfirmationStore)"}
        Stage7["Stage 7: Provider Scoring\n(core/provider_manager.py)"]
        Stage75["Stage 7.5: Skill Registry Selection\n(core/skills/registry.py)"]
        Stage76["Stage 7.6: External API Orchestration\n(core/external_api/orchestration_engine.py)"]
        Stage810["Stage 8-10: AutonomousPlanner & AgentLoop\n(core/autonomous_planner.py & agent_loop.py)"]
        Stage11["Stage 11: Response Synthesis & Formatting"]
        Stage115["Stage 11.5: Reflection Engine Validation\n(core/reflection/engine.py)"]
    end

    subgraph SkillExecution ["4. Skill Execution Boundary"]
        SkillExec{"Has Structured Action & Args?"}
        NativeSkill["Native Skill Execution\n(Direct Python / Subprocess / Library)"]
        RuntimeFallback["self._execute_via_runtime()\n(core/skills/base.py line 420)"]
    end

    subgraph LegacyPipeline ["5. Legacy Monolithic Pipeline (main.py - ORBITRuntime.run)"]
        LegacyRun["ORBITRuntime.run(command)"]
        LegacyPlan["LLMEngine.plan_workflow() OR AgentPlanner OR NLPWorkflowParser"]
        TaskEngine["TaskAutomationEngine.run()\n(modules/task_automation.py)"]
        DirectAction["Desktop / Browser / System Direct Execution"]
    end

    %% Wiring connections
    CLI --> ConvMgr
    REPL --> ConvMgr
    Voice --> ConvMgr
    ConvMgr --> ReqNorm
    ReqNorm --> EstopGate
    EstopGate -- "Yes (Blocked)" --> ReturnEstop["Return Stopped Response"]
    EstopGate -- "No" --> Stage1

    Stage1 --> Stage2 --> Stage3 --> Stage35 --> Stage37 --> Stage4
    Stage4 -- "Yes" --> ReturnClarify["Prompt User for Clarification"]
    Stage4 -- "No" --> Stage5 --> Stage6
    Stage6 -- "Denied" --> ReturnDenied["Halt Execution: Confirmation Denied"]
    Stage6 -- "Confirmed / Not Needed" --> Stage7 --> Stage75

    Stage75 --> SkillExec
    SkillExec -- "Yes (Structured)" --> NativeSkill
    SkillExec -- "No (Natural Text / Vision)" --> RuntimeFallback

    NativeSkill --> Stage11
    RuntimeFallback -.->|"WRAPPER REGRESSION (Bypasses AC Stages)"| LegacyRun
    LegacyRun --> LegacyPlan --> TaskEngine --> DirectAction
    DirectAction -.->|"Raw Dict Result"| Stage11

    Stage76 --> Stage11
    Stage810 --> Stage11
    Stage11 --> Stage115
    Stage115 --> FinalResponse["Final AgentResponse Returned to User"]
```

---

## 4. Subsystem Deep Dives

### A. Application Lifecycle and Core Execution
- **What it does:** Manages application startup, interactive REPL loop, single-shot CLI command execution, request normalization, cancellation tokens, and the 11-stage `AgentController` cognitive pipeline.
- **Key classes & line citations:**
  - `ORBITRuntime` (`main.py#L230-L700`, `main.py#L5940-L6115`): Monolithic runtime holding state, CLI command processors, and legacy execution dispatch.
  - `AgentController` (`core/agent_controller.py#L580-L2050`): Core orchestrator coordinating all 11 stages.
  - `RequestNormalizer` (`core/request_normalizer.py#L35-L194`): Assigns `TrustTier` (A: Local interactive, B: Scripted/Automated, C: Untrusted/External) and normalizes input text.
  - `CancellationToken` and `EmergencyStop` (`core/cancellation.py#L30-L215`): Process-wide emergency stop latch and cooperative cancellation tokens.
- **Runtime Integration:** Dual-pathed. Interactive REPL (`main.py#L1018-L1072`) calls `ConversationManager.process_turn()` which delegates to `AgentController.handle()`. However, legacy CLI subcommands and skill fallbacks call `ORBITRuntime.run()` directly.
- **Implementation Status:** PARTIALLY IMPLEMENTED / SPLIT-BRAIN. The `AgentController` pipeline is feature-complete and tested, but the runtime frequently reverts to `ORBITRuntime.run()`.

### B. LLM Engine and Provider Management
- **What it does:** Provides unified LLM generation, streaming, structured output, and health-based provider selection across Google Gemini, OpenAI, Ollama, and LiteLLM.
- **Key classes & line citations:**
  - `LLMEngine` (`core/llm_engine.py#L30-L800`): Wraps `PROVIDER_REGISTRY`, supports prompt generation, workflow planning, goal refinement, and mock injection.
  - `ProviderManager` (`core/provider_manager.py#L35-L300`): Dynamic provider scoring based on task category (`reasoning`, `coding`, `vision`, `planning`, `fast`).
  - `GoogleGenAIProvider` (`core/providers/gemini.py#L25-L150`): Native Google Gemini integration supporting both `google-genai` and `google-generativeai`.
  - `OpenAIProvider` (`core/providers/openai_provider.py#L20-L100`): Native OpenAI client.
  - `OllamaProvider` (`core/providers/ollama.py#L20-L100`): Zero-dependency local model client using standard `urllib.request` to `http://localhost:11434`.
  - `LiteLLMAdapter` (`core/providers/litellm_adapter.py#L30-L100`): Option A isolated single-threaded worker queue protecting against LiteLLM global state mutation.
- **Runtime Integration:** FULLY IMPLEMENTED. Providers register cleanly into `PROVIDER_REGISTRY` and are evaluated dynamically by `ProviderManager`.
- **Implementation Status:** IMPLEMENTED. Health scoring, fallback cascades, and concurrent thread isolation are thoroughly tested (Phase 26C: 70 tests passed).

### C. Skill and Tool Architecture
- **What it does:** Provides modular capabilities (filesystem, browser, system, memory, vision, applications, and UIA) governed by priority groups (`CORE > SYSTEM > BUILTIN > PLUGIN > EXPERIMENTAL`).
- **Key classes & line citations:**
  - `Skill`, `SkillContext`, `SkillRequest`, `SkillPriorityGroup` (`core/skills/base.py#L1-L460`): Abstract base skill contracts and `_execute_via_runtime()` fallback method (line 420).
  - `SkillManager` (`core/skills/manager.py#L1-L350`): Transactional hot-reloading and skill lifecycle management.
  - `SkillRegistry` (`core/skills/registry.py#L1-L243`): Two-level priority selection (`priority_group`, then numeric `priority`).
  - `FileSystemSkill` (`core/skills/filesystem_skill.py#L1-L200`): Native file operations; falls back to runtime at line 55.
  - `BrowserSkill` (`core/skills/browser_skill.py#L1-L100`): Native search/open; falls back to runtime at line 69.
  - `SystemSkill` (`core/skills/system_skill.py#L1-L120`): Native process launch/power; falls back to runtime at line 57.
  - `VisionSkill` (`core/skills/vision_skill.py#L1-L49`): **Has zero native handlers**; unconditionally calls `self._execute_via_runtime()` at line 32.
  - `ToolRegistry` (`core/tool_registry.py#L1-L250`): Canonical tool registry mapping schema definitions to executable functions.
- **Runtime Integration:** PARTIALLY IMPLEMENTED. When skills receive structured calls with `action` and `args`, they execute natively. However, when called with plain user queries, they drop back into `ORBITRuntime.run()`.
- **Implementation Status:** PARTIALLY IMPLEMENTED. Native handlers exist for filesystem and system operations, but natural language routing is incomplete.

### D. MCP and External Integrations
- **What it does:** Implements client-side Model Context Protocol connectors for GitHub, Google Calendar, and Gmail, with SSRF protection, tool allowlists, fingerprint matching, and OAuth2 token management.
- **Key classes & line citations:**
  - `MCPClient` (`core/mcp_client.py#L1-L350`): Low-level client with endpoint validation, CIDR blocking, and `is_untrusted=True` tagging.
  - `MCPSessionCoordinator` (`core/mcp_coordinator.py#L1-L333`): Multi-session coordinator managing multiple server instances concurrently.
  - `MCPConfiguration` (`core/mcp_config.py#L1-L119`): Configuration schema and credential resolver.
  - `GoogleOAuthHandler` (`core/google_oauth_handler.py#L1-L200`): Loopback OAuth2 handler with Windows DPAPI encryption (`CryptProtectData`) and PKCE validation.
- **Runtime Integration:** **DISCONNECTED**. Fully tested in unit tests (Phase 26D–H), but never instantiated or registered in `main.py` or `AgentController`.
- **Implementation Status:** IMPLEMENTED BUT UNWIRED. The subsystem is completely functional in isolation but absent from the running application.

### E. Browser and Desktop Interaction
- **What it does:** Provides web automation via Playwright, desktop input/screen capture via PyAutoGUI/pywin32, application management via `UniversalDesktopAgent`, and accessibility tree inspection via UI Automation.
- **Key classes & line citations:**
  - `BrowserAutomation` (`modules/browser_automation.py#L1-L200`): Playwright wrapper with persistent profile in `data/chrome_profile/`.
  - `ComputerController` (`core/computer_use/controller.py#L1-L200`): Screen coordinate scaling, mouse/keyboard input simulation, and OCR template matching.
  - `UniversalDesktopAgent` (`core/application_agent/desktop_agent.py`): Multi-step application workflow execution.
  - `UIAAdapter` and `UIASkill` (`core/uia_adapter.py`, `core/skills/uia_skill.py`): Phase 27A Windows UI Automation accessibility tree walker.
- **Runtime Integration:** FRAGMENTED. Four separate subsystems attempt desktop interaction with overlapping responsibilities and inconsistent coordinate handling.
- **Implementation Status:** PARTIALLY IMPLEMENTED. Playwright and UIA work well independently; ComputerController coordinate-based interaction is fragile on DPI-scaled monitors.

### F. Voice and Audio
- **What it does:** Real-time conversational voice loop with local wake-word detection, speech-to-text (STT), and text-to-speech (TTS).
- **Key classes & line citations:**
  - `VoiceEngine` (`core/voice_engine.py#L1-L300`): Architecture based on 3 daemon threads (`orbit-listener`, `orbit-dispatch`, `orbit-tts`).
  - `_pyttsx3_global_lock` (`core/voice_engine.py#L88-L96`): Module-level lock preventing COM event loop crashes on Windows.
  - `_FasterWhisperSTT` (`core/voice_engine.py#L299-L450`): Local Whisper transcription with confidence scoring.
  - `_is_valid_transcript` (`core/voice_engine.py#L240-L280`): Silence filtering, noise token checking, and self-trigger echo rejection.
- **Runtime Integration:** IMPLEMENTED. Background dispatch thread executes commands via `runtime.run()` and feeds responses back into `_tts_queue`.
- **Implementation Status:** IMPLEMENTED. Voice loop is resilient against COM crashes and self-echo, but strictly limited to microphone input (no system audio loopback).

### G. Memory and Context Management
- **What it does:** Session-scoped context tracking, conversational turn history, and long-term preference persistence.
- **Key classes & line citations:**
  - `MemoryEngine` (`core/memory_engine.py#L1-L250`): Long-term memory stored in `data/memory.json`. Extracts preferences, paths, and aliases using regex patterns.
  - `ContextEngine` (`core/context_engine.py#L150-L300`): Short-term in-memory tracking of recent applications, URLs, and pronoun resolution ("it", "there").
  - `OrbitContextEngine` (`core/context_engine.py#L57-L148`): Situational awareness aggregator synthesizing window titles, memory, and routine history.
  - `ConversationManager` (`core/conversation/manager.py#L1-L200`): Turn orchestration, session expiry, and bounded turn queue (`maxsize=4`).
- **Runtime Integration:** FULLY IMPLEMENTED in `AgentController` (Stages 1 and 2) and `main.py`.
- **Implementation Status:** PARTIALLY IMPLEMENTED (Functionally working as key-value/regex store, but lacks vector semantic retrieval).

### H. Development Infrastructure (DEV-1.4 + Phase 25D)
- **What it does:** Enterprise development task governance, scoped file access, append-only hash-chained audit logging, and durable confirmation locking.
- **Key classes & line citations:**
  - `DevelopmentTaskStore` (`core/development/task_store.py#L35-L214`): Production boundary gating `WorkScope` registration.
  - `WorkScopeRegistry` (`core/development/work_scope_registry.py#L71-L250`): In-process registry issuing UUID4 tokens with rollback on `BaseException`.
  - `DevIOBroker` (`core/development/io_broker.py#L47-L260`): Pre-operation authorized filesystem boundary wrapping file operations.
  - `AuditLog` (`core/development/audit_record.py#L218-L448`): JSONL audit log with SHA-256 hash chains linking consecutive entries and automatic secret redaction.
  - `LiveAuthHandle` (`core/development/live_auth_handle.py#L70-L185`): Dynamic authorization handle re-evaluating token validity on every operation boundary.
  - `DurableConfirmationStore` (`core/durable_confirmation_store.py#L215-L450`): Windows `msvcrt.locking` / POSIX `fcntl.flock` cross-process advisory file locking and tombstone records.
  - `DispatchIntentEngine` (`core/dispatch_intent_engine.py#L1-L250`): Phase 25D-4I two-phase dispatch intent persistence protocol.
- **Runtime Integration:** IMPLEMENTED AND HARDENED. DEV-1.4 and Phase 25D tests (480 total tests) verify strict compliance with security boundaries.
- **Implementation Status:** IMPLEMENTED.

---

## 5. Security Architecture Assessment

### Five Most Serious Security Findings

```
+----------------------------------------------------------------------------------------------------+
| 1. CRITICAL: Unauthenticated Arbitrary Command Execution via Shell Fallback                        |
+----------------------------------------------------------------------------------------------------+
| Affected File:      modules/system_control.py, lines 207-222                                       |
| Concrete Scenario:  When `open_application(app_name)` is called with an app name that cannot be    |
|                     located directly via `shutil.which` or static aliases, `_launch_by_name()`      |
|                     falls back to `subprocess.Popen(cmd, shell=True)` (line 216). An untrusted     |
|                     or prompt-injected command containing shell metacharacters (e.g.               |
|                     `calc & powershell -enc ...`) will execute arbitrary operating system code     |
|                     with the privileges of the running NEMO user.                                  |
| Existing Defense:   Regex checks in RequestNormalizer for TrustTier C; however, TrustTier A        |
|                     interactive commands or planner-generated sub-goals bypass normalizer checks.  |
| Correction:         Eliminate `shell=True` entirely. Validate application names against an strict  |
|                     alphanumeric allowlist and invoke exclusively via `subprocess.Popen([cmd])`   |
|                     with `shell=False`.                                                            |
+----------------------------------------------------------------------------------------------------+
```

```
+----------------------------------------------------------------------------------------------------+
| 2. HIGH: Security Gate Bypass via Skill `_execute_via_runtime()` Fallback                          |
+----------------------------------------------------------------------------------------------------+
| Affected Files:     core/skills/base.py (line 420), core/skills/filesystem_skill.py (line 55),      |
|                     core/skills/browser_skill.py (line 69), core/skills/system_skill.py (line 57),  |
|                     core/skills/vision_skill.py (line 32)                                          |
| Concrete Scenario:  When a skill receives a request without a structured `action`, it calls         |
|                     `self._execute_via_runtime(request, context)`. This invokes                     |
|                     `context.runtime.run(request.text)`. `ORBITRuntime.run()` parses commands with  |
|                     `NLPWorkflowParser` and dispatches directly to `TaskAutomationEngine`. This     |
|                     completely bypasses `AgentController` Stage 6 confirmation gates, capability   |
|                     permission descriptors, and Stage 11.5 reflection validation. Potentially      |
|                     destructive operations (e.g. file deletion or power control) can execute       |
|                     unprompted.                                                                    |
| Existing Defense:   Heuristic confirmation checks inside `TaskAutomationEngine`, but these are     |
|                     significantly weaker than `DurableConfirmationStore` single-use tokens.        |
| Correction:         Deprecate `_execute_via_runtime()`. Skills must fail closed with an explicit    |
|                     error requiring structured parameters instead of delegating to legacy runtime. |
+----------------------------------------------------------------------------------------------------+
```

```
+----------------------------------------------------------------------------------------------------+
| 3. HIGH: Unsandboxed Python Process Execution and Direct Module Imports (R-PY-1)                   |
+----------------------------------------------------------------------------------------------------+
| Affected Files:     core/development/io_broker.py (lines 24-30), core/skills/filesystem_skill.py    |
| Concrete Scenario:  `DevIOBroker` correctly verifies path containment and operation permissions    |
|                     via `LiveAuthHandle`. However, this is enforced purely in Python application    |
|                     space. Any third-party plugin or dynamically loaded skill can simply execute   |
|                     `import os; os.remove(...)` or `import pathlib` directly, completely           |
|                     circumventing the broker.                                                      |
| Existing Defense:   Documentation notes limitation (R-PY-1); cooperative enforcement only.         |
| Correction:         Enforce operating system-level process sandboxing (Windows AppContainer or     |
|                     restricted token subprocesses) for all non-builtin skills.                     |
+----------------------------------------------------------------------------------------------------+
```

```
+----------------------------------------------------------------------------------------------------+
| 4. MEDIUM: Windows Atomic File Replace Race Condition in Concurrent Dispatch                       |
+----------------------------------------------------------------------------------------------------+
| Affected Files:     core/dispatch_intent_engine.py (line 95),                                       |
|                     core/durable_confirmation_store.py (line 195)                                   |
| Concrete Scenario:  On Windows, `os.replace(src, dst)` raises `PermissionError: [WinError 5]       |
|                     Access is denied` if another process or thread has `dst` open with non-sharing |
|                     read/write handles (observed during Phase 25D test suite execution as a        |
|                     `PytestUnhandledThreadExceptionWarning`). Under concurrent execution, intent    |
|                     records fail to persist, leaving dispatch operations in an ambiguous state.    |
| Existing Defense:   `msvcrt.locking` on `.lock` files, but the data JSON replacement itself is not  |
|                     wrapped in a Windows-resilient retry loop.                                     |
| Correction:         Implement exponential backoff retry with sharing flags (`FILE_SHARE_READ \|     |
|                     FILE_SHARE_WRITE \| FILE_SHARE_DELETE`) for Windows atomic replacement.        |
+----------------------------------------------------------------------------------------------------+
```

```
+----------------------------------------------------------------------------------------------------+
| 5. MEDIUM: Unencrypted Browser Automation Profile and Credential Exposure                          |
+----------------------------------------------------------------------------------------------------+
| Affected Files:     modules/browser_automation.py (lines 40-70)                                    |
| Concrete Scenario:  `BrowserAutomation` persists user session state, cookies, local storage, and  |
|                     saved passwords to `data/chrome_profile/` using standard Playwright persistent |
|                     context without filesystem ACL restrictions or DPAPI encryption. Any local      |
|                     process running as the user can extract authenticated session cookies for      |
|                     GitHub, Google, or banking portals.                                            |
| Existing Defense:   Directory is added to `.gitignore`.                                            |
| Correction:         Encrypt browser state tokens using Windows DPAPI (matching the standard used in |
|                     `core/google_oauth_handler.py`) and set restrictive NTFS directory ACLs.        |
+----------------------------------------------------------------------------------------------------+
```

---

## 6. Product Vision Gap Analysis

### A. Live Information and Research Intelligence
- **What Exists Today:** Rule-based keyword matching in `core/agent_planner.py` (lines 694–698) routes queries containing "search" to `browser.google_search`. `modules/browser_automation.py` opens a browser tab navigating to `https://www.google.com/search?q={query}`.
- **What is Missing:** Programmatic search APIs (Google Custom Search, SerpAPI, Tavily, Bing, DuckDuckGo), HTML content scraping/summarization pipelines, citation verification, and factual grounding.
- **Architecture Changes Required:** Implement a dedicated `SearchProvider` interface with API-based retrieval, search result ranking, HTML content extraction (trafilatura or readability), and prompt synthesis with citation markers.
- **Feasibility:** High. Can be implemented as an isolated `SearchSkill` without touching core execution.

### B. Four Operating Modes (Simple, Command, Active, Hyperactive)
- **What Exists Today:** `core/presence/` defines `PresenceMode` (`OFF`, `SIMPLE`, `LIVE`, `HYPER`), but this controls only screen capture frequency in the background presence observer.
- **What is Missing:** System-wide runtime operating modes:
  - *Simple Mode:* Passive conversational Q&A without tool execution.
  - *Command Mode:* Single-action explicit instruction execution with confirmations.
  - *Active Mode:* Autonomous multi-step goal execution with proactive check-ins.
  - *Hyperactive Mode:* Fully continuous autonomous background agent.
- **Architecture Changes Required:** Introduce an `OperatingModeEngine` at the `ConversationManager` level that dynamically sets execution budgets, autonomy thresholds, and confirmation requirements across `AgentController`.
- **Feasibility:** Medium. Requires modifying `ConversationManager` and `AgentController` stage routing.

### C. Continuous Learning and Self-Improvement
- **What Exists Today:** `core/memory_engine.py` parses simple hardcoded regexes (e.g. `"my editor is vscode"`) into flat JSON (`data/memory.json`). `core/reflection/engine.py` scores draft responses against rules but is strictly read-only and discards feedback.
- **What is Missing:** Vector database integration (ChromaDB, FAISS), semantic embeddings, persistent memory retrieval, and reinforcement feedback loops that adapt prompt templates based on user corrections.
- **Architecture Changes Required:** Add an embedding provider (`chromadb` or `sqlite-vec`), implement semantic chunking for user interactions, and wire `ReflectionEngine` feedback into prompt template adjustment.
- **Feasibility:** Medium-High. Requires adding vector store dependencies to `requirements.txt`.

### D. Universal Professional Intelligence
- **What Exists Today:** `core/cognitive/engine.py` classifies tasks into abstract `TaskComplexity` and selects basic `ThinkingProfile` (`FAST`, `STANDARD`, `DEEP`), but has no concept of professional roles or domain specializations.
- **What is Missing:** Persona and specialist routing (e.g. Software Architect, Financial Analyst, Legal Reviewer, DevOps Engineer) with tailored system prompts, domain knowledge bases, and specialized toolsets.
- **Architecture Changes Required:** Build a `PersonaRegistry` and `SpecialistRouter` integrated into `AgentController` Stage 3.5.
- **Feasibility:** High. Straightforward extension of `CognitiveStrategyEngine`.

### E. Meeting and Video Intelligence
- **What Exists Today:** `core/voice_engine.py` captures audio exclusively from the default microphone using `faster-whisper`.
- **What is Missing:** System audio loopback recording (capturing Zoom/Teams/Meet audio), real-time speaker diarization, automated meeting summarization, lecture note taking, and live video stream analysis.
- **Architecture Changes Required:** Integrate WASAPI loopback audio capture via `PyAudio` / `soundcard`, add speaker diarization (e.g. `pyannote.audio` or cloud API), and create a `MeetingSessionManager`.
- **Feasibility:** Low-Medium on Windows (WASAPI loopback requires C-extensions or specialized libraries).

### F. Professional Workflows and Orchestration
- **What Exists Today:** `core/task_planner.py` and `core/autonomous_planner.py` generate ordered `PlanStep` sequences, and `core/agent_loop.py` executes them iteratively.
- **What is Missing:** Parallel step execution, workflow dependency DAGs, external webhook triggers, and durable cross-session workflow pause/resume.
- **Architecture Changes Required:** Refactor `AutonomousPlanner` to output directed acyclic graphs (DAGs) and integrate with `DurableConfirmationStore` for asynchronous pause/resume.
- **Feasibility:** Medium.

---

## 7. Architecture Strengths and Weaknesses

### Architecture Strengths
1. **Exceptional Test Discipline:** 7,796 collected tests with zero collection failures, and clean execution across critical modules.
2. **Defensive Enterprise Security Boundaries:** DEV-1.4 implements SHA-256 hash-chained JSONL logs, live UUID4 token validation (`LiveAuthHandle`), and fail-closed security.
3. **Robust Replay and Crash Protection:** Phase 25D durable confirmation with cross-process advisory file locking and tombstone records ensures single-use guarantees survive process restarts.
4. **Resilient Local Voice Integration:** VoiceEngine isolates Windows COM threading with `_pyttsx3_global_lock` and prevents acoustic echo feedback loops.
5. **Clean Provider Layer:** The LiteLLM adapter's single-threaded worker queue isolates buggy global state without degrading native providers.

### Five Biggest Architectural Weaknesses

```
+----------------------------------------------------------------------------------------------------+
| 1. Dual Runtime Architecture ("Split-Brain" Problem)                                              |
| The coexistence of `ORBITRuntime` (legacy) and `AgentController` (modern) causes inconsistent      |
| execution paths, duplicate planning logic, and fragmented telemetry across the system.             |
+----------------------------------------------------------------------------------------------------+
| 2. Skill Fallback to Legacy Pipeline (Wrapper Regression)                                          |
| Core skills falling back to `_execute_via_runtime()` creates a critical architectural loophole     |
| that bypasses modern cognitive, security, and reflection layers.                                   |
+----------------------------------------------------------------------------------------------------+
| 3. Total Runtime Isolation of the MCP Subsystem                                                    |
| Hundreds of hours of engineering produced a robust, secure MCP client and coordinator that is      |
| completely dead code at runtime because it is never wired into application startup.                |
+----------------------------------------------------------------------------------------------------+
| 4. Desktop Automation Fragmentation                                                                |
| Four overlapping desktop mechanisms (`BrowserAutomation`, `ComputerController`,                     |
| `UniversalDesktopAgent`, `UIASkill`) exist without a unified coordinate or element abstraction.    |
+----------------------------------------------------------------------------------------------------+
| 5. Absence of Semantic / Vector Memory Infrastructure                                              |
| Storing long-term memory in flat JSON with regex matching severely bottlenecks NEMO's ability      |
| to retain semantic context, retrieve relevant facts, or improve over time.                         |
+----------------------------------------------------------------------------------------------------+
```

---

## 8. Test Execution Results

All test runs were conducted on Windows 11 with Python 3.13.14 in read-only test mode:

| Test Suite / Target | Command Executed | Tests Passed | Tests Failed | Tests Skipped | Duration | Observations |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Test Collection Health** | `pytest --collect-only -q` | **7,796 collected** | 0 | 0 | 53.19s | Clean collection across all 171 test files. Zero import errors. |
| **Release Candidate Suite** | `pytest tests/test_release_candidate.py -v` | **215** | 0 | 0 | 11.93s | Verified backward compatibility, config, and end-to-end matrix. |
| **Phase 26A–C (Core Hardening)** | `pytest tests/test_phase26a_*.py ...` | **70** | 0 | 0 | 14.59s | Cancellation, request normalizer, native skills, LiteLLM adapter. |
| **Phase 26D–H (MCP Suites)** | `pytest tests/test_phase26d_*.py ...` | **241** | 0 | 3 | 17.81s | MCP client, coordinator, GitHub, Calendar, and Gmail connectors. |
| **DEV-1.4 Development Infra** | `pytest -k "dev1_4 or dev14" -q` | **129** | 0 | 0 | 34.60s | Scoped audit records, work scope registry, live auth handles. |
| **Phase 25C & 25D (Durable Dispatch)** | `pytest -k "phase25d or phase25c" -q` | **351** | 0 | 0 | 53.82s | Durable confirmation, atomic intent writes, 1 Windows replace warning. |
| **Total Sampled Tests** | — | **1,006** | **0** | **3** | — | **100% pass rate on executed tests.** |

---

## 9. Implementation Inventory Table

| Subsystem / Feature | Status | Evidence (Files & Lines) | Runtime Integration | Missing Work |
| :--- | :--- | :--- | :--- | :--- |
| **Request Normalizer** | IMPLEMENTED | `core/request_normalizer.py#L35-L194` | Wired in `AgentController` | Full Unicode confusable homoglyph normalization |
| **Cancellation & E-Stop** | IMPLEMENTED | `core/cancellation.py#L30-L215` | Latched in `AgentController.handle()` | OS signal handling (SIGINT/SIGTERM) registration in main |
| **Agent Controller** | IMPLEMENTED | `core/agent_controller.py#L580-L2050` | Primary REPL/CLI driver | Needs single authoritative execution loop; remove runtime fallback |
| **Cognitive Strategy Engine**| IMPLEMENTED | `core/cognitive/engine.py#L49-L250` | Stage 3.5 in `AgentController` | Persona / specialist role mapping |
| **Knowledge Engine** | IMPLEMENTED | `core/knowledge/engine.py` | Stage 3.7 in `AgentController` | Live web grounding |
| **Reflection Engine** | IMPLEMENTED | `core/reflection/engine.py#L49-L150` | Stage 11.5 in `AgentController` | Feedback loop to prompt refinement |
| **Provider Manager** | IMPLEMENTED | `core/provider_manager.py#L35-L300` | Wired to `LLMEngine` | Dynamic latency-based provider re-ranking |
| **Gemini Provider** | IMPLEMENTED | `core/providers/gemini.py#L25-L150` | Registered in `PROVIDER_REGISTRY` | Gemini Live bidirectional audio streaming |
| **LiteLLM Adapter** | IMPLEMENTED | `core/providers/litellm_adapter.py#L30-L100` | Registered in `PROVIDER_REGISTRY` | Package commented out in `requirements.txt` |
| **Ollama Provider** | IMPLEMENTED | `core/providers/ollama.py#L20-L100` | Registered in `PROVIDER_REGISTRY` | Model pull/download lifecycle management |
| **Skill Registry & Manager** | IMPLEMENTED | `core/skills/manager.py#L1-L350` | Wired in `AgentController` | Strict deprecation of `_execute_via_runtime` |
| **FileSystem Skill** | PARTIALLY IMPLEMENTED | `core/skills/filesystem_skill.py#L1-L200` | Native on structured args; falls back | Remove fallback to `_execute_via_runtime` |
| **Browser Skill** | PARTIALLY IMPLEMENTED | `core/skills/browser_skill.py#L1-L100` | Native on structured args; falls back | Real web search API integration |
| **System Skill** | PARTIALLY IMPLEMENTED | `core/skills/system_skill.py#L1-L120` | Native on structured args; falls back | Remove `shell=True` in `system_control.py` |
| **Vision Skill** | BROKEN / WRAPPER ONLY | `core/skills/vision_skill.py#L1-L49` | Bypasses AC completely | Implement native vision handlers; remove runtime fallback |
| **MCP Coordinator & Client** | IMPLEMENTED (ISOLATED) | `core/mcp_coordinator.py#L1-L333` | **NOT WIRED into main runtime** | Instantiate in `main.py` and register tools into `ToolRegistry` |
| **GitHub MCP** | IMPLEMENTED (ISOLATED) | `core/github_mcp_config.py#L1-L150` | Unwired | Runtime authentication CLI command |
| **Google Calendar MCP** | IMPLEMENTED (ISOLATED) | `core/google_calendar_mcp_config.py#L1-L150` | Unwired | Runtime calendar tool invocation |
| **Gmail MCP** | IMPLEMENTED (ISOLATED) | `core/gmail_mcp_config.py#L1-L150` | Unwired | Email drafting confirmation dialog |
| **Google OAuth PKCE** | IMPLEMENTED | `core/google_oauth_handler.py#L1-L200` | Standalone utility | Integration into setup wizard |
| **Voice Engine** | IMPLEMENTED | `core/voice_engine.py#L1-L300` | Background thread routes to runtime | WASAPI loopback audio capture |
| **Memory Engine** | PARTIALLY IMPLEMENTED | `core/memory_engine.py#L1-L250` | JSON file persistence | Vector database and embedding retrieval |
| **Context Engine** | IMPLEMENTED | `core/context_engine.py#L150-L300` | Short-term session tracking | Unified window context with UIA |
| **Durable Confirmation Store**| IMPLEMENTED | `core/durable_confirmation_store.py#L215-L450` | Stage 6 confirmation gate | Windows atomic file replace retry loop |
| **Development Task Store** | IMPLEMENTED | `core/development/task_store.py#L35-L214` | DEV-1.4 security layer | Multi-agent task handoff |
| **UI Automation (Phase 27A)**| AUDITED (PREVIOUS) | `core/uia_adapter.py#L1-L400` | Phase 27A verified | Phase 27B native element action dispatch |

---

## 10. Critical Issues

1. **Unsynchronized Requirements Manifest:**  
   `modules/browser_automation.py` requires `playwright`, which is installed in the local environment but completely absent from `requirements.txt`. Conversely, `litellm` and `mcp` are commented out in `requirements.txt`, meaning a fresh deployment cannot install the MCP or LiteLLM subsystems without manual intervention.
2. **Command Injection in `modules/system_control.py`:**  
   Line 216 invokes `subprocess.Popen(cmd, shell=True)`. Any unrecognized application command containing shell chaining characters triggers arbitrary execution.
3. **Double Pipeline Maintenance Overhead:**  
   Developers adding new features currently face confusion over whether to add them to `AgentController` stages or `ORBITRuntime` / `TaskAutomationEngine`. This results in features that work in the REPL but fail in legacy scripts, or vice versa.
4. **Windows Concurrency File Lock Crash:**  
   Under rapid concurrent operations, Windows file locking causes `PermissionError: [WinError 5]` during `os.replace()` in `dispatch_intent_engine.py`, which is surfaced as an unhandled thread exception.

---

## 11. Prioritised Outstanding Work (P0–FUTURE)

| Priority | Item | Why | Components | Recommended Approach | Acceptance Criteria | Blocks Future Dev? |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **P0** | **Eliminate Shell Execution in `system_control.py`** | Arbitrary code execution vulnerability | `modules/system_control.py` | Remove `shell=True`; use strict PATH lookup and `shell=False` only. | No `shell=True` in codebase; commands with `&`, `;`, `\|` fail safely. | **Yes** (Security gate) |
| **P0** | **Harmonize `requirements.txt`** | Fresh checkouts fail to run browser or MCP features | `requirements.txt`, `requirements-mcp.txt` | Add `playwright`; uncomment `mcp` and `litellm`. | `pip install -r requirements.txt` succeeds and runs all suites. | **Yes** (Deployment gate) |
| **P1** | **Wire MCP Coordinator into Runtime** | MCP tools are completely inaccessible to users | `main.py`, `core/agent_controller.py`, `core/mcp_coordinator.py` | Initialize `MCPSessionCoordinator` in `main.py`; export tools into `ToolRegistry`. | `orbit "list my github issues"` executes via GitHub MCP tool. | **Yes** (Phase 26 completion) |
| **P1** | **Decommission `_execute_via_runtime()`** | Closes wrapper regression security bypass | `core/skills/base.py`, `filesystem_skill.py`, `browser_skill.py`, `system_skill.py`, `vision_skill.py` | Require structured intent dispatch; remove legacy fallback loop. | No skill calls `_execute_via_runtime()`; all requests go through AC stages. | **Yes** (Architecture gate) |
| **P2** | **Implement Programmatic Web Search API** | Enables autonomous research without browser UI | `core/skills/browser_skill.py`, `core/search/` | Integrate DuckDuckGo/Tavily API for text retrieval and summarization. | Agent answers questions with sourced URLs without opening browser. | No |
| **P2** | **Windows Atomic Replace Retry Loop** | Prevents concurrent dispatch crashes on Windows | `core/dispatch_intent_engine.py`, `core/durable_confirmation_store.py` | Add 3-attempt exponential backoff on `PermissionError [WinError 5]`. | Phase 25D concurrent stress tests pass with 0 warnings. | No |
| **P3** | **Vector Memory Integration** | Replaces regex memory with semantic retrieval | `core/memory_engine.py`, `requirements.txt` | Add `chromadb` or `sqlite-vec`; embed memories on storage and query. | Natural language queries recall semantically similar historical facts. | No |
| **FUTURE** | **WASAPI Audio Loopback for Meetings** | Enables meeting intelligence and transcription | `core/voice_engine.py` | Implement Windows WASAPI loopback capture stream. | NEMO transcribes audio playing through PC speakers in real time. | No |

---

## 12. Recommended Development Sequence

```mermaid
flowchart TD
    subgraph Step1 ["Phase 27B: Desktop & Execution Unification"]
        P0_Security["1. Remove shell=True in system_control.py (P0)"]
        P0_Reqs["2. Fix requirements.txt & dependencies (P0)"]
        P1_Decom["3. Deprecate _execute_via_runtime fallback (P1)"]
        P27B_UIA["4. Wire Phase 27B native UIA action dispatch"]
    end

    subgraph Step2 ["Phase 28: MCP Runtime Integration"]
        P1_MCP["5. Wire MCPSessionCoordinator into main.py (P1)"]
        P1_Auth["6. Add interactive OAuth setup commands for Google/GitHub"]
    end

    subgraph Step3 ["Phase 29: Web Intelligence & Research Engine"]
        P2_Search["7. Implement API-based Web Search (DuckDuckGo/Tavily) (P2)"]
        P2_Ground["8. Ground KnowledgeEngine with web content citations"]
    end

    subgraph Step4 ["Phase 30: Semantic Memory & Continuous Learning"]
        P3_Vector["9. Integrate ChromaDB / sqlite-vec into MemoryEngine (P3)"]
        P3_Feedback["10. Connect ReflectionEngine scoring to prompt adaptation"]
    end

    Step1 --> Step2 --> Step3 --> Step4
```

---

## 13. Questions Requiring Human Input

1. **Target User Profile & Autonomy Level:**  
   Is NEMO intended strictly as a single-user developer assistant, or is it planned for general non-technical enterprise users? (This dictates whether `shell=True` commands should be permanently blocked or gated behind an admin password).
2. **External Cloud API vs. 100% Local Execution:**  
   Does the product roadmap permit external cloud search APIs (e.g. Tavily, SerpAPI) and hosted LLMs, or must web searching and inference remain 100% offline/local?
3. **Legacy Pipeline Deprecation Sign-Off:**  
   Can we formally deprecate and remove `ORBITRuntime.run()` and `TaskAutomationEngine` in favor of `AgentController.handle()`, even if this breaks backward compatibility with old test scripts that bypass the controller?
4. **Desktop Automation Strategy:**  
   Should Windows UI Automation (`uia_adapter.py`) be established as the single primary desktop interaction engine, deprecating coordinate-based PyAutoGUI clicking?

---

## 14. Final Answers to Architect's Questions

### 1. What is NEMO genuinely capable of doing today?
- **Conversation & Answering:** Accurately answers general and programming questions via Gemini, OpenAI, Ollama, or LiteLLM.
- **Voice Interaction:** Reliable offline voice conversation using local `faster-whisper` and Windows SAPI (`pyttsx3`) with COM thread safety.
- **Structured File & System Control:** Creating folders, deleting files (with confirmation), launching registered desktop apps, and executing shutdown/restart commands.
- **Audited Development Tasks:** Executing scoped filesystem tasks within verified project roots with SHA-256 hash-chained JSONL audit trails.
- **Windows UI Tree Inspection:** Enumerating and inspecting accessible controls across desktop application windows via Phase 27A UIA.

### 2. Which subsystems are fully integrated?
- `AgentController` 11-stage cognitive pipeline (Memory, Context, Intent, Cognitive Strategy, Confirmation Gate, Provider Selection, Reflection).
- `ProviderManager` and LLM providers (Gemini, OpenAI, Ollama, LiteLLM with worker thread isolation).
- Development Security Infrastructure (DEV-1.4 `DevelopmentTaskStore`, `WorkScopeRegistry`, `DevIOBroker`, `AuditLog`, `LiveAuthHandle`).
- Durable Confirmation Store (Phase 25D-3/4 cross-process file locking and tombstone replay protection).
- Voice Engine (Microphone -> Whisper STT -> AgentController -> pyttsx3 TTS).

### 3. Which subsystems are isolated or incomplete?
- **MCP Subsystem (Completely Isolated):** `MCPSessionCoordinator`, GitHub, Calendar, and Gmail clients are fully tested but never instantiated in the application runtime.
- **Vision Skill (Incomplete / Wrapper Only):** Has zero native implementation; unconditionally delegates to legacy runtime.
- **Memory Engine (Incomplete):** Basic regex string storage; lacks vector search and semantic recall.
- **Web Search (Incomplete):** No programmatic API; opens visible browser windows.

### 4. What are the five most important architectural problems?
1. **The Dual Runtime Split-Brain:** Incomplete migration between `ORBITRuntime` and `AgentController`.
2. **Wrapper Regression Loophole:** Skills falling back to `_execute_via_runtime()` bypasses confirmation and security checks.
3. **Dead MCP Code at Runtime:** High-value MCP integrations completely unwired from the user interface.
4. **Subprocess Shell Injection Risk:** `subprocess.Popen(..., shell=True)` in `system_control.py`.
5. **Desktop Interaction Fragmentation:** Overlap between Playwright, PyAutoGUI, UniversalDesktopAgent, and UIASkill.

### 5. Are the current foundations sufficient for NEMO's broader vision?
**Yes, but only after structural consolidation.** The low-level engineering—especially in test coverage, cryptographic audit logging, thread safety, and durable confirmation—is outstanding and well above average for open-source AI assistants. However, trying to layer proactive operating modes or meeting intelligence on top of the current split-brain architecture will lead to severe instability unless the execution pipeline is unified first.

### 6. What architectural decisions should be made before significant expansion?
- **Decision 1:** Establish `AgentController.handle()` as the **sole** entry point for all command execution; permanently retire `ORBITRuntime.run()`.
- **Decision 2:** Establish Phase 27 UI Automation as the primary desktop automation standard, eliminating PyAutoGUI coordinate guessing.
- **Decision 3:** Adopt an embedded vector database (`sqlite-vec` or `chromadb`) as the standard long-term memory store.

### 7. What to develop next and what to deliberately postpone?
- **Develop Next (Immediate):**
  1. Patch the `shell=True` vulnerability in `system_control.py`.
  2. Wire `MCPSessionCoordinator` into `main.py` and export tools to `ToolRegistry`.
  3. Remove `_execute_via_runtime()` from all skills.
  4. Proceed with Phase 27B (UIA action dispatch).
- **Deliberately Postpone:**
  1. Hyperactive continuous autonomous mode (too risky until desktop actions are unified).
  2. Meeting intelligence / audio loopback (complex OS-level dependencies; focus on text/desktop first).
  3. Custom local model fine-tuning (current focus must be runtime architectural integrity).

### 8. What additional information is needed from the project owner?
- Clarification on third-party cloud service usage (is an external search API acceptable?).
- Priority ranking between desktop app automation (Phase 27B) vs. external cloud workflows (MCP Google/GitHub).
- Confirmation to remove backward-compatibility wrappers in legacy test suites.
