# NEMO Architecture and Product Roadmap Review
Date: 2026-11-21  
Reviewer: Principal Architect / AI Systems Analyst  
Branch: `vision-v2` @ `e489b173b772a0dcc41738d377d782706a79910b`  
Status: Final  

---

## 1. Executive Assessment

NEMO (evolved from the ORBIT platform) is a privacy-first, locally deployable Windows desktop AI assistant. It integrates multi-modal interaction (voice I/O, local screen OCR, browser automation, and document intelligence) with an extensible planning and execution brain. The system is designed to operate offline-first with rule-based heuristics, while optionally leveraging cloud or local LLM providers (Google Gemini, OpenAI, Anthropic Claude, Ollama, and NVIDIA NIM) for high-order reasoning, goal refinement, and complex execution planning. Today, NEMO demonstrably executes automated browser navigation through persistent Chrome Playwright sessions, operates desktop applications via heuristic screen OCR and mouse/keyboard automation, runs conversational loops via faster-whisper and Windows SAPI/edge-tts, enforces fail-closed development access controls (DEV-1.4 with HMAC-chained audit logging), and provides durable, crash-resilient confirmation gating for high-risk external API dispatches (Phase 25D).

The foremost architectural finding is severe monolithic concentration and orchestration sprawl. Two core files alone account for nearly 10,000 lines of Python code: `main.py` (5,379 lines) and `core/agent_controller.py` (4,261 lines), with `core/conversation/manager.py` adding another 3,075 lines. The system has accumulated 25+ distinct subsystems, wired together across more than 11 sequential execution stages within a single monolithic controller. Furthermore, several modern modular abstractions suffer from architectural regression: built-in skills wrap execution by stringifying actions and re-invoking the legacy CLI parser (`core/skills/base.py:403`), multiple redundant planning engines coexist with overlapping scopes, and the LLM provider interface (`core/providers/base.py`) remains locked to plain text, failing to expose multimodal image reasoning despite the existence of a multimodal pipeline.

The foremost product finding is a sharp divergence between backend capability and user-facing accessibility. While the repository contains 7,186+ unit tests across 106 test files, the application remains bound to a terminal console REPL, lacking a modern desktop GUI, background system tray daemon, or standard ecosystem integration (such as the Model Context Protocol, MCP). Desktop GUI automation relies on brittle visual OCR screen coordinates rather than the native Windows Accessibility/UI Automation tree.

**[RECOMMENDATION]** Execute an evolutionary refactoring that disaggregates `agent_controller.py` into a composable pipeline, replaces custom provider stubs with LiteLLM, adopts MCP for external tool integration, and builds a lightweight Tauri/Electron desktop interface while strictly preserving NEMO's deterministic security gates and offline reliability.

---

## 2. Verified Capability Inventory

