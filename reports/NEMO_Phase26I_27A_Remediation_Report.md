# NEMO Phase 26I & Phase 27A Remediation Report

**Repository:** `C:\Users\LENOVO\orbit`  
**Branch:** `vision-v2`  
**HEAD:** `e489b173b772a0dcc41738d377d782706a79910b` (unchanged; zero staged commits)  
**Date:** 2026-11-26  

---

## 1. Executive Summary

Both **Phase 26I (Execution Governance Closure)** and **Phase 27A (Windows UI Automation Remediation)** have been implemented and verified without modifying frozen directories (`core/external_api/` or `core/development/`) or violating any git/dependency constraints.

- **Execution Governance (Milestone 1):** Closed runtime re-entry, unguarded multi-step execution, auto-approval fallbacks, `ORBIT_SKIP_CONFIRM` bypasses, missing `EmergencyStop` propagation, and unmapped fail-open defaults across `AgentController`, `AgentLoop`, `TaskAutomationEngine`, `ToolRegistry`, `ApplicationSkill`, and all five production native skills (`BrowserSkill`, `FileSystemSkill`, `MemorySkill`, `SystemSkill`, `VisionSkill`).
- **Windows UI Automation (Milestone 2):** Replaced UIA stubs with a real `ctypes`/`pywin32` COM backend (`_CtypesUIABackend` in `core/uia_adapter.py`) with zero third-party UIA dependencies (`uiautomation`, `pywinauto`, `comtypes` absent), registered `UIASkill` in `SkillManager`, mapped all six `uia.*` intents in `IntentRouter`, `DecisionRouter`, and `AutonomousPlanner`, hardened `UIASkill` and `ToolRegistry` UIA handlers with shared `EmergencyStop`, `CancellationToken`, and fail-closed confirmation gates (both `DurableConfirmationStore` single-use binding consumption and strict action/HWND-bound confirmation), propagated `WAITING_CONFIRMATION` cleanly through `AgentController` Stage 7.5/11/12, and verified live UIA inspection and focus against Windows 11 Notepad.
- **Atomic I/O & Stale Tests (Milestone 3):** Hardened `atomic_replace()` in `core/atomic_io.py` to retry only transient sharing/permission errors, fail fast on `FileNotFoundError`, and clean up orphaned temporary source files without touching destination files. Updated stale tests in `tests/test_phase17_validation.py` and `tests/test_phase23b_api_wiring.py` to match Phase 25B/26I hardened contracts.

---

## 2. Milestone 1 — Execution Governance Closure

### M1.1 Destructive Intents & Fail-Closed Risk Classification
- **`core/agent_controller.py` (`_DESTRUCTIVE_INTENTS`, lines 92–108):** Includes `"system.control"`, `"system.shutdown"`, `"system.restart"`, `"system.sleep"`, `"uia.invoke"`, `"uia.invoke_element"`, and `"uia.set_value"` alongside filesystem, process, and coding destructive intents.
- **`core/tool_registry.py` (`classify_action_risk` & UIA definitions, lines 1320–1375):**
  - `uia::invoke_element` and `uia::set_value` are registered with `RiskLevel.DANGEROUS`.
  - `uia::discover_windows`, `uia::inspect_window`, `uia::inspect_element`, and `uia::set_focus` are `RiskLevel.SAFE`.
  - Unmapped actions passed to `classify_action_risk()` fail closed to `RiskLevel.DANGEROUS`, never `RiskLevel.SAFE`.

### M1.2 AgentLoop Confirmation & Cancellation/EmergencyStop Enforcement
- **`core/agent_loop.py` (`_request_confirmation`, lines 550–565):** Fails closed (`return False`) when `ctx.confirmation_fn is None` or when `confirmation_fn` raises an exception.
- **`core/agent_loop.py` (`_step_requires_confirmation`, lines 522–548):** Consults planner flag, `_DANGEROUS_ACTIONS`, `ORBIT_REGISTRY` (`DANGEROUS`/`CRITICAL`), and regex fallback.
- Step execution checks `EmergencyStop` and `CancellationToken` before executing steps.

