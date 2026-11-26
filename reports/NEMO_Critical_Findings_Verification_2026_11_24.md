# NEMO — Critical Architecture Findings Verification
Date: 2026-11-24
Verifier: Independent Security & Architecture Engineer
Scope: Verification of reported critical findings from 2026-11-23 audit

---

## 1. Repository Baseline Confirmation

A complete repository baseline check was conducted prior to any investigation or testing. The working tree is strictly unmodified by this verification activity.

- **Current Branch:** `vision-v2`
- **Head Commit:** `e489b17 phase25d3: cross-process locking, durable retirement tombstones, concurrency hardening`
- **Python Version:** `Python 3.13.14`
- **Staged Changes (`git diff --cached --stat`):** Empty (0 files changed, 0 insertions, 0 deletions).
- **Working Tree State (`git status --short`):**
  - Tracked modifications in working tree are from prior development phases:
    `M core/agent_controller.py`, `M core/durable_confirmation_store.py`, `M core/permission_engine.py`, `M core/production/permissions.py`, `M core/provider_manager.py`, `M core/skills/application_skill.py`, `M core/skills/base.py`, `M core/skills/browser_skill.py`, `M core/skills/filesystem_skill.py`, `M core/skills/memory_skill.py`, `M core/skills/system_skill.py`, `M core/tool_registry.py`, `M data/*`, `M main.py`, `M requirements.txt`, `M tests/test_phase25c1_wiring.py`, `M tests/test_phase25d3_concurrency_hardening.py`.
  - Untracked files consist of audit reports (`reports/*.md`, `reports/*.txt`), test fixtures, test files for DEV-1.4 and Phases 25D/26A-H/27A, and new core modules (`core/cancellation.py`, `core/dispatch_intent_engine.py`, `core/mcp_*.py`, etc.).
  - All unstaged/untracked files originate from previous implementation phases, with no unexpected changes.

---

## 2. Dual Execution Pipeline — Verified Call Graph

### Architectural Analysis

The codebase contains two fundamentally different execution paths:
1. **Primary Governed Pipeline (`AgentController.handle`):** Driven by `ConversationManager.submit_turn()` or CLI non-interactive modes (`--run`, `--demo`). This path traverses an 11-stage security and governance pipeline before executing tools.
2. **Legacy / Direct Pipeline (`ORBITRuntime.run`):** Driven directly by certain CLI commands (`listen` in REPL, `demo` in REPL), fallback voice engine paths, and internal skill/agent loops. This path bypasses the governance stages and directly invokes `TaskAutomationEngine.run()`.

Critically, **the two pipelines are circular:**
In `AgentController.handle()` at **Stage 10 (Execution)** (lines 3922, 3926), after all gates have passed, the controller executes by calling `runtime.run(request.text)`. `runtime.run()` then repeats intent classification (`router.classify`), decision routing (`decision_router.decide`), and autonomous planning (`autonomous_planner.plan`) inside `ORBITRuntime.run()`, discarding the controller's cognitive choices and dispatching directly to `TaskAutomationEngine.run()`.