| Capability Area | Classification | Evidence & Implementation Location |
|---|---|---|
| **Runtime & Startup** | Implemented | `main.py:140-380` (`ORBITRuntime`), ANSI console initialization, automated environment diagnostics, and startup cleanup routines (`core/production/startup_diagnostics.py`). |
| **Agent Abstraction** | Partial | `core/agent_controller.py:88-120` (`AgentController`, `AgentRequest`, `AgentResponse`, `AgentState`), `core/agent_loop.py` (`AgentLoop`). Centralized in an oversized monolith with tight coupling across 11+ stages. |
| **Skill System** | Implemented | `core/skills/base.py:247-372` (`Skill`, `SkillCapability`, `SkillPriorityGroup`), `core/skills/manager.py:39-100` (`SkillManager`), `core/skills/registry.py:32-100` (`SkillRegistry`). Note: built-in skills regress execution back to runtime string parsing (`base.py:403`). |
| **Tool Permissions** | Implemented | `core/tool_registry.py:49-150` (`RiskLevel`, `ToolDefinition`), `core/production/permissions.py:27-100` (`CapabilityDescriptor`, `CAPABILITY_REGISTRY`), `core/permission_engine.py:1-24` (legacy prefix check). |
| **LLM Provider Abstraction** | Implemented | `core/llm_engine.py:1-63`, `core/provider_manager.py:72-150` (`ProviderManager`), `core/providers/` (`gemini.py`, `nvidia.py`, `ollama.py`, `openai_provider.py`, `claude.py`). Standardized error taxonomy (`ProviderErrorCategory`). |
| **Memory (Retrieval)** | Partial | `core/memory_engine.py:1-150` (local JSON persistence in `data/memory.json`, heuristic regex extraction, semantic type tagging). Lacks vector embeddings and semantic similarity search. |
| **Context Management** | Implemented | `core/context_engine.py:4-150` (`ContextEngine` short-term session tracking with pronoun reference resolution; `OrbitContextEngine` high-level situational awareness across windows/projects). |
| **External API Connectors** | Implemented | `core/external_api/` (frozen, 40+ files), `orchestration_engine.py:1-80` (`ExecutionPlan`, dependency-aware step execution), OpenAPI/custom YAML parsing (`data/api_contracts/`). |
| **Automation & Scheduling** | Partial | `core/routine_engine.py:1-150` (`RoutineEngine`, recording and replaying workflow sequences in `data/routines.json`, pattern detection). Lacks background cron/timer daemon execution. |
| **Desktop Interaction** | Implemented | `core/computer_use/controller.py:1-80` (`ComputerController`, `InputController`, `WindowManager`), `modules/vision.py:1-60` (OCR-guided element finding via easyocr, window filtering, click cooldowns). |
| **Browser Automation** | Implemented | `modules/browser_automation.py:1-60` (Playwright-based browser engine with dedicated persistent Chrome profile in `data/chrome_profile/`, fallback to Chromium). |
| **Multi-Step Orchestration** | Implemented | `core/external_api/orchestration_engine.py:78-150`, `core/task_planner.py:80-160`, `core/agent_loop.py:40-120`. Handles step scheduling, dependency resolution, and data handoff. |
| **Development Authorization** | Implemented | DEV-1.4: `core/development/` (`task_store.py:35-80`, `work_scope_registry.py:71-120`, `io_broker.py:47-80`, `live_auth_handle.py`). Validated by 129 passing unit tests (`tests/test_dev1_4_*.py`). |
| **Approval & Confirmation** | Implemented | Phase 25D: `core/durable_confirmation_store.py`, `core/approval_state_store.py`, `core/dispatch_intent_engine.py:1-150` (cross-process `.oplock` locking, durable tombstones, outcome classification). |
| **Audit Logging** | Implemented | `core/development/audit_record.py` (`AuditLog`, HMAC SHA-256 hash chaining, fail-closed write semantics via `AuditWriteError`). |
| **Voice Interaction** | Implemented | `core/voice_engine.py:1-60` (3 daemon threads: listener, dispatcher, TTS; faster-whisper STT, Windows SAPI pyttsx3 / edge-tts, VAD silence filtering, wake-word debounce). |
| **Document Intelligence** | Implemented | `core/document_intelligence/` (`engine.py`, `chunking.py`, `citations.py`, `extractor.py`, `layout.py`, `tables.py`, `images.py`). |
| **Multimodal Intelligence** | Partial | `core/multimodal/pipeline.py:1-60` (Pipelines defined for Vision, OCR, Layout, Tables; Video and LipSync are stubs). LLM providers in `core/providers/` do not accept raw image inputs. |
| **Presence & Awareness** | Implemented | Phase 21: `core/presence/presence_engine.py:1-80` (`PresenceEngine`, window/screen monitors, activity tracker, opportunity detector, interruption policy). |
| **Conversation Management** | Implemented | Phase 21E: `core/conversation/manager.py:1-80` (`ConversationManager`, turn orchestration, session tracking, cognitive strategy routing, voice adapter). |

---

## 3. Architecture Assessment

### 3.1 Strengths

1. **Strict Proposal vs. Authorization Boundary:**  
   The system strictly enforces the principle that generative LLMs propose plans, while deterministic code validates and authorizes them. In `core/external_api/orchestration_engine.py:18-23`, invariants such as `POLICY_DENIAL_CANNOT_BE_OVERRIDDEN = True` and `EXTERNAL_CONTENT_IS_UNTRUSTED_DATA = True` are hardcoded. Similarly, `core/agent_controller.py:1542-1595` enforces fail-closed validation for development requests.
2. **Crash-Resilient Dispatch-Intent Protocol (Phase 25D):**  
   In `core/dispatch_intent_engine.py:27-68`, cross-process operation-level locking (`<hash>.oplock` via `O_CREAT | O_EXCL`) and atomic two-phase write operations (`DISPATCHING` → `COMPLETED` / `FAILED`) guarantee that in-flight requests interrupted by a process crash are recovered as `AMBIGUOUS` and flagged for operator review rather than blindly re-executed.
3. **Robust Development Authorization Subsystem (DEV-1.4):**  
   The isolation architecture in `core/development/` (`task_store.py`, `work_scope_registry.py`, `io_broker.py`) establishes an unforgeable token lookup model (UUID4), project root path confinement (`is_relative_to()`), and tamper-evident audit logging with cryptographic hash chaining (`audit_record.py`).
4. **Graceful Degradation and Offline Operation:**  
   The runtime does not fail when external cloud APIs or optional hardware dependencies are missing. `core/llm_engine.py:25-31` and `core/provider_manager.py:49-54` fall back from cloud providers to local Ollama or rule-based planners. The voice engine seamlessly falls back from neural edge-tts to offline Windows SAPI (`pyttsx3`).
5. **Durable Browser Session Management:**  
   `modules/browser_automation.py:8-25` leverages Playwright's `launch_persistent_context` backed by a dedicated profile in `data/chrome_profile/`, preserving authenticated sessions across assistant restarts without contaminating the user's primary desktop browser profile.

### 3.2 Structural Weaknesses

1. **Extreme Monolith Concentration:**  
   - `main.py` (5,379 lines / 287.9 KB) acts as a monolithic container instantiating and manually wiring 25+ subsystems into `ORBITRuntime`.  
   - `core/agent_controller.py` (4,261 lines / 236.9 KB) implements over 11 execution stages in a single procedural flow, interweaving memory recall, context resolution, clarification gates, destructive confirmation, skill dispatch, external API resolution, multi-step orchestration resumption, cognitive strategy, and reflection.  
   - `core/conversation/manager.py` (3,075 lines / 160.7 KB), though documented as a "thin orchestration layer" (`line 6`), contains massive orchestration and turn-handling logic.
