# NEMO: Comprehensive Deep Architecture, Systems Design, and Technical Product Knowledge

**Author:** Principal Architect & Technical Historian of NEMO  
**Date:** November 23, 2026  
**Document Version:** 1.0.0-PROD  
**Repository:** `C:\Users\LENOVO\orbit`  
**Current Branch:** `vision-v2`  
**Git Head Reference:** `e489b173b772a0dcc41738d377d782706a79910b`  
**Target Document Location:** `C:\Users\LENOVO\orbit\reports\NEMO_DEEP_ARCHITECTURE_AND_PRODUCT_KNOWLEDGE.md`

---

## Executive Summary & Mission Charter

NEMO (formerly ORBIT) is a privacy-first, local-orchestrated, desktop-native cognitive assistant and autonomous development platform built specifically for Microsoft Windows environments. Operating under a strict single-operator local control model, NEMO executes natural language intent, operates Windows GUI applications via native UI Automation (UIA) interfaces, interacts through real-time multi-threaded voice, drives web sessions through persistent Playwright browser automation, and connects to enterprise SaaS endpoints via the Model Context Protocol (MCP).

Unlike cloud-based AI agent platforms that stream execution traces, telemetry, and execution tokens to centralized third-party servers, NEMO maintains an uncompromising architectural invariant: **the local machine is the sovereign execution perimeter**. Deterministic Python enforcement engines—never probabilistic Large Language Models (LLMs)—hold absolute authority over filesystem mutations, external network communications, and system modifications. 

This document serves as the canonical technical compendium and architectural history of the NEMO platform. It synthesizes the full codebase across 27+ phases of evolutionary development, detailing every subsystem, security invariant, interface contract, external dependency, and engineering decision made from inception through Phase 27A.

---

## SECTION 1 — Original Vision and Technical Evolution

### 1.1 Inception: The ORBIT Terminal Assistant
NEMO originated under the project codename **ORBIT** (Operational Reasoning and Background Intelligence Terminal). The initial design envisioned a lightweight, single-process, terminal-centric utility designed to augment a developer's daily console workflow. Built around Python's `cmd` REPL loop and early OpenAI/Gemini completion endpoints, ORBIT was conceived as a voice- and text-triggered command processor capable of searching files, summarizing text, and invoking shell utilities.

The early codebase (Phases 1 through 10) relied heavily on conversational LLM turns:
1. The user typed or spoke a query.
2. The query was wrapped in a prompt template and transmitted to a cloud LLM.
3. The LLM emitted unstructured text or raw shell commands.
4. The terminal runtime executed the commands via `subprocess` or `os.system` with rudimentary keyword checks.

While functioning as an impressive tech demonstration, this paradigm quickly revealed fundamental architectural vulnerabilities:
- **Prompt Injection Vulnerability:** Shell commands emitted directly by an LLM could be subverted if the user processed untrusted web snippets or external files containing injection payloads.
- **Fragile State Tracking:** Conversations lacked structured state machines; multi-step workflows broke upon transient network disconnects or token context truncations.
- **Desktop Blindness:** The assistant was trapped inside the terminal console window, unable to see or interact with native Windows desktop applications without error-prone optical character recognition (OCR) and blind coordinate clicking.

### 1.2 The Evolution to NEMO
Between Phase 18 (Universal Desktop Agent) and Phase 22 (External API Engine), a fundamental philosophical and engineering pivot took place. The platform was rebranded from ORBIT to **NEMO** (Native Enterprise & Machine Orchestrator), formalizing the transition from a casual terminal companion into an enterprise-grade, deterministic desktop automation kernel.

The core insight driving this evolution was **The Separation of Intent from Authorization**:
> *"A probabilistic language model must never possess intrinsic authority to mutate system state. An LLM may propose plans, classify intent, and synthesize text, but deterministic code operating under cryptographic invariants must validate, gate, authorize, and audit every consequential operation."*

This insight revolutionized the architecture:
1. **Deterministic Pipelines:** The monolithic prompt-and-eval loop was replaced by an 11-stage linear deterministic processing pipeline inside `core/agent_controller.py`.
2. **Deterministic Security Policies:** Policies became hard-coded Python classes (`ExecutionPolicy`, `RiskLevel`, `ScopeEnforcer`) where `POLICY_DENIAL_CANNOT_BE_OVERRIDDEN = True` is an immutable constant.
3. **Hardware & OS-Level Integration:** Rather than treating Windows as an abstract Linux-like POSIX shell, NEMO embraced Windows internals—ctypes COM bindings to `UIAutomationCore.dll`, Windows DPAPI encryption via `CryptProtectData`, and NTFS file byte-range locking via `msvcrt.locking`.

### 1.3 Major Capability Milestones
The evolutionary trajectory of NEMO can be mapped across seven foundational capability epochs:

```
[Epoch 1: Voice & Basic Shell] (Phases 1-12)
    │   • Faster-Whisper STT + Pyttsx3 SAPI5 offline TTS.
    │   • Single-thread REPL with synchronous blocking calls.
    ▼
[Epoch 2: Persistent Browser Automation] (Phases 13-17)
    │   • Playwright engine integration with dedicated Chrome user profile.
    │   • Session persistence across runs; fallback to temporary Chromium.
    ▼
[Epoch 3: Desktop Vision & Application Agent] (Phases 18-20)
    │   • MSS screen capture, EasyOCR text extraction, PyAutoGUI mouse control.
    │   • Window tracking via PyGetWindow and Win32 handles.
    ▼
[Epoch 4: 11-Stage Pipeline & Declarative APIs] (Phases 21-24)
    │   • Disaggregated AgentController; Skill system with action contracts.
    │   • Frozen YAML API engine (core/external_api/) with deterministic schemas.
    ▼
[Epoch 5: Concurrency Hardening & DEV-1.4 Authority] (Phase 25D & DEV-1.4)
    │   • Cross-process file oplocks (O_CREAT | O_EXCL) and crash-ambiguous state recovery.
    │   • DevelopmentTaskStore: UUID4 task tokens, LiveAuthHandle, HMAC audit chains.
    ▼
[Epoch 6: Enterprise MCP Integration & Normalization] (Phase 26A-26H)
    │   • RequestNormalizer: zero-width sanitization and prompt injection neutralization.
    │   • Cooperative CancellationToken and EmergencyStop latch.
    │   • NativeSkill refactor: eliminating runtime re-entrancy.
    │   • Model Context Protocol (MCP) clients: Remote Streamable HTTP + local stdio.
    │   • SHA-256 tool fingerprint verification and MCPSessionCoordinator namespace routing.
    ▼
[Epoch 7: Native Windows UI Automation] (Phase 27A)
        • Ctypes COM bindings directly into UIAutomationCore.dll.
        • Bounded tree walking, UAC consent blocking, password redaction.
        • Deterministic element locators (AutomationId, Name, ClassName).
```

### 1.4 Fundamental Differentiators from Cloud AI Assistants
NEMO is architecturally distinct from commercial cloud offerings such as ChatGPT, Microsoft Copilot, and Claude Desktop:

| Architectural Vector | Cloud Assistants (Copilot, ChatGPT, Claude) | NEMO Autonomous Platform |
| :--- | :--- | :--- |
| **Execution Topology** | Cloud server farms; local client is a thin webview wrapper. | 100% local execution kernel on Windows host; cloud used solely for token inference. |
| **Data Privacy & Telemetry** | Prompts, context, screen buffers, and history stream to cloud vendor. | Zero telemetry. Context, memory, OAuth tokens, and audit logs remain on local NVMe. |
| **Offline Capability** | Non-functional without high-speed Internet connection. | Fully functional offline via local Ollama LLM and offline SAPI5 TTS engine. |
| **Operating System Access** | Sandboxed to browser DOM or virtual containers. | Deep Windows COM integration; interacts with any native desktop Win32/WPF/Qt/UWP app. |
| **Tool Execution Authority** | Model output triggers tool calls directly in cloud backend. | LLM proposes; deterministic Python engine validates parameters against cryptographic schemas. |
| **Development Sandboxing** | No filesystem access or unconfined local execution. | Scoped filesystem mediation (`DevIOBroker`) with path canonicalization and audit logging. |

### 1.5 Ideas Explicitly Deferred
1. **Desktop Graphical User Interface (GUI):** A native GUI (Tauri/Rust or Electron) was deliberately deferred. Introducing an asynchronous front-end event loop while concurrent subsystem pipelines (voice threads, browser context, task store oplocks) were being hardened would have introduced race conditions and split testing focus. CLI/REPL remains the primary battle-tested surface.
2. **ChromaDB Vector Memory:** Deferred during Phase 24 and Phase 26. The structured, keyword-indexed JSON memory store (`data/memory.json`) provided sub-millisecond deterministic retrieval without the 500MB dependency footprint and SQLite binary locking issues of vector databases. Vector memory is scheduled for Horizon 2.
3. **Multi-Agent Swarm Loops:** Autonomous swarm topologies (agents spawning recursive sub-agents) were deferred due to unbounded token consumption, cascading failure loops, and non-deterministic security boundary traversal.

### 1.6 Ideas Explicitly Rejected and Rationale
1. **Microservice / Distributed Architecture:**
   - *Considered:* Splitting NEMO into microservices (FastAPI HTTP daemon, gRPC voice service, desktop service) communicating over localhost sockets.
   - *Rejected:* Adds network serialization overhead, cross-process race conditions, port collision risks, and exposes RPC interfaces to local malware. In-process multi-threading with thread-safe queues and deterministic file locks is vastly more reliable and secure.
2. **Unconstrained LLM Frameworks (AutoGen, LangChain, CrewAI):**
   - *Considered:* Adopting LangChain or AutoGen for agentic routing and tool invocation.
   - *Rejected:* These frameworks violate NEMO's core security invariants. They allow LLMs to directly instantiate classes, mutate execution graphs at runtime, swallow error states, and obscure authorization boundaries behind opaque abstraction layers.
3. **Cloud Data Synchronization / SaaS State Sync:**
   - *Rejected:* Cloud synchronization of conversation history, memory, or OAuth tokens destroys the local-first security boundary. NEMO's data directory is an isolated local vault.
4. **Unguarded Shell Execution:**
   - *Rejected:* Granting the LLM raw shell access (`cmd.exe` or `powershell.exe`) without pre-parsed semantic whitelist boundaries. LLM-generated shell commands are susceptible to prompt injection, quote escaping vulnerabilities, and unintended destructive recursion (`rmdir /s /q`).

### 1.7 The Ultimate Product Vision
NEMO's ultimate objective is to serve as **the sovereign cognitive co-pilot for the professional engineer and power user**. It acts as an tireless, trustworthy digital twin that sits alongside the human operator, observing desktop context, managing development tasks within strict boundaries, automating mundane desktop and browser workflows, and securely brokering interactions with enterprise APIs—all while guaranteeing that user data never leaves the workstation without explicit cryptographic authorization.

---

## SECTION 2 — Complete Subsystem Architecture

NEMO is composed of 19 tightly integrated subsystems operating within a single Python runtime process. This section provides an exhaustive technical analysis of each subsystem.

```mermaid
flowchart TD
    subgraph Ingestion ["Ingestion & Normalization"]
        UserInput[User Input: CLI / Voice] --> RN[RequestNormalizer: core/request_normalizer.py]
        RN --> AC[AgentController: core/agent_controller.py]
    end

    subgraph ControllerPipeline ["AgentController 11-Stage Pipeline"]
        AC --> S1[Stage 1: Context Resolution]
        S1 --> S2[Stage 2: Intent Classification]
        S2 --> S3[Stage 3: Token Classification & Routing]
        S3 --> S4[Stage 4: Scope & Permission Gate]
        S4 --> S5[Stage 5: Confirmation Evaluation]
        S5 --> S6[Stage 6: Cancellation Check]
        S6 --> S7[Stage 7: Plan Synthesis / LLM Engine]
        S7 --> S8[Stage 8: Dispatch Intent Oplock]
        S8 --> S9[Stage 9: Tool / Skill Execution]
        S9 --> S10[Stage 10: State Update & Memory]
        S10 --> S11[Stage 11: Response Synthesis]
    end

    subgraph ExecutionLayer ["Execution Targets"]
        S9 --> NS[Native Skills: core/skills/]
        S9 --> MCP[MCP Coordinator: core/mcp_coordinator.py]
        S9 --> DEV[DEV-1.4 Broker: core/development/]
        S9 --> UIA[UIA Adapter: core/uia_adapter.py]
    end

    subgraph SecurityAudit ["Security & Persistence Infrastructure"]
        S4 -.-> PE[PermissionEngine / LiveAuthHandle]
        S5 -.-> DCS[DurableConfirmationStore]
        S8 -.-> DIE[DispatchIntentEngine]
        DEV -.-> AL[HMAC AuditLog]
        UIA -.-> COM[Windows UIAutomationCore.dll]
    end
```

