# NEMO — Phase 26I Closure and Phase 27A Acceptance Verification
Date: 2026-11-26
Verifier: Independent Security & Architecture Engineer

---

## 1. Executive Summary

An independent, read-only security and architecture closure verification was conducted across the NEMO codebase (`C:\Users\LENOVO\orbit`, branch `vision-v2`, HEAD `e489b17`) covering **Phase 26I** hardening changes and **Phase 27A** Windows UI Automation (`UIASkill` / `UIAAdapter`) integration.

- **Phase 26I Hardening:** `[PARTIALLY VERIFIED]` — Removal of `shell=True` across executable paths is complete `[VERIFIED]`. Stage 7.5 native skill action derivation (`INTENT_TO_ACTION`, 28 mappings) and Stage 10 `execute_direct()` bypass of `ORBITRuntime.run()` are implemented `[VERIFIED]`. Atomic-replace retry logic (`core/atomic_io.py`) is wired across all four targeted stores `[PARTIALLY VERIFIED]`, though `atomic_replace()` does not exclude `FileNotFoundError` from `OSError` retries and `DispatchIntentEngine._write_intent()` lacks temp-file cleanup on failure. Critically, **Stage 10 sub-step execution does NOT perform per-step risk classification, `DurableConfirmationStore` verification, or central audit logging** `[FAILED]`, `VisionSkill` and unmapped native skills still reach `_execute_via_runtime()` `[PARTIALLY VERIFIED]`, and two existing test suites (`test_phase17_validation.py`, `test_phase23b_api_wiring.py`) contain 4 failing legacy assertions broken by Phase 26I changes `[FAILED]`.
- **Phase 27A UIA Integration:** `[FAILED]` — While `UIAAdapter` provides bounded discovery/inspection, password redaction, and UAC/secure-desktop checks `[VERIFIED]`, and 6 tools are registered in `ToolRegistry` `[VERIFIED]`, four blocking defects prevent acceptance: (1) `UIASkill` is not registered in `SkillManager._BUILTIN_SKILLS` or routed by `IntentRouter` / `DecisionRouter`, making it **unreachable** in the live production pipeline `[FAILED]`; (2) `_CtypesUIABackend.invoke()`, `set_value()`, and `set_focus()` are no-op stubs unconditionally returning `True`, while `uia_adapter.py` still attempts `import uiautomation` / `import pywinauto` and leaks COM pointers / thread `CoInitialize()` allocations `[FAILED]`; (3) `UIASkill._is_confirmed()` bypasses `DurableConfirmationStore` (no single-use token or replay protection), makes `confirmed_action`/`confirmed_hwnd` optional, omits `locator`/`value` binding, and `AgentController` Stage 7.5 turns `needs_confirmation` into `FAILED` `[FAILED]`; and (4) `EmergencyStop` is not propagated into `SkillContext`, `ORBITRuntime._emergency_stop`, or `ToolRegistry` handlers `[FAILED]`.
- **Phase 27B Readiness:** `[FAILED]` — None of the 9 Phase 27B capabilities (Menu, Form, List/ComboBox, Table/Grid, Scroll, Expand/Collapse, Toggle, Virtualized items, Async UIA events) are implemented, and the Phase 27A COM/routing/security foundation is incomplete.

---

## 2. Repository Baseline

**[VERIFIED]** Repository baseline collected read-only on `C:\Users\LENOVO\orbit`:

```text
vision-v2
e489b17 phase25d3: cross-process locking, durable retirement tombstones, concurrency hardening
 M core/agent_controller.py
 M core/durable_confirmation_store.py
 M core/permission_engine.py
 M core/plan_execution_store.py
 M core/production/permissions.py
 M core/provider_manager.py
 M core/skills/application_skill.py
 M core/skills/base.py
 M core/skills/browser_skill.py
 M core/skills/filesystem_skill.py
```

- `git diff --cached --stat`: *(empty — zero staged changes)*.
- Note: Uncommitted working-tree modifications (`M`) and untracked (`??`) Phase 26I / 27A files (including `core/atomic_io.py`, `core/skills/uia_skill.py`, `core/uia_adapter.py`, `tests/test_phase26i_hardening.py`, `tests/test_phase27a_uia.py`, etc.) are present in the workspace on top of commit `e489b17`.

---

## 3. Phase 26I — Remaining Execution Path Inventory

### 3.1 `_execute_via_runtime` Occurrences

**[PARTIALLY VERIFIED]** Verbatim search across `core/skills/*.py`, `core/agent_controller.py`, and `main.py`:

```text
Path                                                        LineNumber Line
----                                                        ---------- ----
C:\Users\LENOVO\orbit\core\skills\base.py                          420     def _execute_via_runtime(
C:\Users\LENOVO\orbit\core\skills\browser_skill.py                  69         return self._execute_via_runtime(requ...
C:\Users\LENOVO\orbit\core\skills\filesystem_skill.py               55         return self._execute_via_runtime(requ...
C:\Users\LENOVO\orbit\core\skills\memory_skill.py                   60         return self._execute_via_runtime(requ...
C:\Users\LENOVO\orbit\core\skills\system_skill.py                   57         return self._execute_via_runtime(requ...
C:\Users\LENOVO\orbit\core\skills\vision_skill.py                   32         return self._execute_via_runtime(requ...
C:\Users\LENOVO\orbit\core\agent_controller.py                     836         ``_execute_via_runtime()``.
```

Reachability and security bypass analysis per occurrence:

1. `Skill._execute_via_runtime()` (`core/skills/base.py:420-470`): Calls `runtime.run(request.text)` (`core/skills/base.py:453`). Checks `context.cancellation_token` (`base.py:443-462`), **bypasses `EmergencyStop`, `DurableConfirmationStore`, `AuditLog`, and Stage 6 authorization**. Because `ORBITRuntime.run()` (`main.py:733-810`) calls `execute_direct()` rather than re-entering `AgentController.handle()`, it does not trigger recursion depth guards.
2. `VisionSkill.execute()` (`core/skills/vision_skill.py:31-32`): **Unconditionally** calls `self._execute_via_runtime(...)`. Any normal user request classified as `vision.describe`, `vision.find`, `vision.click`, `vision.ocr`, or `vision.*` enters `VisionSkill` at Stage 7.5 and falls back to `runtime.run()` because `vision.*` is absent from `INTENT_TO_ACTION`.
3. `BrowserSkill.execute()` (`core/skills/browser_skill.py:59-69`): Reached whenever `request.action is None and request.action_args is None` (e.g., unmapped `browser.click` or any `browser.*` intent where `AgentController._derive_skill_action()` returns `None`).
4. `FileSystemSkill.execute()` (`core/skills/filesystem_skill.py:45-55`): Reached whenever `request.action is None and request.action_args is None` (e.g., `filesystem.format` or unmapped `filesystem.*` intents). Note: `filesystem.delete` and `filesystem.format` remain gated at Stage 6 upstream via `_DESTRUCTIVE_INTENTS`.
5. `MemorySkill.execute()` (`core/skills/memory_skill.py:50-60`): Reached whenever `request.action is None and request.action_args is None` (e.g., unmapped `memory.*` variants).
6. `SystemSkill.execute()` (`core/skills/system_skill.py:47-57`): Reached whenever `request.action is None and request.action_args is None` — triggered directly by normal requests for `"desktop.close"` (declared in `SystemSkill.supported_intents` at `system_skill.py:24` but omitted from `INTENT_TO_ACTION`) or `"system.control"` intents without shutdown/restart/sleep/process keywords (e.g., volume/brightness commands fall through `AgentController._derive_skill_action` lines `859-879` returning `None`).

*(Note: `core/agent_controller.py:836` is a docstring mention only.)*

### 3.2 `runtime.run()` Occurrences

**[PARTIALLY VERIFIED]** Verbatim search across `core/*.py`, `main.py`, and `modules/*.py`:

```text
C:\Users\LENOVO\orbit\core\agent_controller.py                      31 * **Backward compatible** - ORBITRuntime.run(...
C:\Users\LENOVO\orbit\core\agent_controller.py                     799         to loop.run_goal() instead of calling...
C:\Users\LENOVO\orbit\core\agent_controller.py                     815         before invoking the Planner or runtim...
C:\Users\LENOVO\orbit\core\agent_controller.py                    1037         matching external API capabilities be...
C:\Users\LENOVO\orbit\core\agent_controller.py                    1412         ORBITRuntime.run().
C:\Users\LENOVO\orbit\core\agent_controller.py                    1796         # existing Planner → runtime.run() pi...
C:\Users\LENOVO\orbit\core\agent_controller.py                    1800         #   If execute() raises, we do NOT fa...
C:\Users\LENOVO\orbit\core\agent_loop.py                             8 All execution is delegated to the existing ru...
C:\Users\LENOVO\orbit\core\agent_loop.py                            13 * Execute one plan step at a time via runtime...
C:\Users\LENOVO\orbit\core\agent_loop.py                            30                 runtime.run(request.text)   [...
C:\Users\LENOVO\orbit\core\agent_loop.py                            36       result = ctx.runtime.run(command)
C:\Users\LENOVO\orbit\core\agent_loop.py                           104         ORBITRuntime instance. Execution dele...
C:\Users\LENOVO\orbit\core\agent_loop.py                           198     When disabled, AgentController falls back...
C:\Users\LENOVO\orbit\core\agent_loop.py                           469         V1: delegates to ctx.runtime.run(step...
C:\Users\LENOVO\orbit\core\agent_loop.py                           476                 result = ctx.runtime.run(comm...
C:\Users\LENOVO\orbit\core\agent_loop.py                           486             result  = ctx.runtime.run(command)
C:\Users\LENOVO\orbit\core\context_engine.py                      1242         Call this after every planning step i...
C:\Users\LENOVO\orbit\core\decision_router.py                       49   In ORBITRuntime.run():
C:\Users\LENOVO\orbit\core\intent_router.py                         35   In ORBITRuntime.run():
C:\Users\LENOVO\orbit\core\routine_engine.py                       131         # In ORBITRuntime.run() — after every...
C:\Users\LENOVO\orbit\core\voice_engine.py                          11             → [orbit-dispatch]  transcript-va...
C:\Users\LENOVO\orbit\core\voice_engine.py                        1387         FIX 9  — re-validates command before ...
C:\Users\LENOVO\orbit\main.py                                      147         result  = runtime.run("open github an...
C:\Users\LENOVO\orbit\main.py                                      327         # one at a time via runtime.run(). At...
C:\Users\LENOVO\orbit\main.py                                      826         Called by AgentController Stage 10 an...
C:\Users\LENOVO\orbit\modules\task_automation.py                   520         return self.run(workflow, **kwargs)
```