2. **Skill System Execution Indirection (Architecture Regression):**  
   In `core/skills/base.py:396-435`, `Skill._execute_via_runtime()` executes a skill by stringifying the user request and delegating it back to `context.runtime.run(request.text)`. This bypasses modular decoupling, re-invoking regex command parsing inside an already-dispatched skill.
3. **Planner Fragmentation and Overlap:**  
   The codebase contains five separate planning engines with redundant responsibilities:
   - `core/agent_planner.py` (Rule-based tool planner)
   - `core/task_planner.py` (Multi-step goal decomposition)
   - `core/autonomous_planner.py` (LLM-driven execution plan generator)
   - `core/application_agent/planner.py` (Desktop application capability planner)
   - `core/external_api/capability_planner.py` (External API multi-step planner)
   There is no unified execution graph; the controller uses ad-hoc conditional branches to decide which planner runs.
4. **Unsandboxed Execution for Standard Skills:**  
   While DEV-mode operations are gated by `DevIOBroker`, standard skills (`core/skills/filesystem_skill.py`) and general tools run directly in the host Python process. As documented in `core/development/io_broker.py:25-29`, Python-level checks do not stop code from importing `os` or `subprocess` directly.
5. **Runtime Environment Fragility:**  
   `core/external_api/contract_parser.py:57` imports `yaml`, but PyYAML is not installed in the standard environment, causing collection failures across 3 test suites (`tests/test_phase22b_contract.py`, `tests/test_phase22g_sources.py`, `tests/test_phase23d_contracts.py`).

### 3.3 Architecture Overview

```
                      ┌───────────────────────────────────────────────┐
                      │          User Request (CLI / Voice)           │
                      └───────────────────────┬───────────────────────┘
                                              │
                                              ▼
                      ┌───────────────────────────────────────────────┐
                      │          ORBITRuntime / VoiceAdapter          │
                      │  - Normalizes text & drains thread print queue│
                      └───────────────────────┬───────────────────────┘
                                              │
                                              ▼
                      ┌───────────────────────────────────────────────┐
                      │    AgentController.handle() [Central Brain]   │
                      ├───────────────────────────────────────────────┤
                      │ Stage 1: Context Resolution (ContextEngine)   │
                      │ Stage 2: Intent Classification (IntentRouter) │
                      │ Stage 3: Decision Routing (DecisionRouter)    │
                      │ Stage 3.5: Cognitive Strategy (CognitiveEngine│
                      │ Stage 4: Clarification Gate (< 0.35 conf)     │
                      │ Stage 5: Destructive Confirmation Gate        │
                      │ Stage 6: Provider Scoring (ProviderManager)   │
                      └───────┬───────────────┬───────────────┬───────┘
                              │               │               │
            ┌─────────────────┘               │               └─────────────────┐
            ▼                                 ▼                                 ▼
┌───────────────────────┐         ┌───────────────────────┐         ┌───────────────────────┐
│     Skill Manager     │         │ External API Engine   │         │ Task / Auto Planners  │
│ (core/skills/base.py) │         │(core/external_api/..) │         │(core/agent_planner.py)│
├───────────────────────┤         ├───────────────────────┤         ├───────────────────────┤
│ • FileSystemSkill     │         │ • ContractRegistry    │         │ • ToolRegistry lookup │
│ • BrowserSkill        │         │ • CredentialManager   │         │ • LLM workflow parse  │
│ • DevSkill (DEV-1.4   │         │ • PolicyEngine        │         │ • AgentLoop execution │
│   LiveAuthHandle gate)│         │ • DispatchIntentEngine│         │                       │
└───────────┬───────────┘         │   (oplock + durable)  │         └───────────┬───────────┘
            │                     └───────────┬───────────┘                     │
            │                                 │                                 │
            └─────────────────────────┬───────┴─────────────────────────────────┘
                                      │
                                      ▼
                      ┌───────────────────────────────────────────────┐
                      │            Execution Subsystems               │
                      ├───────────────────────────────────────────────┤
                      │ • Playwright Browser (modules/browser.py)     │
                      │ • Desktop / OCR / Win32 (modules/vision.py)   │
                      │ • DevIOBroker File I/O (core/development/)    │
                      │ • OS System Control (modules/system_control)  │
                      └───────────────────────┬───────────────────────┘
                                              │
                                              ▼
                      ┌───────────────────────────────────────────────┐
                      │     AgentResponse / Reflection & Audit        │
                      │ • ReflectionEngine (QC scoring)               │
                      │ • AuditLog (HMAC SHA-256 chain)               │
                      │ • MemoryEngine (record behavior & learn)      │
                      └───────────────────────────────────────────────┘
```

### 3.4 Monolith Risk Analysis