### M1.3 Stage 10 / `execute_direct()` & `TaskAutomationEngine` Authorization
- **`main.py` (`ORBITRuntime.execute_direct`, lines 821–900):** Enforces `self.emergency_stop.check()` at entry and executes direct plans without re-entering Stage 1–5 routing/planning.
- **`modules/task_automation.py` (`_classify_and_guard_step` & `_call_system`, lines 388–483):**
  - Removed the `ORBIT_SKIP_CONFIRM` bypass (`0` occurrences remain in `modules/task_automation.py`).
  - `_call_system()` invokes `self._classify_and_guard_step(action, args=params, module="system")` prior to dispatching any `system_control` call, checking `EmergencyStop`, `CancellationToken`, `ToolRegistry` risk classification, `DurableConfirmationStore` confirmation context, and `AuditLog`.

### M1.4 Removal of `_execute_via_runtime()` from Production Skills
- Removed `_execute_via_runtime()` calls from all five production skills:
  - `core/skills/browser_skill.py`
  - `core/skills/filesystem_skill.py`
  - `core/skills/memory_skill.py`
  - `core/skills/system_skill.py`
  - `core/skills/vision_skill.py` (`VisionSkill.execute_native`, lines 51–61, returns `NOT_IMPLEMENTED` after entry `EmergencyStop` and `CancellationToken` checks)
- Security grep confirms `0` occurrences of `_execute_via_runtime` across all five files.

### M1.5 Shared `EmergencyStop` Propagation
- **`main.py` (lines 173–183):** Instantiates a single `self.emergency_stop = EmergencyStop()`, passes it to `TaskAutomationEngine(emergency_stop=self.emergency_stop)`, and binds it to `ORBIT_REGISTRY.bind_emergency_stop(self.emergency_stop)`.
- **`core/agent_controller.py` (line 1985):** Propagates `emergency_stop=self.emergency_stop` into `SkillContext` when invoking skills at Stage 7.5.

### M1.6 ApplicationSkill Confirmation Hardening
- **`core/skills/application_skill.py` (`_handle_run_goal`, lines 183–192):** Replaced dummy `lambda: True` auto-confirmation with `meta.get("confirmation_fn")` (`None` by default, failing closed when absent).

---

## 3. Milestone 2 — Windows UI Automation (Phase 27A) Remediation

### M2.1–M2.7 Core UIA COM Backend & Routing Integration
- **`core/uia_adapter.py` (`_CtypesUIABackend`, lines 286–310+):** Direct Windows UIA COM implementation using `ctypes` and `pywin32` only (`uiautomation`, `pywinauto`, and `comtypes` have `0` imports).
  - `_is_emergency_stop_active()` (lines 271–283) evaluates `is_active() is True`, `is_set() is True`, or `active is True` so unit-test mocks do not spuriously trip EmergencyStop while real `EmergencyStop` triggers are strictly enforced before entry, during BFS tree traversal, and after COM calls.
  - Note: Synchronous Win32 COM calls block the calling thread until COM returns.
- **Skill & Intent Routing:**
  - `UIASkill` registered in `core/skills/manager.py` (`_BUILTIN_SKILLS`).
  - All 6 UIA intents (`uia.discover_windows`, `uia.inspect_window`, `uia.inspect_element`, `uia.set_focus`, `uia.invoke_element`, `uia.set_value`) registered in `core/intent_router.py` (`INTENT_REGISTRY`, lines 111–116), mapped to `"uia"` engine / `"none"` provider / `requires_planner=False` in `core/decision_router.py` (lines 91, 118–123, 152–157, 184–189), and weighted (`"uia": 1.5`) in `core/autonomous_planner.py` (line 142).

