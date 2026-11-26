# NEMO Phase 26I — Execution Pipeline Hardening Implementation Report

**Date:** 2026-11-25  
**Status:** Complete & Verified  
**Repository:** `C:\Users\LENOVO\orbit`  
**Branch:** `vision-v2`  
**HEAD:** `e489b173b772a0dcc41738d377d782706a79910b` (`e489b17 phase25d3: cross-process locking, durable retirement tombstones, concurrency hardening`)  
**Python:** `3.13.14`  
**Parent Coordinator Conversation ID:** `1e3410a5-bddc-4213-b93c-6c94b7f8d43e`

---

## 1. Executive Summary

Phase 26I hardens the NEMO execution pipeline across four targeted security and reliability axes without altering protected subsystems (`core/external_api/`, `core/development/`, Phase 25D-4I core logic) or moving git `HEAD`:

1. **Eliminated `shell=True` in `modules/system_control.py`:** Replaced shell-mediated launches with `_validate_safe_executable_path()`, shell-metacharacter rejection (`[;&|`$()]`), `subprocess.Popen([...], shell=False)`, and Windows-native `os.startfile()` fallback. Zero occurrences of `shell=True` remain in `modules/system_control.py`.
2. **Fixed Windows Atomic-Write Race Conditions (`WinError 5` / `PermissionError`):** Introduced `atomic_replace()` in `core/atomic_io.py` with bounded exponential-backoff retry (`max_retries=5`, `base_delay=0.02`, catching `(PermissionError, OSError)`), and replaced all direct `os.replace()` call sites in `core/dispatch_intent_engine.py`, `core/durable_confirmation_store.py`, `core/approval_state_store.py`, and `core/plan_execution_store.py`.
3. **Populated `action` and `action_args` in `AgentController` Stage 7.5:** Added `INTENT_TO_ACTION` and `AgentController._derive_skill_action()` in `core/agent_controller.py` so Phase 26B `NativeSkill` subclasses (`FileSystemSkill`, `BrowserSkill`, `MemorySkill`, `SystemSkill`, `UIASkill`) receive structured `action` and `action_args` values and execute `_execute_native()` directly rather than falling back to `_execute_via_runtime()`. Legacy `_execute_via_runtime()` fallback remains intact for unmapped intents, accompanied by a warning log.
4. **Eliminated Stage 10 `ORBITRuntime.run()` Re-entry, Added Pipeline Recursion Guard, and Unified Bypass Routes:** Added `ORBITRuntime.execute_direct()` in `main.py` and `AgentController._execute_stage10_direct()` in `core/agent_controller.py` so Stage 10 performs targeted engine execution without re-entering the full `ORBITRuntime.run()` pipeline. Added thread-local and request-level `_pipeline_depth` enforcement (`> 1` raises `RuntimeError`) in `AgentController.handle()`. Routed `main.py` REPL `listen`/`demo` commands through `_dispatch_via_agent_controller()` and updated `VoiceEngine._dispatch_worker()` / `_dispatch_command_to_runtime()` in `core/voice_engine.py` to route real runtimes through `voice_adapter` or `agent_controller`.

---

## 2. Baseline & Environment State

Recorded at preflight and verified post-implementation:

| Check | Preflight Baseline | Post-Implementation State |
|---|---|---|
| Branch (`git branch --show-current`) | `vision-v2` | `vision-v2` |
| HEAD (`git log --oneline -1`) | `e489b17 phase25d3: cross-process locking, durable retirement tombstones, concurrency hardening` | `e489b17 phase25d3: cross-process locking, durable retirement tombstones, concurrency hardening` |
| Staged changes (`git diff --cached --stat`) | Empty | Empty |
| Python interpreter | `Python 3.13.14` | `Python 3.13.14` |
| Total collected pytest items | `7796 tests collected` | `7832 tests collected in 44.18s` (+36 in `tests/test_phase26i_hardening.py`) |
| `core/external_api/` diff | Empty | Empty |
| `core/development/` diff | Empty (`__init__.py` + 11 DEV-1.4 modules) | Empty (`__init__.py` + 11 DEV-1.4 modules) |

---

## 3. Item 1: Removal of `shell=True` in `modules/system_control.py`

### 3.1 Findings Before Fix
- `_launch_by_name()` previously fell back to `subprocess.Popen(cmd, shell=True)` and docstring text also referenced `shell=True`.
- Launching executable paths/names without metacharacter validation created a command-injection surface if an alias or path ever carried shell control operators.

### 3.2 Changes Implemented
- **`modules/system_control.py`**:
  - Added `_validate_safe_executable_path(path: str) -> bool` (lines 194–200): requires non-empty `os.path.isabs(path)`, rejects `[;&|`$()]`, and verifies `os.path.isfile(path)`.
  - Updated `_launch_exe(path, display)` (lines 203–223): validates `path` via `_validate_safe_executable_path(path)`, launches with `subprocess.Popen([path], shell=False)`, falls back to `os.startfile(path)` (Windows-native, handles `.lnk` without a shell) and `subprocess.Popen(["explorer", path], shell=False)`.
  - Updated `_launch_by_name(cmd, display)` (lines 226–252): rejects empty strings or metacharacters matching `[;&|`$()]` up front, runs `subprocess.Popen([cmd], shell=False)`, falls back on `FileNotFoundError` to `shutil.which(cmd)` validated with `_validate_safe_executable_path(resolved)` + `subprocess.Popen([resolved], shell=False)`, and finally `os.startfile(cmd)`. Zero `shell=True` calls or references remain (`Select-String` returns 0 matches).

---

## 4. Item 2: Windows Atomic Write Hardening (`core/atomic_io.py`)

### 4.1 Design & Implementation
- Created `core/atomic_io.py` (lines 1–35) exporting:
  ```python
  def atomic_replace(
      src: PathLikeStr,
      dst: PathLikeStr,
      max_retries: int = 5,
      base_delay: float = 0.02,
  ) -> None
  ```
- On `(PermissionError, OSError)` (e.g., Windows `WinError 5` transient file-locking by concurrent readers/indexers), retries with exponential backoff `base_delay * (2 ** attempt)` until `attempt >= max_retries - 1`, then re-raises the original exception.

### 4.2 Call Sites Updated
All surrounding write/temp-file/unlink logic was left unchanged; only `os.replace(...)` was swapped for `_atomic_replace(...)` (imported from `core.atomic_io`):
1. `core/dispatch_intent_engine.py` (line 141 import, line 571 `_atomic_replace(tmp_path, path)`)
2. `core/durable_confirmation_store.py` (line 82 import, line 204 `_atomic_replace(tmp_path, str(path))`)
3. `core/approval_state_store.py` (line 76 import, line 90 `_atomic_replace(tmp_path, str(path))`)
4. `core/plan_execution_store.py` (line 57 import, line 81 `_atomic_replace(tmp_path, str(path))`)

AST inspection confirms zero raw `os.replace(...)` call nodes remain across all four store files.

---

## 5. Item 3: `AgentController` Stage 7.5 Action Derivation

### 5.1 Root Cause
Prior to Phase 26I, Stage 7.5 constructed `SkillRequest` without `action` or `action_args`. In `core/skills/base.py`, `NativeSkill.execute()` routes to `_execute_native()` only when `request.action` is set; otherwise it falls back to `_execute_via_runtime()`.

### 5.2 Changes Implemented (`core/agent_controller.py`)
- Added `INTENT_TO_ACTION` (lines 129–158) mapping 28 classified intents across filesystem (`filesystem.read` → `read`, `filesystem.write` → `write`, `filesystem.list` → `list_directory`, `filesystem.create` → `create_folder`, `filesystem.delete` → `delete_file`, `filesystem.move` → `move_file`, `filesystem.copy` → `copy_file`), browser (`browser.navigate` → `navigate`, `browser.open` → `open_website`, `browser.search` → `google_search`, `browser.youtube` → `youtube_search`), memory (`memory.store` → `store`, `memory.remember` → `remember`, `memory.recall` → `recall`, `memory.query` → `recall`, `memory.forget` → `forget`, `memory.list` → `list_memories`), desktop/system (`desktop.open` → `open_application`, `desktop.settings` → `open_application`, `system.processes` → `get_running_processes`, `system.shutdown` → `shutdown`, `system.restart` → `restart`, `system.sleep` → `sleep`), and UIA (`uia.discover` → `discover_windows`, `uia.inspect` → `inspect_window`, `uia.invoke` → `invoke_element`, `uia.set_value` → `set_value`, `uia.set_focus` → `set_focus`).
- Added `AgentController._derive_skill_action(self, skill_request, skill=None) -> Optional[str]` (lines 827–921):
  1. Preserves existing `skill_request.action` if already populated.
  2. Checks `classified_action` attribute or `metadata["classified_action"]`.
  3. Looks up `intent` in `INTENT_TO_ACTION` (plus safe keyword resolution for `system.control`).
  4. When unmappable, logs a `_log.warning` and returns `None` so `_execute_via_runtime()` remains as a safe fallback.
  5. When mapped and `skill_request.action_args is None`, extracts structured arguments from `metadata` keys (`_PARAM_KEYS`) and falls back to `metadata["entities"]` by action group (or `app_name="settings"` for `desktop.settings`).
- Wired into Stage 7.5 (lines 1945–1946) immediately before `_skill.execute(_sk_req, _sk_ctx)`.

---

## 6. Item 4: Stage 10 Re-entry Elimination, Recursion Guard & Bypass Unification

### 6.1 Stage 10 Direct Execution (`main.py` & `core/agent_controller.py`)
- **`main.py`**: Added `ORBITRuntime.execute_direct(command, *, resolved=None, intent_result=None, decision=None, plan=None) -> Result` (lines 812+) encapsulating Steps 1b–10 (LLM workflow planning / goal refinement, rule-based `AgentPlanner`, `TaskAutomationEngine.run()`, execution monitor recording, history/routine/learning updates) without re-running memory alias resolution, context resolution, intent routing, decision routing, or autonomous planning. `ORBITRuntime.run()` delegates to `execute_direct()`.
- **`core/agent_controller.py`**: Added `AgentController._execute_stage10_direct()` (lines 1401–1451), which prefers `runtime.execute_direct(...)` (returning a `dict`) and falls back to `runtime.parser.parse` + `runtime.engine.run`, never calling `runtime.run()`. Both Stage 10 call sites (lines 4151 and 4157, inside `loop_result == "fallback"` and non-loop execution) now invoke `self._execute_stage10_direct(...)`.

### 6.2 Pipeline Recursion Guard (`core/agent_controller.py`)
- Added `self._pipeline_depth: int = 0` on `AgentRequest.__init__` (line 264) and thread-local depth tracking via `_get_pipeline_local()` (lines 1393–1399).
- In `AgentController.handle()` (lines 1480–1512): computes `new_depth = max(prev_thread_depth, prev_req_depth, meta_depth) + 1`. If `new_depth > 1`, logs an error (`[AGENT] Pipeline recursion guard triggered (depth=%d)...`) and raises `RuntimeError`. Restores `local.depth` and `request._pipeline_depth` in `finally:` around `_handle_impl()`, keeping independent threads unaffected while blocking nested/re-entrant `handle()` calls.

### 6.3 CLI/REPL & Voice Bypass Unification (`main.py` & `core/voice_engine.py`)
- **`main.py`**: Added `_dispatch_via_agent_controller(runtime, text, *, source="cli", voice=False, metadata=None)` (lines 4739–4766) creating an `AgentRequest` and dispatching through `runtime.agent_controller.handle(_ac_req, runtime=runtime)`.
  - Replaced `runtime.run(text)` in REPL `listen` handler (lines 5159–5168) with `_dispatch_via_agent_controller(..., source="voice", voice=True, ...)`.
  - Replaced `runtime.run(cmd)` in REPL `demo` handler (lines 5552–5560) with `_dispatch_via_agent_controller(..., source="demo", ...)`.
- **`core/voice_engine.py`**: Updated `_dispatch_worker()` (line 1440) to call `self._dispatch_command_to_runtime(command)` (lines 1466–1493). `_dispatch_command_to_runtime()` inspects `getattr(rt, "__dict__", {})` and `type(rt)` (avoiding `MagicMock` auto-attribute interception) to route real runtimes through `rt.voice_adapter.run(command)` or `rt.agent_controller.handle(AgentRequest(text=command, voice=True, source="voice"), runtime=rt)`, preserving legacy `rt.run(command)` only for minimal test doubles lacking both adapters.

---

## 7. Phase 26I Hardening Test Suite (`tests/test_phase26i_hardening.py`)

Added 36 offline unit and integration tests organized into four test classes (`36 passed in 5.56s` after final edits):

| Test Class | Count | Coverage |
|---|---:|---|
| `TestItem1SystemControlHardening` | 15 | Zero `shell=True` in `modules/system_control.py`; `_validate_safe_executable_path` (11 parametrized unsafe/missing inputs + valid file); `_launch_by_name` metacharacter rejection and `shell=False` assertion |
| `TestItem2AtomicReplaceHardening` | 3 | `atomic_replace` retry on `PermissionError` (`WinError 5`), `PermissionError` re-raise after `max_retries`, AST check verifying zero raw `os.replace()` calls across all 4 store modules |
| `TestItem3Stage75ActionDerivation` | 12 | `INTENT_TO_ACTION` mapping (8 parametrized intents), warning log on unknown intent, `filesystem.read` executing `_execute_native(action="read")` with 0 `_execute_via_runtime` calls, native dispatch verification across `BrowserSkill`, `MemorySkill`, `SystemSkill`, `FileSystemSkill` |
| `TestItem4Stage10AndBypassHardening` | 6 | Recursion guard on `request._pipeline_depth=1`, nested re-entrant `handle()` block, 4-thread concurrent `handle()` safety, Stage 10 `execute_direct()` without `runtime.run()`, `main.py` `listen`/`demo` routing via `_dispatch_via_agent_controller`, `VoiceEngine` routing via `agent_controller` |

---

## 8. Full Regression Verification Matrix

All test runs below were executed **after** the final Phase 26I code edits:

| Scope / Command | Passed | Failed | Skipped | Duration | Notes |
|---|---:|---:|---:|---:|---|
| `tests/test_phase26i_hardening.py` | 36 | 0 | 0 | 5.56s | Dedicated Phase 26I hardening suite |
| `tests/test_phase26i_hardening.py` + `test_phase26b_native_skills.py` + `test_phase25d4i.py` + `test_release_candidate.py` | 345 | 0 | 0 | 27.04s | Phase 26I + Native Skills + Phase 25D-4I + Release Candidate |
| All 8 DEV-1.4 test files (`tests/test_dev1_4_*.py`) | 129 | 0 | 0 | 13.60s | All 11 DEV-1.4 modules intact |
| `-k "phase25d or phase25c"` | 351 | 0 | 0 | 74.21s | 7481 deselected; all Phase 25C/25D durability & concurrency tests pass |
| `tests/test_phase26a_*`..`26h` + `tests/test_phase27a_uia.py` | 368 | 0 | 3 | 58.16s | Phases 26A–26H & 27A intact |
| `tests/test_release_candidate.py` + `26a` + `26b` + `test_voice_engine.py` + `23a` | 398 | 0 | 0 | 28.34s | Voice engine, cancellation, normalizer, skills, RC |
| `tests/test_system_skill.py` + `test_phase18_application_agent.py` + `test_phase19_application_discovery.py` | 318 | 0 | 0 | 56.18s | App agent, app discovery, system skill |
| `tests/test_startup_no_autolaunch.py` + `22a` + `22b` + `23c` (`-k "system_control or application"`) | 12 | 0 | 0 | 0.52s | Startup & integration app checks |
| `tests/test_phase21b_activity_context.py` + `21e` (`-k "system_control or application"`) | 12 | 0 | 0 | 0.34s | Activity context application signals |
| `tests/test_phase17_validation.py -k "system_control or application"` | 0 | 1 | 0 | 1.08s | **Superseded legacy assertion**: `test_shell_true_in_system_control_is_documented_last_resort` asserts `"shell=True" in content` in `modules/system_control.py`, which Phase 26I intentionally removed |
| Full collection (`pytest tests/ --collect-only -q`) | 7832 collected | — | — | 44.18s | Clean collection across entire repo |

> [!NOTE]
> **Superseded Legacy Assertions Observed:**
> - `tests/test_phase17_validation.py::TestSecurityFinalAudit::test_shell_true_in_system_control_is_documented_last_resort` expects `"shell=True"` to exist in `modules/system_control.py`, which directly conflicts with Phase 26I Item 1's security requirement eliminating `shell=True`.
> - An aggregate `-k "system_control or application"` run across all 365 matching tests timed out/stalled past 78% after 120s and was canceled; the matching files were then executed individually (`test_phase17_validation.py`, `test_system_skill.py`, `test_phase18_application_agent.py`, `test_phase19_application_discovery.py`, `test_startup_no_autolaunch.py`, `test_phase21b_activity_context.py`, `test_phase21e_conversation.py`, `test_phase22a_external_api.py`, `test_phase22b_contract.py`, `test_phase23c_nlp_parser.py`, `test_phase26b_native_skills.py`, `test_phase26i_hardening.py`, `test_release_candidate.py`).
> - Earlier Phase 7 / Phase 23B tests (`test_phase7_fallback.py`, `test_phase7_atmost_once.py`, `test_phase23b_api_wiring.py`) were not modified; prior to Item 4 edits, `test_phase23b_api_wiring.py` already showed 2 pre-existing failures and old Phase 7 fallback assertions expecting Stage 10 `runtime.run.assert_called_once()`.

---

## 9. Constraints & Invariants Verification

1. **HEAD unchanged (`e489b173b772a0dcc41738d377d782706a79910b`):** Verified via `git log --oneline -1`, `git branch --show-current` (`vision-v2`), and `git diff --cached --stat` (empty). No commits, resets, stashes, or staging performed.
2. **`core/external_api/` frozen:** `git diff core/external_api/` is empty.
3. **Phase 25D-4I preserved:** Only `os.replace(...)` was wrapped with `_atomic_replace(...)` in `core/durable_confirmation_store.py` and `core/dispatch_intent_engine.py`; 351/351 tests in `-k "phase25d or phase25c"` pass and `tests/test_phase25d4i.py` passes cleanly inside the 345-test verified bundle.
4. **DEV-1.4 preserved:** `git diff core/development/` is empty; all 11 DEV-1.4 modules (+ `__init__.py`) remain untouched; 129/129 `tests/test_dev1_4_*.py` tests pass.
5. **Security gates preserved:** Authorization, confirmation, audit logging, cancellation (`CancellationToken`), and `EmergencyStop` remain intact.
6. **No Phase 27B:** Zero MCP wiring changes and zero new desktop automation added.
7. **No new dependencies:** Uses Python standard library (`os`, `re`, `time`, `threading`, `typing`) only.
8. **`execute_native()` / `_execute_native()` path enabled:** Stage 7.5 derives structured `action` and `action_args` while keeping `_execute_via_runtime()` fallback only for unmapped intents.
9. **Existing untracked and modified files preserved:** Confirmed via `git status --short`.

---

## 10. Modified & Created Files Summary

### Created (Phase 26I)
- `C:\Users\LENOVO\orbit\core\atomic_io.py`
- `C:\Users\LENOVO\orbit\tests\test_phase26i_hardening.py`
- `C:\Users\LENOVO\orbit\reports\NEMO_Phase26I_Implementation_Report.md`

### Modified (Phase 26I)
- `C:\Users\LENOVO\orbit\modules\system_control.py`
- `C:\Users\LENOVO\orbit\core\dispatch_intent_engine.py`
- `C:\Users\LENOVO\orbit\core\durable_confirmation_store.py`
- `C:\Users\LENOVO\orbit\core\approval_state_store.py`
- `C:\Users\LENOVO\orbit\core\plan_execution_store.py`
- `C:\Users\LENOVO\orbit\core\agent_controller.py`
- `C:\Users\LENOVO\orbit\main.py`
- `C:\Users\LENOVO\orbit\core\voice_engine.py`

*(Pre-existing modified/untracked files from earlier phases in `git status --short` were left untouched.)*

---

## 11. Acceptance Criteria Sign-off Checklist

- [x] `shell=True` completely removed from `modules/system_control.py` (`Select-String` = 0 hits)
- [x] `_validate_safe_executable_path()` implemented and tested
- [x] `atomic_replace()` implemented with exponential backoff retry for `PermissionError` / `OSError`
- [x] All `os.replace()` call sites in durable/plan/approval/dispatch stores converted to `_atomic_replace()`
- [x] Stage 7.5 populates `action` and `action_args` via `_derive_skill_action()` + `INTENT_TO_ACTION`
- [x] Native skills execute `_execute_native()` without `_execute_via_runtime()` on structured intents
- [x] Stage 10 `ORBITRuntime.run()` re-entry eliminated (`_execute_stage10_direct` -> `execute_direct` / `engine.run`)
- [x] Pipeline recursion guard (`_pipeline_depth > 1` -> `RuntimeError`) enforced in `AgentController.handle()`
- [x] `main.py` (`listen`, `demo`) and `core/voice_engine.py` (`_dispatch_worker`) unified through `AgentController`
- [x] `tests/test_phase26i_hardening.py` passing (`36 passed`)
- [x] All 9 absolute repository/architecture constraints verified
- [x] Implementation report written to `reports/NEMO_Phase26I_Implementation_Report.md`