| Component | File Path | Physical Lines | File Size (KB) | Structural Role & Primary Risk |
|---|---|---|---|---|
| **Runtime Glue** | `main.py` | 5,379 | 287.9 KB | Instantiates and manually connects all 25+ subsystems; contains CLI loops, ANSI rendering, REPL state. Modifying startup requires touching thousands of lines. |
| **Central Controller** | `core/agent_controller.py` | 4,261 | 236.9 KB | Implements all 11 execution stages procedurally; mixes auth checks, locking, skill routing, API dispatch, and metrics. High regression risk per change. |
| **Conversation Manager** | `core/conversation/manager.py` | 3,075 | 160.7 KB | Orchestrates multi-turn state, privacy gating, and speech adapters. Highly coupled to controller internals. |
| **Voice Engine** | `core/voice_engine.py` | 1,355 | 63.3 KB | Manages 3 background worker threads, audio devices, and STT/TTS queues. Relatively isolated but complex concurrency. |
| **Context Engine** | `core/context_engine.py` | 1,409 | 69.5 KB | Combines session pronoun resolution and desktop window situational awareness. |
| **Total Monolithic Core** | Top 5 files | **15,479** | **818.3 KB** | **Over 15,000 lines concentrated in five orchestration files.** |

**Risk Assessment:**
- **High Blast Radius:** A failure in any stage of `agent_controller.py` can break unrelated skills or basic text queries.
- **Test Fragility:** Constructing a test harness for `AgentController` requires mocking 48 distinct attributes and subsystems (`tests/test_dev1_4_classification.py:40`).
- **High Onboarding Cost:** New developers cannot add an action or tool without navigating the intertwined control flow of `agent_controller.py`.

---

## 4. Key Technical and Product Gaps

1. **Absence of a Modern Desktop GUI:**  
   *Evidence:* `main.py:1` defines a CLI REPL loop (`python main.py`). There is no desktop window (WinUI, WPF, Tauri, or Electron) or system tray presence. Users interact via terminal text or voice commands only.
2. **Brittle Visual Screen Automation (No Accessibility Tree Integration):**  
   *Evidence:* `modules/vision.py:10-15` and `core/computer_use/controller.py:17` rely entirely on screen capture (`mss`), OCR (`easyocr`), and pixel coordinate clicks (`pyautogui`). There is no structured UI Automation (UIA) or Microsoft Active Accessibility (MSAA) integration to read UI element trees natively without OCR lag and scaling errors.
3. **Provider Layer Maintenance Overhead:**  
   *Evidence:* `core/providers/` maintains separate, hand-crafted SDK wrappers for `gemini.py`, `openai_provider.py`, `claude.py`, `ollama.py`, and `nvidia.py`. Each wrapper requires custom error mapping, retry loops, and auth handling, creating ongoing maintenance debt as provider APIs evolve.
4. **Lack of Standardized Tool Interoperability (No MCP Support):**  
   *Evidence:* `core/external_api/` implements a custom, proprietary contract and registry system (`data/api_contracts/github_public_v3.yaml`, `open_meteo_forecast.yaml`) spanning 40+ files. It lacks support for Anthropic’s open Model Context Protocol (MCP), isolating NEMO from the rapidly growing ecosystem of community tools.
5. **Primitive Long-Term Memory Without Vector Search:**  
   *Evidence:* `core/memory_engine.py:59-90` stores memories in a flat JSON file (`data/memory.json`) and relies on regex keyword extraction (`_infer_semantic_type`). There is no embedding generation, semantic vector database (e.g., ChromaDB), or approximate nearest neighbor retrieval.
6. **Absence of True Background Scheduling / Daemon Automation:**  
   *Evidence:* `core/routine_engine.py:1-45` records and replays named workflow sequences in `data/routines.json`, but does not provide a persistent background daemon, cron scheduler, or integration with Windows Task Scheduler for unprompted autonomous execution.
7. **Skill Execution Architectural Inversion:**  
   *Evidence:* `core/skills/base.py:403` implements `_execute_via_runtime()` by passing raw command text back to `context.runtime.run(request.text)`. Rather than calling encapsulated Python actions directly, skills bounce back through the root regex parser.
8. **Disconnected Multimodal Pipeline:**  
   *Evidence:* While `core/multimodal/pipeline.py` defines image and document pipelines, `core/providers/base.py:7-9` and `core/providers/gemini.py:174-196` only expose string-based `ask(prompt: str)` and `chat(messages)`. Multimodal reasoning cannot pass image buffers directly to multimodal LLMs.
9. **Environment Dependency Gaps:**  
   *Evidence:* Pytest collection fails with `ModuleNotFoundError: No module named 'yaml'` in `core/external_api/contract_parser.py:57`, breaking 3 contract test suites during basic discovery.
10. **Lack of In-Flight Execution Cancellation:**  
    *Evidence:* `core/conversation/manager.py:63-68` notes: *"Response deadline ≠ cancellation. ModelRouter is synchronous with no cancel API. A timeout guard results in request abandonment; the worker may still be running."* The runtime lacks cancellation tokens to abort stuck background threads or long-running shell actions.

---

## 5. Security Assessment

Evaluation of the 13 foundational security principles against verified code:

1. **Least Privilege for Regular Skills:**  
   **Status: FAIL.** Regular skills execute inside the host Python process. In `core/skills/filesystem_skill.py`, actions call the runtime directly. Any skill can import `os`, `sys`, or `subprocess` without sandbox constraints (`core/development/io_broker.py:25-29`).