```mermaid
flowchart TD
    subgraph Inputs ["User Input Entry Points"]
        CLI_Turn["CLI Interactive Turn\nmain.py:5944"]
        CLI_Run["CLI Single Run / Demo\nmain.py:6074, 6092"]
        Voice_Adapter["VoiceEngine (via VoiceAdapter)\nmain.py:4987"]
        CLI_Listen["CLI 'listen' Command\nmain.py:5071 [BYPASS]"]
        CLI_Demo["CLI 'demo' Command\nmain.py:5455 [BYPASS]"]
        Voice_Direct["VoiceEngine (No Adapter)\nvoice_engine.py:1440 [BYPASS]"]
    end

    subgraph CM ["ConversationManager (Phase 21E-C)"]
        CM_Worker["CM Worker Thread\nprocess_turn()"]
        CM_Call["_call_agent_controller()\nmanager.py:1625"]
    end

    subgraph AC ["AgentController.handle() — 11 Governance Stages"]
        S1["Stage 1: Memory Lookup"]
        S2["Stage 2: Context Lookup"]
        S3["Stage 3: Intent Classification"]
        S35["Stage 3.5: Cognitive Strategy Engine"]
        S37["Stage 3.7: Knowledge Engine"]
        S4["Stage 4: Clarification Gate"]
        S5["Stage 5: Decision Router"]
        S6["Stage 6: Confirmation Gate (Destructive)"]
        S7["Stage 7: Provider Selection"]
        S75["Stage 7.5: Skill Registry"]
        S76["Stage 7.6: API Capability Service"]
        S77["Stage 7.7: Multi-Step Orchestration"]
        S10["Stage 10: Execution Dispatch\nagent_controller.py:3926"]
    end

    subgraph RuntimeRun ["ORBITRuntime.run() — Legacy Pipeline"]
        R_Mem["Step 0: Memory Extraction"]
        R_Ctx["Step 1: Context Reference Resolution"]
        R_Intent["Step 1a: Intent Classification (Observational)"]
        R_Dec["Step 1b: Decision Routing (Observational)"]
        R_Plan["Step 1c: Autonomous Planner (Observational)"]
        R_LLM["Step 1b: LLM Workflow Planning"]
        R_AgentPlan["Step 2: AgentPlanner (Rule-based)"]
        R_NLP["Step 3: NLP Parser (Fallback)"]
        R_Exec["Step 5: TaskAutomationEngine.run()\nmodules/task_automation.py"]
    end

    subgraph Skills ["Native Skills Base (Phase 26B)"]
        Skill_Exec["Skill.execute()"]
        Skill_Fallback["_execute_via_runtime()\nskills/base.py:453"]
    end

    CLI_Turn --> CM_Worker --> CM_Call --> AC
    Voice_Adapter --> CM_Worker
    CLI_Run --> AC

    CLI_Listen -->|Direct Bypass| RuntimeRun
    CLI_Demo -->|Direct Bypass| RuntimeRun
    Voice_Direct -->|Direct Bypass| RuntimeRun

    S1 --> S2 --> S3 --> S35 --> S37 --> S4 --> S5 --> S6 --> S7 --> S75
    S75 -->|Skill Matched, No Action/Args| Skill_Exec --> Skill_Fallback -->|Re-entry Bypass| RuntimeRun
    S75 -->|Skill Matched Native| NativeModules["Direct Python Service (file_manager, etc.)"]
    S75 -->|No Skill Matched| S76 --> S77 --> S10
    S10 -->|Re-entry into Legacy Pipeline| RuntimeRun

    RuntimeRun --> R_Exec
```

### Divergence and Bypass Point Tracing

| Path | Entry Point | Route | Security Stages Traversed | Security Stages Bypassed | Status |
|---|---|---|---|---|---|
| **Path 1 (Standard CLI)** | `main.py:5944` | `runtime.submit_cli_turn(raw)` → `ConversationManager` → `AgentController.handle()` | All 11 stages (Memory, Context, Clarification, Confirmation, CSE, Provider, Skills, etc.) | None initially; Stage 10 re-enters `runtime.run()` | `[VERIFIED]` |
| **Path 2 (CLI --run / --demo)** | `main.py:6074`, `6092` | `runtime.agent_controller.handle(_ac_req)` | All 11 stages | None initially; Stage 10 re-enters `runtime.run()` | `[VERIFIED]` |
| **Path 3 (Voice with Adapter)** | `main.py:4987`, `voice_adapter.py:229` | `VoiceAdapter.run()` → `CM.submit_turn()` → `AgentController.handle()` | All 11 stages | None initially | `[VERIFIED]` |
| **Path 4 (CLI 'listen' Command)** | `main.py:5071` | `result = runtime.run(text)` | **None** | Clarification, Confirmation, CSE, Provider, Skills, DEV-1.4, EmergencyStop | `[VERIFIED]` |
| **Path 5 (REPL 'demo' Command)** | `main.py:5455` | `result = runtime.run(cmd)` | **None** | Clarification, Confirmation, CSE, Provider, Skills, DEV-1.4, EmergencyStop | `[VERIFIED]` |
| **Path 6 (Direct Voice Dispatch)** | `voice_engine.py:1440` | `result = self._runtime.run(command)` | **None** (Only internal `_is_dangerous` prompt) | All AgentController governance stages | `[VERIFIED]` |
| **Path 7 (Skill Fallback Re-entry)** | `core/skills/base.py:453` | `result = runtime.run(request.text)` | Checks `CancellationToken`, but re-enters `runtime.run()` | Durable confirmation, DEV-1.4, Audit record, EmergencyStop | `[VERIFIED]` |
| **Path 8 (Autonomous Loop Re-entry)**| `core/agent_loop.py:476`, `486` | `result = ctx.runtime.run(command)` | Internal confirmation prompt only | Re-enters `runtime.run()` directly | `[VERIFIED]` |

---

## 3. Skill Fallback Verification

### Per-Skill Analysis Table

Every skill in `core/skills/` was inspected for its inheritance, native implementation, fallback conditions, authorization checks, audit logging, and emergency stop enforcement:

| Skill | Inherits | Uses `_execute_via_runtime`? | Fallback Conditions | Authorization Gate | Audit Logging | EmergencyStop Check |
|---|---|---|---|---|---|---|
| **FileSystemSkill** | `Skill` (`base.py`) | **YES** (`filesystem_skill.py:55`) | When `request.action` is `None` AND `request.action_args` is `None` | In native: none; In fallback: none | None in skill | Checks `CancellationToken`; no `EmergencyStop` |
| **BrowserSkill** | `Skill` (`base.py`) | **YES** (`browser_skill.py:69`) | When `request.action` is `None` AND `request.action_args` is `None` | In native: none; In fallback: none | None in skill | Checks `CancellationToken`; no `EmergencyStop` |
| **SystemSkill** | `Skill` (`base.py`) | **YES** (`system_skill.py:57`) | When `request.action` is `None` AND `request.action_args` is `None` | In native: none; In fallback: none | None in skill | Checks `CancellationToken`; no `EmergencyStop` |
| **MemorySkill** | `Skill` (`base.py`) | **YES** (`memory_skill.py:60`) | When `request.action` is `None` AND `request.action_args` is `None` | In native: none; In fallback: none | None in skill | Checks `CancellationToken`; no `EmergencyStop` |
| **VisionSkill** | `Skill` (`base.py`) | **ALWAYS** (`vision_skill.py:32`) | Unconditional (100% of calls) — has no native implementation | None | None | Checks `CancellationToken` in `base.py`; no `EmergencyStop` |
| **ApplicationAgentSkill** | `Skill` (`base.py`) | **NO** (`application_skill.py:154`) | Delegates to `UniversalDesktopAgent.run()` | In-line `_confirm` dummy callback | Logger only | Checks `CancellationToken` |
| **UIASkill** | `Skill` (`base.py`) | **NO** (`uia_skill.py:123`) | Executes natively via `UIAAdapter` (Phase 27A native pattern) | Strict confirmation required for consequential actions (`set_value`, `invoke_element`) | Structured logging | Checks `EmergencyStop` and `CancellationToken` |

### Authorization Coverage by Execution Path

A critical architectural flaw exists in the connection between `AgentController.handle()` Stage 7.5 and the built-in skills:

1. **How AgentController dispatches to skills (`agent_controller.py:1596-1605`):**
   ```python
   _sk_req = _SkillReq(
       text       = request.text,
       intent     = intent_result.intent,
       confidence = intent_result.confidence,
       metadata   = {
           "entities": intent_result.entities,
           "engine":   decision_result.engine,
           **request.metadata,
       },
   )
   _best = self._skill_manager.registry.select(_sk_req)
   ```
2. For all incoming natural language requests, `request.metadata` contains neither `"action"` nor `"action_args"`. Therefore, `_sk_req.action` is `None` and `_sk_req.action_args` is `None`.
3. In `FileSystemSkill`, `BrowserSkill`, `SystemSkill`, and `MemorySkill`, the dispatch begins with:
   ```python
   if action is not None or args is not None:
       return self._execute_native(...)
   return self._execute_via_runtime(request, context, t_start)
   ```
4. **Because `action` and `args` are `None`, 100% of real user commands matching these skills fall back to `_execute_via_runtime()`.**
5. `_execute_via_runtime()` executes:
   ```python
   result = runtime.run(request.text)
   ```
6. **Consequence:** Despite Phase 26B implementing native handlers in `FileSystemSkill`, `BrowserSkill`, `SystemSkill`, and `MemorySkill`, the production pipeline **never executes the native handlers for natural language user requests**. Instead, execution re-enters `runtime.run()`, which uses `NLPWorkflowParser` and legacy modules (`modules/task_automation.py`, `modules/system_control.py`, `modules/file_manager.py`), bypassing durable confirmation, audit records, and emergency stops.

---

## 4. Shell Execution Vulnerability — Confirmed Analysis

### Complete Attack Path

A complete static code trace was performed to verify shell command execution:

- **File:** `C:\Users\LENOVO\orbit\modules\system_control.py`
- **Line Number:** Line 216
- **Code:**
  ```python
  def _launch_by_name(cmd: str, display: str) -> Result:
      """Launch by executable name (resolved from PATH by OS)."""
      try:
          subprocess.Popen([cmd], shell=False)
          print(f"[SYSTEM] Launched (cmd): {display} → {cmd}")
          return _ok(f"Opened {display}.", command=cmd, type="exe")
      except FileNotFoundError:
          # Last attempt via shell=True
          try:
              subprocess.Popen(cmd, shell=True)
              return _ok(f"Opened {display} (shell).", command=cmd)
          except Exception as exc:
              return _err(f"Command '{cmd}' not found on PATH: {exc}")
      except Exception as exc:
          return _err(f"Failed to launch '{display}': {exc}")
  ```

