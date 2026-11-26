# NEMO Phase 27B.1 — Core Contracts, UIA Worker Process & Interaction Engine Implementation Report

**Date:** 2026-11-26  
**Branch:** `vision-v2`  
**Pre-Task HEAD:** `e489b173b772a0dcc41738d377d782706a79910b`  
**Post-M5 Commit:** `f58b3629cb3d6eb02e5ad0860dfd659cf7992c4a`  
**Platform:** Windows (`win32`), Python `3.13.14`, `pywin32`, `ctypes` (`UIAutomationCore.dll`)  
**Status:** Complete & Verified

---

## 1. Executive Summary

Phase 27B.1 delivers NEMO's out-of-process Windows UI Automation (UIA) architecture approved in Phase 27B.0 (Decisions 1–5, Q1–Q5):

1. **Core Contracts (`core/uia_contracts.py`):** Immutable, JSON-serializable `UIAOperationRequest`, `UIALocator` (extending Phase 27A with `require_unique=True`, `runtime_id`, `parent_scope`, `process_name`, `expected_window_title`), `UIAOperationResult` (enforcing `may_have_mutated=True` whenever `status == INDETERMINATE` and `verified_state` on `SUCCESS`), `MutationDispatchState`, and parent-only `AuthContext` that raises `UIAIPCSerializationError` if serialized.
2. **COM Definitions & Capability Probe (`core/uia_com_defs.py`):** Centralized CLSIDs/IIDs, UIA pattern/property IDs, HRESULT helpers, vtable index tables, `read_bstr_call` / `release_com` memory safety helpers, and `UIACapabilityProbe` (`IUIAutomationElement::GetCurrentPattern` + `QueryInterface` verification with guaranteed `Release`).
3. **Dedicated MTA Worker Process & Supervisor (`core/uia_worker.py`, `core/uia_worker_client.py`, `core/uia_worker_protocol.py`, `core/uia_worker_supervisor.py`):**
   - Lazy-started single persistent worker (`python -m core.uia_worker --bootstrap-handle <int>`), recycled every 1,000 idle operations (Q2).
   - Dedicated MTA COM thread (`CoInitializeEx(None, COINIT_MULTITHREADED)`) decoupled from pipe/control I/O thread so `HEARTBEAT`, `CANCEL`, and `SHUTDOWN` remain responsive even during hung COM calls.
   - Fail-closed startup validation: denies Session 0 (`session_id < 1`), non-`WinSta0\Default` desktops (rejects `winlogon`, `screen-saver`, `disconnect`), and `SYSTEM` mandatory integrity (`>= 0x4000`).
   - Hardened IPC: User-SID-only DACL Named Pipe with `PIPE_REJECT_REMOTE_CLIENTS`, inherited anonymous bootstrap pipe handle (no env vars or CLI secrets), 32-byte startup nonce verified with `hmac.compare_digest`, authoritative PID verification via `GetNamedPipeClientProcessId` / `GetNamedPipeServerProcessId`, and `MAX_FRAME_SIZE = 1 MiB`.
   - OS containment: Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_PROCESS_MEMORY | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION`, 256 MB cap) and read-only (`EVENT_SYNCHRONIZE`) Win32 Named Events for cross-process `EmergencyStop` and per-op `CancellationToken`.
4. **Parent-Only Governance & `INDETERMINATE` Recovery (`core/uia_worker_client.py`, `core/skills/uia_skill.py`, `core/agent_loop.py`, `core/agent_controller.py`):**
   - Two-phase mutation dispatch handshake (`RECEIVED -> VALIDATED -> PREPARED -> AUTHORIZED -> MUTATION_DISPATCH_ARMED -> MUTATION_DISPATCHED -> COMPLETED`).
   - Worker resolves element and probes capabilities (`PREPARED`), parent recomputes canonical Phase 27A `compute_uia_operation_fingerprint`, validates/consumes single-use `DurableConfirmationStore` token, checks `EmergencyStop`/`CancellationToken`, and only then issues `MUTATION_PERMIT`.
   - Any timeout, crash, disconnect, cancellation, or `EmergencyStop` **after** `MUTATION_DISPATCHED` terminates the worker and fails closed into `UIAOperationStatus.INDETERMINATE` (`may_have_mutated=True`, `requires_reinspection=True`), audited with `UIAIndeterminateError`. `AgentLoop` and `AgentController` halt immediately without silent retries or automatic replanning.
5. **Hybrid 6-Stage Engine & Phase 27A Parity Migration (`core/uia_engine.py`, `core/skills/uia_skill.py`, `core/tool_registry.py`):**
   - Implements Decision 1 pipeline (`RequestInterpreter -> ElementResolver -> UIACapabilityProbe -> PatternHandler -> StateVerifier -> ErrorMapper`) + stateless per-pattern handlers for the 6 Phase 27A operations only (`discover_windows`, `inspect_window`, `inspect_element`, `set_focus`, `invoke_element`, `set_value`).
   - Migrates both `UIASkill` and `ORBIT_REGISTRY` (`uia::*`) onto `UIAInteractionEngine` sharing one persistent `UIAWorkerClient`, while preserving mock `UIAAdapter` unit test compatibility and rejecting Phase 27B.2+ operations (`scroll`, `toggle`, `expand_collapse`, `select_item`, etc.).

---

## 2. Git Preservation & Milestone Commit History

Before modifying any code, the workspace was backed up externally to:
- `C:\Users\LENOVO\nemo_27b1_backup_20261126_163522`

Runtime/secret artifacts were intentionally kept uncommitted (`data/`, `.env`, `test_output.txt`, `.agents/`). No remote push was performed (`git remote -v` empty; `git stash list` empty).

| Commit | Scope | Summary |
| :--- | :--- | :--- |
| `e489b17` | Baseline | Pre-task repository HEAD |
| `829d67c` | Checkpoint | `chore(checkpoint): preserve NEMO development progress through Phase 27A acceptance` (120 files) |
| `dd8dc98` | Phase 27B.0 | `docs(phase-27b): record approved worker architecture blueprint` |
| `2b6fb07` | M0 | `feat(uia-27b1): add operation and result contracts` (`core/uia_contracts.py`, `tests/test_phase27b1_contracts.py`) |
| `2cc6600` | M1 | `feat(uia-27b1): add COM definitions and capability probe` (`core/uia_com_defs.py`, `tests/test_phase27b1_com_defs.py`) |
| `0f86417` | M2 | `feat(uia-27b1): add supervised MTA worker process` (`core/uia_worker_protocol.py`, `core/uia_worker_supervisor.py`, `core/uia_worker.py`, `core/uia_worker_client.py`, `tests/test_phase27b1_worker.py`, `tests/test_phase27b1_worker_live.py`) |
| `d5ce7d2` | M3 | `security(uia-27b1): enforce governed worker dispatch and recovery` (`core/uia_worker_client.py`, `core/uia_worker.py`, `core/uia_contracts.py`, `core/skills/uia_skill.py`, `core/agent_loop.py`, `core/agent_controller.py`, `tests/test_phase27b1_governance.py`) |
| `2961d5c` | M4 | `feat(uia-27b1): migrate Phase 27A operations to worker engine` (`core/uia_engine.py`, `core/skills/uia_skill.py`, `core/tool_registry.py`, `tests/test_phase27b1_migration.py`) |
| `f58b362` | M5 | `test(uia-27b1): add worker integration and failure recovery tests` (`tests/test_phase27b1_hung_app.py`) |

---

## 3. Security & Architecture Highlights

```
+-------------------------------------------------------------------------+
| NEMO PARENT PROCESS (Trusted Governance Plane)                          |
|  UIASkill / ToolRegistry -> UIAInteractionEngine (6-stage pipeline)     |
|   - RequestInterpreter (Phase 27B.1 op allowlist + bounded args)        |
|   - Parent-only AuthContext, DurableConfirmationStore, UIAAuditLogger   |
|   - Approved app allowlist enforcement (_resolve_process_name)          |
|   - Two-phase gate: PREPARED -> fingerprint verify -> MUTATION_PERMIT   |
|   - AgentLoop / AgentController: INDETERMINATE => abort, zero retry     |
+------------------------------+--------------------+---------------------+
                               |                    |
        Named Pipe (User SID   |                    | Named Events (Parent write,
        DACL, REJECT_REMOTE,   |                    | Worker EVENT_SYNCHRONIZE)
        PID & nonce verified)  |                    | + Job Object (KILL_ON_CLOSE,
                               v                    |   256 MB cap)
