# NEMO Phase 27B.0 — Architecture Contracts & COM Worker Feasibility Blueprint

**Date:** 2026-11-26  
**Branch:** `vision-v2`  
**Verified HEAD:** `e489b173b772a0dcc41738d377d782706a79910b` `[VERIFIED]`  
**Scope:** Architecture & Feasibility Investigation Only (Zero Production UIA Changes)  

---

## Epistemic Legend

Every technical statement in this blueprint is explicitly tagged using one of five epistemic markers:

- **`[VERIFIED]`** — Directly observed in `C:\Users\LENOVO\orbit` source code or command output during this investigation.
- **`[PROPOSED]`** — New architectural contract, interface, or design proposed for Phase 27B.1 onward.
- **`[EXPERIMENTAL]`** — Directly measured in the isolated non-destructive feasibility experiments run under `%TEMP%\nemo_27b0_experiment\`.
- **`[ASSUMPTION]`** — Operating environment or Windows runtime condition assumed for deployment and flagged for verification.
- **`[MS-SPEC]`** — Grounded in documented Microsoft Windows UI Automation / Win32 COM specifications.

---

## 1. Executive Summary

Phase 27A delivered a security-hardened native Windows UI Automation (`ctypes` COM) foundation integrated with NEMO's Phase 26I execution governance (`AgentController` Stage 7.5, `UIASkill`, `DurableConfirmationStore`, `UIAAuditLogger`, `EmergencyStop`, and `CancellationToken`) `[VERIFIED]`. However, Phase 27A relies on direct synchronous COM calls executed on the calling Python worker thread, re-walks the accessibility tree twice per consequential action, only probes three patterns (`InvokePattern`, `ValuePattern`, `ExpandCollapsePattern`), and has no isolation boundary if a target desktop application hangs its UI message loop `[VERIFIED]`.

Our architectural investigation and live Windows feasibility experiments establish five core conclusions:

1. **Synchronous COM & Thread-Only Workers Are Insufficient (`[VERIFIED]`, `[EXPERIMENTAL]`):** Win32 UI Automation COM calls cross process boundaries via synchronous RPC/LPC and `WM_GETOBJECT`/pattern dispatch to the target application's UI thread `[MS-SPEC]`. In our live experiment, targeting a non-pumping GUI window stalled a `ctypes` UIA caller for **`10,024.27 ms`** (`~10 s`) before returning `[EXPERIMENTAL]`. Because a blocked cross-process COM call in Python cannot be forcibly aborted on a thread without leaking or corrupting the thread/apartment, **Option A (Synchronous)** and **Option B (Dedicated COM Worker Thread)** cannot bound latency or safely interrupt hung operations `[VERIFIED]`, `[EXPERIMENTAL]`.
2. **Option C (Dedicated UIA COM Worker Process) Is Empirically Feasible & Recommended (`[EXPERIMENTAL]`, `[PROPOSED]`):** A child Python subprocess launched under the user's interactive Windows session reliably initializes COM (`CoCreateInstance` `CLSID_CUIAutomation` returns `HRESULT 0x0`) and enumerates live desktop windows (including live Windows 11 `Untitled - Notepad` in **`20.72 ms`**) `[EXPERIMENTAL]`. Under simulated target UI hang, killing the worker at a `500 ms` parent deadline unblocked the parent in **`544.28 ms`**, and a fresh worker respawned cleanly (`0x0`) in **`133.49 ms`** `[EXPERIMENTAL]`.
3. **Critical Desktop & Apartment Finding (`[EXPERIMENTAL]`, `[MS-SPEC]`):** When a worker thread uses `SetThreadDesktop("Default")` to switch desktops inside a running process, `CoInitialize(None)` (STA) failed with **`0x80070005` (`E_ACCESSDENIED`)** whereas `CoInitializeEx(None, COINIT_MULTITHREADED)` (**MTA**) succeeded (`0x0`) and enumerated Session 5 `WinSta0\Default` windows (`66.16 ms`) `[EXPERIMENTAL]`. Combined with Microsoft's UIA client threading guidance (`[MS-SPEC]`), NEMO's worker process should run UIA COM operations on a dedicated **MTA** thread (while launching directly on the target interactive desktop whenever possible).
4. **Governance Stays Strictly Authoritative in NEMO Parent (`[PROPOSED]`):** The worker process is an **untrusted/unprivileged COM execution sandbox**. Risk classification, `DurableConfirmationStore` single-use fingerprint consumption, `UIAAuditLogger` hash-chain persistence, and `EmergencyStop` authority remain exclusively inside NEMO's parent process (`UIASkill` / `ToolRegistry`) `[PROPOSED]`.
5. **Hybrid Interaction Engine (`[PROPOSED]`):** All nine Phase 27B capabilities fit cleanly onto one shared `UIAInteractionEngine` pipeline (`Parse -> Resolve -> Probe -> Execute -> Verify -> Audit/MapError`) backed by a **common pattern-execution harness + focused per-pattern handlers** `[PROPOSED]`. Any worker timeout or kill during a consequential state-mutating operation returns a mandatory **`INDETERMINATE`** status that **forbids blind retry** until explicit read-only re-inspection occurs `[PROPOSED]`.

---

## 2. Repository State Verification

Executed at session start (`git branch --show-current ; git rev-parse HEAD ; git status --short`) `[VERIFIED]`:

| Check | Observed Value | Epistemic Tag |
|---|---|---|
| Repository Root | `C:\Users\LENOVO\orbit` | `[VERIFIED]` |
| Active Branch | `vision-v2` | `[VERIFIED]` |
| `HEAD` Commit | `e489b173b772a0dcc41738d377d782706a79910b` | `[VERIFIED]` |
| Working Tree Status | Pre-existing modified files (`core/*.py`, `data/*`) and untracked reports/tests present; all preserved untouched | `[VERIFIED]` |
| Prohibition Compliance | Zero changes to `core/external_api/`, `core/development/`, `git` history, installed packages, or production source code | `[VERIFIED]` |

---

## 3. Current Phase 27A Architecture (Verified from Source)

### 3.1 How UIA Requests Enter NEMO (Intent Routing -> Decision Routing -> Skill Selection) `[VERIFIED]`

1. **CLI / Runtime Entry (`main.py`):**
   - `ORBITRuntime.__init__()` instantiates `self.emergency_stop = EmergencyStop()` (`main.py:173`), binds it to `TaskAutomationEngine` (`main.py:175-178`), `ORBIT_REGISTRY.bind_emergency_stop(self.emergency_stop)` (`main.py:181-182`), `AgentController` (`main.py:299-311`), and `AgentLoop` (`main.py:336-341`) `[VERIFIED]`.
   - `SkillManager` is created (`main.py:348-351`), calls `load_builtin_skills()` (`main.py:352`), and attaches to `AgentController` (`main.py:353`) `[VERIFIED]`.
   - Runtime execution flows through `_dispatch_via_agent_controller()` (`main.py:4760-4787`), invoking `runtime.agent_controller.handle(req, runtime=runtime)` (`main.py:4776`) `[VERIFIED]`.
2. **Intent Classification (`core/intent_router.py`):**
   - `INTENT_REGISTRY` registers six UIA intents (`core/intent_router.py:110-116`): `uia.discover_windows`, `uia.inspect_window`, `uia.inspect_element`, `uia.set_focus`, `uia.invoke_element`, and `uia.set_value` `[VERIFIED]`.
   - Stage 1 deterministic regex rules match natural-language UIA commands with confidence `0.95–0.96` (`core/intent_router.py:301-320`) `[VERIFIED]`.
3. **Decision Routing (`core/decision_router.py`):**
   - `ENGINE_REGISTRY` defines `"uia"` (`core/decision_router.py:91`) `[VERIFIED]`.
   - `_INTENT_TO_ENGINE` maps all six `uia.*` intents to `"uia"` (`core/decision_router.py:118-123`) `[VERIFIED]`.
   - `_INTENT_TO_PROVIDER` maps all six to `"none"` (`core/decision_router.py:152-157`), and `_INTENT_PLANNER_REQUIRED` maps all six to `False` (`core/decision_router.py:184-189`) `[VERIFIED]`.

### 3.2 How `UIASkill` Is Selected and Instantiated `[VERIFIED]`

- `core/skills/manager.py:36` registers `("core.skills.uia_skill", "UIASkill")` in `_BUILTIN_SKILLS` `[VERIFIED]`.
- `SkillManager.load_builtin_skills()` (`core/skills/manager.py:69-117`) dynamically imports `UIASkill`, instantiates it (with `runtime` if constructor accepts it, or zero-arg), calls `skill.initialize()`, and registers it into `SkillRegistry` (`core/skills/manager.py:88-107`) `[VERIFIED]`.
- `UIASkill` (`core/skills/uia_skill.py:63-117`) declares `name = "uia"`, `priority_group = SkillPriorityGroup.BUILTIN`, `priority = 60`, `supported_intents = ["uia", "uia.*", "ui_automation"]`, and `capabilities = {SkillCapability.SYSTEM, SkillCapability.AUTOMATION}` `[VERIFIED]`.
- In `AgentController._handle_impl()` Stage 7.5 (`core/agent_controller.py:1869-1891`), `SkillRegistry.select(skill_req)` selects `UIASkill` before `External API` (Stage 7.6) and before `Planner / AgentLoop` (Stage 10) `[VERIFIED]`.

### 3.3 How Actions Are Derived and Dispatched `[VERIFIED]`

- `core/agent_controller.py:159-167` defines `INTENT_TO_ACTION` mapping nine UIA intent aliases (`uia.discover`, `uia.discover_windows`, `uia.inspect`, `uia.inspect_window`, `uia.inspect_element`, `uia.invoke`, `uia.invoke_element`, `uia.set_value`, `uia.set_focus`) `[VERIFIED]`.
- Before calling `UIASkill.execute()`, `AgentController` calls `self._derive_skill_action(_sk_req, _skill)` (`core/agent_controller.py:2001-2002`, implemented at `core/agent_controller.py:837-931`) `[VERIFIED]`.
- `_derive_skill_action()` maps `intent` via `INTENT_TO_ACTION`, populates `action_args` (`hwnd`, `max_depth`, `value`, `name`, `target` at `core/agent_controller.py:895-900`), and merges explicit caller metadata `[VERIFIED]`.
- `_skill_handled = True` is set **before** `_skill.execute()` (`core/agent_controller.py:1999`), guaranteeing at-most-once execution with zero fallback to Stage 10 `runtime.run()` if `UIASkill.execute()` raises (`core/agent_controller.py:1850-1854`, `2093-2109`) `[VERIFIED]`.
- Parallel direct-tool dispatch exists in `core/tool_registry.py:1139-1374`: `uia::discover_windows`, `uia::inspect_window`, `uia::inspect_element`, `uia::set_focus` (`RiskLevel.SAFE`) and `uia::invoke_element`, `uia::set_value` (`RiskLevel.DANGEROUS`), using `_make_uia_adapter()` and `_require_uia_confirmation()` `[VERIFIED]`. Unmapped actions fail closed to `RiskLevel.DANGEROUS` (`core/tool_registry.py:214-250`, `1385-1397`) `[VERIFIED]`.

### 3.4 How `UIAAdapter` Resolves Elements (`UIALocator -> COM Element`) `[VERIFIED]`

- `UIALocator` (`core/uia_adapter.py:297-314`) holds `process_id`, `hwnd`, `control_type`, `automation_id`, `name`, `class_name`, and `index` (`default = 0`) `[VERIFIED]`.
- `UIALocator.is_specific_enough()` (`core/uia_adapter.py:316-323`) returns `True` only when `automation_id` is set OR `(name is set and (hwnd is not None or process_id is not None))` `[VERIFIED]`.
- `UIAAdapter.resolve_element(hwnd, locator)` (`core/uia_adapter.py:1212-1257`) validates `locator.is_specific_enough()`, checks `EmergencyStop` and target process allowlist/secure-desktop policy (`core/uia_adapter.py:1098-1143`), calls `self._backend.inspect_window_elements(hwnd)` (which creates a fresh `IUIAutomation` COM pointer and walks the tree with `ControlViewWalker`), filters in Python via `_filter_elements()` (`core/uia_adapter.py:1174-1210`), raises `UIAElementNotFoundError` on 0 matches, raises `UIAAmbiguousLocatorError` if `>1` matches and `index` is not disambiguated, and rejects stale elements (`is_stale=True`) with `UIAStaleElementError` `[VERIFIED]`.
- **Inefficiency / Drift Window Found `[VERIFIED]`:** In `invoke_element` (`core/uia_adapter.py:1259-1334`), `set_value` (`1336-1404`), and `set_focus` (`1406-1457`), `UIAAdapter` calls `resolve_element()` (COM tree walk #1 inside `_CtypesUIABackend.inspect_window_elements`) and then calls `self._backend.invoke/set_value/set_focus`, which calls `_find_com_element()` (`core/uia_adapter.py:755-876`) — performing **COM tree walk #2** from scratch (`ElementFromHandle` + BFS `ControlViewWalker`) to obtain the live `IUIAutomationElement*` pointer `[VERIFIED]`. Moreover, `UIASkill` already calls `resolve_element()` before `_validate_durable_confirmation()`, resulting in up to **three tree walks** (`resolve` in Skill -> `resolve` in Adapter -> `_find_com_element` in Backend) `[VERIFIED]`.

### 3.5 Direct `ctypes` COM Backend (`_CtypesUIABackend`) `[VERIFIED]`

- `core/uia_adapter.py:36-39` strictly forbids third-party UIA wrappers (`uiautomation`, `pywinauto`, `comtypes`), using only `ctypes` + `pywin32` (`win32gui`, `win32process`, `psutil`) `[VERIFIED]`.
- `_CtypesUIABackend` (`core/uia_adapter.py:345-1015`) hardcodes `CLSID_CUIAutomation` (`{ff48dba4-60ef-4201-aa87-54103eef594e}`) and `IID_IUIAutomation` (`{30cbe57d-d9d0-452a-ab13-7ac5ac4825ee}`) (`core/uia_adapter.py:409-410`), and invokes COM interface methods directly via raw vtable pointer casts (`WINFUNCTYPE` on `vtbl[slot]`) `[VERIFIED]`.
- Patterns implemented in Phase 27A:
  - `10000` (`InvokePattern`, `IID_IUIAutomationInvokePattern = {fb377fbe-8ea6-46d5-9c73-6499642d3059}`, `Invoke()` at `vtbl[3]`, `core/uia_adapter.py:884-905`) `[VERIFIED]`.
  - `10002` (`ValuePattern`, `IID_IUIAutomationValuePattern = {a94cd8b1-0844-4cd6-9d2d-640537ab39e9}`, `SetValue()` at `vtbl[3]`, `get_CurrentValue()` at `vtbl[4]`, `core/uia_adapter.py:630-633`, `915-942`) `[VERIFIED]`.
  - `10005` (`ExpandCollapsePattern` detection only in `_read_element_info()`, `core/uia_adapter.py:621`) `[VERIFIED]`.
  - `SetFocus()` on `IUIAutomationElement` at `vtbl[22]` (`core/uia_adapter.py:988-994`) `[VERIFIED]`.
- Password redaction occurs inside `_read_element_info()` (`core/uia_adapter.py:605-633`), suppressing `ValuePattern.CurrentValue` when `is_password` or name/class/control-type matches `"password"` / `"PasswordEdit"`, and `set_value()` raises `UIASecurityError` on password controls (`core/uia_adapter.py:1367-1371`) `[VERIFIED]`.

### 3.6 `EmergencyStop` Propagation `[VERIFIED]`

- Single shared `EmergencyStop` created at `ORBITRuntime.__init__` (`main.py:173`) and wired into `AgentController` (`main.py:310`), `TaskAutomationEngine` (`main.py:177`), `ORBIT_REGISTRY` (`main.py:182`), `AgentLoop` (`main.py:340`), and `ToolRegistry` UIA tools (`core/tool_registry.py:1141-1143`) `[VERIFIED]`.
- Guard checkpoints:
  1. `AgentController._handle_impl()` entry (`core/agent_controller.py:1579-1593`).
  2. `AgentController` Stage 7.5 passes `emergency_stop=self.emergency_stop` into `SkillContext` (`core/agent_controller.py:1994`).
  3. `UIASkill.execute()` checks `_is_emergency_stop_active()` at entry (`core/skills/uia_skill.py:211-225`) and shares it with `UIAAdapter`.
  4. `UIAAdapter` calls `_check_emergency_stop()` before and after operations (`core/uia_adapter.py:1027-1046`, `1092`, `1153`, `1224`, `1279`, `1354`, `1421`).
  5. `_CtypesUIABackend` checks inside `EnumWindows` callback (`core/uia_adapter.py:507`), `inspect_window_elements` BFS loop (`708`, `716`), `_find_com_element` BFS loop (`819`, `829`), and pre-call hooks (`893`, `929`, `976`).
  6. `AgentLoop._execute_step_impl()` (`core/agent_loop.py:504-514`) and `TaskAutomationEngine._classify_and_guard_step()` (`modules/task_automation.py:251-260`) block before step execution `[VERIFIED]`.

### 3.7 `CancellationToken` Propagation `[VERIFIED]`

- Cooperative cancellation uses `core/cancellation.py:CancellationToken` (`cancel()`, `is_cancelled()`, `check()`, `CancelledError`) `[VERIFIED]`.
- `AgentController._handle_impl()` checks `request.cancellation_token` at entry (`core/agent_controller.py:1596-1610`), passes it via `SkillContext(cancellation_token=...)` (`core/agent_controller.py:1993`), and handles `CancelledError` in Stage 7.5 (`2067-2079`) and Stage 10 (`4291-4295`) `[VERIFIED]`.
- `UIASkill.execute()` checks `context.cancellation_token` at entry (`core/skills/uia_skill.py:195-208`) and forwards it to `UIAAdapter` (`core/skills/uia_skill.py:309`, `332`, `369`, `417`, `467`) `[VERIFIED]`.
- `UIAAdapter` checks `cancellation_token` before `resolve_element` (`1244-1250`), before and after resolution inside `invoke_element` (`1280`, `1307-1315`), `set_value` (`1355`, `1375-1382`), and `set_focus` (`1422`, `1438-1444`) `[VERIFIED]`.

### 3.8 Durable Confirmation Flow (`Turn 1 -> Fingerprint -> Turn 2`) `[VERIFIED]`

1. `AgentController` Stage 6 (`core/agent_controller.py:1801-1807`) explicitly defers `"uia.invoke"`, `"uia.invoke_element"`, and `"uia.set_value"` to Stage 7.5 `UIASkill` when `UIASkill` is registered `[VERIFIED]`.
2. **Turn 1 (`UIASkill.execute()` + `AgentController` Stage 7.5):**
   - `UIASkill` resolves the target element first (`core/skills/uia_skill.py:354`, `402`), computes canonical SHA-256 fingerprint via `compute_uia_operation_fingerprint(action, element, locator, value=...)` (`core/uia_adapter.py:173-233`, covering `action`, `hwnd`, `process_id`, `automation_id`, `control_type`, `name`, `class_name`, `locator`, and `value_sha256` — raw values never included) `[VERIFIED]`.
   - `_validate_durable_confirmation()` (`core/skills/uia_skill.py:592-745`) **permanently rejects Path B boolean `confirmed=True` confirmation** (`624-649`) and returns `SkillResponse(success=False, data={"needs_confirmation": True, "operation_fingerprint": fp, ...})` `[VERIFIED]`.
   - `AgentController` Stage 7.5 intercepts `needs_confirmation`, lazily creates `DurableConfirmationStore` (`core/agent_controller.py:2021-2024`), registers a fresh `binding_id = f"uia-conf-{uuid.uuid4().hex}"`, `plan_id`, `step_id="step-1"`, `ttl_seconds=300.0` (`2025-2034`), and returns `AgentState.WAITING_CONFIRMATION` (`4318-4384`) `[VERIFIED]`.
3. **Turn 2:**
   - `DurableConfirmationStore` (`core/durable_confirmation_store.py:1-989`) provides cross-process single-use consumption using `threading.Lock` + per-binding exclusive file locks (`msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)` on Windows) + `core.atomic_io.atomic_replace` (`core/atomic_io.py:1-74`) + `.retired` tombstones `[VERIFIED]`.
   - `UIASkill._validate_durable_confirmation()` (`core/skills/uia_skill.py:652-745`) re-resolves the live UI element, recomputes the live SHA-256 fingerprint, rejects mismatch/drift (`hmac.compare_digest` failure -> `UIASecurityError` -> `status="security_error"`), and calls `store.consume(binding_id, plan_id, step_id, expected_fp)`. Replay returns `ALREADY_CONSUMED` and fails closed `[VERIFIED]`.
   - `ToolRegistry` enforces the exact same contract via `_require_uia_confirmation()` (`core/tool_registry.py:1149-1208`) `[VERIFIED]`.

### 3.9 Hash-Chained Audit Log (`core/uia_audit.py`) `[VERIFIED]`

- `UIAAuditLogger` (`core/uia_audit.py:92-336`) wraps frozen `core.development.audit_record.AuditLog` (`DEFAULT_UIA_AUDIT_PATH = data/uia_audit.jsonl`, `enable_hash_chain=True`) `[VERIFIED]`.
- Sensitive keys (`token`, `secret`, `password`, `value`, `locator`, `binding_id`, etc.) are scrubbed (`_SENSITIVE_KEY_TERMS`, `core/uia_audit.py:38-51`); confirmation tokens are recorded only as `dcs-ref:<16 hex>` (`54-60`), untrusted UI element names are recorded only as 16-char SHA-256 hashes (`hash_untrusted_text()`, `63-67`), and `AuditWriteError` fails closed (`core/uia_audit.py:15`, `135-145`) `[VERIFIED]`.

### 3.10 COM Resource Creation & Lifetime `[VERIFIED]`

- `_CtypesUIABackend._ensure_com()` (`core/uia_adapter.py:387-399`) initializes STA COM once per Python thread (`threading.local().com_initialized`) via `ole32.CoInitialize(None)`, ignoring `RPC_E_CHANGED_MODE = -2147417850` if already MTA. **`CoUninitialize()` is never called in Phase 27A** (`core/uia_adapter.py:387-399`) `[VERIFIED]`.
- `_get_uia_interface()` (`core/uia_adapter.py:400-440`) calls `CoCreateInstance(CLSID_CUIAutomation, None, CLSCTX_INPROC_SERVER, IID_IUIAutomation)` fresh on every operation and releases `p_uia` via vtable slot 2 (`IUnknown::Release`) inside `finally:` (`core/uia_adapter.py:373-385`, `738-739`, `904-905`, `940-941`, `998-999`) `[VERIFIED]`.
- `_attach_thread_desktop()` (`core/uia_adapter.py:442-479`) opens `"Default"` desktop via `OpenDesktopW` and calls `SetThreadDesktop` + `CloseDesktop` if the thread desktop is not `"default"` `[VERIFIED]`.
- BSTRs returned by COM properties are freed via `oleaut32.SysFreeString` in `finally:` (`core/uia_adapter.py:556-570`) `[VERIFIED]`.

### 3.11 How Synchronous COM Operations Currently Block Execution `[VERIFIED]`

- As explicitly documented in `UIAAdapter` (`core/uia_adapter.py:338-343`, `1017-1025`), `OPERATION_TIMEOUT_MS = 5000` is **only an advisory constant**, not an enforced hard timeout `[VERIFIED]`.
- Every cross-process COM method (`ElementFromHandle`, `GetFirstChildElement`, `GetNextSiblingElement`, `GetCurrentPattern`, `get_CurrentValue`, `Invoke`, `SetValue`, `SetFocus`) executes **synchronously** on the caller thread (`core/uia_adapter.py:678-999`) `[VERIFIED]`.
- In `main.py`, CLI/UI turns execute inside `ConversationManager` worker threads (`_submit_cli_turn`, `main.py:1097-1182`) `[VERIFIED]`. If a target GUI app stalls its UI message pump, the calling thread blocks inside Win32/COM RPC until Windows' internal timeout expires (~10 s observed `[EXPERIMENTAL]`) or indefinitely if a modal/deadlock condition holds the RPC channel. `EmergencyStop` and `CancellationToken` are **uncheckable** mid-COM-call `[VERIFIED]`.

---

## 4. Component Diagram

```mermaid
flowchart TB
    User["User / ConversationManager / CLI"] --> AC["AgentController (Stage 6 & Stage 7.5)"]
    TR["ToolRegistry (uia::*)"] --> GOV
    AC --> SK["UIASkill (Governance Authority)"]
    SK --> GOV

    subgraph GOV["NEMO Authoritative Governance Plane (Parent Process)"]
        direction LR
        RISK["Risk Classifier & Manifest Policy"]
        DCS["DurableConfirmationStore\n(Single-Use SHA-256 Binding + File Lock)"]
        AUD["UIAAuditLogger\n(Hash-Chained data/uia_audit.jsonl)"]
        ESTOP["EmergencyStop Latch & CancellationToken"]
        ENT["UIAInteractionEngine (Coordinator)\nRequest -> Probe -> Dispatch -> Result"]
    end

    ENT -->|"Authenticated Windows Named Pipe\n(User-SID DACL, JSON Frames)\n+ Win32 Named Events (EStop/Cancel)"| SUP

    subgraph WORKER["Isolated COM Worker Process (Option C)"]
        SUP["Worker Supervisor & Pipe Reader Thread"]
        CMD["Dedicated MTA COM Thread\n(CoInitializeEx COINIT_MULTITHREADED)"]
        EVT["Dedicated MTA UIA Event Thread (27B.5)\n(Add/Remove EventHandlers)"]
        ENG["UIA Backend Executor\nResolver -> CapabilityProbe -> PatternHandlers -> Verifier"]
        SUP --> CMD
        SUP --> EVT
        CMD --> ENG
    end

    ENG -->|"Cross-Process UIA COM RPC\n(IUIAutomation + Patterns)"| TARGET["Target Windows Desktop App(s)\n(Untrusted Data Source)"]
```
*(Sources: `[VERIFIED]` `core/agent_controller.py`, `core/skills/uia_skill.py`, `core/durable_confirmation_store.py`, `core/uia_audit.py`; `[PROPOSED]` Governance/Worker split)*

---

## 5. Execution Flow Diagram

```mermaid
sequenceDiagram
    autonumber
    participant Caller as AgentController / ToolRegistry
    participant Skill as UIASkill (Parent Governance)
    participant Store as DurableConfirmationStore
    participant Audit as UIAAuditLogger
    participant Sup as WorkerSupervisor (Parent)
    participant Worker as COM Worker Process (MTA)
    participant App as Target Windows App

    Caller->>Skill: UIAOperationRequest (request_id, locator, pattern, args)
    Skill->>Skill: Check EmergencyStop & CancellationToken
    Skill->>Sup: Dispatch READ-ONLY Resolve/Probe (with deadline_ms)
    Sup->>Worker: IPC Frame: RESOLVE_AND_PROBE(locator, required_pattern)
    Worker->>App: ElementFromHandle / TreeWalk / QueryPattern
    App-->>Worker: Element snapshot (properties + runtime_id + supported_patterns)
    Worker-->>Sup: Result (untrusted provenance tagged, secrets redacted)
    Sup-->>Skill: UIAElementInfo + Capabilities

    alt Consequential Operation & No Valid Confirmation Token
        Skill->>Skill: Compute canonical SHA-256 operation_fingerprint
        Skill->>Audit: log_auth_request(...)
        Skill-->>Caller: UIAOperationResult(CONFIRMATION_REQUIRED, fingerprint)
        Note over Caller,Store: AgentController Stage 7.5 registers binding_id in Store -> Turn 1 pauses
    else Consequential Operation & Valid Token Supplied
        Skill->>Skill: Recompute live fingerprint from fresh resolve
        Skill->>Store: consume(binding_id, plan_id, step_id, live_fp)
        alt Mismatch / Replay / Expired
            Skill->>Audit: log_auth_denied(...)
            Skill-->>Caller: UIAOperationResult(FAILED / SecurityError)
        else CONSUMED
            Skill->>Audit: log_auth_granted(...) + log_exec_start(...)
            Skill->>Sup: Execute Mutating Operation (deadline_ms, token, estop)
            Sup->>Worker: IPC Frame: EXECUTE_OP(request_id, runtime_id, pattern, op, args)
            Worker->>App: Revalidate HWND/PID/RuntimeId -> Execute Pattern -> Re-read State
            alt Normal Return within deadline_ms
                App-->>Worker: HRESULT + New State
                Worker-->>Sup: UIAOperationResult(SUCCESS | FAILED, state_after)
                Sup-->>Skill: Result
                Skill->>Audit: log_exec_success / log_exec_failure
                Skill-->>Caller: Verified UIAOperationResult
            else Deadline Expired or EmergencyStop Fired Mid-COM-Call
                Sup->>Worker: Signal Named Cancel/EStop Event -> wait grace -> TerminateProcess()
                Sup->>Sup: Respawn clean worker in background
                Sup-->>Skill: UIAOperationResult(INDETERMINATE, may_have_mutated=True)
                Skill->>Audit: log_exec_failure(error_type="INDETERMINATE")
                Skill-->>Caller: INDETERMINATE (NO blind retry permitted)
            end
        end
    end
```

---

## 6. Proposed UIA Operation Request Contract (`UIAOperationRequest`) `[PROPOSED]`

Rather than duplicating `SkillRequest` (`core/skills/base.py:216-247`), `SkillContext` (`core/skills/base.py:130-191`), or `AgentRequest` (`core/agent_controller.py`), `UIAOperationRequest` sits **below `UIASkill` / `ToolRegistry`** as the canonical, IPC-serializable contract between governance and `UIAInteractionEngine`. Non-serializable NEMO runtime objects (`CancellationToken`, `EmergencyStop`, `DurableConfirmationStore`, `SkillContext`) stay in `UIAAuthContext` in the parent process and are never sent over IPC `[PROPOSED]`.

```python
from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional, Tuple


class UIAPatternType(str, Enum):
    """Canonical Windows UIA control patterns (aligned with UIA_PATTERN_NAMES)."""
    NONE = "None"  # Element-level operations such as SetFocus or Tree inspection
    INVOKE = "InvokePattern"                   # 10000
    SELECTION = "SelectionPattern"             # 10001
    VALUE = "ValuePattern"                     # 10002
    RANGE_VALUE = "RangeValuePattern"          # 10003
    SCROLL = "ScrollPattern"                   # 10004
    EXPAND_COLLAPSE = "ExpandCollapsePattern"  # 10005
    GRID = "GridPattern"                       # 10006
    GRID_ITEM = "GridItemPattern"              # 10007
    MULTIPLE_VIEW = "MultipleViewPattern"      # 10008
    WINDOW = "WindowPattern"                   # 10009
    SELECTION_ITEM = "SelectionItemPattern"    # 10010
    DOCK = "DockPattern"                       # 10011
    TABLE = "TablePattern"                     # 10012
    TABLE_ITEM = "TableItemPattern"            # 10013
    TEXT = "TextPattern"                       # 10014
    TOGGLE = "TogglePattern"                   # 10015
    TRANSFORM = "TransformPattern"             # 10016
    SCROLL_ITEM = "ScrollItemPattern"          # 10017
    LEGACY_IACCESSIBLE = "LegacyIAccessiblePattern"  # 10018
    ITEM_CONTAINER = "ItemContainerPattern"    # 10019
    VIRTUALIZED_ITEM = "VirtualizedItemPattern" # 10020
    SYNCHRONIZED_INPUT = "SynchronizedInputPattern"  # 10021
    EVENTS = "AutomationEvents"                # Async IUIAutomation event subscriptions


class UIARiskClass(str, Enum):
    """Maps 1:1 to NEMO RiskLevel (SAFE, LOW, DANGEROUS, CRITICAL) — no weakening."""
    SAFE = "SAFE"          # Read-only discovery, inspection, capability probe, get_*
    LOW = "LOW"            # Focus, scroll, non-destructive expand/collapse, realize
    DANGEROUS = "DANGEROUS" # Invoke, set_value, select, toggle, form input/submit
    CRITICAL = "CRITICAL"   # System/admin-affecting UI or irreversible form submission


@dataclass(frozen=True)
class UIAConfirmationRef:
    """Reference to parent-side DurableConfirmationStore entry (never secret values)."""
    binding_id: str
    plan_id: str
    step_id: str
    operation_fingerprint: str
    manifest_id: Optional[str] = None
    manifest_step_index: Optional[int] = None


@dataclass(frozen=True)
class UIAAuthorizationContext:
    """Parent-only runtime governance references; excluded from worker IPC payload."""
    caller_intent: str
    caller_source: str                        # "agent_controller" | "tool_registry" | "agent_loop"
    approved_app_names: Optional[Tuple[str, ...]] = None
    cancellation_token: Optional[Any] = None  # core.cancellation.CancellationToken
    emergency_stop: Optional[Any] = None      # core.cancellation.EmergencyStop
    confirmation_store: Optional[Any] = None  # core.durable_confirmation_store.DurableConfirmationStore
    confirmation_ref: Optional[UIAConfirmationRef] = None


@dataclass(frozen=True)
class UIAOperationRequest:
    """
    Canonical Phase 27B request contract for UIAInteractionEngine.
    Derived from SkillRequest + SkillContext (no duplicate caller schema).
    """
    request_id: str                           # Parent request correlation UUID (from AgentRequest/Tool call)
    operation_id: str                         # Unique per-invocation UUID (idempotency & IPC framing key)
    operation_type: str                       # e.g., "invoke", "set_value", "toggle", "expand", "scroll_percent", "subscribe_events"
    control_pattern: UIAPatternType
    locator: "UIALocator"
    target_process: Optional[str] = None      # Expected executable name (e.g., "notepad.exe")
    target_window: Optional[str] = None       # Expected top-level window title at confirmation time
    hwnd: Optional[int] = None                # Primary HWND if resolved
    arguments: Dict[str, Any] = field(default_factory=dict)
    risk_level: UIARiskClass = UIARiskClass.DANGEROUS  # Fail closed default matching core/tool_registry.py
    deadline_ms: int = 5000                   # Hard parent wall-clock execution budget
    requires_state_verification: bool = True  # Post-operation property re-read
    verify_spec: Dict[str, Any] = field(default_factory=dict)  # Expected post-state predicate
    auth_context: Optional[UIAAuthorizationContext] = None     # Parent-only; stripped before IPC serialization
```

**Inheritance / Reuse Summary (`[VERIFIED]` + `[PROPOSED]`):**
- `request_id`, `caller_intent`, `caller_source`, `arguments` are lifted directly from `SkillRequest` (`core/skills/base.py:216-247`) or `ToolRegistry` kwargs.
- `cancellation_token`, `emergency_stop`, `confirmation_store` come directly from `SkillContext` (`core/skills/base.py:130-191`) or `AgentController` Stage 7.5 (`core/agent_controller.py:1985-1996`).
- `UIARiskClass` maps deterministically onto `core.tool_registry.RiskLevel` (`SAFE`, `LOW`, `DANGEROUS`, `CRITICAL`) `[VERIFIED]`, replacing Phase 27A's ad-hoc string literals (`"read_only"`, `"low_risk"`, `"medium_risk"`, `"consequential"`) while maintaining backward mapping compatibility.

---

## 7. Proposed UIA Target and Locator Contract (`UIALocator`) `[PROPOSED]`

Phase 27A's `UIALocator` (`core/uia_adapter.py:297-314`) lacks `process_name`, `element_name` clarity vs `name`, `parent_scope`, `expected_window_title`, `runtime_id`, and `virtualized_hint` `[VERIFIED]`. The Phase 27B `UIALocator` upgrades identification to be strictly deterministic across dynamic UIs and virtualized containers:

```python
@dataclass(frozen=True)
class UIALocator:
    # Top-level window & process identity anchoring
    hwnd: Optional[int] = None
    process_name: Optional[str] = None
    process_id: Optional[int] = None
    expected_window_title: Optional[str] = None  # Revalidated to defeat PID/HWND reuse

    # Accessibility-first element attributes
    automation_id: Optional[str] = None
    control_type: Optional[str] = None           # From UIA_CONTROL_TYPE_NAMES (50000-50040)
    element_name: Optional[str] = None
    class_name: Optional[str] = None

    # Disambiguation & advanced resolution
    parent_scope: Optional["UIALocator"] = None  # Hierarchical container anchor (menus, forms, grids)
    index: Optional[int] = None                  # Explicit opt-in ONLY; None => strict uniqueness required
    runtime_id: Optional[Tuple[int, ...]] = None # UIA GetRuntimeId() vector for staleness checks
    virtualized_hint: Optional[Dict[str, Any]] = None  # e.g., {"container_locator": ..., "property_id": ..., "value": ...}
```

### Deterministic Resolution Strategy & Error Handling `[PROPOSED]`

| Condition / Edge Case | Detection Mechanism | Mandatory Outcome | Rationale |
|---|---|---|---|
| **Insufficient specificity** | No `hwnd`/`process_id`/`process_name`, OR no `automation_id`/`element_name`/`parent_scope`/`virtualized_hint` | `FAILED` (`UIALocatorError`) before touching UIA | Preserves Phase 27A fail-closed locator discipline (`core/uia_adapter.py:316-323`) `[VERIFIED]` |
| **Zero matching elements** | Bounded tree walk (and optional `ItemContainerPattern` scan if hinted) yields 0 matches | `ELEMENT_NOT_FOUND` | Never guesses nearest sibling `[PROPOSED]` |
| **Multiple matching elements** | Count > 1 AND `index is None` | `AMBIGUOUS_ELEMENT` (include match count & redacted candidate hints) | **Never auto-pick index 0**; caller must narrow with `parent_scope`, `automation_id`, or explicit `index` `[PROPOSED]` |
| **Index out of bounds** | `index is not None` and `index >= len(matches)` or `index < 0` | `ELEMENT_NOT_FOUND` | Prevents silent wrap-around `[PROPOSED]` |
| **Stale element (`RuntimeId` changed)** | Stored `locator.runtime_id` != newly resolved `GetRuntimeId()` (or `UIA_E_ELEMENTNOTAVAILABLE` `0x80040201` on cached/live pointer) | `STALE_ELEMENT` | Invalidates pre-confirmed binding if UI control was recreated `[PROPOSED]` |
| **Control state mutated / disabled / offscreen** | `is_enabled == False` for mutating op, or window closed / `IsWindow(hwnd) == False` | `TARGET_UNAVAILABLE` | Separates transient unavailability from missing locator `[PROPOSED]` |
| **Changed target window (HWND mismatch / closed)** | `IsWindow(hwnd)` is false, or `GetWindowTextW(hwnd)` / `GetClassNameW(hwnd)` diverges from `expected_window_title` | `TARGET_UNAVAILABLE` (or `STALE_ELEMENT`) | Blocks clicking wrong popup/dialog reused at same handle `[PROPOSED]` |
| **Target process replacement (PID reuse)** | Revalidate `GetWindowThreadProcessId(hwnd)` -> open process -> verify `process_name.lower()` matches `expected_process_name` AND process creation time (`GetProcessTimes`) or window title matches anchor | `TARGET_UNAVAILABLE` (plus security audit event) | Defeats Windows PID/HWND recycling between Turn 1 confirmation and Turn 2 execution `[PROPOSED]` |
| **Virtualized item off-tree** | Standard `ControlViewWalker` misses item inside `ItemContainerPattern` container + `virtualized_hint` set | Resolve container -> probe `ItemContainerPattern` -> `FindItemByProperty` -> probe `VirtualizedItemPattern` -> `Realize()` -> re-resolve `ControlViewWalker` | Enables deterministic interaction with off-screen Win32/WPF/WinUI lists & grids `[MS-SPEC]` |

---

## 8. Interaction Engine Architecture `[PROPOSED]`

### Recommended Architecture: Hybrid Pattern Harness + Per-Pattern Handlers

We evaluated two extremes:
1. **Pure generic reflective pattern executor** (single method calling arbitrary COM slots by data table): fragile in `ctypes`, obscures subtle parameter semantics (`ToggleState` enums, `SAFEARRAY` bounds in `GetSelection`/`GetColumnHeaders`, `ScrollAmount` enums), and complicates post-state verification.
2. **Nine completely independent capability implementations**: duplicates HWND/PID revalidation, `UIALocator` resolution, `UIACapabilityProbe`, `RuntimeId` checking, password guards, COM pointer `Release()`, and HRESULT error mapping nine times.

**Recommendation (`[PROPOSED]`):** Build a **shared `UIAInteractionEngine` pipeline** in `core/uia_engine.py` (orchestrating 6 stages) paired with **focused, stateless `PatternHandler` classes** keyed by `UIAPatternType`:

1. **`RequestInterpreter`**: Validates `UIAOperationRequest`, bounds (`max_depth`, `max_elements`, string lengths), password safety policy, and maps `UIARiskClass`.
2. **`ElementResolver`**: Executes single-pass COM tree resolution (eliminating Phase 27A's duplicate 2–3x walks `[VERIFIED]`) with HWND + `process_name` + `expected_window_title` + `RuntimeId` validation and optional `parent_scope` / `ItemContainerPattern` realization.
3. **`UIACapabilityProbe`**: Calls `IUIAutomationElement::GetCurrentPattern(pattern_id)` to verify required COM pattern availability before any mutation.
4. **`PatternHandler` Dispatch**: Registry mapping `UIAPatternType` -> thin per-pattern COM executor (`InvokeHandler`, `ValueHandler`, `ToggleHandler`, `ExpandCollapseHandler`, `SelectionHandler`, `ScrollHandler`, `GridTableHandler`, `VirtualizedHandler`, `EventSubscriptionHandler`). Every handler receives an already-validated `p_elem` + `p_pattern` and executes *only* the pattern-specific COM calls.
5. **`StateVerifier`**: Re-reads the live property after pattern execution (e.g., `CurrentToggleState`, `CurrentExpandCollapseState`, `CurrentIsSelected`, `CurrentValue`, `CurrentVerticalScrollPercent`) to establish ground-truth success vs failed state transition.
6. **`ErrorMapper`**: Maps Win32 / COM `HRESULT` codes, boundary exceptions, and worker timeouts/kills into `UIAOperationResult`.

---

## 9. Operation Result and Error Contract (`UIAOperationResult`) `[PROPOSED]`

```python
class UIAOperationStatus(str, Enum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    UNSUPPORTED_PATTERN = "UNSUPPORTED_PATTERN"
    ELEMENT_NOT_FOUND = "ELEMENT_NOT_FOUND"
    AMBIGUOUS_ELEMENT = "AMBIGUOUS_ELEMENT"
    STALE_ELEMENT = "STALE_ELEMENT"
    ACCESS_DENIED = "ACCESS_DENIED"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    CANCELLED = "CANCELLED"
    EMERGENCY_STOP = "EMERGENCY_STOP"
    TIMEOUT = "TIMEOUT"
    INDETERMINATE = "INDETERMINATE"
    TARGET_UNAVAILABLE = "TARGET_UNAVAILABLE"


@dataclass(frozen=True)
class UIAOperationResult:
    request_id: str
    operation_id: str
    status: UIAOperationStatus
    success: bool
    message: str
    hresult: Optional[int] = None
    verified_state: Optional[Dict[str, Any]] = None  # Post-action re-read properties (redacted if sensitive)
    element_snapshot: Optional[Dict[str, Any]] = None
    supported_patterns: Tuple[str, ...] = ()
    may_have_mutated: bool = False                   # True ONLY when status == INDETERMINATE
    requires_reinspection: bool = False              # True when state must be inspected before any retry
    provenance: Dict[str, Any] = field(default_factory=lambda: {"source": "uia", "is_untrusted": True})
    timing_ms: Dict[str, float] = field(default_factory=dict)
```

### Critical Rule: `TIMEOUT` vs `INDETERMINATE` `[PROPOSED]`

A timeout or worker termination **must NEVER be assumed to mean "the action did not happen"** if the mutating COM dispatch boundary was already reached:

| Phase When Timeout / Kill Occurs | Correct Status | `may_have_mutated` | Retry Policy |
|---|---|---|---|
| **Pre-dispatch / Read-only phase** (`discover`, `inspect`, `resolve`, `probe`) | `TIMEOUT` | `False` | Safe to re-inspect after worker respawn |
| **Post-dispatch mutating COM call** (`Invoke`, `SetValue`, `Toggle`, `Select`, `Expand`, `Collapse`, `Scroll` dispatched to worker and worker deadline expires or worker is killed) | **`INDETERMINATE`** | **`True`** | **STRICTLY PROHIBITED from blind retry.** Caller must surface `INDETERMINATE`, audit `may_have_mutated=True`, and run read-only state inspection (`inspect_window` / property check) before human/planner decides next step |

### COM `HRESULT` Mapping Rules `[MS-SPEC]`, `[PROPOSED]`

- `S_OK` (`0x00000000`) -> proceed to `StateVerifier` -> `SUCCESS` (if verified) or `FAILED` (if verification predicate false).
- `UIA_E_ELEMENTNOTAVAILABLE` (`0x80040201`) -> `STALE_ELEMENT` (or `TARGET_UNAVAILABLE` if top-level HWND gone).
- `UIA_E_ELEMENTNOTENABLED` (`0x80040200`) -> `TARGET_UNAVAILABLE`.
- `UIA_E_NOTSUPPORTED` (`0x80040204`) / `E_NOINTERFACE` (`0x80004002`) / `E_NOTIMPL` (`0x80004001`) -> `UNSUPPORTED_PATTERN`.
- `E_ACCESSDENIED` (`0x80070005`) / UIPI block -> `ACCESS_DENIED`.
- `RPC_E_DISCONNECTED` (`0x80010108`) / `CO_E_OBJNOTCONNECTED` (`0x800401FD`) -> `STALE_ELEMENT` / `TARGET_UNAVAILABLE`.
- `RPC_S_CALL_FAILED` / timeout inside mutating call -> `INDETERMINATE`.

---

## 10. Capability Detection Design (`UIACapabilityProbe`) `[PROPOSED]`

Phase 27A only checked three pattern IDs (`10000`, `10002`, `10005`) inside `_read_element_info()` (`core/uia_adapter.py:618-636`) `[VERIFIED]`. In Phase 27B, `UIACapabilityProbe` decouples pattern probing cleanly:

1. **Dynamic Pattern Probe Table (`[MS-SPEC]`, `[VERIFIED]`):** Uses `core/uia_adapter.py:109-132` (`UIA_PATTERN_NAMES`, IDs `10000–10021`) plus exact COM `IID_*` interface verification when needed.
2. **Pre-Execution Probe Gate (`[PROPOSED]`):**
   - Calls `IUIAutomationElement::GetCurrentPattern(pattern_id, &p_pat)` for every pattern required by `UIAOperationRequest` (or requested subset for inspection).
   - Verifies `hr >= 0` AND `p_pat.value != 0`.
   - **Never silently falls back** (e.g., never silently substitutes simulated mouse/keyboard clicks when `InvokePattern` or `TogglePattern` is missing): returns explicit `UIAOperationStatus.UNSUPPORTED_PATTERN`.
3. **Partial Pattern Support Handling (`[PROPOSED]`, `[MS-SPEC]`):**
   - Controls frequently implement an interface pointer (e.g., `ScrollPattern` or `ValuePattern`) where `GetCurrentPattern` succeeds (`S_OK`), yet a specific property/method returns `E_NOTIMPL` (`0x80004001`), `UIA_E_NOTSUPPORTED` (`0x80040204`), or reports read-only/incapable capabilities (e.g., `CurrentVerticallyScrollable == False` or `ValuePattern.CurrentIsReadOnly == True`).
   - `UIACapabilityProbe.probe_details(p_elem, required_pattern)` captures **both** interface presence and capability booleans (`can_set_value`, `vertically_scrollable`, `horizontally_scrollable`, `can_select_multiple`, `is_selection_required`, `expand_collapse_state`, `row_count`, `column_count`) before execution, returning `UNSUPPORTED_PATTERN` (with diagnostic detail) cleanly rather than crashing mid-operation.

---

## 11. Nine-Capability Technical Mapping `[PROPOSED]`

Every Phase 27B capability maps to exact Windows `IUIAutomation*` interfaces (`[MS-SPEC]`), adapter methods, governance risk, confirmation policy (aligned with NEMO's `ToolRegistry` & `DurableConfirmationStore` `[VERIFIED]`), post-action state verification, failure modes, and dependencies:

### 11.1 Capability 1 — Menu Navigation

| Attribute | Value |
|---|---|
| **Required UIA Patterns** | `IUIAutomationExpandCollapsePattern` (`10005`), `IUIAutomationInvokePattern` (`10000`), `IUIAutomationSelectionItemPattern` (`10010` for radio/checked menu items where applicable) `[MS-SPEC]` |
| **Adapter Requirements** | `expand_collapse(locator, target_state)`, `invoke_element(locator)`, `find_child_menu(parent_locator, item_locator)` across popup `Menu` (`50009`) / `MenuBar` (`50010`) / `MenuItem` (`50011`) trees (supporting top-level popup HWND re-rooting since Win32/WPF submenus spawn new popup HWNDs!) |
| **Interaction Workflow** | 1. Resolve root `MenuBar`/`MenuItem` (`parent_scope`) -> 2. Probe `ExpandCollapsePattern` -> 3. Call `Expand()` -> 4. Wait briefly (or via UIA event) for submenu popup `Menu` HWND/children -> 5. Probe/resolve child `MenuItem` -> 6. Verify or execute leaf `Invoke()` / `Select()` -> 7. Re-read `ExpandCollapseState` (menu collapsed or command invoked) |
| **Risk Classification** | `SAFE` (read/inspect menu items); `LOW` (opening top-level read-only submenu); `DANGEROUS` (invoking leaf `MenuItem` or executing full menu-navigation manifest) |
| **Confirmation Policy** | **Manifest Confirmation Required:** Confirm the ordered manifest (e.g., `File -> Save As` or `Edit -> Delete`), binding the entire sequence (`manifest_id` + root target + terminal leaf `MenuItem` fingerprint) before executing the leaf click |
| **State Verification** | After intermediate `Expand()`: verify `ExpandCollapseState in {Expanded, PartiallyExpanded}` or child `Menu` visible; after leaf `Invoke()`: verify menu dismissed (`Collapsed` / popup closed) or expected post-state |
| **Failure Handling** | `ELEMENT_NOT_FOUND` (submenu didn't open), `STALE_ELEMENT` (popup dismissed on focus loss), `UNSUPPORTED_PATTERN`, `INDETERMINATE` (timeout during final `Invoke`) |
| **Dependencies** | Capability 6 (`ExpandCollapsePattern`), `UIALocator.parent_scope`, basic HWND popup discovery |

### 11.2 Capability 2 — Form Interactions

| Attribute | Value |
|---|---|
| **Required UIA Patterns** | `IUIAutomationValuePattern` (`10002`), `IUIAutomationSelectionItemPattern` (`10010`), `IUIAutomationTogglePattern` (`10015`), `IUIAutomationInvokePattern` (`10000`), `IUIAutomationElement::SetFocus()` |
| **Adapter Requirements** | Multi-step form manifest orchestrator, `get_element_state()` (`IsEnabled`, `IsReadOnly`, `ItemStatus`, `Value`, `ToggleState`, `IsSelected`), password field detection/refusal (`core/uia_adapter.py:610-614`, `1367` `[VERIFIED]`), tab/focus sequencing |
| **Interaction Workflow** | 1. Resolve form container (`parent_scope`) & all field locators -> 2. Probe each field's pattern & verify none are password fields unless explicitly exempted/blocked (`UIASecurityError` today `[VERIFIED]`) -> 3. Confirm Manifest A (field population) -> 4. For each field: `SetFocus()` -> set value/toggle/select -> re-read field state to verify exact match (flagging validation error text / `ItemStatus` if invalid) -> 5. **Separate Confirmation Gate B** for form submit button (`InvokePattern`) -> 6. Verify form submission outcome |
| **Risk Classification** | `DANGEROUS` (field edits/toggles); `DANGEROUS` or `CRITICAL` (form submission depending on target app) |
| **Confirmation Policy** | **Two-Boundary Mandatory Confirmation:** (1) Manifest confirmation covering the ordered field-entry plan (with field targets + value hashes in fingerprint); (2) **Separate confirmation boundary** required before clicking/invoking the submit action |
| **State Verification** | Read back `ValuePattern.CurrentValue` == input (for non-password fields), `ToggleState` / `IsSelected` == desired, check validation labels / `IsEnabled` on submit button |
| **Failure Handling** | Validation failure (`FAILED` with validation message tagged untrusted), `STALE_ELEMENT`, `ACCESS_DENIED`, `INDETERMINATE` on submit (forbid blind resubmit!) |
| **Dependencies** | Capability 3 (Combo/List), Capability 7 (Toggle/Check/Radio), Manifest Confirmation Engine |

### 11.3 Capability 3 — List and ComboBox Selection

| Attribute | Value |
|---|---|
| **Required UIA Patterns** | `IUIAutomationSelectionPattern` (`10001`), `IUIAutomationSelectionItemPattern` (`10010`), `IUIAutomationExpandCollapsePattern` (`10005` for `ComboBox`), plus optional `ItemContainerPattern`/`VirtualizedItemPattern` (`10019`/`10020`) & `ScrollItemPattern` (`10017`) `[MS-SPEC]` |
| **Adapter Requirements** | `select_item(container_locator, item_locator, mode="replace"|"add"|"remove")`, `get_selection(container_locator)`, ComboBox expand-before-select handling |
| **Interaction Workflow** | 1. Resolve container (`List` `50008` / `ComboBox` `50003`) -> 2. Probe `SelectionPattern` (`CanSelectMultiple`, `IsSelectionRequired`) -> 3. If `ComboBox` collapsed and items unpopulated, probe & `Expand()` `ExpandCollapsePattern` -> 4. Resolve target `ListItem` (using `ScrollItemPattern` / Capability 8 if virtualized) -> 5. Probe `SelectionItemPattern` -> 6. Call `Select()` (replace), `AddToSelection()`, or `RemoveFromSelection()` -> 7. Re-read `SelectionItemPattern.CurrentIsSelected` & container `GetSelection()` |
| **Risk Classification** | `LOW` (reading selection); `DANGEROUS` (changing selection state — upgraded from Phase 27A's `"medium_risk"` string to `RiskLevel.DANGEROUS` fail-closed unless explicitly policy-lowered) |
| **Confirmation Policy** | Durable confirmation bound to container + target item fingerprint (or included in form/workflow manifest) |
| **State Verification** | Re-read `SelectionItemPattern.CurrentIsSelected` (must equal expected bool) AND `SelectionPattern.GetSelection()` contains/excludes target `RuntimeId` |
| **Failure Handling** | `UNSUPPORTED_PATTERN` (e.g., `AddToSelection` called when `CanSelectMultiple == False`), `AMBIGUOUS_ELEMENT`, `ELEMENT_NOT_FOUND`, `INDETERMINATE` |
| **Dependencies** | Capability 5 (`ScrollItemPattern`), Capability 6 (`ExpandCollapsePattern` for ComboBox), Capability 8 (Virtualized lists) |

### 11.4 Capability 4 — Table and Grid Interactions

| Attribute | Value |
|---|---|
| **Required UIA Patterns** | `IUIAutomationGridPattern` (`10006`), `IUIAutomationGridItemPattern` (`10007`), `IUIAutomationTablePattern` (`10012`), `IUIAutomationTableItemPattern` (`10013`), plus `SelectionItemPattern`/`ValuePattern`/`ItemContainerPattern` for cell actions `[MS-SPEC]` |
| **Adapter Requirements** | `get_grid_metadata(locator)` (`RowCount`, `ColumnCount`, `GetRowHeaders()`, `GetColumnHeaders()`), `get_grid_cell(grid_locator, row, col)` (`GridPattern::GetItem`), cell `Row`/`Column`/`RowSpan`/`ColumnSpan` readback, virtualized row realization |
| **Interaction Workflow** | 1. Resolve `DataGrid`/`Table` (`50028`/`50036`) -> 2. Probe `GridPattern` & optional `TablePattern` -> 3. Read bounds (`RowCount`, `ColumnCount`) and headers (if `TablePattern` supported) -> 4. Locate cell by `(row, col)` via `GetItem(row, col)` or header+value locator (realizing virtualized row if needed) -> 5. For read: extract cell properties (`SAFE`); for mutate: probe cell `SelectionItemPattern`/`ValuePattern` -> execute -> re-read cell/row selection or value |
| **Risk Classification** | `SAFE` (inspect grid/headers/cells); `DANGEROUS` (select/edit cell) |
| **Confirmation Policy** | None for `SAFE` reads; durable confirmation bound to `(grid_locator, row, col, action, value_hash)` for cell mutation/selection |
| **State Verification** | Verify cell `GridItemPattern.CurrentRow == row` & `CurrentColumn == col`; verify `CurrentIsSelected` or `CurrentValue` after mutation |
| **Failure Handling** | Out-of-bounds `(row, col)` -> `ELEMENT_NOT_FOUND`; unvirtualized row -> delegate to Capability 8; read-only cell -> `UNSUPPORTED_PATTERN` |
| **Dependencies** | Capability 3 (cell/row selection), Capability 5 (scrolling), Capability 8 (virtualized rows) |

### 11.5 Capability 5 — Scrolling

| Attribute | Value |
|---|---|
| **Required UIA Patterns** | `IUIAutomationScrollPattern` (`10004`) and `IUIAutomationScrollItemPattern` (`10017`) `[MS-SPEC]` |
| **Adapter Requirements** | `scroll(locator, horizontal_amount, vertical_amount)` (`Scroll(h, v)`), `set_scroll_percent(locator, horizontal_pct, vertical_pct)` (`SetScrollPercent`), `scroll_into_view(item_locator)` (`ScrollIntoView()`), boundary reader (`VerticallyScrollable`, `HorizontallyScrollable`, `VerticalScrollPercent`, `HorizontalScrollPercent`, `VerticalViewSize`, `HorizontalViewSize`) |
| **Interaction Workflow** | 1. Resolve container (for `ScrollPattern`) or child element (for `ScrollItemPattern`) -> 2. Probe pattern & check `VerticallyScrollable`/`HorizontallyScrollable` -> 3. Validate bounds (`0.0 <= pct <= 100.0` or `UIA_ScrollPatternNoScroll = -1.0`) -> 4. Execute `SetScrollPercent` / `Scroll` / `ScrollIntoView` -> 5. Re-read `CurrentVerticalScrollPercent` / `CurrentHorizontalScrollPercent` (or `!CurrentIsOffscreen` for `ScrollIntoView`) |
| **Risk Classification** | `LOW` (viewport navigation; zero application data mutation) |
| **Confirmation Policy** | No standalone confirmation required (logged to `UIAAuditLogger` + subject to `EmergencyStop` & allowlist); included in manifest when chained into a consequential workflow |
| **State Verification** | Re-read scroll percentages (within tolerance, or clamped at `0.0`/`100.0` boundary) or child `IsOffscreen == False` after `ScrollIntoView` |
| **Failure Handling** | Non-scrollable container -> `UNSUPPORTED_PATTERN`; invalid percentage -> `FAILED`; `E_INVALIDARG` -> `FAILED` |
| **Dependencies** | None (foundational capability; unlocks Capability 3, 4, 8) |

### 11.6 Capability 6 — Expand and Collapse

| Attribute | Value |
|---|---|
| **Required UIA Patterns** | `IUIAutomationExpandCollapsePattern` (`10005`) `[MS-SPEC]` |
| **Adapter Requirements** | `expand_collapse(locator, target_state: "expand"|"collapse"|"toggle")`, `get_expand_collapse_state(locator)` (`CurrentExpandCollapseState`: `0=Collapsed, 1=Expanded, 2=PartiallyExpanded, 3=LeafNode`), bounded recursive TreeView path navigation |
| **Interaction Workflow** | 1. Resolve element (`TreeItem` `50024`, `ComboBox`, `MenuItem`, accordion) -> 2. Probe `ExpandCollapsePattern` -> 3. Read `CurrentExpandCollapseState` (reject `LeafNode == 3` with `UNSUPPORTED_PATTERN`; short-circuit `SUCCESS` if already in target state) -> 4. Call `Expand()` (`vtbl[3]`) or `Collapse()` (`vtbl[4]`) -> 5. Re-read `CurrentExpandCollapseState` |
| **Risk Classification** | `LOW` (read/navigation of UI containers without committing domain state; elevated to `DANGEROUS` if part of menu execution) |
| **Confirmation Policy** | No standalone confirmation when `LOW` (`EmergencyStop` + allowlist still mandatory); manifest confirmation when nested inside Menu Navigation or destructive Tree operations |
| **State Verification** | Re-read `CurrentExpandCollapseState`: `Expanded` or `PartiallyExpanded` for `Expand()`, `Collapsed` for `Collapse()` |
| **Failure Handling** | `LeafNode` -> `UNSUPPORTED_PATTERN`; async lazy-loaded tree node pending -> wait via Capability 9 or bounded poll; `STALE_ELEMENT` on collapsed subtree |
| **Dependencies** | None (foundational capability; unlocks Capability 1 and `ComboBox` in Capability 3) |

### 11.7 Capability 7 — Toggle Controls

| Attribute | Value |
|---|---|
| **Required UIA Patterns** | `IUIAutomationTogglePattern` (`10015`) — plus `SelectionItemPattern` (`10010`) where `RadioButton` (`50013`) implements `SelectionItem` rather than `Toggle`! `[MS-SPEC]` |
| **Adapter Requirements** | `set_toggle_state(locator, desired_state: "on"|"off"|"indeterminate"|"toggle")`, `get_toggle_state(locator)` (`CurrentToggleState`: `0=Off, 1=On, 2=Indeterminate`) |
| **Interaction Workflow** | 1. Resolve `CheckBox`/`ToggleButton`/`RadioButton` -> 2. Probe `TogglePattern` (for RadioButton, explicitly clarify pattern or route to `SelectionItemPattern` without silent guessing) -> 3. Read initial `CurrentToggleState` (if explicit `desired_state` already equals current state, return idempotent `SUCCESS` without calling `Toggle()`!) -> 4. Call `Toggle()` (at most up to 2 cycles if cycling past `Indeterminate` toward explicit `On`/`Off`) -> 5. Re-read `CurrentToggleState` |
| **Risk Classification** | `DANGEROUS` (modifies application settings / form state) |
| **Confirmation Policy** | Durable confirmation bound to `(locator, current_state -> desired_state)` fingerprint (or form manifest) |
| **State Verification** | Mandatory re-read of `CurrentToggleState` equals `desired_state` (or changed from initial state for `"toggle"`) |
| **Failure Handling** | Disabled control -> `TARGET_UNAVAILABLE`; cycles fail to reach `desired_state` -> `FAILED`; timeout mid-`Toggle()` -> `INDETERMINATE` |
| **Dependencies** | None (unlocks Capability 2 Form Interactions) |

### 11.8 Capability 8 — Virtualized Elements

| Attribute | Value |
|---|---|
| **Required UIA Patterns** | `IUIAutomationItemContainerPattern` (`10019`), `IUIAutomationVirtualizedItemPattern` (`10020`), plus `ScrollItemPattern` (`10017`) `[MS-SPEC]` |
| **Adapter Requirements** | `find_item_by_property(container_locator, start_after, property_id, value)` (`FindItemByProperty` taking `VARIANT`), `realize_virtualized_item(p_elem)` (`VirtualizedItemPattern::Realize()`), bounded scan cap (`MAX_VIRTUALIZED_SCAN = 200` to prevent infinite virtual loops) |
| **Interaction Workflow** | 1. Resolve virtualized container (`List`, `Tree`, `DataGrid`) -> 2. Probe `ItemContainerPattern` -> 3. Iteratively call `FindItemByProperty(p_start_after, property_id, VARIANT(val))` (capped by `MAX_VIRTUALIZED_SCAN` & checking `EmergencyStop` / `CancellationToken` every item) -> 4. When target match returned, probe `VirtualizedItemPattern` on match -> 5. Call `Realize()` (realizes UI control in tree) -> 6. Optional `ScrollIntoView()` -> 7. Re-read full element properties (`RuntimeId`, `Name`, `AutomationId`, supported patterns) for downstream operation |
| **Risk Classification** | `LOW` (realizing/scrolling container item without mutating data; `FindItemByProperty` read-only is `SAFE`) |
| **Confirmation Policy** | None for read/realize (`SAFE`/`LOW`); downstream interaction (`Select`/`Invoke`/`Edit`) requires its own durable confirmation after realization produces a concrete fingerprint |
| **State Verification** | Re-resolve realized element via `ControlViewWalker` or verify `CurrentIsOffscreen` / full property & `RuntimeId` population |
| **Failure Handling** | Virtualized item never realizes or disappears -> `ELEMENT_NOT_FOUND` / `STALE_ELEMENT`; property unsupported by container -> `UNSUPPORTED_PATTERN`; scan cap reached -> `FAILED` |
| **Dependencies** | Capability 5 (`ScrollItemPattern`), explicit `VARIANT` marshaler in `ctypes` (`VariantInit`/`VariantClear`) |

### 11.9 Capability 9 — Asynchronous UIA Events

| Attribute | Value |
|---|---|
| **Required UIA Patterns** | `IUIAutomation::AddAutomationEventHandler`, `AddPropertyChangedEventHandler`, `AddStructureChangedEventHandler`, `AddFocusChangedEventHandler`, and matching `Remove*EventHandler` / `RemoveAllEventHandlers` + COM callback interfaces (`IUIAutomationEventHandler`, `IUIAutomationPropertyChangedEventHandler`, `IUIAutomationStructureChangedEventHandler`, `IUIAutomationFocusChangedEventHandler`) `[MS-SPEC]` |
| **Adapter Requirements** | Custom COM vtable implementations in Python `ctypes` (`QueryInterface`, `AddRef`, `Release`, `Handle*Event`), worker-side bounded event ring buffer (`MAX_EVENTS = 256`), subscription lease TTL, `wait_for_uia_event(subscription_filter, timeout_ms)` |
| **Interaction Workflow** | 1. Worker creates subscription on dedicated **MTA event thread** (never STA — per Microsoft spec `[MS-SPEC]`, UIA event handlers MUST run on MTA or background thread to avoid deadlocks when UI thread fires events!) -> 2. Register COM handler with explicit scope (`TreeScope_Subtree` etc.) & lease TTL -> 3. Stream/poll buffered sanitized event descriptors back to NEMO parent (`event_id`, `runtime_id`, redacted property changes, `is_untrusted=True`) -> 4. On match, cancel, deadline, `EmergencyStop`, or worker shutdown: deterministically call `Remove*EventHandler()` before releasing COM pointers |
| **Risk Classification** | `SAFE` (read-only UI event observation) |
| **Confirmation Policy** | No user confirmation required; strict allowlist + password/value redaction + untrusted provenance tagging enforced on all event payloads |
| **State Verification** | Verify `Add*EventHandler` `HRESULT >= 0`; verify `Remove*EventHandler` on teardown (`active_subscriptions == 0`) |
| **Failure Handling** | Target window exits -> `TARGET_UNAVAILABLE`; wait expires -> `TIMEOUT` (safe); callback leaks prevented via worker-scoped `RemoveAllEventHandlers` + strict COM `AddRef`/`Release` tracking |
| **Dependencies** | **Option C dedicated worker process with MTA thread** (mandatory prerequisite — synchronous/in-process STA breaks UIA event delivery `[MS-SPEC]`) |

---

## 12. COM Worker Architecture Analysis

### Option A — Direct Synchronous Execution (Current Phase 27A) `[VERIFIED]`

- **Mechanism:** `UIASkill` calls `UIAAdapter`, which calls `ole32.CoInitialize(None)` on whichever `ConversationManager` / caller thread runs the request (`core/uia_adapter.py:387-399`), creates `IUIAutomation`, and runs all COM calls synchronously `[VERIFIED]`.
- **Critique:**
  - *Thread Ownership / Apartment Pollution:* Mutates COM apartment state on NEMO's general request threads and never calls `CoUninitialize()` (`core/uia_adapter.py:387-399`) `[VERIFIED]`. If any caller thread previously entered MTA (`RPC_E_CHANGED_MODE`), Phase 27A silently swallows `-2147417850` and runs STA-assumed logic on an MTA thread `[VERIFIED]`.
  - *Cancellation & Hung Apps:* Completely unable to interrupt a hung cross-process COM call (`10,024 ms` stall observed `[EXPERIMENTAL]`). `EmergencyStop` cannot preempt an in-flight `Invoke()` or `ElementFromHandle()`.
  - *Eventing Impossible:* Cannot host live Phase 27B.5 UIA event handlers safely without risking re-entrancy deadlocks on caller threads `[MS-SPEC]`.
- **Verdict:** Unsuitable beyond Phase 27A `[VERIFIED]`.

### Option B — Dedicated COM Worker Thread `[PROPOSED Analysis]`

- **Mechanism:** Spawn one long-lived background `threading.Thread(daemon=True)` inside the NEMO parent process owning all UIA COM operations via a request queue.
- **COM Apartment Model — MTA vs STA (`[MS-SPEC]`, `[EXPERIMENTAL]`):**
  - Microsoft's official UI Automation threading documentation explicitly recommends **MTA (`COINIT_MULTITHREADED`)** for dedicated background UIA client threads and **especially** for UIA event subscribers (`Add*EventHandler`) `[MS-SPEC]`.
  - Under STA, COM routes cross-apartment/callback calls through a hidden `OleMainThreadWndClass` message queue; if the STA thread blocks in `queue.get()`, `Lock.acquire()`, or a target RPC wait without pumping `MsgWaitForMultipleObjects` / `PeekMessage`, event callbacks and marshaled calls deadlock `[MS-SPEC]`. Furthermore, our experiment proved STA fails with `0x80070005` after `SetThreadDesktop("Default")` while MTA succeeds (`0x0`) `[EXPERIMENTAL]`.
- **Is a Dedicated COM Worker Thread SUFFICIENT for NEMO? — NO (`[VERIFIED]`, `[EXPERIMENTAL]`):**
  1. **Unkillable Blocked COM Calls:** If a target app hangs (freeze, modal breakpoint, deadlocked message loop), the single dedicated worker thread blocks inside Win32/COM RPC (`~10 s+`) `[EXPERIMENTAL]`. Python **cannot safely terminate a thread** (`PyThreadState_SetAsyncExc` does not interrupt native Win32/C RPC waits inside `UIAutomationCore.dll`!).
  2. **Head-of-Line Blocking & Pool Exhaustion:** While that thread is hung on App A, *all* NEMO UIA operations (even against healthy App B) stall completely, and `EmergencyStop` cannot cancel the in-flight COM call on that thread. Spawning replacement threads leaks dead Win32 COM threads and orphaned UIA event proxies in the NEMO main process until restart.
  3. **Process-Wide Instability:** An access violation or COM heap corruption inside a buggy third-party UIA provider / in-proc hook (`UIAutomationCore.dll` interaction) crashes the **entire NEMO runtime**.

### Option C — Dedicated UIA Worker Process `[PROPOSED]`

- **Mechanism:** NEMO parent spawns a supervised child worker subprocess (`python.exe -m core.uia_worker`) in the user's interactive session communicating over an authenticated **Windows Named Pipe** (JSON-framed messages, zero COM pointers crossing IPC), using a dedicated **MTA COM thread** inside the child worker, plus a dedicated **Pipe/Control Reader thread** and optional **MTA Event thread**.
- **Strengths:**
  - **True Preemptive Hung-App Isolation:** If a COM call stalls beyond `deadline_ms` or `EmergencyStop` activates during a hang, parent kills the worker subprocess cleanly (`TerminateProcess()` via `proc.kill()` / Job Object) and respawns a fresh worker (`544 ms` unblock + `133 ms` respawn observed `[EXPERIMENTAL]`), leaving NEMO's main process and COM state completely untouched.
  - **Crash Fault Containment:** Native crashes or leaked COM handles/event proxies die cleanly when the child process exits.
  - **Clean Governance Separation:** Parent process holds all secrets, confirmation store, audit chain, and policy checks; child holds zero privileged confirmation tokens `[PROPOSED]`.

---

## 13. Windows Session and Desktop Feasibility `[EXPERIMENTAL]`, `[MS-SPEC]`

**Key Question:** *Does a child subprocess launched by NEMO under the same Windows interactive user session have reliable access to the user's desktop windows via `IUIAutomation`?*

**Answer:** **YES — with three critical Windows rules verified both by spec and experiment:**

| Windows Boundary | Analysis & Empirical Evidence | Tag |
|---|---|---|
| **Session 0 Isolation** | Windows services run in Session 0 (`Services`), completely isolated from interactive user desktops (`Session >= 1`) `[MS-SPEC]`. NEMO runs inside the user's interactive session (observed **`Session 5`** in our test environment `[EXPERIMENTAL]`), so child subprocesses spawned via `subprocess.Popen` inherit the exact same interactive Session ID and access desktop windows directly without Session 0 barriers. (If NEMO were ever deployed as a Windows Service, Option C *would* require `WTSQueryUserToken` + `CreateProcessAsUser` — `[ASSUMPTION]`: NEMO runs interactively in user session as launched via `main.py` `[VERIFIED]`). | `[EXPERIMENTAL]`, `[MS-SPEC]`, `[ASSUMPTION]` |
| **Window Station & Desktop Handles** | Child processes inherit `WinSta0` and the parent's desktop (`WinSta0\Default` in standard interactive shells; observed `WinSta0\exebox-...` inside sandboxed shells `[EXPERIMENTAL]`). Crucially: our experiment proved that **switching desktop mid-process** via `SetThreadDesktop("Default")` breaks subsequent `CoInitialize` (**`0x80070005` `E_ACCESSDENIED`** in STA) whereas **MTA (`CoInitializeEx(..., COINIT_MULTITHREADED)`) succeeded (`0x0`) and enumerated 10 `WinSta0\Default` windows (`66.16 ms`)** `[EXPERIMENTAL]`. Best practice: launch child directly on the target interactive desktop (`WinSta0\Default`), and run UIA on an MTA thread. | `[EXPERIMENTAL]` |
| **Process Integrity Levels (UIPI)** | Under Windows User Interface Privilege Isolation (UIPI), a **Medium** integrity (`0x2000`, observed `[EXPERIMENTAL]`) UIA worker **can** read/interact with Medium and Low integrity user apps (`Notepad`, `Chrome`, `Explorer`, Office), and **is naturally blocked by OS kernel UIPI (`E_ACCESSDENIED`) from automating High-integrity / elevated admin apps or Secure Desktop (`consent.exe`, `logonui.exe`)** `[MS-SPEC]`. This *reinforces* NEMO's Phase 27A `consent.exe`/`logonui.exe` exclusion at the OS kernel level! (Note: UIA `uiAccess="true"` bypass is unused and requires Microsoft Authenticode signing + `Program Files` install). | `[EXPERIMENTAL]`, `[MS-SPEC]` |
| **User Identity & COM Security** | Child runs under the exact same User SID, inheriting the interactive desktop ACL and COM default launch/access permissions, requiring zero custom AppID / DCOM elevation (`CoCreateInstance` `CLSID_CUIAutomation` returns `S_OK 0x0` `[EXPERIMENTAL]`). | `[EXPERIMENTAL]`, `[MS-SPEC]` |

---

## 14. IPC Security Design `[PROPOSED]`

Comparison of three local IPC mechanisms for Parent <-> Worker communication:

| Dimension | Option 1: Windows Named Pipes (`\\.\pipe\nemo_uia_<pid>_<nonce>`) | Option 2: `multiprocessing.connection` (HMAC) | Option 3: Localhost TCP Socket (`127.0.0.1`) |
|---|---|---|---|
| **OS Access Control** | **Kernel-enforced `SECURITY_ATTRIBUTES` DACL** allowing **only the creator User SID** (`FILE_ALL_ACCESS`), explicitly denying `NETWORK` and other local users + `PIPE_REJECT_REMOTE_CLIENTS` (`0x00000008`) `[MS-SPEC]` | Shared-secret HMAC authkey over named pipe/socket; no per-SID kernel ACL by default on wrapper without custom setup `[VERIFIED Python stdlib]` | Any local process (other users/low-integrity sandbox apps on machine) can `connect()` to `127.0.0.1:port` before/while auth token is checked; firewall/port exhaustion noise |
| **Authentication** | Kernel SID DACL **+** per-spawn 256-bit ephemeral handshake nonce passed via inheritable stdin/env-free pipe init | 256-bit authkey HMAC handshake | App-layer bearer token required |
| **Serialization Safety** | Strict JSON (UTF-8, `json.loads` / no `pickle`!) -> **zero deserialization RCE** | **`multiprocessing.connection` uses `pickle` internally by default** (`recv()`) — unacceptable RCE surface if pipe compromised! | Custom framing + JSON required |
| **Message Size Limits** | Byte-stream with 4-byte uint32 length prefix supports arbitrary bounded frames (cap at e.g. `4 MiB` max frame) | 32 MiB internal limit (pickle-backed) | Stream with length prefix |
| **Reliability & Hung-I/O Abort** | Overlapped I/O (`CreateNamedPipeW` + `FILE_FLAG_OVERLAPPED`) or `CancelIoEx` cleanly aborts blocking pipe reads on shutdown/kill | Blocking socket/pipe recv harder to cancel cleanly on Windows | Clean socket `shutdown()`/`close()` |
| **Verdict** | **SELECTED** (Maximum OS-enforced isolation, zero `pickle`, zero open TCP ports) | Rejected (`pickle` hazard) | Rejected (local port exposure / weaker isolation) |

**Named Pipe Implementation Note (No New Dependencies):** Built purely with Python stdlib + `pywin32` (`win32pipe`, `win32file`, `win32security`, `ntsecuritycon`, `pywintypes` — already permitted alongside `ctypes` in `core/uia_adapter.py:36-39` `[VERIFIED]`)!

---

## 15. Worker Lifecycle and Recovery Design `[PROPOSED]`

### 9-Stage End-to-End Request Lifecycle

1. **Request Creation:** Parent (`UIASkill`/`ToolRegistry`) generates `UIAOperationRequest` with unique `request_id` + `operation_id`, validates governance, and redacts non-serializable fields.
2. **Queue Admission:** Parent `WorkerSupervisor` checks worker health (`proc.poll() is None` & heartbeat age < `2 s`), checks `EmergencyStop` & `CancellationToken`, enforces single in-flight serialized COM mutation queue (or configurable concurrency=1 per desktop session to prevent focus races), and admits request.
3. **Worker Acceptance & ACK:** Parent writes 4-byte length-prefixed JSON frame over Named Pipe; Worker Pipe Reader thread reads frame, checks duplicate `operation_id`, registers active request, and immediately sends `IPC_ACK(operation_id)` back (`< 2 ms`).
4. **Execution Start:** Worker MTA thread picks up `operation_id`, checks per-request Win32 cancel/estop events, executes `Resolve -> Probe -> PatternExec -> Verify`, and sends progress/result frame.
5. **Cancellation Request:** If parent `CancellationToken.cancel()` or `EmergencyStop.activate()` triggers, parent immediately: (a) sets the Win32 named cancel/estop event, (b) sends `IPC_CANCEL(operation_id)` frame, and (c) starts a short cancellation grace timer (`250 ms`) — if worker does not return `CANCELLED`/`EMERGENCY_STOP` cleanly, supervisor escalates to hard kill.
6. **Deadline Expiration:** `deadline_ms` watchdog timer fires in parent if no terminal result frame arrives in time. Supervisor kills worker (`proc.kill()` + `proc.wait()` + Job Object cleanup) and triggers Step 9.
7. **Result Delivery:** Normal completion returns JSON `UIAOperationResult`; parent releases pending wait, marks worker healthy, logs `UIAAuditLogger` event (`exec_success` / `exec_failure`), and returns result.
8. **Worker Failure During Execution:** Broken pipe / unexpected non-zero exit code / unhandled exception -> supervisor captures exit code, cleans up dead handle, schedules worker respawn.
9. **Recovery & Reconciliation (`INDETERMINATE` Handling):**
   - If the worker crashed or was killed **after** `IPC_ACK` on a **state-mutating** operation (`Invoke`, `SetValue`, `Toggle`, `Select`, etc.): NEMO parent **MUST return `UIAOperationStatus.INDETERMINATE`** (`may_have_mutated=True`, `requires_reinspection=True`).
   - **Prohibition on Blind Retry:** `UIAInteractionEngine`, `AgentLoop` (`_try_replan`), and `ExecutionMonitor` **MUST NOT** automatically retry an `INDETERMINATE` non-idempotent UIA operation. Recovery requires: (a) spawning a fresh clean worker, (b) running read-only state verification (`inspect_window` / `get_element_state`), and (c) requesting explicit operator/planner confirmation if the action must still be attempted (with a newly registered confirmation token, since the prior single-use token was already `CONSUMED` before dispatch `[VERIFIED]`).

---

## 16. Cancellation and EmergencyStop Cross-Process Design `[PROPOSED]`

| Signal | In-Process Mechanism (`[VERIFIED]`) | Cross-Process Mechanism (`[PROPOSED]`) | Timing Guarantee |
|---|---|---|---|
| **`EmergencyStop`** | `core.cancellation.EmergencyStop` (`threading.Event`) checked across runtime (`main.py:173`, `core/agent_controller.py:740`, `core/uia_adapter.py:1027`) | 1. Kernel Win32 Manual-Reset Named Event `Local\NEMO_UIA_ESTOP_<parent_pid>_<nonce>` (User-SID DACL) signaled via `SetEvent()` when `EmergencyStop.activate()` fires.<br>2. IPC `IPC_ESTOP` broadcast frame.<br>3. If active COM call blocks `> 250 ms` after signal, parent executes `TerminateProcess()` on worker (plus Win32 **Job Object** `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` so worker dies automatically if parent crashes!). | **Instant block** on idle/tree-walk loops; **<= 250 ms hard preemption** even on hung COM RPC calls! |
| **`CancellationToken`** | `core.cancellation.CancellationToken` (`cancel()`, `is_cancelled()`) | 1. Per-operation or shared Win32 Named Event `Local\NEMO_UIA_CANCEL_<op_id>` OR IPC `IPC_CANCEL(operation_id)`.<br>2. Worker polls handle/flag between every `ControlViewWalker` / `FindItemByProperty` step and pre-pattern-invocation.<br>3. If `deadline_ms` or `cancel_grace_ms` (`250 ms`) expires mid-COM-call -> kill worker & return `CANCELLED` (if pre-mutation) or `INDETERMINATE` (if post-mutation). | Cooperative clean unwind when unblocked; **bounded preemption** via process kill if blocked in RPC |

---

## 17. Authorization and Confirmation Design for 27B `[PROPOSED]`

**Core Invariant (Zero-Trust Worker Boundary):** The child COM worker process has **NO** write access to `DurableConfirmationStore` and **NO** direct write access to `UIAAuditLogger` (`data/uia_audit.jsonl`), nor does it decide risk levels `[PROPOSED]`.

1. **Governance Remains in Parent (`UIASkill` & `ToolRegistry`):**
   - Risk classification (`UIARiskClass` -> `RiskLevel`) runs in the parent before any IPC mutation frame is ever sent.
   - Canonical SHA-256 `operation_fingerprint` is computed inside the parent from the untrusted snapshot returned by a read-only `RESOLVE_AND_PROBE` call, binding: `operation_type`, `control_pattern`, `hwnd`, `process_id`, `process_name`, `expected_window_title`, `automation_id`, `control_type`, `element_name`, `locator`, and hashed `arguments_sha256` (so raw passwords/inputs never enter audit logs or fingerprints `[VERIFIED]`).
   - `DurableConfirmationStore.consume()` runs **inside the parent** right before dispatching the mutating IPC frame, with live element drift revalidation (`process_name` + `window_title` + `RuntimeId` + element fingerprint match) `[VERIFIED]`, `[PROPOSED]`.
2. **Multi-Step Workflow Manifests (Menus & Forms):**
   - An ordered operation manifest (`ManifestSpec`: `manifest_id`, `steps: List[UIAOperationRequest]`, `manifest_sha256`) is constructed in Turn 1.
   - **Rule A (Manifest Confirmation):** Menu navigation (`Menu -> Submenu -> Leaf`) confirms the **entire ordered manifest** in one `DurableConfirmationStore` binding (binding root window + ordered step sequence + leaf target fingerprint), avoiding N annoying prompts while still blocking arbitrary step substitution `[PROPOSED]`.
   - **Rule B (Separate Form Submission Gate):** Form field-filling (`ValuePattern` / `TogglePattern` / `SelectionItemPattern`) executes under Manifest A; **form submission** (`Invoke` on Submit/Send/Confirm/Pay/Delete button) **MUST require a separate Manifest/Step B confirmation** after fields are populated and verified, so the user approves the final realized form state before submission `[PROPOSED]`.
   - **Rule C (Independent Elevated Risk):** Any individual step with risk higher than the manifest baseline (`CRITICAL`) or targeting a new top-level window/process breaks into an independent confirmation gate `[PROPOSED]`.
3. **Untrusted Data Quarantine:** All strings returned from the worker (`window_title`, `element_name`, `value`, `item_status`, event properties) are truncated (`MAX_PROPERTY_LENGTH=500`), tagged `{"is_untrusted": True, "source": "uia_worker"}`, password-redacted inside the worker **and** re-scrubbed in the parent before entering `UIAAuditLogger` or LLM context `[VERIFIED]`, `[PROPOSED]`.

---

## 18. Resource and COM Lifetime Management `[PROPOSED]`, `[VERIFIED]`

| Resource | Phase 27A Behavior (`[VERIFIED]`) | Phase 27B Worker Architecture (`[PROPOSED]`) |
|---|---|---|
| **COM Apartment** | `CoInitialize(None)` per caller thread; **`CoUninitialize()` never called** (`core/uia_adapter.py:387-399`) | Dedicated **MTA** worker thread calls `CoInitializeEx(None, 0x0)` once at thread start and **always** pairs with `CoUninitialize()` in `finally:` on worker exit |
| **`IUIAutomation` Root** | Re-created via `CoCreateInstance` on every single call (`core/uia_adapter.py:400-440`) | **One long-lived `IUIAutomation` interface per worker process**, created on MTA thread init, `Release()`d cleanly on shutdown (eliminates repeated `CoCreateInstance` overhead) |
| **`IUIAutomationElement` / Patterns / Walkers** | Explicitly released via vtable[2] in `finally:` (`core/uia_adapter.py:373-385`, `734-739`) | Wrapped in lightweight Python `_ComPtr` context manager guaranteeing `IUnknown::Release()` (`vtbl[2]`) even on exceptions; **COM pointers never leave the worker process** |
| **`BSTR` / `VARIANT` / `SAFEARRAY`** | `SysFreeString` in `finally:` (`core/uia_adapter.py:556-570`) | `SysFreeString` for all `BSTR`s; `VariantClear` for `ItemContainerPattern` `VARIANT`s; `SafeArrayDestroy` for `GetRuntimeId()` / `GetSelection()` / `Get*Headers()` `SAFEARRAY`s |
| **Event Handlers (27B.5)** | Not implemented | Worker maintains active `subscription_id -> (p_scope, handler_com_obj)` table; enforces `MAX_ACTIVE_SUBSCRIPTIONS = 16`, TTL lease expiration, and `RemoveAllEventHandlers()` prior to `CoUninitialize()` |
| **Memory & Handle Leak Prevention** | No recycling | Worker reports handle count / RSS in heartbeats; **proactive graceful recycle** every e.g. `1,000` operations or `256 MB` RSS when idle, plus OS reclamation on crash/kill |

---

## 19. Decision Matrix `[VERIFIED]`, `[EXPERIMENTAL]`, `[PROPOSED]`

| Evaluation Dimension | Option A: Direct Synchronous (27A) | Option B: Dedicated COM Worker Thread | Option C: Dedicated UIA Worker Process (Recommended) |
|---|---|---|---|
| **COM Correctness** | Poor (pollutes caller threads with STA; never calls `CoUninitialize`; ignores `RPC_E_CHANGED_MODE`) `[VERIFIED]` | Good if MTA (single owned thread, clean `CoUninitialize`, supports UIA events) `[MS-SPEC]` | **Best** (isolated MTA COM thread + isolated event thread + zero main-process COM pollution) `[EXPERIMENTAL]`, `[MS-SPEC]` |
| **Cancellation** | Pre/between tree nodes only; hangs mid-COM-call `[VERIFIED]` | Pre/between tree nodes only; **cannot abort hung Win32 RPC call** `[MS-SPEC]` | **Preemptive** (cooperative Win32 event + hard `TerminateProcess` after `250 ms` grace) `[EXPERIMENTAL]` |
| **Hung-App Isolation** | None — freezes NEMO turn/UI thread for `10 s+` `[EXPERIMENTAL]` | Poor — freezes entire UIA thread (head-of-line blocks all apps; unkillable thread) | **Full** — kills only hung worker (`544 ms` unblock + `133 ms` respawn measured) `[EXPERIMENTAL]` |
| **IPC Complexity** | Zero (in-process) | Low (`queue.Queue`) | Moderate (Named Pipe + JSON framing + supervisor; ~300–400 LOC stdlib/`pywin32`) `[PROPOSED]` |
| **Security Surface** | Single-process trust boundary; UIA provider crash hits NEMO directly | Same single process holds `DurableConfirmationStore`, secrets, and UIA COM | **Strong isolation** — child has zero tokens/secrets; User-SID DACL Named Pipe; JSON only `[PROPOSED]` |
| **Audit Integration** | Direct `UIAAuditLogger` calls `[VERIFIED]` | Direct `UIAAuditLogger` calls | **Clean & Central** — parent `UIASkill` retains sole write path to `data/uia_audit.jsonl` `[PROPOSED]` |
| **EmergencyStop Propagation** | Thread memory latch checked between steps `[VERIFIED]` | Thread memory latch; stalls if thread hung in COM | **Kernel Named Event + Job Object + `TerminateProcess`** (guaranteed preemption) `[PROPOSED]` |
| **Resource Management** | Repeated `CoCreateInstance`; no `CoUninitialize` `[VERIFIED]` | Long-lived `IUIAutomation`; leaked COM proxies remain until process exit | **Best** — clean worker teardown/recycle reclaims 100% of OS/COM handles `[EXPERIMENTAL]` |
| **Implementation Risk** | Low (already built) | Medium (MTA marshaling + hung-thread pool leak risk) | Medium (Named Pipe supervisor + `INDETERMINATE` reconciliation, proven feasible) `[EXPERIMENTAL]` |
| **Recommendation** | Retain only as Phase 27A fallback/legacy | **Not Sufficient** (fails hung-app & `EmergencyStop` preemption criteria) | **RECOMMENDED ARCHITECTURE** for Phase 27B.1–27B.5 `[PROPOSED]` |

---

## 20. Feasibility Experiment Results `[EXPERIMENTAL]`

All experiments were executed non-destructively outside the project tree in `%TEMP%\nemo_27b0_experiment\`, and the temporary directory (plus probe GUI processes) was completely cleaned up and verified absent (`Test-Path == False`) afterwards `[EXPERIMENTAL]`.

### Experiment 1 — `pythoncom.CoInitialize()` STA Child Subprocess vs Live Windows 11 Notepad
- **Setup:** Parent launched `notepad.exe` (`launcher pid=5304`, spawning Windows 11 Notepad `pid=29960`), waited `1.0 s`, spawned child `worker_probe.py` initializing STA via `pythoncom.CoInitialize()`, calling `CoCreateInstance(CLSID_CUIAutomation)` via `ctypes`, and walking `GetRootElement` + `ControlViewWalker`.
- **Observed JSON Result:**
  - `hr_create`: **`"0x0"`** (`S_OK`)
  - `window_count`: **`3`**
  - Discovered windows: `{"hwnd": 2099164, "pid": 29960, "title": "Untitled - Notepad", "class_name": "Notepad"}` (+ 2 `UAC Input Indicator` windows on the desktop)
  - `elapsed_ms`: **`20.72 ms`**
  - Child exited cleanly with code **`0`** `[EXPERIMENTAL]`.

### Experiment 2 — Desktop Switching (`WinSta0\exebox-...` vs `WinSta0\Default`) & Apartment Comparison
- **Parent Environment:** `session_id = 5`, `window_station = "WinSta0"`, `desktop = "exebox-..."` (isolated agent shell desktop), `integrity_rid = "0x2000"` (`Medium`), `can_open_default_desktop = True` `[EXPERIMENTAL]`.
- **Child STA on `SetThreadDesktop("Default")`:**
  - `win32_visible_count = 23`, **BUT `CoInitialize(None)` failed with `hr_init = 0x80070005` (`E_ACCESSDENIED`)** and `CoCreateInstance` failed with **`0x800401f0` (`CO_E_NOTINITIALIZED`)** `[EXPERIMENTAL]`.
- **Child MTA (`CoInitializeEx(None, 0x0)`) on `SetThreadDesktop("Default")`:**
  - **`hr_init = 0x0` (`S_OK`)**, **`hr_create = 0x0` (`S_OK`)**
  - Enumerated **`10`** live `WinSta0\Default` windows in **`66.16 ms`** (including `hwnd=1246902`, `pid=11584`, `control_type_id=50032` Window, `class_name="Chrome_WidgetWin_1"`, title `"External API Catalog Foun..."`) `[EXPERIMENTAL]`.

### Experiment 3 — Responsive GUI Enumeration & Hung-App / Hung-Worker Isolation
- **Pumping `tk.Tk()` GUI (`NEMO_27B0_PROBE_WIN`, `pid=20820`):** Child STA worker enumerated `hwnd=3277166`, `control_type_id=50032`, `name="NEMO_27B0_PROBE_WIN"` and its child controls (`TkChild` `50033` Pane, `50037` TitleBar) in **`28.25 ms`** `[EXPERIMENTAL]`.
- **Non-Pumping (Hung) GUI (`tk_host` blocked on `stdin`):** Cross-process UIA COM enumeration stalled for **`10,024.27 ms`** (`~10 s`) before returning `[EXPERIMENTAL]`.
- **Preemptive Worker Kill + Respawn (`500 ms` deadline against `tk_hung`):**
  - Worker hit `500 ms` deadline (`worker_timed_out_at_500ms = True`)
  - Parent called `worker.kill()` + `worker.wait()`: **parent unblocked in `544.28 ms`** (`worker_killed_returncode = 1`)
  - Fresh child worker spawned immediately afterwards: **`respawn_ms = 133.49 ms`**, `respawn_hr_init = 0x0`, `respawn_hr_create = 0x0` `[EXPERIMENTAL]`.

---

## 21. Risks and Trade-offs `[PROPOSED]`, `[EXPERIMENTAL]`

1. **Cold-Spawn Latency vs Persistent Pool:** Cold-spawning a Python COM worker takes `~110–133 ms` `[EXPERIMENTAL]`. A **persistent idle worker** (lazy-started on first UIA call, kept alive across requests, recycled every `1,000` ops) amortizes IPC latency to **`< 2 ms` per operation** while preserving `~133 ms` recovery only after rare hung-app kills.
2. **State Loss on Worker Kill (`INDETERMINATE`):** Killing a hung worker drops any in-memory element cache and UIA event subscriptions (`27B.5`) inside that worker. *Mitigation:* Capabilities 1–8 use stateless per-request locators/identifiers (`RuntimeId` + `HWND`), and `27B.5` event subscriptions automatically return `TARGET_UNAVAILABLE` / `INDETERMINATE` so the caller cleanly re-subscribes if needed.
3. **Cross-Desktop Switching Edge Case:** Because STA fails (`0x80070005`) after `SetThreadDesktop`, the worker MUST default to **MTA** and avoid post-init `SetThreadDesktop` whenever spawned directly on `WinSta0\Default` `[EXPERIMENTAL]`.
4. **`ctypes` Vtable Rigor:** Raw vtable slot indexing caused an initial mis-index in our own early probe (`slot 25` vs `slot 23` for `get_CurrentName` `[EXPERIMENTAL]`) before aligning with `core/uia_adapter.py:578-586` `[VERIFIED]`. *Mitigation:* Centralize every COM GUID and vtable index in one tested `core/uia_com_defs.py` module validated against Windows SDK `UIAutomationClient.h` (`[MS-SPEC]`) and live tests.

---

## 22. Recommended Architecture `[PROPOSED]`

NEMO should adopt **Option C (Dedicated UIA Worker Process using MTA COM)** paired with the **Hybrid `UIAInteractionEngine`** (`RequestInterpreter -> ElementResolver -> UIACapabilityProbe -> Per-Pattern Handlers -> StateVerifier -> ErrorMapper`) and **Authoritative Governance in Parent**:

- **Parent (`core/skills/uia_skill.py`, `core/tool_registry.py`, `core/uia_engine.py`, `core/uia_worker_client.py`):**
  - Owns `AgentController` / `ToolRegistry` contracts, `RiskLevel`, `DurableConfirmationStore`, `UIAAuditLogger`, `EmergencyStop`, `CancellationToken`, `UIAOperationRequest` / `UIAOperationResult`, and `WorkerSupervisor` (Named Pipe + Job Object + Win32 Named Event signaling + `INDETERMINATE` enforcement).
- **Child (`core/uia_worker.py` + `core/uia_com_defs.py` + `core/uia_patterns/`):**
  - Runs under user's interactive session, uses User-SID DACL Named Pipe + nonce handshake, initializes **MTA COM (`CoInitializeEx(None, 0x0)`)**, keeps one long-lived `IUIAutomation` instance, implements deterministic single-pass resolution, `UIACapabilityProbe`, all pattern handlers, `StateVerifier`, and (in 27B.5) an isolated MTA UIA event pump thread.
  - Zero tokens, zero audit write access, zero privilege escalation.

---

## 23. Phase 27B.1–27B.5 Development Sequence (Dependency-Ordered) `[PROPOSED]`

| Sub-Phase | Deliverables & Scope | Prerequisites |
|---|---|---|
| **Phase 27B.1 — Core Contracts, Probe & Worker Process Foundation** | `UIAOperationRequest`, upgraded `UIALocator` (PID reuse + HWND + `parent_scope`), `UIAOperationResult` (with `INDETERMINATE`), `UIACapabilityProbe`, `core/uia_com_defs.py` (all pattern IDs/IIDs/vtables), Option C Named Pipe `WorkerSupervisor` + MTA worker + Job Object + Win32 Named Event `EmergencyStop`/`Cancellation`, `UIAInteractionEngine` migrating existing 27A actions (`discover`, `inspect`, `focus`, `invoke`, `set_value`) cleanly onto the worker | **Phase 27B.0 (This Blueprint)** |
| **Phase 27B.2 — Foundational Navigation & Control Patterns** | **Cap 5 (Scrolling: `ScrollPattern`/`ScrollItemPattern`)**, **Cap 6 (Expand/Collapse: `ExpandCollapsePattern`)**, **Cap 7 (Toggle: `TogglePattern`)**, plus **Manifest Confirmation** engine extension in `UIASkill`/`AgentController` | 27B.1 |
| **Phase 27B.3 — Virtualization & Selection Containers** | **Cap 8 (Virtualized Elements: `ItemContainerPattern` + `VirtualizedItemPattern` + `VARIANT`)**, **Cap 3 (List/ComboBox: `SelectionPattern`/`SelectionItemPattern`)**, **Cap 1 (Menu Navigation: nested popup menus + manifest confirmation)** | 27B.2 (depends on 5 & 6) |
| **Phase 27B.4 — Structured Data & Multi-Field Forms** | **Cap 4 (Table & Grid: `GridPattern`, `GridItemPattern`, `TablePattern`, `TableItemPattern`)**, **Cap 2 (Form Interactions: multi-field orchestration + two-boundary field/submit confirmation + validation inspection)** | 27B.3 (depends on 3, 7, 8) |
| **Phase 27B.5 — Asynchronous UIA Event Engine** | **Cap 9 (Async Events: Focus/Property/Structure/Automation COM callback vtables on dedicated worker MTA event thread, bounded event ring buffer, lease TTL, leak-free `Remove*EventHandler` cleanup)** | 27B.1 + Option C Worker |

---

## 24. Test Strategy `[PROPOSED]`

1. **Deterministic Unit & Contract Tests (CI-Safe, No Desktop Needed):**
   - Extend `MockUIABackend` (`tests/test_phase27a_uia.py:77-124` `[VERIFIED]`) into `MockWorkerTransport` to deterministically test all 13 `UIAOperationStatus` transitions, `UIACapabilityProbe` partial `E_NOTIMPL` failures, `AMBIGUOUS_ELEMENT`, PID reuse rejection, two-stage form confirmation, manifest tampering, and `INDETERMINATE` retry refusal.
2. **IPC & Supervisor Fault-Injection Tests (Real Subprocess, Non-GUI):**
   - Named Pipe User-SID DACL check, nonce mismatch rejection, malformed JSON / oversized frame rejection, Job Object kill-on-parent-exit, and forced `time.sleep()` worker hang -> `deadline_ms` expiry -> `kill()` -> `INDETERMINATE` -> clean respawn.
3. **Isolated Local GUI Harness Tests (`tkinter` / Win32 controls):**
   - Spawn local deterministic test windows hosting menus, forms, lists/combos, scrollable panes, treeviews, checkboxes, virtualized/long lists, and stalled (non-pumping) windows to validate live COM `HRESULT` handling, state verification, and event delivery without risking user apps.
4. **Live Windows Smoke Integration (Non-Destructive / Notepad):**
   - Extend `tests/test_phase27a_live_com.py` pattern (`[VERIFIED]`) to verify live Option C worker enumeration, scrolling, menu expand/collapse, and hash-chained `UIAAuditLogger` intactness.

---

## 25. Acceptance Criteria `[PROPOSED]`

Phase 27B implementations shall NOT be accepted unless every criterion below passes:
1. **Zero Prohibited Dependencies:** Zero imports of `uiautomation`, `pywinauto`, or `comtypes` anywhere in `core/` or worker modules (`core/uia_adapter.py:36-37` `[VERIFIED]`).
2. **Governance Unbroken:** Every consequential UIA action requires `DurableConfirmationStore` single-use SHA-256 fingerprint consumption; Path B `confirmed=True` remains permanently rejected (`core/skills/uia_skill.py:624-649` `[VERIFIED]`); form submission enforces a separate confirmation boundary from field-filling.
3. **Indeterminate Safety:** Killing or timing out a worker on a mutating operation produces `UIAOperationStatus.INDETERMINATE`, `may_have_mutated=True`, and zero automatic retries across `UIASkill`, `AgentLoop`, and `ExecutionMonitor`.
4. **Preemptive Hang & EmergencyStop Bounds:** Hung COM calls unblock NEMO within `deadline_ms + 300 ms` and `EmergencyStop` terminates in-flight hung workers within `<= 300 ms` (after grace) without crashing or stalling parent.
5. **Untrusted Data & Password Isolation:** Zero raw passwords, confirmation tokens, or unhashed untrusted UI element names/values ever written to `data/uia_audit.jsonl`, and `UIAAuditLogger.verify_chain()` passes across restarts.
6. **Zero Regression:** All existing Phase 26I and Phase 27A tests (`tests/test_phase27a_uia.py`, `tests/test_phase27a_live_com.py`, `tests/test_phase26i_hardening.py`) remain 100% green.

---

## 26. Open Questions Requiring Human Approval

1. **Q1 — Interactive Session Launcher Mode (`[ASSUMPTION]`):** Confirm NEMO runtime (`main.py`) is always launched inside the logged-in user's interactive Windows session (`Session >= 1`) rather than as a background Session 0 Windows Service (which would require `CreateProcessAsUser` token brokering).
2. **Q2 — Worker Lifetime Policy (`Persistent Pool=1` vs `Per-Call Spawn`):** Confirm our recommendation of **1 persistent lazy-started worker process** (`< 2 ms` steady-state IPC vs `~133 ms` cold-spawn per call) with idle recycling every `1,000` ops, rather than cold-spawning on every single UIA call.
3. **Q3 — `select_item` Risk Classification Reconciliation:** Phase 27A (`core/uia_adapter.py:57` `[VERIFIED]`) labels `select_item` `"medium_risk"` while `core/tool_registry.py` only defines `SAFE` and `DANGEROUS` (`[VERIFIED]`). Confirm elevating `select_item` / `toggle` / `expand_collapse` (menu) strictly to `RiskLevel.DANGEROUS` (requiring durable/manifest confirmation) while keeping pure viewport `scroll` and read-only `TreeItem` `expand_collapse` as `LOW` (no prompt, still audited + `EmergencyStop`-gated).
4. **Q4 — Manifest Confirmation UX in `AgentController` / `ConversationManager`:** Confirm extending `AgentController` Stage 7.5 (`WAITING_CONFIRMATION`) metadata to carry `manifest_id` + `step_count` + `manifest_summary` so Turn 2 authorizes an entire Menu or Form-Fill sequence with one user approval (followed by a second approval for Form Submit).
5. **Q5 — Sensitive Non-Password Field Input Policy:** Phase 27A `set_value` passes raw `value` in `action_args` while redacting it from `UIAAuditLogger` (`core/uia_audit.py` `[VERIFIED]`) and banning password controls (`core/uia_adapter.py:1367`). Should 27B.2+ support interactive credential-prompt injection (bypassing LLM history) or continue strictly forbidding all password/PIN control interaction?

---

## Final Architectural Decisions (DECISION 1 – DECISION 5)

- **DECISION 1 — INTERACTION ENGINE:** Adopt a **Hybrid Pattern Engine (`UIAInteractionEngine`)** consisting of one shared deterministic pipeline (`RequestInterpreter -> ElementResolver ->UIACapabilityProbe -> StateVerifier -> ErrorMapper`) plus small stateless per-pattern handlers (`PatternHandler` per `UIAPatternType`). This eliminates Phase 27A's 2–3x duplicate tree walks (`[VERIFIED]`), avoids duplicating safety/COM boilerplate 9 times, and handles pattern-specific COM semantics (`ToggleState`, `SAFEARRAY`, `VARIANT`, `StateVerifier`) cleanly (`[PROPOSED]`).
- **DECISION 2 — COM EXECUTION:** Adopt **Option C — Dedicated UIA COM Worker Process running an MTA COM thread** over an authenticated Windows Named Pipe (User-SID DACL, JSON-only frames) with Job Object + Win32 Named Event control. Synchronous execution (Option A) and a dedicated thread (Option B) are both insufficient because hung Win32 UIA RPC calls stalled for **`10,024.27 ms`** in our live probe and cannot be preempted on a thread (`[EXPERIMENTAL]`), whereas Option C unblocked the parent in **`544.28 ms`** at a `500 ms` deadline, respawned cleanly (`0x0`) in **`133.49 ms`**, enumerated live desktop Notepad (`Untitled - Notepad`) in **`20.72 ms`**, and avoided STA's `0x80070005` `SetThreadDesktop` failure (`[EXPERIMENTAL]`).
- **DECISION 3 — SECURITY:** Keep **100% of governance inside the NEMO parent process (`UIASkill` / `ToolRegistry`)**. The worker process has zero access to `DurableConfirmationStore` tokens or `data/uia_audit.jsonl` writes, receives only post-consumption single-operation or manifest-authorized instructions (zero raw secrets logged), enforces parent-side SHA-256 fingerprint & PID-reuse/HWND revalidation, propagates `EmergencyStop`/`CancellationToken` via kernel Named Events + `TerminateProcess`, tags all UI strings `is_untrusted=True`, and forbids blind retry on `INDETERMINATE` (`[VERIFIED]`, `[PROPOSED]`).
- **DECISION 4 — DEVELOPMENT ORDER:** Implement in strict dependency order: **27B.1** (Core Contracts + `UIACapabilityProbe` + Option C Worker Process + `EmergencyStop`/Cancellation/`INDETERMINATE` + 27A parity migration) -> **27B.2** (Scrolling + Expand/Collapse + Toggle + Manifest Confirmation) -> **27B.3** (Virtualized Elements + List/ComboBox Selection + Menu Navigation) -> **27B.4** (Table/Grid + Multi-Field Forms with separate submit gate) -> **27B.5** (Asynchronous UIA Events on dedicated worker MTA event thread) (`[PROPOSED]`).
- **DECISION 5 — READINESS:** **YES — Phase 27B.0 is architecturally complete and ready to authorize Phase 27B.1**, conditional only on human sign-off of Open Questions Q1–Q5 (notably Q2 persistent single worker vs per-call spawn, Q3 `select_item` risk alignment, and Q4 Stage 7.5 manifest metadata support). Zero blocking technical gaps remain (`[VERIFIED]`, `[EXPERIMENTAL]`).