#### Call Chain Traced from User Input:
1. User supplies input (e.g., `"open <app>"` or crafted command).
2. NLP parser or LLM routes intent to `module="system"`, `action="open_application"`, with `app_name`.
3. `modules.system_control.open_application(app_name)` is invoked.
4. `query = app_name.strip().lower()`.
5. If `discovery.search_app(query)` returns `None`, code checks `_STATIC_ALIASES.get(query)`.
6. If exact match is absent, code performs substring search over aliases (`system_control.py:170-173`):
   ```python
   for alias, resolved in sorted(_STATIC_ALIASES.items(), key=lambda x: -len(x[0])):
       if alias in query or query in alias:
           cmd = resolved
           break
   ```
7. `_launch_by_name(cmd, app_name)` is called.
8. If `cmd` is not found by direct executable resolution, `FileNotFoundError` is caught at line 213.
9. **Line 216 triggers:** `subprocess.Popen(cmd, shell=True)`.

### Risk Classification: HIGH (Latent Arbitrary Command Injection)

- In the current implementation of `open_application()`, `cmd` is constrained to values within `_STATIC_ALIASES` (e.g., `"cmd"`, `"calc"`, `"code"`).
- However:
  1. `_launch_by_name` is an internal function accepting an arbitrary string `cmd`. If any caller, tool, or skill passes unvalidated user input or LLM-generated strings to `_launch_by_name`, `shell=True` passes the string directly to `cmd.exe /c`.
  2. On Windows, executing `cmd` with `shell=True` invokes `cmd.exe /c <cmd>`. If metacharacters (`;`, `&`, `|`, `&&`, `||`, `%VAR%`) are present, arbitrary command chaining occurs.
  3. In `tests/test_phase17_validation.py` lines 1028–1040, test `test_shell_true_in_system_control_is_documented_last_resort` explicitly documents that `shell=True` was kept as an acknowledged "last resort" rather than being refactored to a secure implementation.

### Safe Correction (Description Only)

1. **Eliminate `shell=True` entirely:** Remove the `except FileNotFoundError` block in `_launch_by_name` that invokes `subprocess.Popen(cmd, shell=True)`.
2. **List-Based Execution:** Only allow list-based subprocess invocations (`subprocess.Popen([cmd], shell=False)`).
3. **Strict Validation & Extension Resolution:** If launching Windows built-in commands or scripts (`.bat`, `.cmd`), explicitly invoke `["cmd.exe", "/c", resolved_script_path]` where `resolved_script_path` is an absolute, verified path from an allowlist, with arguments passed as separate list elements without shell interpolation.

---

## 5. MCP Runtime Integration Gap — Exact Analysis

### What Is Wired

- **`core/mcp_client.py`:** Fully functional synchronous and asynchronous MCP client implementation supporting stdio and SSE/HTTP transports, protocol version handshakes, and tool invocations.
- **`core/mcp_config.py`:** Configuration allowlisting, schema definitions, risk classifications, and pinned SHA-256 tool fingerprints for:
  - Local Demo Server (`tests/fixtures/mcp_demo_server.py`)
  - GitHub MCP Server (`core/github_mcp_config.py`)
  - Google Calendar MCP Server (`core/google_calendar_mcp_config.py`)
  - Gmail MCP Server (`core/gmail_mcp_config.py`)
- **`core/mcp_coordinator.py`:** `MCPSessionCoordinator` with server registry, namespace resolution (`mcp::<server_id>::<tool_name>`), failure isolation, credential isolation, EmergencyStop checking, and cooperative cancellation.
- **Test Coverage:** All 35 tests in `tests/test_phase26h_mcp_coordinator.py` pass (0.81s).

### What Is Missing

A complete repository scan confirmed:
1. **`main.py`:** Contains **zero occurrences** of `mcp`, `MCPSessionCoordinator`, `build_mcp_coordinator`, or any MCP configuration. `MCPSessionCoordinator` is **never instantiated** during runtime startup.
2. **`core/agent_controller.py`:** Contains **zero occurrences** of `mcp`, `MCPSessionCoordinator`, or MCP tool routing. There is no stage or integration point in `AgentController` that consults an MCP coordinator.
3. **`core/tool_registry.py`:** `ToolCategory.MCP = "mcp"` is defined (line 63), and lines 454–461 check for `tool.handler` callables. However, **zero MCP tools are ever registered** into `ORBIT_REGISTRY`.
4. **Conclusion:** The MCP subsystem exists purely as a disconnected set of library modules with passing unit tests, but is completely absent from the live application lifecycle.