### M2.8 `UIASkill` Security & Confirmation Closure (`core/skills/uia_skill.py`)
- **`_resolve_emergency_stop()` & `_get_adapter()` (lines 102–125):** Resolves shared `EmergencyStop` from `context.emergency_stop` or `context.runtime.{emergency_stop, _emergency_stop}` and binds it onto both `UIAAdapter` and `_backend`.
- **Entry Guard (lines 142–164):** Checks `CancellationToken` and `_is_emergency_stop_active(estop)` on `execute()` entry before dispatching any UIA action.
- **Consequential Confirmation Gate (lines 178–197, `_is_confirmed`):**
  - Path A: When `binding_id` is supplied, requires `plan_id`, `step_id`, and `operation_fingerprint` and consumes single-use binding via `DurableConfirmationStore.consume()` (plus matching action/hwnd).
  - Path B: Requires `type(confirmed) is bool and confirmed is True` **and** non-empty matching `confirmed_action` **and** integer-matching `confirmed_hwnd`; bare `confirmed=True` is rejected fail-closed.
  - Denial returns `SkillResponse(success=False, data={"needs_confirmation": True, "requires_confirmation": True, "action": ..., "hwnd": ..., "reason": ..., "confirmation_prompt": ...})`.

### M2.9 `AgentController` Stage 7.5 / 11 / 12 Confirmation Propagation (`core/agent_controller.py`)
- **Stage 7.5 (lines 2006–2019):** Detects `_sk_resp.data.get("needs_confirmation")` on failed skill responses, sets `_skill_needs_confirmation = True`, preserves `_skill_confirmation_data`, sets `execution_summary["status"] = "needs_confirmation"`, and preserves `execution_summary["confirmation_prompt"]`.
- **Stage 11 & 12 (lines 4283–4360):** Maps `_skill_needs_confirmation` to `final_state = AgentState.WAITING_CONFIRMATION`, `success = True`, `needs_confirmation = True`, `response_text = confirmation_prompt`, and attaches `needs_confirmation`, `requires_confirmation`, `pending_intent`, `pending_action`, and `pending_hwnd` to `AgentResponse.metadata`.

### M2.10 `ToolRegistry` UIA Handlers (`core/tool_registry.py`)
- Added `ToolRegistry._emergency_stop`, `bind_emergency_stop()`, and `emergency_stop` property (wired by `main.py` lines 181–182).
- `_make_uia_adapter()` (lines 1141–1146) binds shared `EmergencyStop`; `_require_uia_confirmation()` (lines 1148–1197) enforces the same dual Path A (`DurableConfirmationStore.consume`) / Path B (strict `bool` + `confirmed_action` + `confirmed_hwnd`) fail-closed gate for `_uia_invoke_element_handler` and `_uia_set_value_handler`, after explicit `_check_emergency_stop()` and `_check_cancellation()`.

### M2.11 Live Windows 11 Notepad UIA Smoke Test
Executed against a live Windows 11 Notepad process (cleanly terminated afterward; verified zero `Notepad` processes remaining):
- `UIAAdapter.is_available()`: `True`
- `discover_windows()`: Found `UIAWindowInfo(hwnd=134938, process_id=16636, process_name='Notepad.exe', window_title='Untitled - Notepad', class_name='Notepad', ...)`
- `inspect_window(134938, max_depth=3)`: Returned `ELEMENT_COUNT: 38`, including `Window`, `Pane`, `TitleBar`, and `Document 'Text editor'` (`class_name='RichEditD2DPT'`, `['ValuePattern']`)
- `set_focus(134938, UIALocator(hwnd=134938, name='Text editor', index=0))`: Returned `{'success': True, 'action': 'set_focus', 'hwnd': 134938, ...}`

---

## 4. Milestone 3 — Atomic I/O Hardening & Stale Test Alignment

### M3.1 `core/atomic_io.py` (`atomic_replace`, lines 23–74)
- Validates `max_retries >= 1`.
- Raises `FileNotFoundError` immediately on missing `src` with zero retries.
- Retries only `PermissionError` or transient sharing `OSError` (`winerror in {5, 32}` or `errno in {EACCES, EPERM, EBUSY}`) with exponential backoff (`base_delay * (2 ** attempt)`).
- Calls `_cleanup_orphaned_src(src)` to unlink orphaned temp `src` without modifying `dst` when non-transient errors occur or retries are exhausted.