2. **Defense in Depth:**  
   **Status: PARTIAL.** Strong within the external API pipeline (`ApiPolicyEngine` → `OperationSideEffectClassifier` → `NetworkSecurityPolicy` → `ConfirmationStore` → `SecurityAuditor`) and DEV subsystem (`DevelopmentTaskStore` → `WorkScopeRegistry` → `LiveAuthHandle`). However, standard skills bypass these checks entirely.
3. **Explicit Authorization for Consequential Actions:**  
   **Status: PASS.** High-risk actions trigger explicit confirmation. Gated by `_DESTRUCTIVE_INTENTS` in `core/agent_controller.py:89-99` (`system.control`, `filesystem.delete`, `process.kill`, git operations) and verified by Phase 25D confirmation records (`core/durable_confirmation_store.py`).
4. **LLM Decides vs. App Authorizes Boundary:**  
   **Status: PASS.** Strictly maintained. LLMs only propose plans or text. In `core/external_api/orchestration_engine.py:19-21`, policy denial cannot be overridden by LLM output. In `core/agent_controller.py:1542-1595`, authorization is resolved deterministically from cryptographic handles.
5. **Prompt Injection Protection:**  
   **Status: FAIL.** System prompts in `core/llm_engine.py:149-164` rely on prompt-level instructions ("NEVER emit shell commands..."). There is no input sanitization, delimiter tagging, or defense against indirect prompt injection from web pages retrieved via Playwright or files scanned by OCR.
6. **Secrets Management:**  
   **Status: PASS.** Defense-in-depth is present. `core/memory_engine.py:33-35` strictly rejects storing credentials (`password`, `api_key`, `token`, `secret`). `core/dispatch_intent_engine.py:85-90` asserts that secrets are never written to disk. Full authorization tokens are never logged (`core/development/work_scope_registry.py:18`).
7. **Audit Trail Durability:**  
   **Status: PASS.** `core/development/audit_record.py` implements append-only JSONL logging with HMAC SHA-256 hash chaining. Failures to write audit records raise `AuditWriteError` and roll back operations (`core/development/task_store.py:29-34`).
8. **Kill Switch / Emergency Stop:**  
   **Status: PARTIAL.** `core/presence/presence_engine.py:18` provides an immediate shutdown for screen observation (`PresenceMode.OFF`). `core/voice_engine.py:31` cancels speech on "orbit stop". However, there is no global execution interrupt to terminate in-flight child processes or Playwright navigations.
9. **Scope Isolation in DEV Mode:**  
   **Status: PASS.** DEV-1.4 enforces strict boundary checks via `ScopeEnforcer` and `ProjectScope` (`core/development/io_broker.py:8-12`). Operations outside the defined project root are rejected before I/O executes.
10. **Input Validation:**  
    **Status: PASS.** Parameter schemas are validated in `core/tool_registry.py:167`. UUID4 token formats are validated via regex in `core/development/work_scope_registry.py:59-69`. Operation keys are deterministically normalized in `core/dispatch_intent_engine.py:51-59`.
11. **Tool Output Trust:**  
    **Status: PARTIAL.** `core/external_api/orchestration_engine.py:22` asserts `EXTERNAL_CONTENT_IS_UNTRUSTED_DATA = True`. However, raw tool outputs from shell and CLI commands are fed back into memory and reflection engines without structural sanitization.
12. **Reversibility:**  
    **Status: PARTIAL.** Tools declare `RiskLevel` (`SAFE`, `DANGEROUS`, `CRITICAL` in `core/tool_registry.py:49-54`). Dangerous actions require confirmation, but the system provides no automated undo/rollback mechanism for filesystem or external API mutations.
13. **Multi-Process Safety:**  
    **Status: PARTIAL.** Phase 25D-4I implements filesystem operation locks (`<hash>.oplock` via `O_CREAT | O_EXCL`) in `core/dispatch_intent_engine.py:99-109`. However, core data stores (`data/memory.json`, `data/routines.json`) use raw file I/O without cross-process write locks.

---

## 6. External Project Evaluation