### Minimal Wiring Approach (Description Only)

1. **Runtime Initialization (`main.py`):** In `ORBITRuntime.__init__()`, check `config.json` for `mcp.enabled`. If enabled, instantiate `MCPSessionCoordinator(emergency_stop=self._emergency_stop)`.
2. **Server Registration:** Register configured servers (Demo, GitHub, Calendar, Gmail) through `build_*_mcp_config()`.
3. **Tool Registry Integration:** At startup or on connection, query authorized tools from the coordinator and register each as a `Tool` in `ORBIT_REGISTRY` with `category=ToolCategory.MCP`, `name="mcp::<server_id>::<tool_name>"`, and `handler=lambda **args: coordinator.call_tool(...)`.
4. **Governance Preservation:** Ensure `call_tool()` calls are intercepted by `AgentController`:
   - Consequential / write MCP tools (e.g., GitHub issues, calendar events, email sending) must require durable confirmation in Stage 6.
   - EmergencyStop and CancellationToken must be passed from the active request context.
   - Results must retain `untrusted=True` content tagging.

---

## 6. DEV-1.4 Boundary Verification

### Confirmed Bypasses

1. **Direct File System I/O in `FileSystemSkill`:**
   - `FileSystemSkill` (`core/skills/filesystem_skill.py`) imports and uses `modules.file_manager`.
   - `modules/file_manager.py` uses raw Python standard library functions (`os.makedirs`, `shutil.move`, `os.remove`, `Path.read_bytes`).
   - Neither `FileSystemSkill` nor `modules.file_manager` imports or references `DevIOBroker`, `WorkScopeRegistry`, or `LiveAuthHandle`.
   - **Result:** File operations executed through skills or `TaskAutomationEngine` completely bypass the DEV-1.4 scoped I/O boundary.
2. **Absence of Production `DevelopmentSkill` Subclasses:**
   - `DevelopmentSkill` is declared in `core/skills/base.py:502` as an abstract class requiring development authorization (`requires_dev_authorization = True`).
   - Repository-wide search confirmed that **not a single concrete skill inherits from `DevelopmentSkill`**.
   - All production skills inherit directly from `Skill`.
3. **`DevIOBroker` Unreferenced in Runtime:**
   - `core/development/io_broker.py` is imported and used exclusively in unit test suites (`tests/test_dev1_4_*.py`). It is never invoked by any runtime skill or orchestration engine.

### Theoretical Limitations

- **Python-level sandbox bypass (R-PY-1):** As documented in `io_broker.py:25-30`, an in-process broker cannot prevent code from importing `os` or `pathlib` directly.
- **Filesystem TOCTOU (R-FS-1):** On Windows NTFS, junction point swaps between path resolution and open cannot be prevented without OS-level file handle binding.

---

## 7. Windows Concurrency Issue Analysis

### Root Cause

Investigation of `core/dispatch_intent_engine.py` and `core/durable_confirmation_store.py` identified the exact root cause of Windows concurrency failures:

1. **`core/dispatch_intent_engine.py:569` in `_write_intent()`:**
   ```python
   fd, tmp_path = tempfile.mkstemp(
       dir=self._intent_dir, prefix=".intent_tmp_", suffix=".json"
   )
   try:
       os.write(fd, data)
   finally:
       os.close(fd)
   os.replace(tmp_path, path)
   ```
2. **`core/durable_confirmation_store.py:202` in `_atomic_write()`:**
   ```python
   tmp_fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
   try:
       with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
           json.dump(data, f, indent=2)
       os.replace(tmp_path, str(path))
   except Exception:
       ...
       raise
   ```
3. **Windows NTFS Semantics:** On Windows, `os.replace(src, dst)` invokes the Windows API `MoveFileExW` with `MOVEFILE_REPLACE_EXISTING`. If another thread or process holds an open file handle on `dst` (such as `load_intent()` or `load()` performing `open(path, "rb")` without `FILE_SHARE_DELETE`), Windows raises `PermissionError: [WinError 5] Access is denied` (or `OSError: [WinError 32]`).
4. **Missing Retry Loop:** Neither `_write_intent()` nor `_atomic_write()` catches `PermissionError` or implements retries with backoff.

### Direct Test Verification (Reproduced in Verification Run)