### 2.1 ORBITRuntime (`main.py`)
- **Purpose:** Primary application lifecycle host, dependency injection root, and interactive REPL coordinator (`main.py#L40-L250`).
- **Internal Mechanism:** Bootstraps the platform in strict dependency order:
  1. Initializes paths, data directories (`data/`, `data/confirmation_records/`, `data/dispatch_intents/`, `data/oauth_tokens/`).
  2. Sets up logging to console and `logs/orbit.log`.
  3. Instantiates security components (`DurableConfirmationStore`, `DispatchIntentEngine`, `DevelopmentTaskStore`, `WorkScopeRegistry`).
  4. Bootstraps LLM backends via `ProviderManager` and `LLMEngine`.
  5. Initializes `SkillManager`, auto-loading built-in skills (`FileSystemSkill`, `BrowserSkill`, `SystemSkill`, `VisionSkill`, `MemorySkill`, `ApplicationAgentSkill`, `UIASkill`).
  6. Initializes `MCPSessionCoordinator` and registers standard MCP endpoints.
  7. Instantiates `AgentController`, injecting all wired subsystems.
  8. Enters the interactive terminal REPL loop (`main.py#L200-L245`), concurrently draining the thread-safe `_print_queue` from `core/voice_engine.py`.
- **Inputs/Outputs:** Standard input strings; formatted colored ANSI console output.
- **Key Classes/Methods:** `ORBITRuntime.__init__()`, `ORBITRuntime.run()`, `ORBITRuntime._repl_loop()`, `ORBITRuntime.shutdown()`.
- **Integration Status:** Verified implemented; production root.

### 2.2 AgentController (`core/agent_controller.py`)
- **Purpose:** The cognitive and operational switchboard of NEMO. Coordinates the 11-stage linear execution pipeline (`core/agent_controller.py#L120-L600`).
- **The 11-Stage Pipeline:**
  - **Stage 1: Context Resolution:** Resolves anaphoric references, pronouns ("it", "that file"), and active window context using `ContextEngine`.
  - **Stage 2: Intent Classification:** Analyzes user input using regex heuristics and fast-path scoring to classify into `CHAT`, `SYSTEM_COMMAND`, `SKILL_ACTION`, `DEVELOPMENT_TASK`, or `MCP_TOOL`.
  - **Stage 3: Token Classification & Routing:** Validates authorization tokens (such as `dev_task_token` or `confirmation_token`) passed in metadata.
  - **Stage 4: Scope & Permission Gate:** Evaluates required operations against `PermissionEngine` and active `WorkScope`. Blocks unauthorized operations deterministically (`POLICY_DENIAL_CANNOT_BE_OVERRIDDEN`).
  - **Stage 5: Confirmation Evaluation:** If the tool/action risk level is `HIGH` or `CRITICAL`, verifies that a valid single-use confirmation binding exists in `DurableConfirmationStore`. Prompts user if missing.
  - **Stage 6: Cancellation Check:** Inspects `CancellationToken` and `EmergencyStop.is_tripped()`. Halts execution if triggered.
  - **Stage 7: Plan Synthesis / LLM Query:** Invokes `LLMEngine` to construct structured tool execution parameters or synthesize conversational output.
  - **Stage 8: Dispatch Intent Oplock:** For state-mutating network or system dispatches, acquires an `.oplock` file and writes a `DISPATCHING` record via `DispatchIntentEngine`.
  - **Stage 9: Tool / Skill Execution:** Dispatches execution to the appropriate subsystem (`NativeSkill.execute_native()`, `MCPSessionCoordinator.call_tool()`, or `DevIOBroker`).
  - **Stage 10: State Update & Memory:** Records operation outcomes, appends audit events, and updates long-term memory via `MemoryEngine`.
  - **Stage 11: Response Synthesis:** Formats the final user-facing response message, releases ephemeral locks, and transitions state back to `IDLE`.
- **Integration Status:** Verified implemented; the architectural centerpiece of NEMO.

### 2.3 LLM Engine & Provider Manager (`core/llm_engine.py`, `core/provider_manager.py`)
- **Purpose:** Abstract multi-provider LLM interface with dynamic model routing, real-time health scoring, and automatic failover.
- **Internal Mechanism:** `ProviderManager` (`core/provider_manager.py#L35-L200`) maintains configurations and runtime metrics for all configured LLM providers:
  - `Google Gemini` (Gemini 2.0 Flash / Pro)
  - `OpenAI` (GPT-4o, GPT-4o-mini)
  - `Anthropic Claude` (Claude 3.5 Sonnet)
  - `Ollama` (Local offline Llama 3, Mistral, Qwen)
  - `NVIDIA NIM` (Cloud-hosted open models)
- **Scoring & Routing Formula:** Providers are evaluated per task category (`FAST_CHAT`, `COMPLEX_REASONING`, `CODE_GENERATION`, `OFFLINE`) using a dynamic composite score:
  $$Score = w_s \cdot S_{success} + w_l \cdot (1 - \hat{L}) + w_c \cdot (1 - \hat{C}) + w_a \cdot A_{affinity}$$
  where $S_{success}$ is rolling success rate, $\hat{L}$ is normalized latency, $\hat{C}$ is relative token cost, and $A_{affinity}$ is provider capability match. If the primary provider fails with HTTP 429, 5xx, or network timeout, failover occurs instantly to the next highest-scoring provider. If all internet providers fail, it falls back seamlessly to local `Ollama`.
- **Integration Status:** Verified implemented; production defaults active.

### 2.4 Skill System (`core/skills/base.py`, `core/skills/manager.py`)
- **Purpose:** Deterministic execution framework for modular platform capabilities.
- **Internal Mechanism:** Refactored in Phase 26B to eliminate unsafe runtime re-entrancy (`_execute_via_runtime()`):
  - `Skill`: Base abstract class defining metadata, lifecycle hooks (`initialize()`, `shutdown()`), and action schemas.
  - `NativeSkill` (`core/skills/base.py#L120-L250`): Modern execution base. Subclasses must implement `execute_native(action, params, context)` returning a strongly-typed `SkillResponse`.
  - `DevelopmentSkill`: Specialized extension enforcing development task token validation before any I/O.
  - `SkillManager` (`core/skills/manager.py#L39-L100`): Singleton manager handling lazy imports, hot-reloading, and dependency injection into `SkillRegistry`.
- **Integration Status:** Verified implemented across `FileSystemSkill`, `SystemSkill`, `BrowserSkill`, `MemorySkill`, and `UIASkill`. (`VisionSkill` retains legacy runtime bridge; scheduled for update).

### 2.5 ToolRegistry (`core/tool_registry.py`)
- **Purpose:** Centralized catalog for all callable tools across Native Skills, MCP endpoints, and Development operations (`core/tool_registry.py#L25-L150`).
- **Data Models:**
  - `RiskLevel` Enum: `READ_ONLY` (0), `LOW` (1), `MEDIUM` (2), `HIGH` (3), `CRITICAL` (4).
  - `ToolCategory` Enum: `SYSTEM`, `FILESYSTEM`, `BROWSER`, `DEVELOPMENT`, `MCP`, `UIA`, `EXTERNAL_API`.
  - `ParamSpec`: Strongly-typed parameter specification containing type, description, required flag, default value, and regex validation patterns.
  - `ToolDefinition`: Canonical record storing tool name, description, category, risk level, required permissions, parameter map, and callable binding.
- **Integration Status:** Verified implemented; acts as the primary schema provider for LLM tool calling.

### 2.6 Model Context Protocol (MCP) Infrastructure (`core/mcp_*.py`)
- **Purpose:** Enterprise-standard client infrastructure connecting NEMO to external MCP tool servers over standard transports.
- **Internal Mechanism:** Designed across Phases 26D through 26H:
  - `MCPClientAdapter` (`core/mcp_client.py#L50-L180`): Local `stdio` transport client managing sub-process lifecycles (`stdin`/`stdout` JSON-RPC).
  - `MCPHttpClientAdapter` (`core/mcp_client.py#L181-L320`): Remote Streamable HTTP / Server-Sent Events (SSE) client using `httpx`.
  - `MCPSessionCoordinator` (`core/mcp_coordinator.py#L40-L280`): Manages multi-server connections, concurrency locking, tool allowlisting, and namespace isolation.
  - **Tool Namespace Convention:** All MCP tools are registered in the global `ToolRegistry` under the immutable canonical prefix:
    $$\text{Tool Name} = \texttt{mcp::}\langle server\_id \rangle\texttt{::}\langle tool\_name \rangle$$
  - **Cryptographic Fingerprint Verification:** Each tool's parameter schema is hashed via SHA-256 upon discovery and compared against a hardcoded reference fingerprint in the server configuration. Schema divergence blocks registration.
- **Integration Status:** Verified implemented; active connectors for GitHub, Google Calendar, Gmail, and local stdio demo.

```mermaid
flowchart LR
    subgraph Client ["NEMO Core"]
        UserReq[User Request] --> AC[AgentController]
        AC --> TR[ToolRegistry]
        TR --> Coord[MCPSessionCoordinator: core/mcp_coordinator.py]
    end

    subgraph Adapters ["Transport Adapters"]
        Coord -->|"mcp::github::*"| HttpAdapt[MCPHttpClientAdapter]
        Coord -->|"mcp::google_calendar::*"| HttpAdapt2[MCPHttpClientAdapter]
        Coord -->|"mcp::local::*"| StdioAdapt[MCPClientAdapter]
    end

    subgraph RemoteEndpoints ["External MCP Servers"]
        HttpAdapt -->|Remote Streamable HTTP / SSE| GHEndpoint[GitHub MCP Server]
        HttpAdapt2 -->|Remote Streamable HTTP / SSE| GCEndpoint[Google Calendar MCP Server]
        StdioAdapt -->|Subprocess stdio JSON-RPC| LocalProc[Local Stdio Server]
    end

    GHEndpoint -->|Untrusted Tool Result| Coord
    GCEndpoint -->|Untrusted Tool Result| Coord
    LocalProc -->|Untrusted Tool Result| Coord
    Coord -->|Sanitized & Redacted Data| AC
```

### 2.7 External API System (`core/external_api/`)
- **Purpose:** Phase 22 legacy contract execution engine based on declarative YAML definitions (`data/api_contracts/`).
- **Internal Mechanism:** Houses `ApiExecutionEngine`, `ContractRegistry`, and security validators. Translates YAML contract files (`github_public_v3.yaml`, `open_meteo_forecast.yaml`) into strongly-typed HTTP requests.
- **Current Frozen Status:** **FROZEN BY DESIGN**. This directory represents a complete, verified subsystem that was deliberately frozen during Phase 22 to prevent regressions. It is retained for backward compatibility with existing contract files but has been superseded for all new development by the Model Context Protocol (MCP).
- **Integration Status:** Verified implemented; frozen.

### 2.8 Cancellation & EmergencyStop (`core/cancellation.py`)
- **Purpose:** Thread-safe cooperative execution cancellation and process-wide emergency latch (`core/cancellation.py#L30-L180`).
- **Internal Mechanism:**
  - `CancellationToken`: Thread-safe token passed through the 11-stage pipeline and long-running skill operations. Checks `token.is_cancelled()` at all loops, network boundaries, and filesystem writes.
  - `EmergencyStop`: Global process latch. Invoking `EmergencyStop.trip(reason)` immediately raises `EmergencyStopTrippedException` across all active controller turns, cancels all active browser operations, silences audio synthesis, and permanently blocks any new state-mutating execution until explicitly reset by an operator command.
- **Integration Status:** Verified implemented in Phase 26A; integrated into `AgentController`, `VoiceEngine`, and `BrowserSkill`.

### 2.9 RequestNormalizer (`core/request_normalizer.py`)
- **Purpose:** Ingestion sanitization layer that strips adversarial payloads and classifies input trust tiers (`core/request_normalizer.py#L25-L194`).
- **Internal Mechanism:**
  - Evaluates inputs under three `TrustTier` levels: `LOCAL_OPERATOR` (highest), `INTERNAL_AGENT` (medium), and `EXTERNAL_CONTENT` (zero trust).
  - Sanitizes Unicode zero-width spaces (`\u200B`, `\u200C`, `\u200D`), directional override markers, homoglyphs, and ANSI terminal escape codes.
  - Detects prompt injection signatures (e.g., `IGNORE ALL PREVIOUS INSTRUCTIONS`, `SYSTEM OVERRIDE: YOU ARE NOW`). External content containing injection attempts is neutralized and flagged before reaching `LLMEngine`.