+---------------------------------------------------+---------------------+
| UIA WORKER PROCESS (Untrusted MTA Execution Sandbox)                    |
|  Pipe/Control Thread <---queue---> MTA COM Thread (CUIAutomation)       |
|   - Startup gates: Session >= 1, WinSta0\Default, non-SYSTEM RID        |
|   - Secure desktop / UAC blacklist + strict password control ban (Q5)   |
|   - Single-walk BFS resolution + UIACapabilityProbe + StateVerifier     |
|   - Waits at PREPARED for MUTATION_PERMIT before Invoke / SetValue      |
+-------------------------------------------------------------------------+
```

- **Parent-Only Governance:** `UIAIPCSerializationError` and `_FORBIDDEN_IPC_KEYS` in `core/uia_worker_protocol.py` block `auth_context`, `confirmation_token`, `confirmation_store`, `durable_confirmation_store`, `cancellation_token`, `emergency_stop`, `audit_log`, and `skill_context` from ever entering IPC frames.
- **Untrusted Data Provenance:** Worker-returned element metadata, window titles, and tree dicts are forcefully stamped `is_untrusted = True` in `uia_worker.py`, `uia_worker_client.py`, `StateVerifier`, and `ErrorMapper`.
- **Q5 Password Protection Retained:** Both `UIASkill`, `BasePatternHandler.check_capability()`, and worker-side `resolve_element_once` / `execute_set_value` reject password controls (`is_password=True`, `PasswordEdit`, or password/passwd/pin names) with `UIASecurityError` / `ACCESS_DENIED`, and omit password values from inspection results and audit logs.
- **Scope Boundary Enforced:** `RequestInterpreter` rejects Phase 27B.2–27B.5 operations (`scroll`, `toggle`, `expand_collapse`, `select_item`, etc.) with `UIAPatternNotSupportedError`. Neither `core/external_api/` nor `core/development/` was modified (`git diff 829d67c..HEAD --stat -- core/external_api core/development` is empty).

---

## 4. Measured Live Performance & Failure-Injection Benchmarks

All measurements were captured live on Windows 11 (`pytest -v -s`) against real Win32 GUI target processes and the persistent `UIAWorkerClient` worker:

| Benchmark | Measured Latency | Notes |
| :--- | :--- | :--- |
| Cold worker startup + `discover_windows` | `220.06 ms` | Includes pipe creation, process spawn, Job Object, nonce & PID handshake, MTA COM init, window enumeration |
| Warm `inspect_window` (`max_depth=4`) | `45.89 ms` | Persistent worker IPC + bounded COM tree walk |
| Warm `inspect_element` | `20.73 ms` | Persistent worker IPC + single-walk BFS resolution |
| Warm `set_focus` | `2025.88 ms` | Includes cross-process Win32/UIA focus sync inside `IUIAutomationElement::SetFocus` + post-op focus probe |
| Warm `set_value` (with `MUTATION_PERMIT`) | `2028.89 ms` | Includes two-phase `PREPARED -> MUTATION_PERMIT` handshake + `SetValue` + `get_CurrentValue` verification |
| Warm `invoke_element` (with `MUTATION_PERMIT`) | `2050.45 ms` | Includes two-phase `PREPARED -> MUTATION_PERMIT` handshake + `Invoke` + post-op enabled probe |
| Hung-app pre-dispatch timeout (`deadline_ms=500`, 8s GUI freeze) | `508.56 ms` | Parent unblocked cleanly, returned `TIMEOUT` (`may_have_mutated=False`), killed hung worker, replaced with gen 2 |
| Hung-app post-dispatch COM hang (`deadline_ms=600`, 8s `BN_CLICKED` hang) | `620.66 ms` | Parent unblocked cleanly, returned `INDETERMINATE` (`may_have_mutated=True`, `requires_reinspection=True`, `last_known_state="MUTATION_DISPATCHED"`), logged `UIAIndeterminateError`, killed hung worker, replaced with gen 2 |

*(Note: During M4 migration verification against raw Win32 `PumpMessages()` subprocess windows, Windows UIA cross-process `SetFocus`/`SetValue`/`Invoke` calls incurred ~2000 ms inside the Win32/UIA COM proxy call on the worker while `inspect_element` resolved in 20.73 ms.)*

---

## 5. Verification & Regression Test Results

### 5.1 Phase 27B.1 & Regression Test Summary (`963 passed, 1 skipped` in `93.02s`)

Command executed after M5 commit `f58b362`:
```powershell
cd C:\Users\LENOVO\orbit ; $files = @(Get-ChildItem tests\test_phase27b1_*.py,tests\test_phase27a_*.py,tests\test_phase26i_hardening.py,tests\test_agent_loop.py,tests\test_agent_controller.py,tests\test_skill_manager.py,tests\test_skill_registry.py,tests\test_startup_no_autolaunch.py,tests\test_phase25c*.py,tests\test_phase25d*.py,tests\test_dev1_4*.py,tests\test_release_candidate.py | ForEach-Object { $_.FullName }) ; python -m pytest @files -v --tb=short
```

| Test Suite | Passed | Skipped | Failed |
| :--- | :---: | :---: | :---: |
| `tests/test_phase27b1_contracts.py` (M0) | 7 | 0 | 0 |
| `tests/test_phase27b1_com_defs.py` (M1) | 4 | 0 | 0 |
| `tests/test_phase27b1_worker.py` (M2 unit) | 4 | 0 | 0 |
| `tests/test_phase27b1_worker_live.py` (M2 live) | 4 | 0 | 0 |
| `tests/test_phase27b1_governance.py` (M3) | 6 | 0 | 0 |
| `tests/test_phase27b1_migration.py` (M4) | 4 | 0 | 0 |
| `tests/test_phase27b1_hung_app.py` (M5) | 3 | 0 | 0 |
| **Phase 27B.1 Subtotal** | **32** | **0** | **0** |
| `tests/test_phase27a_uia.py` | 69 | 1 | 0 |
| `tests/test_phase27a_live_com.py` | 5 | 0 | 0 |
| `tests/test_phase26i_hardening.py` | 43 | 0 | 0 |
| `tests/test_agent_loop.py` + `test_agent_controller.py` | 63 | 0 | 0 |
| `tests/test_skill_manager.py` + `test_skill_registry.py` + `test_startup_no_autolaunch.py` | 56 | 0 | 0 |
| `tests/test_phase25c*.py` + `test_phase25d*.py` | 311 | 0 | 0 |
| `tests/test_dev1_4*.py` | 129 | 0 | 0 |
| `tests/test_release_candidate.py` | 215 | 0 | 0 |
| **Total Verified Suite** | **963** | **1** | **0** |

*(The single skip is `tests/test_phase27a_uia.py::test_live_inspect_existing_window` from Phase 27A's existing suite.)*

### 5.2 Static Security & Integrity Audit

- **Forbidden Libraries & Flags Check:** `Select-String -CaseSensitive` for `import`/`from` of `uiautomation`, `pywinauto`, `comtypes`, `shell=True`, and `ORBIT_SKIP_CONFIRM` across `core/uia_*.py`, `core/skills/uia_skill.py`, `core/tool_registry.py`, `core/agent_loop.py`, and `core/agent_controller.py` returned **0 matches**.
- **Docstring Integrity:** `UIAAdapter.__doc__` preserves `"COM BLOCKING NOTE"` (`COM_BLOCKING_NOTE_PRESENT= True`).
- **Protected Directories:** `git diff 829d67c..HEAD --stat -- core/external_api core/development` returned empty.

---

## 6. Final Verdicts

- **Verdict A — Worker Isolation & IPC Security: PASS.** Dedicated MTA worker process enforces fail-closed environment boundaries (non-Session 0, `WinSta0\Default`, non-SYSTEM integrity), User-SID DACL Named Pipe with `PIPE_REJECT_REMOTE_CLIENTS`, inherited anonymous bootstrap handle, 32-byte nonce & Win32 PID checks, Job Object containment (kill-on-close + 256 MB cap), read-only Win32 Named Events, and deterministic ~500–620 ms parent unblock on hung COM targets.
- **Verdict B — Parent Governance & `INDETERMINATE` Safety: PASS.** Governance never leaves NEMO parent (`AuthContext` blocked from IPC serialization), consequential operations enforce the two-phase `PREPARED -> MUTATION_PERMIT` handshake bound to canonical fingerprints and single-use `DurableConfirmationStore` tokens, and post-dispatch faults cleanly transition to `INDETERMINATE` (`may_have_mutated=True`, `requires_reinspection=True`), audited and never silently retried in `AgentLoop` / `AgentController`.
- **Verdict C — Phase 27A Parity & Readiness for Phase 27B.2: PASS.** All 6 Phase 27A operations across `UIASkill` and `ORBIT_REGISTRY` execute through `UIAInteractionEngine` sharing one persistent worker with full password-ban, ambiguity, allowlist, and Phase 27B.2+ exclusion parity, zero regressions across 963 tests, establishing a verified foundation for Phase 27B.2 pattern expansion.