During execution of the test suite (`python -m pytest -k "phase25d"`), this exact error was triggered and captured as an unhandled thread exception warning:
```text
tests/test_phase25d4i.py::TestPhase25D4I_FixD_RecoveryScanHardening::test_concurrent_writer_does_not_corrupt_scan
  PytestUnhandledThreadExceptionWarning: Exception in thread Thread-81 (concurrent_replace)
  Traceback (most recent call last):
    File "threading.py", line 1044, in _bootstrap_inner
    File "tests/test_phase25d4i.py", line 771, in concurrent_replace
      die._write_intent(binding_id, {...})
    File "core/dispatch_intent_engine.py", line 569, in _write_intent
      os.replace(tmp_path, path)
  PermissionError: [WinError 5] Access is denied:
    '...dispatch_intents\\.intent_tmp_6vcw32is.json' -> '...dispatch_intents\\b-concurrent.intent.json'
```

### Data Loss and State Risk

- **In `DurableConfirmationStore.consume()`:** If `os.replace` fails with `PermissionError`, the transition to `consumed` fails. The operation may be executed without recording consumption, allowing double execution or stale confirmation state.
- **Orphaned Temp Files:** Unhandled replace failures leave `.tmp` files in `data/dispatch_intents/` and `data/confirmation_records/`.

### Existing Mitigation & Minimal Safe Fix

- **Existing:** In `DurableConfirmationStore`, in-process calls are serialized via `self._lock = threading.Lock()`, and cross-process calls acquire `<binding_id>.lock` via `msvcrt.locking`. However, `load()` does NOT acquire the binding lock, permitting reader-writer collision.
- **Minimal Safe Fix:** Wrap `os.replace` in a helper function (`_safe_replace`) featuring a bounded retry loop (5–10 attempts with exponential backoff and jitter over 50–200ms) catching `(PermissionError, OSError)` on Windows before raising.

---

## 8. Operating Mode Reality Check

### What Exists

1. **`PresenceMode` (`core/presence/models.py:35-50`):**
   - Modes: `OFF`, `SIMPLE`, `LIVE`, `HYPER`.
   - Controls strictly desktop observation frequency, window tracking, and activity inference within the Presence subsystem.
2. **`VOICE_MODE` (`core/voice_engine.py:873`):**
   - Modes: `"offline"` (pyttsx3) and `"neural"` (edge-tts).
   - Controls strictly the text-to-speech audio synthesis engine.

### What Is Missing

- **No system-wide `OperatingMode` abstraction exists.**
- There is no central mode manager governing:
  - Voice engine wake-word sensitivity or listening mode.
  - MCP coordination or tool permission levels.
  - Skill execution autonomy.
  - Task planner or cognitive strategy engine depth.
  - Background autonomous worker behavior.

### Conflict With Product Vision

The product roadmap and architecture documents describe high-level system operating modes (Simple, Command, Active, Hyperactive) that define overall assistant autonomy, proactive assistance, and interactivity. In the actual implementation, the rest of the system is completely disconnected from `PresenceMode` and possesses no operating mode awareness.

---

## 9. Dependency and Browser Profile Analysis

### Requirements vs. Installed Dependencies

An environment audit was performed comparing `requirements.txt` / `requirements-mcp.txt` against the active Python environment:

| Package | Declared in Requirements? | Installed Version | Notes / Status |
|---|---|---|---|
| `playwright` | Not in `requirements.txt` | **1.59.0** | Installed in environment |
| `mcp` | In `requirements-mcp.txt` (`==2.3.0`) | **2.3.0** | Installed in environment |
| `mcp-types` | Dependency of `mcp` | **2.3.0** | Installed in environment |
| `httpx` | Dependency of `mcp` | **0.28.1** | Installed in environment |
| `pywin32` | Not explicitly pinned | **312** | Installed in environment |
| `cryptography` | Not in `requirements.txt` | **49.0.0** | Installed in environment |
| `PyYAML` | In `requirements.txt` (`>=6.0.0`) | **6.0.4** | Installed in environment |
| `litellm` | Commented out in `requirements.txt` | **NOT INSTALLED** | Absent; LiteLLM adapter runs in degraded mock mode |
| `chromadb` | Not in `requirements.txt` | **NOT INSTALLED** | Absent |
| `faster-whisper` | In `requirements.txt` (`>=1.0.0`) | **NOT INSTALLED** | Absent; Voice engine falls back to SpeechRecognition |

### Browser Profile Risk