Active executable call sites to `ORBITRuntime.run()`:
1. `core/skills/base.py:453` (`Skill._execute_via_runtime()`).
2. `core/agent_loop.py:486` (`AgentLoop._execute_step_impl()` calls `ctx.runtime.run(command)` for every `PlanStep` when Stage 10 routes through `AgentLoop`, `core/agent_controller.py:4132-4155`).
3. `core/voice_engine.py:1493` (`_dispatch_command_to_runtime()` falls back to `rt.run(command)` when neither `voice_adapter` nor `agent_controller` is attached to `self._runtime`).
*(Note: `modules/task_automation.py:520` is `TaskAutomationEngine.run_json()` calling `self.run(workflow, **kwargs)`, not `ORBITRuntime.run()`.)*

### 3.3 `shell=True`: Confirmed Absent?

**[VERIFIED]** Recursive search across `C:\Users\LENOVO\orbit\modules`, `C:\Users\LENOVO\orbit\core`, and `C:\Users\LENOVO\orbit\main.py` for `shell\s*=\s*True`:

```text
C:\Users\LENOVO\orbit\core\application_discovery\sources.py         17   - No shell=True unless the only available m...
C:\Users\LENOVO\orbit\core\application_discovery\sources.py        398     Uses subprocess with explicit argument li...
```

Zero executable occurrences of `shell=True` remain in `core/`, `modules/`, or `main.py` (both hits in `core/application_discovery/sources.py` are comments/docstrings). `modules/system_control.py` executes processes via `subprocess.Popen(..., shell=False)` with `_validate_safe_executable_path()` and `subprocess.run([...], check=False)`. *(Note: this removal causes `tests/test_phase17_validation.py:1033` to fail because the Phase 17 test asserts `"shell=True" in content`.)*

### 3.4 Pipeline Unification Assessment

**[PARTIALLY VERIFIED]** Primary entry points in `main.py` (`listen`, `demo`, `--run`, `--demo`, and `ConversationManager` fallback) dispatch via `AgentController.handle()`, and `core/voice_engine.py` prefers `agent_controller` / `voice_adapter` when attached. However, `AgentController` Stage 7.5 still falls back to `runtime.run()` via `VisionSkill` and unmapped skill intents, `AgentLoop` (`core/agent_loop.py:486`) still calls `ctx.runtime.run()` per plan step, `voice_engine.py:1493` retains an unguarded `rt.run()` fallback when no controller is attached, and `main.py:5504` (`execute <goal>` -> `_run_task_planner`) remains in the interactive REPL.

---

## 4. Phase 26I — Stage 7.5 NativeSkill Verification

### 4.1 `INTENT_TO_ACTION` Full Mapping

**[VERIFIED]** `INTENT_TO_ACTION` (`core/agent_controller.py:129-158`) defines exactly **28** intent-to-action mappings:

| # | Intent Key | Mapped Action | # | Intent Key | Mapped Action |
|---|---|---|---|---|---|
| 1 | `filesystem.read` | `read` | 15 | `memory.forget` | `forget` |
| 2 | `filesystem.write` | `write` | 16 | `memory.list` | `list_memories` |
| 3 | `filesystem.list` | `list_directory` | 17 | `desktop.open` | `open_application` |
| 4 | `filesystem.create` | `create_folder` | 18 | `desktop.settings` | `open_application` |
| 5 | `filesystem.delete` | `delete_file` | 19 | `system.processes` | `get_running_processes` |
| 6 | `filesystem.move` | `move_file` | 20 | `system.shutdown` | `shutdown` |
| 7 | `filesystem.copy` | `copy_file` | 21 | `system.restart` | `restart` |
| 8 | `browser.navigate` | `navigate` | 22 | `system.sleep` | `sleep` |
| 9 | `browser.open` | `open_website` | 23 | `uia.discover` | `discover_windows` |
| 10 | `browser.search` | `google_search` | 24 | `uia.inspect` | `inspect_window` |
| 11 | `browser.youtube` | `youtube_search` | 25 | `uia.invoke` | `invoke_element` |
| 12 | `memory.store` | `store` | 26 | `uia.set_value` | `set_value` |
| 13 | `memory.remember` | `remember` | 27 | `uia.set_focus` | `set_focus` |
| 14 | `memory.recall` | `recall` | 28 | `memory.query` | `recall` |