| Project & Category | License & Stars | Fit for NEMO | Adoption Cost | Rationale & Recommendation |
|---|---|---|---|---|
| **LiteLLM**  <br>*(LLM Gateway)* | MIT  <br>~60k stars | **High** | Low | Unifies 100+ LLM providers behind a standardized OpenAI-compatible interface. **[RECOMMENDATION: ADOPT]** Replaces custom wrappers in `core/providers/`, slashing maintenance and adding native streaming and retries. |
| **Model Context Protocol (MCP) Python SDK**  <br>*(Tool Protocol)* | MIT  <br>~20k+ ecosystem | **High** | Medium | Anthropic's open standard for client-server tool integration. **[RECOMMENDATION: ADOPT]** Replaces the cumbersome 40+ file `core/external_api/` YAML catalog with standardized MCP client connections. |
| **ChromaDB**  <br>*(Vector Database)* | Apache 2.0  <br>~28k stars | **High** | Low | Lightweight, embedded vector database running locally with ONNX embeddings. **[RECOMMENDATION: ADOPT]** Upgrades `core/memory_engine.py` from flat JSON regex parsing to local semantic retrieval. |
| **Playwright Python**  <br>*(Browser Automation)* | Apache 2.0  <br>~15k stars | **High** | Zero | Industry-standard headless/headed browser automation with persistent profiles. **[RECOMMENDATION: ADOPT (RETAIN)]** Already successfully integrated in `modules/browser_automation.py`; deprecate any legacy Selenium traces. |
| **Mem0**  <br>*(Agent Memory)* | Apache 2.0  <br>~69k stars | **Medium** | Medium | Personalized memory layer tracking user habits, preferences, and session context. **[RECOMMENDATION: EVALUATE]** Excellent fit for personal assistant personalization, but ChromaDB should be evaluated first for basic vector search. |
| **Pydantic AI**  <br>*(Agent Framework)* | MIT  <br>~21k stars | **Medium** | Medium | Type-safe agent framework built on Pydantic validation. **[RECOMMENDATION: EVALUATE]** Well-architected for structured data generation, but adopting it wholesale would require rewriting `AgentController`. Use selectively for schema validation. |
| **Langfuse**  <br>*(LLM Observability)* | MIT (Open Core)  <br>~38k stars | **Medium** | High | Self-hosted observability, tracing, and prompt evaluation platform. **[RECOMMENDATION: EVALUATE]** Highly valuable for tracking execution latency and token costs, but requires local Docker Compose infrastructure. |
| **LangGraph**  <br>*(Agent Orchestrator)* | MIT  <br>~45k stars | **Low** | High | Graph-based cyclical agent workflow framework with state checkpointing. **[RECOMMENDATION: SKIP]** Substantial framework overhead and tight LangChain coupling; NEMO's deterministic pipeline does not require complex cyclic state machines. |
| **Microsoft AutoGen**  <br>*(Multi-Agent)* | MIT  <br>~62k stars | **Low** | High | Multi-agent conversational framework for collaborative agent problem solving. **[RECOMMENDATION: SKIP]** Excessive complexity for a desktop assistant; NEMO operates as a single assistant orchestrating local tools, not an autonomous swarm. |
| **Prefect**  <br>*(Data Workflows)* | Apache 2.0  <br>~17k stars | **Low** | High | Heavyweight data workflow orchestration engine. **[RECOMMENDATION: SKIP]** Designed for data engineering pipelines and distributed scheduled ETLs, not low-latency interactive desktop automation. |

---

## 7. Target Architecture Recommendation

We recommend an **evolutionary refactoring** rather than a clean-slate rewrite. The core deterministic security gates, audit trails, and Playwright integrations are solid and must be preserved. The primary goal is to **disaggregate `agent_controller.py`** into an extensible pipeline of single-responsibility middleware components while standardizing external tools and providers.

```
                      ┌───────────────────────────────────────────────┐
                      │              Client Interface Layer           │
                      │   [CLI / REPL]    [Tauri / Electron GUI]      │
                      └───────────────────────┬───────────────────────┘
                                              │
                                              ▼
                      ┌───────────────────────────────────────────────┐
                      │              NEMO Gateway Pipeline            │
                      │ (Lightweight Middleware Chain - replaces AC)  │
                      ├───────────────────────────────────────────────┤
                      │ 1. ContextEnrichmentMiddleware (Context/Mem) │
                      │ 2. IntentClassificationMiddleware (Router)    │
                      │ 3. PolicyAuthorizationMiddleware (Permissions)│
                      │ 4. ConfirmationGateMiddleware (Durable Store) │
                      └───────────────────────┬───────────────────────┘
                                              │
                                              ▼
                      ┌───────────────────────────────────────────────┐
                      │               Execution Bus                   │
                      ├───────────────────────┬───────────────────────┤
                      │                       │                       │
                      ▼                       ▼                       ▼
          ┌───────────────────────┐ ┌───────────────────┐ ┌───────────────────┐
          │  MCP Client Engine    │ │  Skill Registry   │ │  OS & Browser     │
          │  (Replaces External   │ │  (Decoupled native│ │  Automation       │
          │   API Custom YAMLs)   │ │   actions; no CLI │ │ • Playwright      │
          │ • File System Tools   │ │   re-parsing)     │ │ • Windows UI      │
          │ • GitHub / Weather    │ │ • DevSkill        │ │   Automation (UIA)│
          │ • Community Servers   │ │ • Office / Coding │ │ • pyttsx3 / Edge  │
          └───────────┬───────────┘ └─────────┬─────────┘ └─────────┬─────────┘
                      │                       │                     │
                      └───────────────────────┼─────────────────────┘
                                              │
                                              ▼
                      ┌───────────────────────────────────────────────┐
                      │           Unified Model Gateway               │
                      │                 (LiteLLM)                     │
                      │ • Gemini 2.0 / Flash  • Local Ollama          │
                      │ • Claude 3.5 Sonnet   • NVIDIA NIM            │
                      └───────────────────────┬───────────────────────┘
                                              │
                                              ▼
                      ┌───────────────────────────────────────────────┐
                      │             Durable State & Audit             │
                      │ • SQLite State Store (Plans, Resumes, Locks)  │
                      │ • ChromaDB (Local Semantic Embeddings)        │
                      │ • HMAC SHA-256 Audit Logger (DEV-1.4)         │
                      └───────────────────────────────────────────────┘
```