- **Location:** `C:\Users\LENOVO\orbit\data\chrome_profile\`
- **Contents:** Full live Chrome user data directory, including `Default/Cookies`, `Default/Network`, `Default/Local Storage`, `Default/Sessions`, and `Local State`.
- **Permissions:** Standard inherited Windows NTFS ACLs:
  - `NT AUTHORITY\SYSTEM`: FullControl
  - `BUILTIN\Administrators`: FullControl
  - `LAST\LENOVO`: FullControl
- **Risk Assessment:**
  1. The user profile is located inside the codebase working tree (`data/chrome_profile/`). Any accidental git add/commit, repository backup, or script processing `data/` could leak active session cookies, web credentials, and browser history.
  2. No application-level encryption or DPAPI boundary isolates this directory from other processes running under user `LENOVO`.

---

## 10. Test Verification Results

All test runs were executed against the codebase without modification:

| Test Suite / Target | Command Executed | Result | Details |
|---|---|---|---|
| **Phase 26A Security (Cancellation & Normalization)** | `python -m pytest tests/test_phase26a_cancellation.py tests/test_phase26a_request_normalizer.py -v --tb=short` | **16 passed in 0.22s** | EmergencyStop, CancellationToken, TrustTier, and destructive gating all pass. |
| **DEV-1.4 Security & Classification** | `python -m pytest -k "dev1_4" --tb=short -q` | **129 passed, 7667 deselected in 34.04s** | Classification, token checks, scope enforcement pass. |
| **Phase 25D Concurrency & Store** | `python -m pytest -k "phase25d" --tb=short -q` | **291 passed, 7505 deselected, 1 warning in 44.78s** | Confirms `PermissionError: [WinError 5]` in background thread during `test_phase25d4i.py`. |
| **Phase 26B Native Skills** | `python -m pytest tests/test_phase26b_native_skills.py -v --tb=short` | **30 passed in 0.23s** | Tests pass, including test asserting that unmigrated requests use fallback! |
| **Phase 26H MCP Coordinator** | `python -m pytest tests/test_phase26h_mcp_coordinator.py -v --tb=short` | **35 passed in 0.81s** | Coordinator unit logic passes in isolation. |

---

## 11. Verified Findings Summary Table

| Finding | Verified? | Severity | File:Line | Evidence Type |
|---|---|---|---|---|
| **Dual Execution Pipeline (Bypass Paths)** | **VERIFIED** | **CRITICAL** | `main.py:5071`, `5455`; `core/agent_controller.py:3926` | `[VERIFIED - code traced]` |
| **Skills Re-entering Runtime.run()** | **VERIFIED** | **HIGH** | `core/skills/base.py:453`; `filesystem_skill.py:55`; `browser_skill.py:69`; `system_skill.py:57`; `memory_skill.py:60`; `vision_skill.py:32` | `[VERIFIED - code traced]` |
| **Shell Execution via `shell=True`** | **VERIFIED** | **HIGH** | `modules/system_control.py:216` | `[VERIFIED - grep confirmed]` |
| **MCP Subsystem Completely Unwired** | **VERIFIED** | **HIGH** | `main.py` (0 matches); `core/agent_controller.py` (0 matches) | `[VERIFIED - grep confirmed]` |
| **DEV-1.4 Boundaries Bypassed by Skills** | **VERIFIED** | **MEDIUM** | `core/skills/filesystem_skill.py:33-35`; `modules/file_manager.py:45` | `[VERIFIED - code traced]` |
| **Windows Concurrency `os.replace` WinError 5** | **VERIFIED** | **HIGH** | `core/dispatch_intent_engine.py:569`; `core/durable_confirmation_store.py:202` | `[VERIFIED - code traced]` (Triggered live in `test_phase25d4i.py`) |
| **Absence of Global Operating Mode** | **VERIFIED** | **MEDIUM** | `core/presence/models.py:35` | `[VERIFIED - code traced]` |
| **Missing Dependencies (`faster-whisper`, `litellm`)** | **VERIFIED** | **MEDIUM** | Environment `pip list` vs `requirements.txt` | `[VERIFIED - grep confirmed]` |
| **Chrome Profile Inside Repository Workspace** | **VERIFIED** | **MEDIUM** | `data/chrome_profile/Default/` | `[VERIFIED - code traced]` |

---

## 12. Findings That Could Not Be Verified

1. **Claim that `shell=True` exists in `app_discovery.py` or `file_manager.py`:**
   - **Status:** **DISPROVEN / NOT VERIFIED.**
   - **Evidence:** Comprehensive regex scan across `modules/*.py` confirmed `shell=True` exists **only** in `modules/system_control.py:216`. `app_discovery.py` uses list-based `subprocess.run` with `shell=False`.
2. **Claim that `os.system()` or `os.popen()` are used in `core/` or `modules/`:**
   - **Status:** **DISPROVEN / NOT VERIFIED.**
   - **Evidence:** Repository scan returned zero instances of `os.system` or `os.popen`.
3. **Claim that Phase 26B Native Skills had no tests:**
   - **Status:** **DISPROVEN.**
   - **Evidence:** `tests/test_phase26b_native_skills.py` contains 30 comprehensive tests, all passing. (The gap is not test absence, but that natural language inputs never supply `action`/`action_args` in production).

---

## 13. Recommended Corrections (Ordered by Priority)

| Priority | Finding | Correction Description | Acceptance Criteria | Prerequisite |
|---|---|---|---|---|
| **P0** | **Windows Concurrency File Lock Crash** | Wrap `os.replace` in a Windows-safe retry loop with backoff (5–10 retries, catching `PermissionError`/`OSError`) in `_write_intent` and `_atomic_write`. | Concurrent writer tests in `test_phase25d4i.py` complete with zero unhandled thread warnings or `WinError 5`. | None |
| **P0** | **Shell Injection via `shell=True`** | Remove `subprocess.Popen(cmd, shell=True)` from `system_control.py:216`. Enforce list-only arguments with `shell=False`. | `system_control.py` contains zero occurrences of `shell=True`; `test_phase17_validation.py` updated to verify absence of `shell=True`. | None |
| **P1** | **Circular Dual Execution Pipeline** | Refactor `AgentController.handle()` Stage 10 to execute parsed workflow steps directly via `engine.run(executable)` instead of calling `runtime.run(request.text)`. Remove direct bypasses in `main.py` (`listen`, `demo`). | No call to `runtime.run()` originates from inside `AgentController.handle()`. CLI commands route exclusively through `AgentController`. | P0 |
| **P1** | **Skill Fallback Action Extraction** | Update `AgentController` Stage 7.5 or skill `execute()` methods to extract action and parameters from intent entities before execution, preventing automatic fallback to `_execute_via_runtime()`. Implement native execution in `VisionSkill`. | Natural language filesystem and browser requests execute via `_execute_native()`, with zero invocations of `_execute_via_runtime()`. | P1 (Pipeline) |
| **P1** | **MCP Runtime Wiring** | Wire `MCPSessionCoordinator` into `main.py` startup, register approved servers, and expose tools through `ToolRegistry` and `AgentController` Stage 7.8 with confirmation gates. | Approved MCP tools can be discovered, confirmed, and executed in an interactive CLI turn. | P0, P1 |
| **P2** | **DEV-1.4 Filesystem Enforcement** | Route `FileSystemSkill` native operations through `DevIOBroker` when in development mode or when a `dev_task_token` is present. | Filesystem modifications outside authorized scope raise `DevIOBrokerError` during dev tasks. | P1 (Skills) |
| **P2** | **Chrome Profile Relocation** | Move `data/chrome_profile` outside the git repository workspace into OS user local app data (e.g., `%LOCALAPPDATA%\NEMO\chrome_profile`). | No user profile artifacts exist under `orbit/data/chrome_profile`. | None |
| **P3** | **Global Operating Mode Alignment** | Unify `PresenceMode`, voice listening state, and task autonomy under a central `OperatingModeController`. | Mode changes in presence propagate to voice and execution subsystems. | P1 |

---

## 14. Prerequisites Before Phase 27B

Phase 27B should **not** begin until the foundational architecture defects identified above are remediated. The following dependency-ordered prerequisites must be completed:

1. **Prerequisite 1: Eliminate `shell=True` in `system_control.py`**
   - **Why:** System automation and app launching under Phase 27B must not expose arbitrary command injection risks.
   - **Complexity:** Simple (delete fallback `shell=True`, standardize list-based invocation).
2. **Prerequisite 2: Windows Concurrency File Locking Fix (`_safe_replace`)**
   - **Why:** State stores and dispatch intent records fail under Windows file-locking conditions, producing intermittent `WinError 5` crashes and risking confirmation bypass.
   - **Complexity:** Simple (implement bounded backoff retry wrapper for `os.replace`).
3. **Prerequisite 3: Break the Circular Execution Pipeline**
   - **Why:** `AgentController.handle()` cannot provide authoritative governance as long as Stage 10 calls `runtime.run()`, which repeats planning and strips controller context.
   - **Complexity:** Moderate (refactor Stage 10 to call `engine.run(plan.to_workflow())` directly).
4. **Prerequisite 4: Fix Skill Action/Args Extraction to Eliminate Fallback**
   - **Why:** Phase 26B Native Skills currently drop into `_execute_via_runtime` for all natural language inputs. Phase 27B relies on native skill execution.
   - **Complexity:** Moderate (extract structured actions from intent entities in Stage 7.5).
5. **Prerequisite 5: Wire MCP Session Coordinator into Runtime**
   - **Why:** Multi-tool orchestration cannot proceed if MCP tools exist only in isolated tests and cannot be invoked by the agent.
   - **Complexity:** Moderate (instantiate in `main.py`, register in `ToolRegistry`).