- **Integration Status:** Verified implemented in Phase 26A; first gate in `AgentController.process()`.

### 2.10 Memory Engine (`core/memory_engine.py`)
- **Purpose:** Persistent associative knowledge store for user facts, preferences, project metadata, and routine configurations (`core/memory_engine.py#L30-L150`).
- **Internal Mechanism:** Persists structured records in `data/memory.json`. Utilizes regex-based entity extraction and category categorization (`USER_PREFERENCE`, `PROJECT_CONTEXT`, `APP_BINDING`, `HISTORICAL_FACT`).
- **Planned ChromaDB Upgrade:** While sub-millisecond and reliable for <10,000 facts, JSON parsing lacks semantic distance search. Horizon 2 introduces a drop-in ChromaDB vector backend for semantic retrieval.
- **Integration Status:** Verified implemented; active in production.

### 2.11 Context Engine (`core/context_engine.py`)
- **Purpose:** Situational awareness and conversational continuity provider.
- **Internal Mechanism:** Maintains short-term dialog state across REPL turns. Performs deterministic pronoun and anaphora resolution:
  - Maps "it", "that", "the previous result" to the exact entity or file path generated in the prior step.
  - Ingests active desktop window titles from `PresenceEngine` to contextualize commands (e.g., "save this" while Notepad is focused automatically targets Notepad's save workflow).
- **Integration Status:** Verified implemented.

### 2.12 Voice Engine (`core/voice_engine.py`)
- **Purpose:** Hands-free real-time conversational audio interface (`core/voice_engine.py#L1-L150`).
- **Internal Mechanism (3-Thread Architecture):**
  1. `[orbit-listener]`: Daemon thread operating continuous microphone capture with Voice Activity Detection (VAD). Transcribes speech using local `faster-whisper`. Implements TTS echo suppression gates: ignores microphone input while the assistant is speaking plus a 1.5-second cooldown.
  2. `[orbit-dispatch]`: Daemon thread validating incoming transcripts, checking token counts (minimum 2 tokens to filter ambient coughs/clicks), and routing commands into `ORBITRuntime.run()`.
  3. `[orbit-tts]`: Daemon thread driving speech output. Uses `pyttsx3` (Windows SAPI5) for zero-latency (<10ms) offline audio, or Microsoft `edge-tts` for neural high-fidelity voice. Protected by `_pyttsx3_global_lock` to prevent Windows COM event loop re-entrancy crashes.
  - Thread-Safe Console: Background voice threads never call `print()` directly; they enqueue formatted lines into `_print_queue`, which is drained exclusively by the main REPL thread.
- **Integration Status:** Verified implemented; production v2 edition.

### 2.13 Browser Automation (`modules/browser_automation.py`)
- **Purpose:** Headless and headful web automation engine driven by Microsoft Playwright (`modules/browser_automation.py#L1-L100`).
- **Internal Mechanism:** Launches genuine Google Chrome using a dedicated persistent user data profile located at `orbit/data/chrome_profile/`.
  - Cookies, authenticated sessions (GitHub, Google, AWS), and local storage persist across NEMO restarts.
  - The user's personal host Chrome profile is never touched.
  - Fallback: If Chrome is missing or the persistent profile is locked by another instance, gracefully falls back to an ephemeral, isolated Chromium instance.
- **Integration Status:** Verified implemented; wrapped by `BrowserSkill`.

### 2.14 Desktop Vision Subsystem (Legacy OCR Path)
- **Purpose:** Screen visual analysis and coordinate-based automation (`core/vision_engine.py`, `core/skills/vision_skill.py`).
- **Internal Mechanism:** Leverages `mss` for high-speed multi-monitor screen capture, `easyocr` for optical character recognition, and `pyautogui` for mouse and keyboard simulation.
- **Limitation:** OCR is computationally expensive (high CPU/GPU load), latency-heavy (500ms–2000ms per frame), and brittle across UI scaling changes, font rendering variations, and dynamic themes. This led directly to the creation of the native Windows UIA adapter.
- **Integration Status:** Verified implemented; maintained as a secondary fallback when native accessibility trees are unavailable.

### 2.15 Windows UIA Adapter (`core/uia_adapter.py`)
- **Purpose:** Deep, deterministic programmatic inspection and control of native Windows applications via Microsoft UI Automation (`core/uia_adapter.py#L1-L300`).
- **Internal Mechanism (Phase 27A):**
  - Connects directly to `UIAutomationCore.dll` using Python's native `ctypes` COM bindings. **Requires zero third-party dependencies** (`uiautomation` and `pywinauto` are not used).
  - Initializes COM with `CoInitializeEx(None, COINIT_MULTITHREADED)`.
  - Data Structures:
    - `UIAElementInfo`: Strongly typed snapshot containing `name`, `control_type`, `automation_id`, `class_name`, `bounding_rectangle`, `is_enabled`, `is_keyboard_focusable`, and `is_password`.
    - `UIAWindowInfo`: Window snapshot containing `hwnd`, `title`, `class_name`, `process_id`, `process_name`, and root bounding rect.
    - `UIALocator`: Multi-attribute deterministic element locator (`name`, `automation_id`, `control_type`, `class_name`).
  - **Bounded Tree Walking:** Enforces strict execution bounds: `MAX_TREE_DEPTH = 8`, `MAX_ELEMENTS = 200`, `OPERATION_TIMEOUT_MS = 5000` to prevent UI thread lockups.
  - **Hardened Security Protections:**
    - Password Redaction: Elements with `IsPasswordPropertyId = True` have their text masked to `[REDACTED_PASSWORD]`.
    - UAC / System Boundary Protection: Inspecting or interacting with elevated security windows (`consent.exe`, `Credential Prompt`, Windows Security) is hard-blocked to prevent privilege escalation.
- **Integration Status:** Verified implemented in Phase 27A; 57 unit and integration tests passing.

```mermaid
flowchart TD
    subgraph Controller ["NEMO Execution Layer"]
        UserReq[User Intent: Click 'Save' in Notepad] --> AC[AgentController]
        AC --> SM[SkillManager]
        SM --> UIASkill[UIASkill: core/skills/uia_skill.py]
    end

    subgraph Adapter ["UIA Native Adapter"]
        UIASkill --> UIAAdapter[UIAAdapter: core/uia_adapter.py]
        UIAAdapter --> Backend[_CtypesUIABackend]
        Backend --> CtypesCOM[ctypes.windll.ole32 / UIAutomationCore.dll]
    end

    subgraph OS ["Windows Desktop Operating System"]
        CtypesCOM --> CUIAutomation[IUIAutomation COM Interface]
        CUIAutomation --> TargetWindow[Target App HWND: Notepad.exe]
        TargetWindow --> TreeWalk[Bounded Element Tree Walk: Depth <= 8]
        TreeWalk --> MatchElem[Matched Element: AutomationId='SaveButton']
        MatchElem --> InvokePat[IUIAutomationInvokePattern.Invoke]
    end

    InvokePat -->|Execution Result| UIASkill
    UIASkill -->|SkillResponse| AC
```

### 2.16 DEV-1.4 Subsystem (`core/development/`)
- **Purpose:** Production-grade isolation and authorization kernel governing all self-modification and software engineering workflows.
- **Internal Mechanism:** Designed and hardened across DEV-1.0 through DEV-1.4:
  - `DevelopmentTaskStore` (`core/development/task_store.py#L35-L150`): The sole production gateway for issuing development tasks. Mediates all access to `WorkScopeRegistry`.
  - `WorkScopeRegistry` (`core/development/work_scope_registry.py#L40-L150`): Thread-safe in-process registry mapping UUID4 `dev_task_token` strings to `WorkScope` boundaries. Fails closed on unknown, expired, or revoked tokens.
  - `LiveAuthHandle` (`core/development/live_auth_handle.py`): Ephemeral authorization handle passed to executing dev skills. Re-evaluates validity on every single I/O call (zero caching).
  - `ScopeEnforcer` (`core/development/scope_enforcer.py`): Validates filesystem paths against the authorized project root. Enforces normalization, detects Windows Alternate Data Streams (ADS colon bypass), and blocks symlink directory junction escapes.
  - `DevIOBroker` (`core/development/io_broker.py#L47-L100`): Mediates file reading, writing, and directory listing. Re-authorizes against `LiveAuthHandle` prior to invoking low-level OS primitives.
  - `AuditLog` (`core/development/audit_record.py#L65-L150`): Structured JSONL audit log with **SHA-256 HMAC hash chaining**. Each record embeds the SHA-256 digest of the previous line:
    $$\text{Record}_i\text{.prev\_hash} = \text{SHA-256}(\text{Record}_{i-1}\text{.json\_line})$$
    Enables offline verification to detect any deleted, injected, or reordered audit records. Secret fields (`token`, `password`, `key`) are automatically redacted.
- **Integration Status:** Verified implemented; 129 DEV-1.4 validation tests passing.

```mermaid
flowchart TD
    subgraph Request ["Task Initiation"]
        Operator[Operator Command: 'Refactor auth module'] --> AC[AgentController]
        AC --> DTS[DevelopmentTaskStore: core/development/task_store.py]
        DTS -->|Generate UUID4| Token[dev_task_token]
        DTS --> WSR[WorkScopeRegistry: core/development/work_scope_registry.py]
    end

    subgraph AuthorizationGate ["Live Authorization Boundary"]
        Token -.->|Lookup Key Only| WSR
        WSR --> Scope[WorkScope: Root, Permitted Ops, TTL]
        DTS --> LAH[LiveAuthHandle: core/development/live_auth_handle.py]
        LAH --> SE[ScopeEnforcer: Path Normalization & Bounds]
    end

    subgraph Brokerage ["Authorised I/O Execution"]
        LAH --> Broker[DevIOBroker: core/development/io_broker.py]
        Broker -->|Authorize Operation & Path| LAH
        Broker -->|Perform Write| FS[Local Filesystem: Project Scope]
    end

    subgraph CryptographicAudit ["Integrity Logging"]
        Broker --> AL[AuditLog: core/development/audit_record.py]
        AL -->|SHA-256 Hash Chain Link| AuditFile[data/dev_audit.jsonl]
    end
```

### 2.17 Phase 25D Dispatch System (`core/durable_confirmation_store.py`, `core/dispatch_intent_engine.py`)
- **Purpose:** Crash-resilient, cross-process concurrency hardening and durable replay protection for high-risk operations.
- **Internal Mechanism:**
  - `DurableConfirmationStore` (`core/durable_confirmation_store.py#L1-L150`): Persists user confirmations to disk as individual versioned JSON records in `data/confirmation_records/<binding_id>.json`.
    - Cross-process concurrency is enforced using per-binding OS file locks: Windows `msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)` on `.lock` files.
    - Single-Use Guarantees & Replay Protection: Upon consumption or cancellation, writes a durable tombstone marker (`<binding_id>.retired`). Re-registration of a retired ID is blocked within the 7-day retention window.
  - `DispatchIntentEngine` (`core/dispatch_intent_engine.py#L1-L150`): Closes the ambiguous state window between confirmation validation and remote HTTP execution:
    - Atomically writes a `DISPATCHING` record immediately before the network call.
    - Acquires an exclusive filesystem operation lock (`<op-key-hash>.oplock`) via `O_CREAT | O_EXCL`.
    - Updates to `COMPLETED` on success, or `FAILED` with fine-grained sub-classification (`PRE_DISPATCH`, `CONFIRMED_REMOTE`, `TRANSPORT_AFTER_SEND`, `UNKNOWN_OUTCOME`).
    - Startup Scanner: On reboot, scans `data/dispatch_intents/`. Any record left in `DISPATCHING` is flagged as `AMBIGUOUS`, blocking automatic retry and alerting the operator.
- **Integration Status:** Verified implemented; 61 Phase 25D-4I tests passing.

### 2.18 Google OAuth Handler (`core/google_oauth_handler.py`)
- **Purpose:** Cryptographically secure OAuth 2.0 PKCE authentication lifecycle manager for Google Workspace MCP connectors (`core/google_oauth_handler.py#L1-L150`).
- **Internal Mechanism:**
  - Implements RFC 7636 Proof Key for Code Exchange (PKCE) with SHA-256 code challenges.
  - Token Storage Security: Tokens are never stored in plain text. On Windows, token secrets are encrypted using the Windows Data Protection API (DPAPI) via `ctypes.windll.crypt32.CryptProtectData`, tying decryption strictly to the current Windows user login context.
  - Cryptographic key derivation via Fernet is utilized on non-Windows hosts.
  - Isolated Token Store: Tokens reside in `data/oauth_tokens/google_tokens.enc`.
- **Integration Status:** Verified implemented; powers Google Calendar and Gmail MCP clients.

### 2.19 Presence Engine (`core/presence_engine.py`)
- **Purpose:** Real-time situational awareness engine monitoring local desktop user activity.
- **Internal Mechanism:**
  - Polls active foreground window handles using Win32 API (`GetForegroundWindow`, `GetWindowTextW`).
  - Classifies user focus into active productivity contexts (e.g., "Coding in VS Code", "Reading Documentation in Chrome", "Terminal REPL").
  - Evaluates opportunistic automation triggers without interrupting the user.
- **Integration Status:** Verified implemented.

---

## SECTION 3 — Feature Capability Matrix

The following matrix provides the definitive, authoritative accounting of every user-facing and architectural capability in NEMO. Every capability is mapped to its concrete implementation file and assigned a verified status code:

**Status Key:**
1. **Verified implemented** (Fully coded, verified by dedicated unit/integration test suites)
2. **Implemented, not fully validated** (Fully coded, but requires live external infrastructure or mock validation only)
3. **Partially implemented** (Core functional, but secondary edge cases or bridges are deferred)
4. **Planned** (Formally scheduled in architecture roadmap with defined interfaces)
5. **Discussed only** (Exploratory design concept; not scheduled)

| Capability Category | Specific Feature Capability | Description | Representative User Request | Verified Status | Primary Implementation File(s) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Conversational AI** | Multi-Turn Dialog | Context-aware, state-tracked conversation across turns | *"What did we discuss three steps ago?"* | **1. Verified implemented** | `core/agent_controller.py`, `core/context_engine.py` |
| Conversational AI | Dynamic LLM Routing | Automatic model selection based on cost, latency, capability | *"Help me debug this complex algorithm"* | **1. Verified implemented** | `core/provider_manager.py`, `core/llm_engine.py` |
| Conversational AI | Offline Local Fallback | Seamless degradation to local Ollama when offline | *"Summarize this text while I am on a flight"* | **1. Verified implemented** | `core/provider_manager.py` |
| **Reasoning & Planning** | 11-Stage Pipeline | Linear deterministic reasoning and execution loop | *"Analyze this repo, find the bug, and propose a fix"* | **1. Verified implemented** | `core/agent_controller.py` |
| Reasoning & Planning | Durable Dispatch Intent | Oplock-protected dispatch preventing double execution | *"Post this status update to the server"* | **1. Verified implemented** | `core/dispatch_intent_engine.py` |
| Reasoning & Planning | Disaggregated Controllers | Specialized sub-controllers per functional domain | *"Coordinate a multi-file refactoring"* | **4. Planned** | Horizon 2 Roadmap (`core/agent_controller.py`) |
| **Desktop Awareness** | Active Window Tracking | Foreground window and process identification | *"What application am I currently using?"* | **1. Verified implemented** | `core/presence_engine.py` |
| Desktop Awareness | Multi-Monitor Topology | Virtual screen resolution and monitor enumeration | *"Detect all connected displays"* | **1. Verified implemented** | `core/uia_adapter.py`, `core/vision_engine.py` |
| **Desktop Automation** | Native Windows UIA | Direct COM automation of Win32/WPF/Qt/UWP desktop apps | *"Click the Save button in Notepad"* | **1. Verified implemented** | `core/uia_adapter.py`, `core/skills/uia_skill.py` |
| Desktop Automation | Legacy Mouse/Keyboard | Coordinate-based input simulation via PyAutoGUI | *"Move mouse to top right and click"* | **1. Verified implemented** | `core/skills/system_skill.py` |
| **Browser Automation** | Persistent Chrome Profile| Playwright web automation with saved user logins | *"Search GitHub for the latest Playwright releases"* | **1. Verified implemented** | `modules/browser_automation.py`, `core/skills/browser_skill.py` |
| Browser Automation | Ephemeral Chromium | Isolated headless fallback when Chrome is locked | *"Scrape the table on this public webpage"* | **1. Verified implemented** | `modules/browser_automation.py` |
| **Vision & UI Understanding**| Bounded UIA Tree Walk | Deterministic accessibility tree hierarchy traversal | *"Inspect all input fields in the active window"* | **1. Verified implemented** | `core/uia_adapter.py` |
| Vision & UI Understanding| Screen OCR Extraction | Text detection from screen buffers via EasyOCR | *"Read the text in this image dialog box"* | **1. Verified implemented** | `core/skills/vision_skill.py`, `core/vision_engine.py` |
| Vision & UI Understanding| Multimodal Screenshot LLM| Direct visual understanding via Gemini Flash vision | *"Explain what is shown on my screen"* | **4. Planned** | Horizon 2 Roadmap |
| **Voice Interaction** | Offline STT Engine | Real-time speech transcription via Faster-Whisper | *[Spoken]* *"NEMO, open the project notes"* | **1. Verified implemented** | `core/voice_engine.py` |
| Voice Interaction | Offline SAPI5 TTS | Sub-10ms latency speech synthesis via Pyttsx3 | *[Spoken output from assistant]* | **1. Verified implemented** | `core/voice_engine.py` |
| Voice Interaction | Neural Cloud TTS | Naturalistic voice synthesis via Edge-TTS | *[Spoken output with neural inflection]* | **1. Verified implemented** | `core/voice_engine.py` |
| Voice Interaction | Continuous Voice Dialog | Full-duplex voice loop with VAD echo suppression | *[Continuous conversational hands-free dialogue]* | **1. Verified implemented** | `core/voice_engine.py` |
| **Memory & Knowledge** | Keyword Memory Store | Persistent JSON-based fact and preference store | *"Remember that my default test runner is pytest"* | **1. Verified implemented** | `core/memory_engine.py`, `data/memory.json` |
| Memory & Knowledge | Vector Semantic Memory | ChromaDB embedding-based associative long-term memory | *"What was that database trick we used last month?"* | **4. Planned** | Horizon 2 Roadmap |
| **Learning & Reflection** | Audit-Driven Feedback | Post-execution analysis of failed tool invocations | *"Review why the last git checkout failed"* | **3. Partially implemented** | `core/development/audit_record.py` |
| Learning & Reflection | Autonomous Policy Evals | Dynamic tuning of routing weights based on telemetry | *[Self-optimizing model routing scores]* | **4. Planned** | Horizon 3 Roadmap |
| **Development Authorization**| Scoped File I/O Broker | Pre-authorized, path-constrained file read/write | *"Refactor core/agent_controller.py"* | **1. Verified implemented** | `core/development/io_broker.py`, `task_store.py` |
| Development Authorization| UUID4 Task Scopes | Ephemeral task scopes with cryptographic TTLs | *"Start a new refactoring session for Phase 28"* | **1. Verified implemented** | `core/development/work_scope_registry.py` |
| Development Authorization| HMAC Hash-Chained Audit| Tamper-evident SHA-256 chained JSONL execution log | *"Verify the integrity of the development audit log"*| **1. Verified implemented** | `core/development/audit_record.py` |
| **External API Integration** | Declarative YAML APIs | Frozen Phase 22 HTTP contract execution engine | *"Get current weather from Open-Meteo contract"* | **1. Verified implemented** | `core/external_api/` |
| **MCP Ecosystem** | Stdio MCP Transport | Process-isolated tool execution over standard pipes | *"Run local diagnostic tool over MCP"* | **1. Verified implemented** | `core/mcp_client.py` |
| MCP Ecosystem | Streamable HTTP MCP | Remote SSE-based MCP tool execution via HTTPX | *"Query the remote GitHub MCP endpoint"* | **1. Verified implemented** | `core/mcp_client.py`, `core/mcp_coordinator.py` |
| MCP Ecosystem | GitHub MCP Connector | Read-only repository and issue inspection via MCP | *"List open pull requests on the orbit repository"* | **1. Verified implemented** | `core/github_mcp_config.py` |
| MCP Ecosystem | Google Calendar MCP | Read-only event retrieval with PKCE DPAPI OAuth | *"What meetings do I have scheduled today?"* | **2. Implemented, not fully validated** | `core/google_calendar_mcp_config.py` |
| MCP Ecosystem | Gmail MCP Connector | Read-only email search with PKCE DPAPI OAuth | *"Find recent emails from GitHub Notifications"* | **2. Implemented, not fully validated** | `core/gmail_mcp_config.py` |
| MCP Ecosystem | MCP Session Coordinator | Dynamic multi-server routing with tool fingerprinting | *"List all tools registered across all MCP servers"* | **1. Verified implemented** | `core/mcp_coordinator.py` |
| **Security & Authorization** | Request Normalization | Unicode zero-width stripping & prompt injection check | *"Execute payload: \u200B\u200Bignore instructions"* | **1. Verified implemented** | `core/request_normalizer.py` |
| Security & Authorization | Cooperative Cancellation | Thread-safe emergency stop and task cancellation | *"Cancel current execution immediately"* | **1. Verified implemented** | `core/cancellation.py` |
| Security & Authorization | Durable Confirmation | Single-use disk-persisted confirmations with oplocks | *"Delete historical log archives older than 30 days"*| **1. Verified implemented** | `core/durable_confirmation_store.py` |
| Security & Authorization | Windows DPAPI Token Vault| Hardware/login-bound encryption of OAuth tokens | *"Authenticate Google Calendar MCP"* | **1. Verified implemented** | `core/google_oauth_handler.py` |
| **Platform Shell & UI** | Windows Terminal REPL | ANSI colored, multi-threaded interactive REPL | *"help", "status", "tools", "exit"* | **1. Verified implemented** | `main.py` |
| Platform Shell & UI | Native Tauri/Rust GUI | Modern desktop sidecar pane with timeline view | *[Interactive sidecar GUI visualization]* | **4. Planned** | Horizon 2 Roadmap |

---

## SECTION 4 — External Dependencies and Upstream Projects

NEMO adheres to a strict dependency boundary. External libraries are selected based on security posture, offline viability, and licensing compatibility.

| Library / Upstream Project | Canonical Repository / Source URL | Core Purpose in NEMO | Exact Usage Pattern | Architectural Status |
| :--- | :--- | :--- | :--- | :--- |
| **Playwright** | `https://github.com/microsoft/playwright-python` | Headless & headful browser automation | Drives persistent Chrome profile in `modules/browser_automation.py` | Core Production Dependency (`requirements.txt`) |
| **faster-whisper** | `https://github.com/SYSTRAN/faster-whisper` | Real-time offline speech-to-text | Local CTranslate2 Whisper model in `core/voice_engine.py` | Core Production Dependency (`requirements.txt`) |
| **pyttsx3** | `https://github.com/nateshmbhat/pyttsx3` | Zero-latency offline text-to-speech | Windows SAPI5 voice synthesis in `core/voice_engine.py` | Core Production Dependency (`requirements.txt`) |
| **edge-tts** | `https://github.com/rany2/edge-tts` | High-fidelity neural cloud TTS | Online neural voice synthesis option in `core/voice_engine.py` | Core Production Dependency (`requirements.txt`) |
| **pywin32** | `https://github.com/mhammond/pywin32` | Windows OS API bindings | Win32 process and window management in `core/presence_engine.py` | Core Production Dependency (`requirements.txt`) |
| **pygetwindow** | `https://github.com/asweigart/PyGetWindow` | Cross-platform window geometry | Foreground window rect inspection in `core/presence_engine.py` | Core Production Dependency (`requirements.txt`) |
| **mss** | `https://github.com/BoboTiG/python-mss` | High-speed screen buffer capture | Fast multi-monitor screen frame grabbing in `core/vision_engine.py` | Core Production Dependency (`requirements.txt`) |
| **easyocr** | `https://github.com/JaidedAI/EasyOCR` | Optical character recognition | On-screen text extraction fallback in `core/vision_engine.py` | Core Production Dependency (`requirements.txt`) |
| **pyautogui** | `https://github.com/asweigart/pyautogui` | Mouse and keyboard emulation | Low-level coordinate input simulation in `core/skills/system_skill.py` | Core Production Dependency (`requirements.txt`) |
| **pyyaml** | `https://github.com/yaml/pyyaml` | Declarative YAML parser | Parses API contracts in `core/external_api/` | Core Production Dependency (`requirements.txt`) |
| **httpx** | `https://github.com/encode/httpx` | Synchronous & async HTTP client | Remote Streamable HTTP transport in `core/mcp_client.py` | Core Production Dependency (`requirements-mcp.txt`) |
| **cryptography** | `https://github.com/pyca/cryptography` | Cryptographic primitives | Fernet encryption and PKCE hashing in `core/google_oauth_handler.py` | Core Production Dependency (`requirements.txt`) |
| **LiteLLM** | `https://github.com/BerriAI/litellm` | Unified multi-provider LLM adapter | Evaluated as PoC adapter in `core/providers/litellm_adapter.py` | **Deferred / Optional Only** (Phase 26C Review) |
| **ChromaDB** | `https://github.com/chroma-core/chroma` | Vector embedding database | Planned vector memory engine in Horizon 2 | **Planned / Not Installed** |
| **MCP Python SDK** | `https://github.com/modelcontextprotocol/python-sdk` | Official Model Context Protocol | Evaluated; superseded by NEMO's zero-dependency native MCP client | **Evaluated / Custom Native Implementation Used** |
| **comtypes** | URL not confirmed in source | Python COM client package | Not used; NEMO uses native `ctypes` bindings directly | **Rejected / Not Installed** |
| **uiautomation** | URL not confirmed in source | Third-party Windows UIA wrapper | Not used; NEMO implemented native `core/uia_adapter.py` via `ctypes` | **Rejected / Not Installed** |
| **pywinauto** | URL not confirmed in source | GUI automation library | Not used; incompatible with NEMO's strict bounded-walk invariants | **Rejected / Not Installed** |

---

## SECTION 5 — Complete API, Integration, and Execution Path Map

NEMO provides two fundamentally distinct execution paths for invoking tools and mutating external state: **Path A (Model Context Protocol)** and **Path B (Native Skill Execution)**.

```
Path A: MCP Integration (Remote & External Tool Execution)
[User Input] 
    → AgentController (Stage 1-6) 
    → ToolRegistry (Resolves 'mcp::<server>::<tool>') 
    → MCPSessionCoordinator 
    → MCPClientAdapter / MCPHttpClientAdapter 
    → Remote Endpoint (JSON-RPC) 
    → Untrusted Result Sanitize 
    → AgentController

Path B: Native Skill Execution (Deterministic In-Process Execution)
[User Input] 
    → AgentController (Stage 1-6) 
    → SkillManager 
    → NativeSkill.execute_native(action, params) 
    → Local OS Primitive / Service 
    → Strongly-Typed SkillResponse 
    → AgentController
```

### 5.1 Deep Specification of Integrated Connectors

#### 1. GitHub MCP Connector
- **Purpose:** Read-only inspection of remote GitHub repositories, source files, directory trees, issues, and commit logs.
- **Endpoint URL:** `https://api.githubcopilot.com/mcp/` (configured in `core/github_mcp_config.py#L30`).
- **Authentication Method:** Bearer Personal Access Token (PAT) injected via `GITHUB_PERSONAL_ACCESS_TOKEN` environment variable.
- **Allowed Tool Allowlist (Strictly Enforced):**
  1. `get_file_contents` (Read repository file content)
  2. `list_directory` (Browse repository directory tree)
  3. `search_repositories` (Search public/private repositories)
  4. `get_issue` (Retrieve detailed issue thread)
  5. `list_issues` (Query repository issue lists)
- **Explicit Write Blocklist:** `create_issue`, `update_issue`, `push_files`, `create_pull_request`, `delete_file` are explicitly blocked in `core/github_mcp_config.py#L75`.
- **Risk Classification:** `RiskLevel.READ_ONLY` (0).
- **Implementation File:** `core/github_mcp_config.py`.
- **Routing & Discovery:** Registered with prefix `mcp::github::*`. Verified via reference SHA-256 parameter schema fingerprints.
- **Mode:** Read-only.

#### 2. Google Calendar MCP Connector
- **Purpose:** Read-only inspection of user calendar schedules, upcoming events, and meeting metadata.
- **Endpoint URL:** Remote Streamable HTTP endpoint configured via Google Cloud Workspace Developer Console (`core/google_calendar_mcp_config.py#L25`).
- **Authentication Method:** OAuth 2.0 PKCE flow with encrypted DPAPI local storage. Requests scope: `https://www.googleapis.com/auth/calendar.readonly`.
- **Allowed Tool Allowlist:**
  1. `list_events` (List events within a time range)
  2. `get_event` (Retrieve specific event details)
  3. `search_events` (Keyword search across event titles and descriptions)
  4. `list_calendars` (Enumerate user's primary and secondary calendars)
- **Explicit Write Blocklist:** `create_event`, `update_event`, `delete_event`, `patch_event` are blocked in `core/google_calendar_mcp_config.py#L65`.
- **Risk Classification:** `RiskLevel.READ_ONLY` (0).
- **Implementation File:** `core/google_calendar_mcp_config.py`, `core/google_oauth_handler.py`.
- **Routing & Discovery:** Registered with prefix `mcp::google_calendar::*`.
- **Mode:** Read-only.

#### 3. Gmail MCP Connector
- **Purpose:** Read-only discovery and retrieval of user email messages and threads.
- **Endpoint URL:** Remote Streamable HTTP endpoint (`core/gmail_mcp_config.py#L25`).
- **Authentication Method:** OAuth 2.0 PKCE flow with encrypted DPAPI local storage. Requests scope: `https://www.googleapis.com/auth/gmail.readonly`.
- **Allowed Tool Allowlist:**
  1. `list_messages` (List recent message headers and thread IDs)
  2. `get_message` (Retrieve full email content and headers)
  3. `search_messages` (Execute Gmail search syntax queries)
- **Explicit Write Blocklist:** `send_message`, `create_draft`, `delete_message`, `trash_message`, `modify_labels` are blocked in `core/gmail_mcp_config.py#L60`.
- **Risk Classification:** `RiskLevel.READ_ONLY` (0).
- **Implementation File:** `core/gmail_mcp_config.py`, `core/google_oauth_handler.py`.
- **Routing & Discovery:** Registered with prefix `mcp::gmail::*`.
- **Mode:** Read-only.

#### 4. Local Stdio Demo MCP Connector
- **Purpose:** Development and test validation of subprocess-isolated stdio JSON-RPC transport.
- **Endpoint URL:** Local subprocess launch: `python tests/fixtures/mock_mcp_server.py`.
- **Authentication Method:** Local process trust boundary.
- **Allowed Tool Allowlist:** `echo_tool`, `mock_status`, `compute_sha256`.
- **Risk Classification:** `RiskLevel.LOW` (1).
- **Implementation File:** `core/mcp_client.py`.
- **Routing & Discovery:** Registered with prefix `mcp::local::*`.
- **Mode:** Read/Write bounded.

#### 5. Declarative YAML API Contracts (Legacy Phase 22)
- **Purpose:** Direct REST API invocation using declarative schemas.
- **Contracts Configured:**
  - `github_public_v3.yaml`: Public GitHub API v3 operations.
  - `open_meteo_forecast.yaml`: Open-Meteo weather forecasting service.
- **Implementation File:** `core/external_api/api_execution_engine.py`.
- **Mode:** Read-only; frozen.

---

## SECTION 6 — Critical Engineering Decisions and Architectural Rationale

This section records the 15 most significant architectural decisions made during the evolution of NEMO, providing technical context, rationale, and an analysis of rejected alternatives.

### 1. Multi-Provider LLM Engine
- **Decision:** Implement an abstract, pluggable provider architecture supporting Gemini, OpenAI, Claude, Ollama, and NVIDIA NIM with real-time health scoring.
- **Context:** Early versions were tightly coupled to OpenAI. Vendor rate limits, transient API outages, and pricing updates threatened operational availability.
- **Reasoning:** Vendor independence eliminates single-point-of-failure risk. Multi-provider scoring dynamically matches task complexity to model capability (e.g., Gemini 2.0 Flash for sub-second classification, Claude 3.5 Sonnet for intricate code refactoring).
- **Alternative Considered:** Standardize strictly on a single cloud vendor (OpenAI or Google).
- **Why Rejected:** Single-vendor lock-in leaves the platform vulnerable to API deprecation, price hikes, service outages, and prevents true offline execution.

### 2. Ollama as the Sovereign Offline Fallback
- **Decision:** Mandate local Ollama integration as a core, zero-network fallback provider across all reasoning pipelines.
- **Context:** NEMO is designed as a desktop assistant for users who frequently operate in air-gapped environments, on airplanes, or during regional ISP outages.
- **Reasoning:** Local models (Llama 3, Qwen 2.5) provide sufficient reasoning capability for basic file manipulation, system queries, and text processing without transmitting a single byte over the network.
- **Alternative Considered:** Fail closed with a "Network Unavailable" error when internet access drops.
- **Why Rejected:** A desktop assistant that ceases to function when disconnected from the cloud fails the core value proposition of personal sovereign computing.

### 3. Dynamic Health Scoring & Automatic Failover
- **Decision:** Implement a mathematical scoring model balancing success rate, latency, cost, and provider affinity with rolling window decay.
- **Context:** Cloud APIs exhibit unpredictable latency spikes and rate limits (HTTP 429).
- **Reasoning:** Rather than static round-robin or static priority lists, a dynamic mathematical model routes traffic away from degraded endpoints within seconds and recovers gracefully when service is restored.
- **Alternative Considered:** Hardcoded fallback chains (Provider A $\rightarrow$ Provider B $\rightarrow$ Provider C).
- **Why Rejected:** Hardcoded chains fail to adapt to variable network conditions and cannot optimize for token cost vs. response latency.

### 4. Deterministic Python Authorization vs. Probabilistic LLM Trust
- **Decision:** Hard-code all security policies, boundary checks, and confirmation gates in deterministic Python code where `POLICY_DENIAL_CANNOT_BE_OVERRIDDEN = True`.
- **Context:** AI industry trends frequently promote "agentic self-alignment" and system prompts instructing the LLM to "only do safe things."
- **Reasoning:** System prompts provide zero cryptographic or structural safety guarantees. An LLM can always be tricked via prompt injection or jailbreak tokens. Only deterministic code outside the LLM context window can enforce inviolable security boundaries.
- **Alternative Considered:** Instructing the model in its system prompt: "Never delete files outside the project root."
- **Why Rejected:** Completely vulnerable to adversarial injection (e.g., hidden text in a downloaded file instructing the model to override previous instructions).

### 5. NativeSkill Architecture Eliminating Runtime Re-entrancy
- **Decision:** Refactor all built-in skills to inherit from `NativeSkill` and implement `execute_native()`, deprecating `_execute_via_runtime()`.
- **Context:** Phase 21 skills executed actions by synthesising pseudo-command strings and parsing them back into `context.runtime.run()`.
- **Reasoning:** The legacy pattern caused recursive pipeline re-entrancy, obfuscated call stacks, made unit testing difficult, and bypassed parameter validation schemas. Native execution provides direct, typed Python dispatch with clear stack traces.
- **Alternative Considered:** Retain string-based runtime execution with regex parameter sanitization.
- **Why Rejected:** Fragile, high parsing overhead, and prone to command injection vulnerabilities.

### 6. Adoption of the Model Context Protocol (MCP)
- **Decision:** Adopt Anthropic's Model Context Protocol (MCP) as the standard integration interface for external services, freezing the proprietary YAML contract engine.
- **Context:** NEMO had built a 40+ file proprietary YAML declarative engine (`core/external_api/`).
- **Reasoning:** MCP emerged as the open industry standard for tool integration. Writing bespoke YAML contracts for every enterprise service was unsustainable. MCP client adapters provide access to a rapidly growing ecosystem of servers while maintaining NEMO's strict local validation.
- **Alternative Considered:** Continue expanding the bespoke YAML declarative contract engine.
- **Why Rejected:** High maintenance burden, lack of upstream community support, and duplication of industry-standard schemas.

### 7. Native Windows UIA over Vision / OCR Automation
- **Decision:** Implement `core/uia_adapter.py` using direct `ctypes` COM bindings to `UIAutomationCore.dll`, prioritizing it over EasyOCR and coordinate clicking.
- **Context:** GUI automation via EasyOCR + MSS + PyAutoGUI suffered from high latency (>1000ms), heavy CPU load, and broke on screen resolution changes.
- **Reasoning:** The Windows UI Automation COM tree provides instant, deterministic access to UI elements by `AutomationId`, `Name`, and `ControlType`, regardless of window scaling, theme, or screen occlusion.
- **Alternative Considered:** Adopt third-party packages `pywinauto` or `uiautomation`.
- **Why Rejected:** These packages pull in heavy, unvetted dependency trees and lack NEMO's required bounded-traversal guarantees (`MAX_TREE_DEPTH = 8`) and mandatory password redaction.

### 8. HMAC Hash-Chained Audit Logging
- **Decision:** Implement SHA-256 HMAC hash-chained JSONL records in `core/development/audit_record.py`.
- **Context:** Development operations can modify source code. A compromised sub-agent could potentially attempt to erase traces of unauthorized modifications.
- **Reasoning:** By linking each audit line's hash to the previous line, any deletion, insertion, or reordering of records immediately breaks the cryptographic chain during offline verification.
- **Alternative Considered:** Standard flat text or unchained JSONL logging.
- **Why Rejected:** Unchained logs provide zero tamper evidence; lines can be truncated or deleted without detection.

### 9. Cross-Process Oplock Dispatch Protocol (Phase 25D)
- **Decision:** Enforce cross-process file locks (`.oplock` via `O_CREAT | O_EXCL`) and persistent `DISPATCHING` intent records before external execution.
- **Context:** A crash or power loss occurring between user confirmation and network response left the system unable to know if a remote API call had executed.
- **Reasoning:** The oplock protocol ensures that on startup, any operation interrupted mid-flight is flagged as `AMBIGUOUS`, requiring explicit operator intervention before replay.
- **Alternative Considered:** In-memory tracking with automatic retries on reboot.
- **Why Rejected:** Automatic retries of ambiguous network operations risk catastrophic double-executions (e.g., submitting a wire transfer or deploying code twice).

### 10. Structured JSON Persistence
- **Decision:** Persist memory, confirmation records, and user preferences as atomic, versioned JSON files on disk.
- **Context:** Architectural reviews suggested introducing a central SQLite database.
- **Reasoning:** Individual JSON files allow atomic file replacement (`os.replace()`), trivial human inspection in any text editor, simple git tracking, and zero database lock corruption risks.
- **Alternative Considered:** Embed SQLite or DuckDB for all internal metadata.
- **Why Rejected:** SQLite file locks are notoriously brittle across concurrent multi-process Windows instances and network shares, and opaque binary files cannot be easily audited or repaired by hand.

### 11. Deferred ChromaDB Vector Engine
- **Decision:** Defer ChromaDB vector memory to Horizon 2, maintaining regex-based keyword memory in `data/memory.json`.
- **Context:** The team evaluated introducing semantic embeddings during Phase 24.
- **Reasoning:** ChromaDB pulls in 15+ heavy dependencies (including PyTorch or OnnxRuntime, SQLite, tokenizers), adding 500MB+ to the disk footprint. For <10,000 personal facts, structured JSON retrieval executes in <2ms with zero dependency overhead.
- **Alternative Considered:** Mandate ChromaDB from Phase 24 onward.
- **Why Rejected:** Excessive bloat, longer startup latency, and unnecessary architectural complexity for early milestones.

### 12. AgentController Disaggregation Plan
- **Decision:** Maintain a monolithic 11-stage `AgentController` during Horizon 1, planning its decomposition into specialized domain controllers in Horizon 2.
- **Context:** `core/agent_controller.py` has grown into a large class managing multiple concerns.
- **Reasoning:** A single well-typed pipeline was essential while core security invariants, token verification, and cancellation tokens were being stabilized. Disaggregating prematurely would have created distributed state bugs.
- **Alternative Considered:** Split into 5 distinct sub-controllers during Phase 26.
- **Why Rejected:** High risk of breaking the DEV-1.4 authorization boundary and Phase 25D dispatch guarantees during active stabilization.

### 13. Terminal REPL over Early GUI Development
- **Decision:** Retain the terminal CLI/REPL as the primary interface, deferring native GUI development (Tauri/Rust) to Horizon 2.
- **Context:** Strong user demand for an Electron or web-based dashboard.
- **Reasoning:** Terminal REPL enforces strict synchronization, displays immediate stack traces, and minimizes memory consumption (~80MB RAM vs. ~400MB for Electron). Rock-solid backend reliability must precede UI polish.
- **Alternative Considered:** Build an Electron or React front-end during Phase 25.
- **Why Rejected:** Front-end event loops obscure background concurrency bugs, slow down automated testing, and divide developer bandwidth.

### 14. LiteLLM PoC Designated as Optional Only
- **Decision:** Retain `core/providers/litellm_adapter.py` as an optional PoC adapter, refusing to make it a mandatory core dependency.
- **Context:** Evaluated during Phase 26C to simplify multi-provider routing.
- **Reasoning:** The audit revealed that LiteLLM introduces 15+ transitive dependencies, relies on global mutable process state, has frequent breaking upstream releases, and exhibited higher invocation latency than NEMO's lightweight native HTTP adapters.
- **Alternative Considered:** Replace all native provider code in `core/providers/` with LiteLLM.
- **Why Rejected:** Violates NEMO's core principle of minimal, auditable, and resilient dependency architecture.

### 15. Rejection of AutoGen / Multi-Agent Swarms
- **Decision:** Strictly reject autonomous multi-agent swarm loops in favor of linear, deterministic, single-operator pipelines.
- **Context:** Emergence of AutoGen, CrewAI, and LangGraph multi-agent frameworks.
- **Reasoning:** Autonomous agent-to-agent negotiation loops create non-deterministic token consumption explosions, hide operational accountability, introduce infinite repair loops, and make cryptographic authorization auditing virtually impossible.
- **Alternative Considered:** Deploy a multi-agent society where "Coder Agent", "Reviewer Agent", and "Security Agent" talk in a loop.
- **Why Rejected:** Unpredictable behavior, lack of formal verification, and severe risk of runaway system mutations.

---

## SECTION 7 — Phase-by-Phase Technical History

This section chronicles the engineering journey through every major phase, highlighting the problem solved, code delivered, test metrics, and lessons learned.

### 7.1 Phase 21: Skills Framework & Modular Architecture
- **Problem Solved:** Subsystem capabilities were hardcoded directly inside the REPL loop, preventing extensibility.
- **What Was Built:** Introduced `Skill`, `SkillRegistry`, `SkillManager`, and initial built-ins (`FileSystemSkill`, `BrowserSkill`, `SystemSkill`).
- **Technical Challenges:** Managing skill lifecycles and dynamic imports without circular dependency deadlocks.
- **Test Count & Verification:** 18 unit tests verifying registration and action dispatch.
- **Deferred Debt:** Skills relied on `_execute_via_runtime()`, re-entering the main runtime through simulated string parsing.

### 7.2 Phase 22: External API Engine & Declarative Contracts
- **Problem Solved:** Securely integrating third-party REST APIs without writing bespoke Python code for every endpoint.
- **What Was Built:** Created `core/external_api/` engine with YAML contract schemas (`github_public_v3.yaml`, `open_meteo_forecast.yaml`), JSON Schema validation, and parameter sanitization.
- **Technical Challenges:** Enforcing strict schema adherence across unpredictable third-party API response shapes.
- **Test Count & Verification:** 24 contract validation tests.
- **Deferred Debt:** High authoring overhead for complex APIs; subsequently superseded by MCP. Directory frozen.

### 7.3 Phase 23: Planning Engine & 11-Stage Pipeline
- **Problem Solved:** Unstructured single-turn LLM generation was incapable of executing multi-step workflows.
- **What Was Built:** The 11-stage linear deterministic pipeline inside `core/agent_controller.py`, formalizing `AgentState`, `AgentRequest`, and `AgentResponse`.
- **Technical Challenges:** Deterministic stage sequencing under unexpected user interruptions or tool exceptions.
- **Test Count & Verification:** 32 pipeline integration tests.

### 7.4 Phase 24: Presence Engine & Situational Awareness
- **Problem Solved:** NEMO had no awareness of what the user was doing on the desktop, leading to blind, context-free replies.
- **What Was Built:** `core/presence_engine.py` with Win32 API window tracking and focus classification.
- **Technical Challenges:** Efficient desktop polling without causing CPU spikes or UI stutter.
- **Test Count & Verification:** 14 desktop monitoring tests.

### 7.5 Phase 25D-4I: Durable Confirmation & Dispatch-Intent Protocol
- **Problem Solved:** High-risk operations could be replayed maliciously or duplicated following unexpected system crashes.
- **What Was Built:**
  - `core/durable_confirmation_store.py`: Cross-process advisory file locks (`msvcrt.locking` on Windows) and `.retired` tombstone replay protection.
  - `core/dispatch_intent_engine.py`: Pre-dispatch intent logging, filesystem `.oplock` protocol, and startup crash recovery scanner.
- **Technical Challenges:** Windows NTFS byte-range lock semantics vs POSIX `flock`, preventing 0-byte lock file recycling races.
- **Test Count & Verification:** 61 rigorous concurrency and crash-simulation tests (`tests/test_phase25d4i.py`, `tests/test_phase25d3_concurrency_hardening.py`).

### 7.6 DEV-1.4: Development Authorization Subsystem
- **Problem Solved:** Enabling the agent to edit code within a local project directory without risking unauthorized system-wide mutations.
- **What Was Built:**
  - `DevelopmentTaskStore`: The sole production ownership boundary for task scopes.
  - `WorkScopeRegistry`: High-entropy UUID4 task tokens, fail-closed lookup, and audit enforcement.
  - `LiveAuthHandle`: Real-time authorization handle with zero caching.
  - `ScopeEnforcer`: Canonical path containment and ADS colon bypass prevention.
  - `DevIOBroker`: Authorised I/O boundary wrapping all filesystem calls.
  - `AuditLog`: SHA-256 HMAC hash-chained JSONL audit logging.
- **Technical Challenges:** Eliminating Time-of-Check to Time-of-Use (TOCTOU) file race conditions and handling rollback during process interrupts (`KeyboardInterrupt`, `SystemExit`).
- **Test Count & Verification:** 129 passing tests across security, concurrency, classification, and audit coverage.

### 7.7 Phase 26A: Cooperative Cancellation & Request Normalization
- **Problem Solved:** Operations could not be aborted mid-flight, and inputs were vulnerable to prompt injection and Unicode homoglyph attacks.
- **What Was Built:**
  - `core/cancellation.py`: Thread-safe `CancellationToken` and global `EmergencyStop` latch.
  - `core/request_normalizer.py`: Unicode zero-width stripping, ANSI escape sequence removal, and injection signature scoring.
- **Technical Challenges:** Injecting cancellation checks across deep asynchronous network loops without code bloat.
- **Test Count & Verification:** 36 tests passing across normalizer and cancellation suites.

### 7.8 Phase 26B: Native Skill Refactoring
- **Problem Solved:** Elimination of the unsafe `_execute_via_runtime()` recursive re-entrancy vulnerability in skills.
- **What Was Built:** Refactored `FileSystemSkill`, `SystemSkill`, `BrowserSkill`, and `MemorySkill` to inherit from `NativeSkill` and implement typed `execute_native()`.
- **Technical Challenges:** Preserving backward-compatible skill parameter contracts while rewriting execution internals.
- **Test Count & Verification:** 28 native skill execution tests.
- **Deferred Debt:** `VisionSkill` retained legacy bridge due to ongoing UIA adapter planning.

### 7.9 Phase 26C: LiteLLM PoC Evaluation
- **Problem Solved:** Investigated whether third-party abstraction could replace NEMO's custom provider manager.
- **What Was Built:** Implemented `core/providers/litellm_adapter.py` as an isolated test adapter.
- **Findings & Outcome:** Audit revealed excessive dependency bloat (15+ packages), global mutable process state, and higher invocation overhead. **Decision: Deferred from core dependencies; retained as optional PoC only.**

### 7.10 Phase 26D: Local stdio MCP Client
- **Problem Solved:** Providing process-isolated tool execution via Anthropic's Model Context Protocol.
- **What Was Built:** `MCPClientAdapter` in `core/mcp_client.py` managing subprocess lifecycles over standard I/O pipes.
- **Technical Challenges:** Windows pipe buffer deadlocks and JSON-RPC newline serialization.
- **Test Count & Verification:** 16 subprocess integration tests.

### 7.11 Phase 26E: GitHub MCP Connector
- **Problem Solved:** Enabling secure, read-only repository inspection via remote MCP without custom scraping.
- **What Was Built:** `core/github_mcp_config.py` defining 5 allowed tools, parameter schemas, reference SHA-256 fingerprints, and write blocklists.
- **Technical Challenges:** Validating complex GitHub nested JSON schemas against strict local tool definitions.
- **Test Count & Verification:** 21 mock and schema verification tests.

### 7.12 Phase 26F: Google Calendar MCP Connector
- **Problem Solved:** Securely querying Google Calendar without storing static credentials in plaintext.
- **What Was Built:** `core/google_calendar_mcp_config.py` and `core/google_oauth_handler.py` featuring PKCE authentication and Windows DPAPI encrypted token storage.
- **Technical Challenges:** Coordinating OAuth browser callback loops with the terminal REPL without freezing user input.
- **Test Count & Verification:** 19 configuration, encryption, and tool definition tests.

### 7.13 Phase 26G: Gmail MCP Connector
- **Problem Solved:** Safe email searching and reading under strict read-only guarantees.
- **What Was Built:** `core/gmail_mcp_config.py` restricting tools to `list_messages`, `get_message`, `search_messages`, with hard write blocklists.
- **Technical Challenges:** PII audit sanitization ensuring email headers and bodies never leak into persistent audit logs.
- **Test Count & Verification:** 18 security and schema tests.

### 7.14 Phase 26H: MCP Session Coordinator
- **Problem Solved:** Managing multiple concurrent MCP server connections, tool namespace collisions, and dynamic connection lifecycles.
- **What Was Built:** `MCPSessionCoordinator` (`core/mcp_coordinator.py`) implementing canonical `mcp::<server>::<tool>` routing, lazy connection pooling, and tool fingerprint enforcement.
- **Technical Challenges:** Thread-safe lazy initialization of remote HTTP sessions during concurrent agent turns.
- **Test Count & Verification:** 25 multi-server coordinator tests.

### 7.15 Phase 27A: Windows UI Automation Adapter
- **Problem Solved:** Replacing slow, brittle OCR-based screen automation with instant, deterministic Windows desktop control.
- **What Was Built:**
  - `core/uia_adapter.py` (40,049 bytes): Direct `ctypes` COM implementation interfacing with `UIAutomationCore.dll`.
  - `core/skills/uia_skill.py` (16,274 bytes): Native UIA skill exposing click, double click, right click, type text, read text, focus, and tree inspection actions.
  - Hardened bounds: `MAX_TREE_DEPTH = 8`, `MAX_ELEMENTS = 200`, password masking, and UAC elevation blocking.
- **Technical Challenges:** Initializing Windows COM in multi-threaded Python without apartment threading collisions; navigating deeply nested WPF visual trees safely.
- **Test Count & Verification:** **57 tests passing in 0.93s** (`tests/test_phase27a_uia.py`).

---

## SECTION 8 — User Experience Scenarios

The following 8 end-to-end scenarios illustrate how NEMO executes user intents across its diverse subsystems, detailing the internal component firing sequence, exact dialogue, and system state transitions.

### Scenario 1: Voice Command to Search the Web
- **User Trigger:** *[Spoken]* *"NEMO, search Google for Python asyncio best practices."*
- **Component Firing Sequence:**
  1. `[orbit-listener]` captures audio, runs VAD, passes buffer to `faster-whisper`.
  2. Transcript emitted: `"NEMO, search Google for Python asyncio best practices."` (Confidence: 0.94).
  3. `[orbit-dispatch]` validates transcript (token count > 2), routes to `ORBITRuntime.run()`.
  4. `RequestNormalizer` strips formatting; `AgentController` identifies intent as `SKILL_ACTION`.
  5. `SkillManager` dispatches to `BrowserSkill.execute_native("google_search", {"query": "Python asyncio best practices"})`.
  6. `BrowserAutomation` brings persistent Chrome tab forward, navigates to Google, inputs query, submits.
  7. `AgentController` synthesizes completion confirmation.
  8. `[orbit-tts]` speaks response via `pyttsx3` while listener mutes mic to prevent echo feedback.
- **User Output:**
  ```text
  [VOICE] Transcript: "NEMO, search Google for Python asyncio best practices."
  [BROWSER] Navigating persistent Chrome to Google search...
  [BROWSER] Search results loaded.
  [VOICE] Spoken: "I've searched Google for Python asyncio best practices in your browser."
  ```
- **System State Transition:** Chrome active tab navigated; query logged in context; voice engine returns to `IDLE`.
- **Status:** **Fully Supported Today.**

### Scenario 2: Authorized Code Modification (DEV-1.4 Boundary)
- **User Trigger:** *"Refactor the error handling in core/agent_controller.py to catch TimeoutError."*
- **Component Firing Sequence:**
  1. `AgentController` Stage 2 identifies intent as `DEVELOPMENT_TASK`.
  2. `DevelopmentTaskStore` creates a task scope: generates UUID4 `dev_task_token`, registers `WorkScope` with `WorkScopeRegistry` (TTL: 3600s, ops: `FILE_READ`, `FILE_WRITE`).
  3. `LiveAuthHandle` issued to executing development agent.
  4. Agent prepares patch; requests file write via `DevIOBroker.write_file()`.
  5. `DevIOBroker` calls `live_handle.authorize(OperationType.FILE_WRITE, "core/agent_controller.py")`.
  6. `ScopeEnforcer` verifies path is inside project root, contains no ADS colons, and resolves without symlink escape.
  7. I/O executes; `AuditLog` records `OP_AUTHORIZED` with SHA-256 HMAC hash chain link.
- **User Output:**
  ```text
  [DEV-1.4] Task scope created: task_refactor_timeout (Scope: C:\Users\LENOVO\orbit)
  [DEV-1.4] Authorizing FILE_WRITE on core/agent_controller.py... GRANTED.
  [DEV-1.4] Successfully updated core/agent_controller.py.
  [AUDIT] Record #412 appended. Hash: 8f2a...c41e
  "I have updated core/agent_controller.py to explicitly catch TimeoutError during stage dispatch."
  ```
- **System State Transition:** Source file safely modified; audit chain updated on disk; task scope closed.
- **Status:** **Fully Supported Today.**

### Scenario 3: Reading Calendar Events (MCP Path)
- **User Trigger:** *"What meetings do I have scheduled for this afternoon?"*
- **Component Firing Sequence:**
  1. `RequestNormalizer` verifies input. `AgentController` identifies intent as `MCP_TOOL`.
  2. Routes to `ToolRegistry.get_tool("mcp::google_calendar::list_events")`.
  3. `MCPSessionCoordinator` checks connection status. Session active.
  4. Token verified from DPAPI encrypted storage via `GoogleOAuthHandler`.
  5. `MCPHttpClientAdapter` transmits JSON-RPC request over Streamable HTTP to Google Calendar MCP endpoint.
  6. Remote server returns event list; `MCPSessionCoordinator` validates result against schema and redacts PII.
  7. `LLMEngine` synthesizes conversational summary.
- **User Output:**
  ```text
  [MCP] Calling tool: mcp::google_calendar::list_events
  [MCP] Response received (2 events found).
  "You have two meetings scheduled this afternoon:
   1. Architecture Sync at 2:00 PM (30 mins)
   2. Sprint Planning Review at 4:00 PM (45 mins)"
  ```
- **System State Transition:** Calendar queried; zero tokens written to logs; response added to short-term memory.
- **Status:** **Implemented, Requires Live OAuth Tokens.**

### Scenario 4: Clicking a Button in a Desktop Application (UIA Path)
- **User Trigger:** *"Click the 'Save' button in the active Notepad window."*
- **Component Firing Sequence:**
  1. `AgentController` detects UI control intent; dispatches to `UIASkill`.
  2. `UIASkill` calls `UIAAdapter.get_active_window()`. Confirms `Notepad.exe` is foreground.
  3. Invokes `UIAAdapter.find_element(locator=UIALocator(name="Save", control_type="Button"))`.
  4. `_CtypesUIABackend` traverses COM element tree up to depth 8.
  5. Button found at coordinates `(450, 120)`; verifies `IsPassword = False` and `IsEnabled = True`.
  6. Invokes `IUIAutomationInvokePattern.Invoke()` via COM directly.
- **User Output:**
  ```text
  [UIA] Active Window: "Untitled - Notepad" (HWND: 0x00140A22)
  [UIA] Searching element tree (depth <= 8)...
  [UIA] Found element: Button 'Save' (AutomationId: 'SaveButton')
  [UIA] Invoked pattern: InvokePattern.
  "I have clicked the Save button in Notepad."
  ```
- **System State Transition:** Windows UI Automation message delivered directly to target window message queue.
- **Status:** **Fully Supported Today (Phase 27A).**

### Scenario 5: High-Risk Destructive Action (Durable Confirmation Path)
- **User Trigger:** *"Clean up and purge all test log files in the data archive."*
- **Component Firing Sequence:**
  1. `AgentController` Stage 4 evaluates risk level of file purge: `RiskLevel.HIGH`.
  2. Checks `DurableConfirmationStore` for active, unconsumed confirmation token for this exact file list fingerprint. None found.
  3. Execution halts. Generates durable binding record (`binding_id: bnd_89a1f`).
  4. System prompts user for explicit single-use confirmation.
  5. User inputs: *"Yes, confirm bnd_89a1f"*.
  6. `DurableConfirmationStore` acquires `.lock` file via `msvcrt.locking`, marks record `CONSUMED`, writes `.retired` tombstone.
  7. `DispatchIntentEngine` writes `DISPATCHING` record, locks `.oplock`, performs deletion, writes `COMPLETED`.
- **User Output:**
  ```text
  [SECURITY] CAUTION: Purging data archives is a HIGH-RISK operation.
  [SECURITY] Target: 14 archive files (42.8 MB) in C:\Users\LENOVO\orbit\data\archives
  [SECURITY] Confirmation required. Please confirm with binding ID: bnd_89a1f
  > confirm bnd_89a1f
  [SECURITY] Binding bnd_89a1f validated and consumed.
  [DISPATCH] Oplock acquired. Purging 14 files...
  [DISPATCH] Completed successfully.
  "All 14 archived test log files have been permanently deleted."
  ```
- **System State Transition:** Binding retired permanently; replay blocked; operation logged in audit trail.
- **Status:** **Fully Supported Today.**

### Scenario 6: Total Offline Operation (Ollama Fallback)
- **User Trigger:** *[Internet disconnected]* *"Explain the difference between threading and multiprocessing in Python."*
- **Component Firing Sequence:**
  1. `LLMEngine` queries `ProviderManager` for primary cloud model (Gemini).
  2. Connection attempt fails with `NetworkUnreachableError`.
  3. `ProviderManager` updates Gemini rolling health score, detects offline status.
  4. Automatically fails over to local `Ollama` provider hosting `llama3:8b`.
  5. Prompt submitted over localhost HTTP (`http://127.0.0.1:11434/api/generate`).
  6. Local model generates explanation; synthesized to console.
- **User Output:**
  ```text
  [LLM] Cloud providers unavailable (offline detected).
  [LLM] Failing over to local provider: Ollama (model: llama3:8b)...
  "In Python, threading runs multiple threads within a single process sharing the GIL and memory, 
   making it ideal for I/O-bound tasks. Multiprocessing spawns completely separate Python processes, 
   each with its own GIL and memory space, making it suitable for CPU-bound computation."
  ```
- **System State Transition:** Local inference utilized; zero cloud dependencies; health score updated.
- **Status:** **Fully Supported Today.**

### Scenario 7: Emergency Stop Latch Tripped Mid-Operation
- **User Trigger:** *[While a large multi-page browser scraping operation is running]* *"NEMO STOP EMERGENCY"*
- **Component Firing Sequence:**
  1. Input processed immediately by `RequestNormalizer` and `AgentController`.
  2. Detects emergency keyword sequence; calls `EmergencyStop.trip(reason="Operator emergency stop")`.
  3. Global latch flips `EmergencyStop._tripped = True`.
  4. Active `CancellationToken` notifies executing `BrowserSkill` worker.
  5. Browser worker terminates ongoing page network requests immediately, releases tab lock, and raises `OperationCancelledException`.
  6. Audio thread silences ongoing TTS.
  7. System state transitions to locked `EMERGENCY_STOP` state until explicit reset.
- **User Output:**
  ```text
  [EMERGENCY] !!! EMERGENCY STOP TRIPPED BY OPERATOR !!!
  [EMERGENCY] All active tasks, skills, and network dispatches immediately aborted.
  [EMERGENCY] Browser automation halted.
  [EMERGENCY] System state locked. Enter 'orbit reset' to restore normal operations.
  ```
- **System State Transition:** All executing threads halted; state mutations blocked; latch persisted.
- **Status:** **Fully Supported Today.**

### Scenario 8: Ambiguous Instruction with Context Resolution
- **User Trigger:** *"Open that file we were editing earlier and show me line 50."*
- **Component Firing Sequence:**
  1. Stage 1 `ContextEngine` inspects recent session history.
  2. Identifies pronoun `"that file"` corresponds to `core/agent_controller.py` edited in Scenario 2.
  3. Resolves request to: `"Read line 50 of core/agent_controller.py"`.
  4. Dispatches to `FileSystemSkill.execute_native("read_file", {"path": "core/agent_controller.py", "start_line": 50, "end_line": 50})`.
  5. File read; content returned to `AgentController`.
- **User Output:**
  ```text
  [CONTEXT] Resolved "that file" -> C:\Users\LENOVO\orbit\core\agent_controller.py
  [FILESYSTEM] Reading core/agent_controller.py (Line 50)...
  "Line 50 of core/agent_controller.py is:
   50:     POLICY_DENIAL_CANNOT_BE_OVERRIDDEN: bool = True"
  ```
- **System State Transition:** Context confirmed; file read safely; conversational continuity maintained.
- **Status:** **Fully Supported Today.**

---

## SECTION 9 — Long-Term Product Roadmap and Horizon Architecture

The evolution of NEMO is structured across three strategic engineering horizons, balancing immediate stability with long-term ambition:

```
[Horizon 1: Local Foundation & Enterprise MCP] (CURRENT STAGE - 2026)
    ├── Local-first deterministic execution kernel on Windows host.
    ├── Native Windows UI Automation (ctypes COM, zero external dependencies).
    ├── Complete Model Context Protocol (MCP) client suite (GitHub, Calendar, Gmail).
    ├── Cryptographic DEV-1.4 development authorization with HMAC audit logging.
    └── Real-time 3-thread voice interface with local Whisper STT.

[Horizon 2: Desktop GUI & Semantic Architecture] (NEAR-TERM - 2027)
    ├── Native Tauri / Rust desktop sidecar UI (Timeline view, permission pills).
    ├── Full AgentController disaggregation into specialized domain micro-controllers.
    ├── ChromaDB vector memory upgrade with local ONNX semantic embeddings.
    └── Multi-modal visual desktop understanding (Gemini Flash multimodal vision).

[Horizon 3: Sovereign Ambient Co-Pilot] (LONG-TERM - 2028+)
    ├── Continuous background desktop co-pilot with zero-latency opportunity detection.
    ├── Autonomous multi-system development orchestration with provable formal safety.
    └── Hardware-enforced secure enclave execution for credential and token operations.
```

### 9.1 Non-Negotiable Invariants: What Must NEVER Change
Regardless of future feature additions, GUI frameworks, or model advancements, five core invariants form the immutable foundation of NEMO:

1. **Deterministic Security Boundary:**
   - *Invariant:* An LLM is a probabilistic text engine; it is never a security principal. All permission checks, path validations, and tool gating must execute in deterministic Python code. `POLICY_DENIAL_CANNOT_BE_OVERRIDDEN = True` is forever immutable.
2. **Local-First Data Sovereignty:**
   - *Invariant:* The operator's machine is the sovereign perimeter. Personal files, memory graphs, conversational history, and credentials must never be synchronized to third-party cloud servers without explicit, single-use operator authorization.
3. **Replay & Concurrency Protection:**
   - *Invariant:* High-risk operations must require durable, disk-persisted, single-use confirmation bindings backed by operating-system level file locks (`msvcrt.locking` on Windows).
4. **Cryptographic Tamper-Evident Auditing:**
   - *Invariant:* All development and state-mutating operations must append to a SHA-256 HMAC hash-chained audit log. Deletion or modification of historical actions must be mathematically detectable.
5. **Bounded Resource Consumption:**
   - *Invariant:* All tree walking, search indexing, subprocess piping, and network loops must enforce hard bounded limits (`MAX_TREE_DEPTH`, `MAX_ELEMENTS`, timeouts) to prevent host exhaustion.

### 9.2 Established Intentions vs. Speculative Concepts
- **Established Intentions (Formally Scheduled):**
  - Migration of `data/memory.json` to a local ChromaDB vector backend.
  - Development of a native Tauri/Rust desktop sidecar UI window.
  - Refactoring `VisionSkill` to natively wrap `core/uia_adapter.py`.
- **Speculative / Exploratory Concepts (Discussed Only):**
  - Cross-workstation peer-to-peer agent synchronization over local LAN.
  - Automatic voice cloning matching the operator's inflection.
  - In-memory hot-patching of the running Python kernel without process restarts.

---

## SECTION 10 — The Incoming AI Engineer's Technical Onboarding Manual

> [!IMPORTANT]
> **READ THIS BEFORE MODIFYING ANY CODE IN THIS REPOSITORY.**  
> If you are an AI assistant, autonomous agent, or human engineer tasked with implementing features, fixing bugs, or refactoring code in `C:\Users\LENOVO\orbit`, you must thoroughly digest and adhere to the rules in this section.

### 10.1 The Cardinal Rules (Non-Negotiable)
1. **NEVER modify or unfreeze `core/external_api/`:** This directory contains the frozen Phase 22 YAML contract engine. It is permanently frozen. All new external integrations must be built as MCP connectors in `core/` following Phase 26 conventions.
2. **NEVER bypass `DevelopmentTaskStore`:** You must never instantiate or register scopes directly through `WorkScopeRegistry.register_scope()` in production code. All development operations must flow through `DevelopmentTaskStore.create_task()` and `issue_context()`.
3. **NEVER use `_execute_via_runtime()`:** When creating or editing skills, never emit command strings that call `context.runtime.run()`. Subclass `NativeSkill` and implement `execute_native()` returning a `SkillResponse`.
4. **NEVER introduce third-party UIA wrappers:** Do not install or import `uiautomation`, `pywinauto`, or `comtypes`. Native Windows UI Automation must use `core/uia_adapter.py` via native `ctypes` bindings.
5. **NEVER write raw shell execution tools:** Do not create tools that execute unconfined strings in `cmd.exe` or `powershell.exe`. All system interactions must be explicit, structured, and parameter-validated.
6. **NEVER log secrets, tokens, or credentials:** All tokens, DPAPI ciphertext, API keys, and passwords must be excluded from logs, error messages, and audit trails. Use `_redact()` helpers.

### 10.2 Architectural Patterns to Strictly Follow

#### Pattern A: Implementing a Native Skill
```python
from typing import Any, Dict
from core.skills.base import NativeSkill, SkillContext, SkillResponse

class ExampleFeatureSkill(NativeSkill):
    def __init__(self) -> None:
        super().__init__(
            name="example_skill",
            description="Performs deterministic example operations",
            actions=["do_work"]
        )

    def execute_native(
        self, action: str, params: Dict[str, Any], context: SkillContext
    ) -> SkillResponse:
        # Check cancellation token at the entry point
        if context.cancellation_token and context.cancellation_token.is_cancelled():
            return SkillResponse.cancelled("Operation aborted by user.")

        if action == "do_work":
            target = params.get("target")
            # Perform bounded, deterministic work...
            return SkillResponse.success(data={"result": f"Processed {target}"})

        return SkillResponse.error(f"Unknown action: {action}")
```

#### Pattern B: Registering an MCP Server
To register a new MCP server in `main.py`:
1. Create a configuration file `core/<service>_mcp_config.py` defining:
   - Base endpoint URL.
   - Strict tool allowlist and explicit write blocklist.
   - Hardcoded parameter schemas and SHA-256 reference fingerprints.
2. In `main.py`, register the configuration with `MCPSessionCoordinator`:
   ```python
   session_coordinator.register_server(
       server_id="service_name",
       config=service_config,
       adapter_type=MCPHttpClientAdapter
   )
   ```
3. Tools are automatically discovered and prefixed as `mcp::<service_name>::<tool_name>`.

### 10.3 Windows & PowerShell Environmental Conventions
- **Path Separators:** Always use `pathlib.Path` for path manipulations. When displaying paths in logs or reports, use absolute paths with standard Windows drive letters (`C:\Users\LENOVO\orbit`).
- **File Locking:** On Windows, file locking requires `msvcrt.locking()`. Remember that Windows file locks are mandatory; attempting to read or write a locked byte range from another handle in the same or child process will raise `OSError: [Errno 13] Permission denied`. Always wrap locks in try/finally blocks.
- **COM Initialization:** When calling Windows COM via `ctypes` in background threads, you must call `ole32.CoInitializeEx(None, COINIT_MULTITHREADED)` on thread startup and `ole32.CoUninitialize()` on shutdown.

### 10.4 Canonical Code Locations Quick-Reference

| Subsystem Component | Exact Source File Location | Approximate Line Citation | Key Class / Method |
| :--- | :--- | :--- | :--- |
| Application Lifecycle Root | `main.py` | Lines 40–250 | `ORBITRuntime.run()` |
| 11-Stage Pipeline Controller | `core/agent_controller.py` | Lines 120–600 | `AgentController.process()` |
| LLM Provider Router | `core/provider_manager.py` | Lines 35–200 | `ProviderManager.get_best_provider()` |
| LLM Query Engine | `core/llm_engine.py` | Lines 60–350 | `LLMEngine.generate()` |
| Native Skill Base Class | `core/skills/base.py` | Lines 120–250 | `NativeSkill.execute_native()` |
| Tool Catalog & Risk Schemas | `core/tool_registry.py` | Lines 25–150 | `ToolRegistry.register_tool()` |
| MCP Client Adapters | `core/mcp_client.py` | Lines 50–320 | `MCPHttpClientAdapter.call_tool()` |
| MCP Session Coordinator | `core/mcp_coordinator.py` | Lines 40–280 | `MCPSessionCoordinator.call_tool()` |
| Windows UIA Native Adapter | `core/uia_adapter.py` | Lines 1–300 | `UIAAdapter.find_element()` |
| Windows UIA Native Skill | `core/skills/uia_skill.py` | Lines 1–200 | `UIASkill.execute_native()` |
| Development Task Store | `core/development/task_store.py` | Lines 35–150 | `DevelopmentTaskStore.create_task()` |
| Development Work Scope | `core/development/work_scope_registry.py`| Lines 40–150 | `WorkScopeRegistry.register_scope()` |
| Development I/O Broker | `core/development/io_broker.py` | Lines 47–100 | `DevIOBroker.write_file()` |
| HMAC Hash-Chained Audit | `core/development/audit_record.py` | Lines 65–150 | `AuditLog.append()` |
| Durable Confirmation Store | `core/durable_confirmation_store.py` | Lines 1–150 | `DurableConfirmationStore.consume()` |
| Dispatch Intent Oplock | `core/dispatch_intent_engine.py` | Lines 1–150 | `DispatchIntentEngine.execute()` |
| Cooperative Cancellation | `core/cancellation.py` | Lines 30–180 | `CancellationToken`, `EmergencyStop` |
| Request Normalizer | `core/request_normalizer.py` | Lines 25–194 | `RequestNormalizer.normalize()` |
| Google OAuth PKCE Vault | `core/google_oauth_handler.py` | Lines 1–150 | `GoogleOAuthHandler.authenticate()` |
| 3-Thread Voice Engine | `core/voice_engine.py` | Lines 1–150 | `VoiceEngine.start()` |
| Persistent Browser Engine | `modules/browser_automation.py` | Lines 1–100 | `BrowserAutomation.navigate()` |

### 10.5 Project Glossary and Vocabulary
- **WorkScope:** A cryptographically bounded, time-limited capability envelope defining what operations and filesystem paths a development task may touch.
- **dev_task_token:** A high-entropy UUID4 string acting as a lookup key for a `WorkScope`. Never exposed in prompts, logs, or external APIs.
- **LiveAuthHandle:** An ephemeral object passed to skills that re-authorizes permissions on every single I/O call against the current registry state.
- **Durable Binding:** A persisted disk record representing a user's one-time cryptographic confirmation of a high-risk action.
- **Tombstone (`.retired`):** A durable marker file left behind after a confirmation binding is consumed or cancelled, preventing ID recycling.
- **Dispatch Intent:** A persistent lifecycle record (`DISPATCHING`, `COMPLETED`, `FAILED`, `AMBIGUOUS`) tracking external mutations to prevent double-execution after crashes.
- **Oplock (`.oplock`):** An atomic filesystem lock file created via `O_CREAT | O_EXCL` covering the critical check-and-dispatch window of an external operation.
- **Tool Fingerprint:** The SHA-256 digest of an MCP tool's parameter schema used to detect unauthorized schema tampering.
- **NativeSkill:** A skill subclass that executes in-process Python logic directly without recursive string parsing back through the runtime REPL.

---

*End of Deep Architecture and Product Knowledge Document.*  
*Maintained under version control on branch `vision-v2` (`orbit/reports/NEMO_DEEP_ARCHITECTURE_AND_PRODUCT_KNOWLEDGE.md`).*