*(Note: `memory.query` is #14 in file order `core/agent_controller.py:144`, listed sequentially across lines `130-157`, totaling 28 entries.)*

### 4.2 Dangerous Action Mapping Safety

**[PARTIALLY VERIFIED]** Verification of the five requested high-risk intents/actions:

| Requested Intent | Mapped in `INTENT_TO_ACTION`? | Mapped `action` | Stage 6 `_DESTRUCTIVE_INTENTS` (`agent_controller.py:92-102`) | Skill-Level Confirmation Before Execution? |
|---|---|---|---|---|
| `filesystem.delete` | Yes (`L134`) | `delete_file` | **Yes** (`L94`) — gated at Stage 6 | **No** (`FileSystemSkill._execute_native` performs no confirmation check) |
| `system.control` | No (keyword heuristic in `_derive_skill_action` `L859-870`) | `cancel_shutdown` / `shutdown` / `restart` / `sleep` / `get_running_processes` / `None` | **Yes** (`L93`) — gated at Stage 6 | **No** (`SystemSkill._execute_native` `L110-126` performs no confirmation check) |
| `browser.click` | **No** | `None` (falls back to `_execute_via_runtime`) | **No** | **No** |
| `uia.invoke_element` *(actual key: `uia.invoke`)* | `uia.invoke` (`L155`) | `invoke_element` | **No** | **Weak** (`UIASkill._is_confirmed` — flawed, no `DurableConfirmationStore`; see §8) |
| `uia.set_value` | Yes (`L156`) | `set_value` | **No** | **Weak** (`UIASkill._is_confirmed` — flawed, no `DurableConfirmationStore`; see §8) |

**Critical Gap Identified (`[FAILED]`):** `system.shutdown` (`L150`), `system.restart` (`L151`), `system.sleep` (`L152`), `uia.invoke` (`L155`), and `uia.set_value` (`L156`) are mapped in `INTENT_TO_ACTION` to destructive/consequential native actions, yet **none of them are in `_DESTRUCTIVE_INTENTS` (`core/agent_controller.py:92-102`)**. While `IntentRouter` currently routes natural-language power-off/restart phrases to `system.control` (`core/intent_router.py`), any request whose classified intent is `system.shutdown` or `system.restart` (e.g., LLM classification or structured API caller) **bypasses Stage 6 AND executes `SystemSkill._execute_native()` (`core/skills/system_skill.py:110-118`) with zero confirmation**.

### 4.3 Authorization Coverage Analysis

**[PARTIALLY VERIFIED]** Architecture note: `core/skills/base.py` has **no** `NativeSkill` base class or `Skill.execute_native()` method. Instead, `Skill` defines `execute(request, context)` (`core/skills/base.py:334`) and `_execute_via_runtime()` (`base.py:420`); domain skills (`BrowserSkill`, `FileSystemSkill`, `MemorySkill`, `SystemSkill`) define `_execute_native()` internally, while `UIASkill` implements its entire logic inside `execute()` (`core/skills/uia_skill.py:122`).

Inside `_execute_native()` across the native skills:
- **CancellationToken:** Checked before/during native execution (`filesystem_skill.py:65-73`, `browser_skill.py:79-87`, `system_skill.py:67-75`, `memory_skill.py:70-78`). `[VERIFIED]`
- **EmergencyStop:** **NOT checked** inside `FileSystemSkill`, `BrowserSkill`, `MemorySkill`, or `SystemSkill._execute_native()`, nor in `AgentController` Stage 7.5 (`agent_controller.py:1931-1971`) after request entry (`agent_controller.py:1536`). `[FAILED]`
- **Risk Level & DurableConfirmationStore:** **NOT checked** inside Stage 7.5 (`agent_controller.py:1931-1960`) or `_execute_native()`. `DurableConfirmationStore` is wired only to Stage 7.7/7.7a multi-step plan orchestration (`agent_controller.py:2338-4013`), whereas Stage 6 confirmation (`_is_confirmation_valid`, `agent_controller.py:4381-4411`) checks only `request.metadata["confirmed"]` and `confirmed_intent == intent_result.intent`. Furthermore, `ApplicationAgentSkill._handle_run_goal` (`core/skills/application_skill.py:179-182`) defines an auto-approving `def _confirm(...) -> True`. `[FAILED]`

### 4.4 Unmapped Intent Handling

**[VERIFIED]** When `_derive_skill_action()` (`core/agent_controller.py:827-921`) cannot derive an action (`L872-879`), it logs a warning and returns `None`, leaving `skill_request.action = None`. `BrowserSkill`, `FileSystemSkill`, `MemorySkill`, and `SystemSkill` then enter `_execute_via_runtime()`, while `VisionSkill` enters `_execute_via_runtime()` unconditionally (`vision_skill.py:32`).

---

## 5. Phase 26I — Stage 10 Authorization Analysis

**[FAILED]** Stage 10 (`core/agent_controller.py:4128-4165` and `_execute_stage10_direct`, `core/agent_controller.py:1401-1451`) does **NOT** apply per-step risk classification, `DurableConfirmationStore` confirmation, `EmergencyStop` checks, or central `AuditLog` entries to sub-steps:

1. `_execute_stage10_direct()` (`agent_controller.py:1417-1443`) delegates directly to `ORBITRuntime.execute_direct()` (`main.py:812+`) or `parser.parse()` -> `engine.run()` (`modules/task_automation.py:408-502`).
2. `ORBITRuntime.execute_direct()` plans workflows via `self.llm.plan_workflow(...)`, `self.planner.plan(...)`, or `NLPWorkflowParser`, and executes every generated step through `TaskAutomationEngine.run()`. Neither `execute_direct()` nor `TaskAutomationEngine.run()` consults `PermissionEngine`, `DurableConfirmationStore`, `EmergencyStop`, or `AgentController._DESTRUCTIVE_INTENTS`.
3. Consequently, **authorization occurs only once at the top level (Stage 6) on the coarse `IntentResult`**. If an unmapped, ambiguous, or benign-classified request (e.g., `"unknown"` or `"desktop.open"`) reaches Stage 10 and the planner/LLM emits consequential sub-steps (such as `filesystem:delete_file` or `system:shutdown`), those sub-steps execute without per-step Stage 6 or durable confirmation. The only sub-step guard in `TaskAutomationEngine._call_system` (`modules/task_automation.py:177-196`) is a CLI `input()` prompt solely for `"shutdown"` / `"restart"`, bypassed when `ORBIT_SKIP_CONFIRM` is set.
4. When `AgentLoop` is enabled for multi-step plans (`core/agent_controller.py:4132-4155`), `AgentLoop._execute_step_impl()` (`core/agent_loop.py:461-489`) calls `ctx.runtime.run(command)`, and `_request_confirmation()` (`core/agent_loop.py:511-522`) **auto-approves whenever `ctx.confirmation_fn is None`** (which is the case in `--run`, `--demo`, and `voice_engine.py`) and never uses `DurableConfirmationStore`.

---

## 6. Phase 26I — Atomic-Write Reliability Assessment

**[PARTIALLY VERIFIED]**

1. **`core/atomic_io.py` (`L19-35`):**
   - Signature: `atomic_replace(src: PathLikeStr, dst: PathLikeStr, max_retries: int = 5, base_delay: float = 0.02) -> None`.
   - Backoff: `delay = base_delay * (2 ** attempt)` (sleeps `0.02s`, `0.04s`, `0.08s`, `0.16s` across 4 sleeps / 5 attempts).
   - **Defect 1 (Broad Exception Handling):** `except (PermissionError, OSError):` (`core/atomic_io.py:30`) **does NOT exclude `FileNotFoundError`** (a subclass of `OSError`), causing missing source files to incur 5 wasted retries (~0.30s stall) before re-raising.
   - **Defect 2 (No Internal Temp Cleanup):** `atomic_replace()` contains no `finally` cleanup of `src` if all retries fail; cleanup is delegated to callers.
2. **Adoption Across the 4 Modified Stores:** All four target stores import `atomic_replace as _atomic_replace` from `core.atomic_io` and contain zero direct `os.replace()` calls:
   - `core/durable_confirmation_store.py:82, 200-210` (`[VERIFIED]` writes via `tempfile.mkstemp(dir=str(path.parent))`, `os.fdopen` + `json.dump`, `_atomic_replace`, and cleans up `tmp_path` in `except Exception: os.unlink(tmp_path)`).
   - `core/approval_state_store.py:76, 84-96` (`[VERIFIED]` same safe pattern with temp cleanup on exception).
   - `core/plan_execution_store.py:57, 72-87` (`[VERIFIED]` same safe pattern with temp cleanup on exception).
   - `core/dispatch_intent_engine.py:141, 564-571` (`[FAILED — Defect 3]` `DispatchIntentEngine._write_intent` closes `fd` in `finally`, then calls `_atomic_replace(tmp_path, path)` at `L571` **outside any `try/except` cleanup block** — if `_atomic_replace` raises after exhausting retries, the `.intent_tmp_*.json` file leaks on disk).
3. **Concurrent Readers:** Because temp files are created in the target directory, fully written and flushed/closed before `_atomic_replace()`, concurrent readers cannot observe half-written JSON in any of the 4 stores `[VERIFIED]`. *(Note: Two unrelated direct `os.replace()` calls remain outside Phase 26I's 4 stores at `core/external_api/oauth_manager.py:933` and `core/user_intelligence/storage.py:128`.)*

---

## 7. Phase 27A — UIASkill Production Integration

### 7.1 `ToolRegistry` Registration

**[PARTIALLY VERIFIED]** All 6 UIA tools are registered in `core/tool_registry.py:1091-1235`:
- `uia::discover_windows` (`RiskLevel.SAFE`, `L1137-1148`)
- `uia::inspect_window` (`RiskLevel.SAFE`, `L1150-1164`)
- `uia::inspect_element` (`RiskLevel.SAFE`, `L1166-1182`)
- `uia::set_focus` (`RiskLevel.SAFE`, `L1184-1199`)
- `uia::invoke_element` (`RiskLevel.DANGEROUS`, `L1201-1216`)
- `uia::set_value` (`RiskLevel.DANGEROUS`, `L1218-1234`)

**Gap:** Every handler (`core/tool_registry.py:1093-1135`) instantiates `adapter = UIAAdapter()` with `emergency_stop=None`, `approved_app_names=None`, and `audit_callback=None`, and `_uia_invoke_element_handler` (`L1121-1127`) / `_uia_set_value_handler` (`L1129-1135`) perform **zero confirmation checks** before invoking the adapter.

### 7.2 `SkillManager` Registration

**[FAILED — CRITICAL BLOCKER]** `UIASkill` is **NOT registered** in `core/skills/manager.py:_BUILTIN_SKILLS` (`L29-36`), which loads only `BrowserSkill`, `FileSystemSkill`, `SystemSkill`, `VisionSkill`, `MemorySkill`, and `ApplicationAgentSkill`. Searching `core/` and `main.py` confirms **zero imports or references to `UIASkill` or `core.skills.uia_skill` anywhere in production startup or runtime code**.

### 7.3 `AgentController` Routing

**[FAILED — CRITICAL BLOCKER]** While `INTENT_TO_ACTION` (`core/agent_controller.py:153-157`) maps `uia.discover`, `uia.inspect`, `uia.invoke`, `uia.set_value`, and `uia.set_focus`, searching `core/intent_router.py` and `core/decision_router.py` finds **zero** `uia` intents or routing rules. Consequently, normal natural-language commands cannot classify to `uia.*`, and even if injected artificially, `SkillManager` does not load `UIASkill`. **Conclusion: `UIASkill` is NOT reachable through the normal production runtime.**

### 7.4 Operation Risk Table

**[PARTIALLY VERIFIED]** From `core/skills/uia_skill.py` (`L122-300`) and `core/uia_adapter.py` (`L75-84, 951-970`):

| Operation | `UIA_OPERATION_RISK` (`uia_adapter.py:75-84`) | `ToolRegistry` Risk (`tool_registry.py`) | EmergencyStop Checked? | CancellationToken Checked? | Confirmation Gated? |
|---|---|---|---|---|---|
| `discover_windows` | `read_only` | `SAFE` | Adapter checks if wired *(not wired via `SkillContext`!)* | `UIASkill.execute` pre-check (`L126-135`); not passed to `adapter.discover_windows()` | N/A |
| `inspect_window` | `read_only` | `SAFE` | Same wiring gap | `UIASkill.execute` pre-check (`L126-135`); not passed to `adapter.inspect_window()` | N/A |
| `inspect_element` | `read_only` | `SAFE` | Same wiring gap | `UIASkill.execute` pre-check (`L126-135`); not passed to `adapter.inspect_element()` | N/A |
| `set_focus` | `low_risk` | `SAFE` | Same wiring gap | Checked in `UIASkill` (`L126`) & passed to `adapter.set_focus` (`L235`) | No |
| `invoke_element` | `consequential` | `DANGEROUS` | Same wiring gap | Checked in `UIASkill` (`L126`) & passed to `adapter.invoke_element` (`L255`) | Flawed (`UIASkill._is_confirmed` only; no `DurableConfirmationStore`) |
| `set_value` | `consequential` | `DANGEROUS` | Same wiring gap | Checked in `UIASkill` (`L126`) & passed to `adapter.set_value` (`L284`) | Flawed (`UIASkill._is_confirmed` only; no `DurableConfirmationStore`) |

---

## 8. Phase 27A — Confirmation Security Assessment

**[FAILED — CRITICAL SECURITY BLOCKER]** Tracing `invoke_element` and `set_value` in `core/skills/uia_skill.py:150-167, 369-402` and `core/agent_controller.py:1949-1960`:

1. **No `DurableConfirmationStore` Integration:** `UIASkill` never queries or consumes from `DurableConfirmationStore`. There is **no confirmation token ID, no TTL, and no single-use consumption** — an approved `confirmed=True` metadata/args payload can be **replayed indefinitely**.
2. **Optional Action & HWND Binding Bypass (`core/skills/uia_skill.py:391-401`):**
   - Line `393`: `if conf_action and ...` — if `confirmed_action` is omitted/empty, action binding is **skipped**.
   - Line `399`: `if conf_hwnd is not None and target_hwnd is not None and ...` — if `confirmed_hwnd` is omitted (`None`), HWND binding is **skipped**.
   - Thus a bare `metadata={"confirmed": True}` authorizes **any** `invoke_element` or `set_value` against **any** window HWND.
3. **No Locator / Value / Process Binding:** `_is_confirmed()` (`L369-402`) never binds confirmation to `locator` (`automation_id`, `name`, `control_type`), `value`, `window_title`, or `process_name`. Even when `confirmed_action` and `confirmed_hwnd` are supplied, a caller can freely swap the target control inside that window (e.g., `"Cancel"` -> `"Delete"` / `"Send"`) or swap the injected `value` under the same approval.
4. **Stage 7.5 Confirmation Dead-End (`core/agent_controller.py:1949-1960`):** When `UIASkill.execute()` returns `SkillResponse(success=False, data={"needs_confirmation": True, ...})` (`uia_skill.py:154-167`), `AgentController` Stage 7.5 does **not** inspect `needs_confirmation` or transition to `AgentState.WAITING_CONFIRMATION`; it marks `success = False` (`FAILED`).
5. **Untrusted UI Text Isolation:** Confirmed safe `[VERIFIED]` in code inspection (`UIASkill` checks `args.get("confirmed")` / `metadata.get("confirmed")`, not UI element strings), though audit records emitted by `UIAAdapter._audit` stay in an in-memory list (`audit_callback=None`) rather than NEMO's central hash-chained `AuditLog`.

---

## 9. Phase 27A — EmergencyStop and COM Safety

**[FAILED — CRITICAL BLOCKER]**

1. **EmergencyStop Wiring Gap (`core/skills/uia_skill.py:101-109`):**
   - `UIAAdapter._check_emergency_stop()` (`core/uia_adapter.py:951-956`) correctly fails closed when `self._emergency_stop` is active.
   - However, `UIASkill._get_adapter()` (`core/skills/uia_skill.py:104-108`) looks for `getattr(context, "emergency_stop", None)` or `getattr(context.runtime, "_emergency_stop", None)`. Neither exists in production: `SkillContext` (`core/skills/base.py:96-135`) has no `emergency_stop` attribute, `AgentController` Stage 7.5 (`core/agent_controller.py:1931-1940`) does not pass `self._emergency_stop` to `_SkillCtx`, and `ORBITRuntime` (`main.py`) has no `_emergency_stop` attribute. Similarly, `ToolRegistry` UIA handlers (`core/tool_registry.py:1093-1135`) construct `UIAAdapter()` with `emergency_stop=None`. (Mid-execution emergency stops are therefore invisible to `UIAAdapter`.)
2. **Banned UIA Library Imports Still Present (`core/uia_adapter.py:47-65`):**
   - Lines `49` and `57` still attempt `import uiautomation as _auto` and `import pywinauto` before falling back to `ctypes_uia` at line `65`. It only uses direct `ctypes` COM when neither banned library is installed.
3. **Live Action Backends Are Stubs (`core/uia_adapter.py:598-612`):**
   - `_CtypesUIABackend.invoke()` (`L598-602`), `set_value()` (`L604-607`), and `set_focus()` (`L609-612`) unconditionally **`return True`** without resolving the target element or calling `InvokePattern`, `ValuePattern`, or `SetFocus` COM methods.
4. **COM Threading & Pointer Leaks (`core/uia_adapter.py:319-324, 545-596`):**
   - `_CtypesUIABackend` calls `ole32.CoInitialize(None)` per thread without `CoUninitialize()` or STA/MTA mode (`CoInitializeEx`) checks, and `inspect_window_elements()` (`L545-596`) never calls `Release()` on `p_uia`, `p_root`, `p_walker`, or traversed `p_child`/`p_next` COM interface pointers.
5. **Bounds, Password Redaction & UAC/Secure Desktop (`core/uia_adapter.py`):**
   - `[VERIFIED]` Password controls detected (`get_CurrentIsPassword`, `PasswordEdit`, and password/pin keyword heuristics) with read value redacted (`None`), writes blocked, and audit fields redacted (`[REDACTED]` via `_sanitize_audit_dict`, `L157-170`); UAC / secure desktop windows (`consent.exe`, `logonui.exe`, `winlogon.exe`) blocked in `_check_security_boundaries` (`L965-970`); traversal bounded (`MAX_TREE_DEPTH=8`, `MAX_ELEMENTS=200`, `MAX_PROPERTY_LENGTH=500`, `MAX_WINDOWS_TO_DISCOVER=50`, `L69-72`).

---

## 10. Test and Regression Results

All 8 required pytest runs were executed directly (read-only) with verbatim outputs recorded below:

| # | Test Suite / Filter | Outcome | Exit Code | Verbatim Pytest Summary |
|---|---|---|---|---|
| 1 | `tests/test_phase26i_hardening.py` | `[VERIFIED]` Pass | `0` | `36 passed in 2.33s` |
| 2 | `tests/test_phase26b_native_skills.py` | `[VERIFIED]` Pass | `0` | `30 passed in 0.21s` |
| 3 | `tests/test_phase25d4i.py` | `[VERIFIED]` Pass | `0` | `64 passed in 0.95s` |
| 4 | `tests/test_phase27a_uia.py` | `[VERIFIED]` Pass | `0` | `57 passed in 0.19s` |
| 5 | `tests/test_phase17_validation.py` | `[FAILED]` 1 Fail | `1` | `1 failed, 103 passed in 17.39s` |
| 6 | `tests/test_phase23b_api_wiring.py` | `[FAILED]` 3 Fail | `1` | `3 failed, 8 passed in 6.85s` |
| 7 | `-k "dev1_4 or dev14"` | `[VERIFIED]` Pass | `0` | `129 passed, 7703 deselected in 32.65s` |
| 8 | `tests/test_release_candidate.py` | `[VERIFIED]` Pass | `0` | `215 passed in 11.89s` |

### Legacy Test Failures: Phase 17 and Phase 23B

1. **`tests/test_phase17_validation.py` (`1 failed, 103 passed`):**
   - `TestSecurityFinalAudit.test_shell_true_in_system_control_is_documented_last_resort` (`tests/test_phase17_validation.py:1033`): Fails on `assert "shell=True" in content` because Phase 26I removed `shell=True` from `modules/system_control.py`, rendering the legacy Phase 17 audit test obsolete.
2. **`tests/test_phase23b_api_wiring.py` (`3 failed, 8 passed`):**
   - `test_preconfirmed_execution_delegates_to_engine` (`tests/test_phase23b_api_wiring.py:417`): `assert "completed successfully" in resp.response` failed against actual `"External API operation 'restart_service' completed (HTTP 200).\n\nResult:\n  service: restarted"`.
   - `test_fallback_to_stage8_when_no_api_match` (`tests/test_phase23b_api_wiring.py:496`): `mock_runtime.run.assert_called_once_with("open my documents folder")` failed (`Expected 'run' to be called once. Called 0 times.`) because Phase 26I Stage 10 calls `runtime.execute_direct()` instead of `runtime.run()`.
   - `test_response_safety_untrusted_data` (`tests/test_phase23b_api_wiring.py:670`): `assert "completed successfully" in resp.response` failed against actual `"External API operation 'get_current_weather' completed (HTTP 200).\n\nResult:\n  payload: ...\n  cmd: ...\n  sql: ..."`.

*(Note: `test_phase27a_uia.py` passes `57 passed in 0.19s` using mocks/adapters, which masks the no-op `_CtypesUIABackend` action stubs and missing `SkillManager`/`IntentRouter`/`DurableConfirmationStore` production wiring.)*

---

## 11. Remaining Blockers

| Severity | Phase | File & Line | Blocker Description |
|---|---|---|---|
| **CRITICAL** | 27A | `core/uia_adapter.py:598-612` | `_CtypesUIABackend.invoke()`, `set_value()`, and `set_focus()` are no-op stubs returning `True` without performing Windows COM pattern calls. |
| **CRITICAL** | 27A | `core/skills/manager.py:29-36`, `core/intent_router.py` | `UIASkill` is omitted from `_BUILTIN_SKILLS` and `IntentRouter` has zero `uia.*` routes; unreachable via live NEMO runtime. |
| **CRITICAL** | 27A | `core/skills/uia_skill.py:151-167, 369-402`, `core/agent_controller.py:1949-1960` | `UIASkill._is_confirmed()` bypasses `DurableConfirmationStore` (no replay protection), makes `confirmed_action`/`confirmed_hwnd` optional, lacks `locator`/`value` binding, and Stage 7.5 drops `needs_confirmation` into `FAILED`. |
| **CRITICAL** | 26I | `core/agent_controller.py:1401-1451`, `main.py:812+`, `modules/task_automation.py:408-502` | Stage 10 `execute_direct()` / `TaskAutomationEngine.run()` executes multi-step sub-actions without per-step risk classification, `DurableConfirmationStore`, `EmergencyStop`, or central `AuditLog`. |
| **HIGH** | 26I | `core/agent_controller.py:150-152, 92-102`, `core/skills/system_skill.py:110-122` | `system.shutdown`, `system.restart`, `system.sleep`, `uia.invoke`, and `uia.set_value` are in `INTENT_TO_ACTION` but omitted from `_DESTRUCTIVE_INTENTS`; direct `system.shutdown`/`restart` bypasses Stage 6 and runs unconfirmed. |
| **HIGH** | 27A | `core/skills/uia_skill.py:104-108`, `core/agent_controller.py:1931-1940`, `core/tool_registry.py:1093-1135` | `EmergencyStop` is not passed through `SkillContext` / `ORBITRuntime._emergency_stop` / `ToolRegistry` handlers to `UIAAdapter`. Also `ToolRegistry` UIA handlers perform no confirmation checks for `uia::invoke_element` / `uia::set_value`. |
| **HIGH** | 26I | `core/agent_loop.py:486, 511-522` | `AgentLoop._execute_step_impl()` still calls `ctx.runtime.run()`, and `_request_confirmation()` auto-approves when `ctx.confirmation_fn is None`. |
| **MEDIUM** | 27A | `core/uia_adapter.py:47-65, 319-324, 545-596` | Banned `uiautomation` and `pywinauto` imports are still attempted at module load; COM pointers and per-thread `CoInitialize(None)` allocations are never released. |
| **MEDIUM** | 26I | `core/skills/vision_skill.py:32`, `core/skills/base.py:420-470` | `VisionSkill` (unconditionally) and unmapped intents (`desktop.close`, `browser.click`, `system.control` volume/brightness) still enter `_execute_via_runtime()` -> `runtime.run()`, bypassing `EmergencyStop`, `DurableConfirmationStore`, and `AuditLog`. |
| **MEDIUM** | 26I | `core/atomic_io.py:30`, `core/dispatch_intent_engine.py:571` | `atomic_replace()` retries `FileNotFoundError` under `OSError`; `DispatchIntentEngine._write_intent()` calls `_atomic_replace()` outside `try/except`, leaking temp files on failure. |
| **LOW** | 26I | `tests/test_phase17_validation.py:1033`, `tests/test_phase23b_api_wiring.py:417, 496, 670` | 4 legacy test assertions remain stale/failing after Phase 26I refactors. |

---

## 12. Phase 27B Readiness

**Phase 27B Readiness: `[FAILED]` (0 of 9 capabilities ready)**

Inspection of `core/uia_adapter.py` confirms that while `UIA_PATTERN_NAMES` (`L132-155`) declares standard UIA pattern IDs and `UIA_OPERATION_RISK` (`L80-81`) lists `"expand_collapse"` and `"select_item"`, **none** of the 9 Phase 27B capabilities have COM backend implementations or `UIASkill` dispatchers:

1. **Menu navigation (`Menu`/`MenuItem`):** Not implemented (no menu expansion / traversal / invoke sequence).
2. **Form filling (tab, fill, submit):** Not implemented (no multi-field orchestrator or per-step confirmation).
3. **List / ComboBox selection:** Not implemented (`"select_item"` in `UIA_OPERATION_RISK` and `SelectionPattern` / `SelectionItemPattern` IDs only; no method or COM vtable call).
4. **Table / Grid cell inspection and selection:** Not implemented (no `GridPattern` / `GridItemPattern` / `TablePattern` / `TableItemPattern` COM wrappers).
5. **Scrolling (vertical and horizontal):** Not implemented (no `ScrollPattern` / `ScrollItemPattern` COM wrappers).
6. **Expand / Collapse (TreeView, accordions):** Not implemented (`"expand_collapse"` in `UIA_OPERATION_RISK` and `10005` constant only; no method or COM call).
7. **Toggle controls (checkboxes, radio buttons):** Not implemented (no `TogglePattern` COM wrappers).
8. **Virtualized elements (off-screen realization):** Not implemented (no `ItemContainerPattern` / `VirtualizedItemPattern` `Realize()` COM wrappers).
9. **Asynchronous UIA events (wait for element):** Not implemented (no COM event handlers or bounded async wait loop).

---

## 13. Three Final Verdicts

- **DECISION A — PHASE 26I: `CONDITIONALLY ACCEPTED`**
  Phase 26I successfully eliminated all executable `shell=True` calls `[VERIFIED]`, unified Stage 7.5 native dispatch for 28 mapped intents `[VERIFIED]`, replaced direct `ORBITRuntime.run()` re-entry in Stage 10 with `execute_direct()` `[VERIFIED]`, and deployed `atomic_replace` across the 4 state stores `[PARTIALLY VERIFIED]`; **acceptance is strictly conditioned on** closing Stage 10 / `AgentLoop` sub-step authorization gaps, adding `system.shutdown`/`system.restart` to `_DESTRUCTIVE_INTENTS`, excluding `FileNotFoundError` in `atomic_io.py` + adding cleanup in `DispatchIntentEngine._write_intent`, migrating `VisionSkill`/unmapped intents off `_execute_via_runtime()`, and updating the 4 broken legacy assertions in `test_phase17_validation.py` and `test_phase23b_api_wiring.py`.

- **DECISION B — PHASE 27A: `NOT ACCEPTED`**
  Phase 27A cannot be accepted because `UIASkill` is unreachable in production (`SkillManager` and `IntentRouter` lack registration/routes), `_CtypesUIABackend.invoke()`/`set_value()`/`set_focus()` are no-op `return True` stubs with COM leaks and lingering `uiautomation`/`pywinauto` imports, `UIASkill._is_confirmed()` bypasses `DurableConfirmationStore` with optional action/HWND checks and no parameter binding, and `EmergencyStop` is disconnected from `UIAAdapter` in both `UIASkill` and `ToolRegistry`.

- **DECISION C — PHASE 27B: `NOT READY`**
  Phase 27B must not begin until Phase 27A's live COM action backend, production routing (`SkillManager` + `IntentRouter`), `DurableConfirmationStore` + parameter-bound confirmation flow, and `EmergencyStop` wiring are fixed and verified, as 0 of 9 Phase 27B UIA patterns/capabilities currently exist.