### Module Extraction Strategy from `agent_controller.py`

1. **Extract `core/pipeline/context_stage.py`:** Extract Stages 1, 3.5, and 3.7 (pronoun resolution, cognitive strategy selection, knowledge acquisition) into a discrete pre-processing stage.
2. **Extract `core/pipeline/authorization_gate.py`:** Move DEV-1.4 classification (`lines 1508-1595`), destructive intent checks, and Phase 25D confirmation verification into an isolated, fail-closed authorization gate.
3. **Extract `core/pipeline/execution_router.py`:** Replace the 600-line inline execution branch (`lines 1597-2200`) with an execution router that dispatches to either:
   - Native Python Skill Handlers (without bouncing back to `runtime.run()`)
   - Model Context Protocol (MCP) Client tools
   - Playwright Browser Automation
4. **Standardize on SQLite for Coordination:** Replace loose JSON files (`data/memory.json`, `data/routines.json`, `data/session.json`) with a single embedded `data/nemo_state.db` (using WAL mode), eliminating concurrency race conditions and ad-hoc file locking.

---

## 8. Three-Horizon Roadmap

### Horizon 1: Foundation, Stability & Decoupling (Months 1–3)
*Focus: Eliminate technical debt, disaggregate the monolith, and standardize dependencies for 1–2 engineers.*

- **H1.1 — Dependency & Test Environment Cleanup:** Add missing `pyyaml` and environment dependencies to `requirements.txt`. Ensure all 7,186 unit tests collect and pass cleanly in CI. *(Effort: 3 days; Zero risk)*
- **H1.2 — Disaggregate `AgentController`:** Refactor `agent_controller.py` into distinct pipeline stages (Context, Classification, Authorization Gate, Dispatcher). Keep public interfaces backwards-compatible. *(Effort: 3 weeks; Dependencies: H1.1)*
- **H1.3 — LiteLLM Provider Gateway Integration:** Replace custom wrappers in `core/providers/` with `litellm`. Retain `core/provider_manager.py` scoring logic, but delegate API calls and streaming to LiteLLM. *(Effort: 2 weeks; Dependencies: H1.2)*
- **H1.4 — Skill System Inversion Fix:** Remove `_execute_via_runtime()` from `core/skills/base.py`. Skills must call underlying service methods directly rather than stringifying requests back to the CLI parser. *(Effort: 2 weeks; Dependencies: H1.2)*
- **H1.5 — MCP Client Ingestion Proof-of-Concept:** Implement an MCP client capable of discovering tools from a local MCP server, demonstrating parity with `data/api_contracts/github_public_v3.yaml`. *(Effort: 2 weeks; Dependencies: H1.3)*

### Horizon 2: Native Capabilities & Semantic Intelligence (Months 3–9)
*Focus: Enhance interaction quality, desktop reliability, and proactive assistance.*

- **H2.1 — ChromaDB Local Memory Layer:** Replace the heuristic regex parser in `core/memory_engine.py` with an embedded ChromaDB collection using local ONNX sentence embeddings for semantic retrieval. *(Effort: 3 weeks; Dependencies: H1.2)*
- **H2.2 — Windows UI Automation (UIA) Integration:** Augment `modules/vision.py` with native Windows Accessibility tree queries (`pywinauto` or `uiautomation`). Use visual OCR as a fallback only when accessibility nodes are missing. *(Effort: 4 weeks; Dependencies: H1.4)*
- **H2.3 — Background Scheduler Daemon:** Build a lightweight Windows background worker using `APScheduler` or Windows Task Scheduler to execute proactive routines from `core/routine_engine.py`. *(Effort: 3 weeks; Dependencies: H1.2)*
- **H2.4 — Multimodal Prompt Integration:** Extend `GeminiProvider` and `LiteLLM` adapters to accept screenshot buffers directly from `modules/vision.py`, enabling true visual chain-of-thought desktop reasoning. *(Effort: 3 weeks; Dependencies: H1.3, H2.2)*

### Horizon 3: Product Maturity & Enterprise Readiness (Months 9–18)
*Focus: Desktop interface, security sandboxing, and enterprise productionization.*

- **H3.1 — Modern Desktop Interface (Tauri / Electron):** Build a responsive, modern desktop client featuring chat, audio waveform visualization, floating action bar, and approval cards for Phase 25D confirmation requests. *(Effort: 8 weeks; Dependencies: H1.2, H2.3)*
- **H3.2 — OS Process Isolation for Skills:** Implement process sandboxing (Windows AppContainer or isolated worker processes) for community skills, resolving the Python-level bypass risk documented in `R-PY-1`. *(Effort: 6 weeks; Dependencies: H1.4)*
- **H3.3 — Self-Hosted Langfuse Observability:** Add optional Langfuse tracing for enterprise deployments, tracking token usage, latency, and step verification rates. *(Effort: 2 weeks; Dependencies: H1.3)*

---

## 9. Recommended Next Phase

### Phase 26A — Controller Disaggregation & LiteLLM Integration