### M3.2–M3.3 Stale Test Updates
- `tests/test_phase17_validation.py::test_shell_true_in_system_control_is_documented_last_resort`: Updated to assert `"shell=True" not in content` and `"shell=False" in content` matching `modules/system_control.py`.
- `tests/test_phase23b_api_wiring.py`:
  - `test_preconfirmed_execution_delegates_to_engine` and `test_response_safety_untrusted_data`: Updated expected response text assertions to Phase 25B `"completed"` + operation ID (`"restart_service"`, `"get_current_weather"`).
  - `test_fallback_to_stage8_when_no_api_match`: Updated to verify `mock_runtime.execute_direct.assert_called_once()` and `mock_runtime.run.assert_not_called()` per Phase 26I Stage 10 governance.

---

## 5. Post-Final-Edit Verification Results

| Check / Suite | Command / Scope | Result | Exit Code |
| :--- | :--- | :--- | :---: |
| Core & Remediation Pytest Suite | `tests/test_phase26i_hardening.py`, `test_phase26b_native_skills.py`, `test_release_candidate.py`, `test_agent_loop.py`, `test_phase24_fixes.py`, `test_phase27a_uia.py`, `test_skill_manager.py`, `test_phase7_lifecycle.py`, `test_phase7_performance.py`, `test_phase17_validation.py`, `test_phase23b_api_wiring.py` | **526 passed, 1 skipped** in 49.79s | 0 |
| DEV-1.4 & Phase 25C/25D Filter | `python -m pytest tests/ -k "dev1_4 or dev14 or phase25d or phase25c" -q --tb=short` | **480 passed**, 7377 deselected in 70.99s | 0 |
| Intent Router Suite | `python tests/test_intent_router.py` | **ALL 213 TESTS PASSED** | 0 |
| Autonomous Planner Suite | `python tests/test_autonomous_planner.py` | **ALL 867 TESTS PASSED** | 0 |
| Agent Controller Suite | `python tests/test_agent_controller.py` | **29 passed** in 15.03s | 0 |
| Full Pytest Collection | `python -m pytest --collect-only -q` | **7857 tests collected** in 39.62s | 0 |

*Note on the 1 skip:* `tests/test_phase27a_uia.py::test_live_inspect_existing_window` skips cleanly when `discover_windows()` yields 0 eligible top-level windows in a non-interactive desktop session; live Windows UIA functionality was additionally validated via the Notepad smoke test above.

---

## 6. Security & Git Integrity Invariants

Verified after all edits:
- **Git Branch & HEAD:** `vision-v2` at `e489b173b772a0dcc41738d377d782706a79910b` (0 commits created; `git diff --cached --stat` empty).
- **Frozen Directories:** `git status --short -- core/external_api core/development` shows only pre-existing untracked `?? core/development/` with zero modifications inside either `core/external_api/` or `core/development/`.
- **`_execute_via_runtime` in 5 production skills:** `0` matches across `browser_skill.py`, `filesystem_skill.py`, `memory_skill.py`, `system_skill.py`, `vision_skill.py`.
- **`ORBIT_SKIP_CONFIRM` in `modules/task_automation.py`:** `0` matches.
- **Forbidden UIA dependencies in `core/uia_adapter.py`:** `0` imports of `uiautomation`, `pywinauto`, or `comtypes`.
- **`shell=True` in `modules/system_control.py`:** `0` matches.

---

## 7. Known Pre-Existing Gaps & Limitations

1. **`tests/test_decision_router.py` pre-existing unmapped intents:** Fails independently due to pre-existing unmapped `application.*` (7 intents) and `presence.*` (2 intents) in `INTENT_REGISTRY` vs `DecisionRouter`. All 6 newly added `uia.*` intents pass `DecisionRouter` mapping and coverage checks (`core/decision_router.py` lines 118–123, 152–157, 184–189).
2. **Synchronous Win32 COM Blocking:** `_CtypesUIABackend` COM calls block the calling Python thread until Win32 COM returns (`EmergencyStop` is enforced prior to entry, during BFS steps, and after COM return).