**Goal:** Decouple the 4,261-line `AgentController` into testable, single-purpose pipeline components and replace the fragile, hand-maintained provider wrappers with LiteLLM, establishing an extensible foundation for MCP tools.

**Scope:**
1. Fix missing dependencies in `requirements.txt` (`pyyaml`) to achieve 100% test collection pass rate.
2. Decompose `core/agent_controller.py` into `core/pipeline/` modules:
   - `pre_routing.py` (Memory & context enrichment)
   - `auth_gate.py` (DEV-1.4 tokens, destructive intents, Phase 25D confirmations)
   - `dispatcher.py` (Skill & tool execution routing)
3. Integrate `litellm` inside `core/llm_engine.py` while preserving existing `ProviderManager` health scoring.
4. Refactor `Skill._execute_via_runtime` to invoke action methods directly without re-invoking `runtime.run()`.

**Concrete Deliverables:**
- `requirements.txt` updated with `pyyaml>=6.0` and `litellm>=1.40.0`.
- New directory `core/pipeline/` containing decomposed pipeline stages.
- `core/agent_controller.py` reduced from 4,261 lines to < 500 lines of orchestration glue.
- Unit test suite verifying that all 129 DEV-1.4 tests and Phase 25D confirmation tests pass unchanged against the decomposed pipeline.

**Acceptance Criteria:**
- `pytest tests/test_agent_controller.py` and `pytest tests/test_dev1_4_*.py` pass with zero failures.
- Zero collection errors across the entire test suite (`pytest --collect-only` exits with code 0).
- Provider switching between Gemini, Ollama, and OpenAI works through LiteLLM without touching custom provider code.
- `git status` shows modular extraction with no regressions in existing contracts.

---

## 10. Deferred Work

The following initiatives are **explicitly NOT recommended** at this time:

1. **Microservices / Distributed Architecture:**  
   *Reason:* NEMO is a local Windows desktop assistant running on consumer PCs. Converting subsystems into gRPC/HTTP microservices would introduce serialization latency, port management conflicts, deployment fragility, and unnecessary resource overhead.
2. **Multi-Agent Swarm Frameworks (AutoGen / CrewAI):**  
   *Reason:* Desktop automation tasks (opening apps, managing tabs, editing files) require deterministic, low-latency, linear execution with strict security gating, not open-ended inter-agent conversation loops that consume excessive tokens and introduce non-deterministic failures.
3. **Cloud Synchronization of Personal Data:**  
   *Reason:* NEMO's primary competitive advantage is local privacy. Syncing desktop activity, window titles, or memory logs to cloud backends violates the core privacy-first design model.
4. **Autonomous Shell / Terminal Execution Without Gates:**  
   *Reason:* Granting unrestricted, unprompted CLI/PowerShell execution to an LLM loop introduces catastrophic safety risks on user workstations.

---

## 11. Evidence, Assumptions, and Unresolved Questions

### 11.1 Verified Facts
1. `core/agent_controller.py` contains 4,261 lines and handles 11+ procedural stages in a single file (`Measure-Object` on disk).
2. `main.py` contains 5,379 lines and instantiates 25+ subsystems manually (`Measure-Object` on disk).
3. `core/conversation/manager.py` contains 3,075 lines (`Measure-Object` on disk).
4. `core/skills/base.py:403` implements `_execute_via_runtime()` by calling `context.runtime.run(request.text)`.
5. `core/permission_engine.py:1-24` is a 24-line legacy prefix mapping that is decoupled from `core/production/permissions.py`.
6. `data/api_contracts/` contains only two YAML contracts: `github_public_v3.yaml` and `open_meteo_forecast.yaml`.
7. `pytest --collect-only` collected 7,186 tests and failed on 3 test files due to `ModuleNotFoundError: No module named 'yaml'` in `core/external_api/contract_parser.py:57`.
8. `core/development/io_broker.py:25-29` explicitly documents that Python broker checks do not prevent direct `os`/`subprocess` imports (R-PY-1).
9. `core/dispatch_intent_engine.py:99-109` implements cross-process lock files via `O_CREAT | O_EXCL` on NTFS.
10. `modules/browser_automation.py:8-25` uses Playwright persistent Chrome contexts backed by `data/chrome_profile/`.

### 11.2 Reasonable Assumptions
1. `[ASSUMPTION]` The test suite's 7,186 collected tests reflect comprehensive internal logic coverage, but because tests rely heavily on mocks (`tests/test_release_candidate.py:45`), they do not guarantee real-world desktop robustness against changing Windows UI environments.
2. `[ASSUMPTION]` The presence of 70+ `_test_*.json` fixture files in `data/` indicates that past integration tests left behind temporary artifacts due to missing cleanup teardown fixtures.
3. `[ASSUMPTION]` Users prefer an interactive system tray icon or desktop widget over running a terminal PowerShell session to launch commands.

### 11.3 Could Not Verify
1. Real-world OCR accuracy and click reliability on high-DPI multi-monitor Windows setups (requires interactive hardware testing with physical display scaling).
2. End-to-end latency of the complete voice loop (microphone hardware → faster-whisper STT → AgentController → SAPI TTS) under high CPU load.
3. Behavior and performance of NVIDIA NIM endpoints under live production rate limits.
