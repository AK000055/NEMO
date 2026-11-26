# NEMO DEV-1.4 — Final Production Integration Verification

**Date:** 2026-11-21  
**Auditor:** Antigravity (Principal Software Architect / Application Security Auditor)  
**Branch:** `vision-v2`  
**HEAD (pre-audit):** `e489b173b772a0dcc41738d377d782706a79910b`  
**HEAD (post-audit):** `e489b173b772a0dcc41738d377d782706a79910b` — UNCHANGED  

---

## 1. Executive Summary

This report documents an independent, evidence-based verification of the NEMO DEV-1.4 corrective implementation. All source files and test execution were verified against actual code — no claims from prior reports were accepted without evidence.

**Verdict: ACCEPTED — READY FOR NEXT DEVELOPMENT MILESTONE**

All four correction classes (A1, A2/A3, B, C/D) are correctly implemented. All 105 DEV-1.4 tests pass. All regression suites pass. Real file I/O through the authorization chain was verified in an isolated temporary directory. The registry rollback was verified both by running T-C3-11 and by inline execution.

One documentation inconsistency was found (corrective report used the name `issue_task_context` to describe the production call; the actual production method on `DevelopmentTaskStore` is `issue_context`). This is cosmetic — the production call chain is correct.

One low-severity test coverage deficiency was confirmed: S-6 (`test_revoke_task_delegates`) has a weakened post-revocation assertion. This does not affect correctness of the implementation.

---

## 2. Repository and Git State

### Pre-audit state
```
Branch: vision-v2
HEAD:   e489b17 phase25d3: cross-process locking, durable retirement tombstones, concurrency hardening
Modified tracked (13 files):
  M core/agent_controller.py
  M core/durable_confirmation_store.py
  M core/permission_engine.py
  M core/production/permissions.py
  M core/skills/base.py
  M data/{app_discovery_cache,apps_registry,memory,routines}.json
  M data/user_intelligence/profile.json
  M main.py
  M tests/test_phase25c1_wiring.py
  M tests/test_phase25d3_concurrency_hardening.py
Untracked: .agents/, core/approval_state_store.py, core/development/,
           core/dispatch_intent_engine.py, reports/ (8 files),
           tests/ (13 DEV-1.4 and Phase 25D test files)
```

### Phase 1.2.8 discrepancy
The Phase 1.2.8 preflight reportedly showed 12 modified tracked files and did NOT list `main.py`. The current state shows 13 modified tracked files INCLUDING `main.py`. The DEV-1.4 implementation added a development-subsystem initialization block to `main.py` (lines 305–318). This change is legitimate and authorized — it is the production wiring block that installs `DevelopmentTaskStore` into `ORBITRuntime`. The discrepancy is explained by the fact that Phase 1.2.8 was authored before the `main.py` wiring was applied.

### Post-audit state
Identical to pre-audit. `git diff HEAD -- core/external_api/` = 0 lines (untouched).  
No files modified, staged, committed, or created in the repository during this audit.

---

## 3. Actual Runtime Startup Verification (Verification A)

### A1 — `attach_dev_store()` exists
**CONFIRMED CORRECT.**

```python
# core/agent_controller.py L730–749
def attach_dev_store(self, store: Any) -> None:
    """
    Wire a DevelopmentTaskStore for production authorization (DEV-1.4).
    ...
    """
    self._dev_store    = store
    self._dev_registry = store.registry   # kept for _resolve_work_scope compat
    _log.info(
        "[AGENT] DevelopmentTaskStore attached (registry=%s).",
        type(store.registry).__name__,
    )
```

### A2 — Object identity verified
Runtime verification (using real objects outside the repository):
```
_dev_store is store: True
_dev_registry is store.registry: True
_dev_registry is reg: True  (reg is the WorkScopeRegistry passed to DevelopmentTaskStore)
```

### A3 — `main.py` wiring
**CONFIRMED CORRECT.** Lines 305–318 of `main.py`:

```python
# ── DEV-1.4: Development subsystem wiring ──────────────
_dev_cfg = _raw_cfg.get("development", {})
if isinstance(_dev_cfg, dict) and _dev_cfg.get("enabled", False):
    from core.development.audit_record import get_shared_audit_log
    from core.development.work_scope_registry import WorkScopeRegistry
    from core.development.task_store import DevelopmentTaskStore
    _audit_path = _ROOT / "data" / "dev_audit.jsonl"
    self._dev_audit = get_shared_audit_log(_audit_path, enable_hash_chain=True)
    _dev_registry = WorkScopeRegistry(
        audit_log=self._dev_audit,
        require_audit=True,
    )
    self._dev_store = DevelopmentTaskStore(registry=_dev_registry)
    self.agent_controller.attach_dev_store(self._dev_store)
```

Findings:
- Correctly guarded by `development.enabled=True`
- Production registry uses `require_audit=True`
- Non-development startup: the block is entirely skipped — `_dev_store` and `_dev_registry` remain `None` on `AgentController`
- No exception handler wraps the block: initialization failures propagate to the caller

**One minor finding:** `attach_dev_store()` accepts `Any` and performs no input validation (no `isinstance` check). This matches the pattern of other `attach_*` methods in the controller (duck-typed). Acceptable for the current threat model.

### A4 — Full ORBITRuntime construction
Full runtime construction was not exercised (requires a real config environment with all subsystems). Instead, component-level identity was verified with real objects. This is documented as a limitation of this audit.

---

## 4. DevelopmentTaskStore API and Ownership (Verification B)

### Actual public API of `DevelopmentTaskStore`

| Method | Signature | Delegates to |
|---|---|---|
| `create_task` | `(task_id, project_scope, permitted_operations, permitted_path_patterns, ttl_seconds, agent_id) -> str` | `WorkScopeRegistry.register_scope()` |
| `issue_context` | `(token, agent_id, request_id, ttl_seconds) -> DevTaskContext` | `WorkScopeRegistry.issue_task_context()` |
| `create_live_handle` | `(context, enforcer) -> LiveAuthHandle` | `WorkScopeRegistry.create_live_handle()` |
| `revoke_task` | `(token) -> bool` | `WorkScopeRegistry.revoke_scope()` |
| `resolve_scope` | `(token) -> Optional[WorkScope]` | `WorkScopeRegistry.resolve_scope()` |
| `registry` | (property) | Direct `self._registry` |

**`issue_task_context()` does NOT exist on `DevelopmentTaskStore`.** It exists on `WorkScopeRegistry`. The corrective implementation report used this name incorrectly. The production call chain is:

```
AgentController.handle()
  → self._dev_store.issue_context(token, agent_id, request_id)
    → self._registry.issue_task_context(token, agent_id, ttl_seconds, request_id)
      → DevTaskContext(...)
```

This is **functionally correct** — `DevelopmentTaskStore.issue_context()` is the intended production API.

### Production bypass check
`_resolve_work_scope()` calls `self._dev_registry.resolve_scope()` directly (bypassing `DevelopmentTaskStore`). This is a **read-only lookup** (resolve, not mutate) and is the existing DEV-1 pattern. The store's `resolve_scope()` method delegates identically. This is a documentation inconsistency, not a security defect: resolve_scope is a read path with no audit side-effects that differ between the two code paths.

### Ownership chain
```
AgentController → DevelopmentTaskStore → WorkScopeRegistry → AuditLog
```
Confirmed implemented correctly for all mutating operations (`issue_context`, `create_live_handle`, `revoke_task`, `create_task`).

---

## 5. Live Authorization Execution Trace (Verification C)

### Complete `handle()` live-auth path (lines 1505–1546)

```python
# Phase B: execution
if _best is not None:
    _skill, _score = _best
    # DEV-1.4: resolve development scope and issue live auth handle
    _work_scope = self._resolve_work_scope(request)         # Token → WorkScope from registry
    _live_handle = None
    if _work_scope is not None and self._dev_store is not None:
        # Fail-closed: if live auth cannot be established, deny.
        try:
            from core.development.live_auth_handle import (
                LiveAuthHandle as _LiveAuthHandle,
                ScopeEnforcer  as _ScopeEnforcer,
            )
            _dev_token   = request.metadata.get("dev_task_token", "")
            _dev_ctx     = self._dev_store.issue_context(      # → DevelopmentTaskStore API
                token      = _dev_token,
                agent_id   = getattr(self, "_agent_id", "default"),
                request_id = request.request_id,
            )
            _enforcer    = _ScopeEnforcer(_work_scope.project_scope)
            _live_handle = self._dev_store.create_live_handle(  # → Registry-backed handle
                context  = _dev_ctx,
                enforcer = _enforcer,
            )
        except Exception as _live_exc:
            _log.warning("[AGENT] Dev live-auth failed ...")
            return self._error_response(                        # Fail-closed
                request,
                "Development authorization could not be established.",
                t_start,
            )
    _sk_ctx = _SkillCtx(
        ...
        work_scope        = _work_scope,          # DEV-1
        live_auth_handle  = _live_handle,         # DEV-1.4
    )
```

**Answers to required questions:**

1. **Trusted local `dispatch_id`:** Not explicitly present in handle() — `request_id` is used as the binding identity in the `DevTaskContext`. `uuid4()` is called in `WorkScopeRegistry.issue_task_context()` for `context_id`. The corrective report's claim that `dispatch_id` is generated locally is misleading — the per-dispatch identity is `context_id` (uuid4 inside `issue_task_context`), not a separate `dispatch_id` field. *(DOCUMENTATION INCONSISTENCY — not a defect)*
2. **`dispatch_id` distinct from `request_id`:** `context_id` (issued per authorization, uuid4) is distinct from `request.request_id`. ✅
3. **Request ID bound into context:** Yes — `request_id=request.request_id` passed to `issue_context`. ✅
4. **`handle()` calls DevelopmentTaskStore API:** Yes — `issue_context` and `create_live_handle`. ✅
5. **Real `DevTaskContext` created:** Yes — from `WorkScopeRegistry.issue_task_context()`. ✅
6. **Correct `ScopeEnforcer` used:** `ScopeEnforcer(_work_scope.project_scope)` — scope from registry, not from metadata. ✅
7. **`create_live_handle()` returns real `LiveAuthHandle`:** Verified by type check in real execution. ✅
8. **Exact handle passed to `SkillContext`:** `live_auth_handle=_live_handle` in `_SkillCtx(...)`. ✅
9. **Non-development requests unaffected:** Live-auth block only runs when `_work_scope is not None and self._dev_store is not None`. ✅
10. **`live_auth_handle` ever `None` for dev dispatch:** Only if `_work_scope is None` (failed scope resolution) OR `_dev_store is None`. In both cases the execution proceeds with `_live_handle = None` — but only because no skill was matched with a work scope in those scenarios. *(See Q14 below)*
11. **DevIOBroker obtains handle:** Via `SkillContext.live_auth_handle` — available to cooperative skills.
12. **Every I/O operation calls `authorize()` before I/O:** YES — confirmed in `io_broker.py`. Every method calls `_authorize_path()` as first step.
13. **Failed authorization prevents protected skill execution:** YES — `_error_response` returned before `_skill.execute()`.

**Q14 — Can a development request proceed with `live_auth_handle=None`?**

**Answer: YES, in one specific case.** If `_work_scope is None` (scope resolution failed or `_dev_registry` is `None`) AND `_best is not None` (a skill was selected), then:
- `_live_handle` stays `None`
- `_sk_ctx` is constructed with `live_auth_handle=None`
- `_skill.execute()` is called

This means a skill can execute with `live_auth_handle=None` if no dev token was present in the request (i.e., it's a non-development request handled by a skill). This is **by design** — not all skill requests are development requests. However, if a skill implementation assumes `live_auth_handle` is populated without checking, it would fail at the `DevIOBroker` level (which correctly raises `DevIOBrokerError` when handle is `None`). The enforcement is deferred to the broker boundary.

**Classification:** PARTIALLY VERIFIED — by design for non-dev skill requests; `DevIOBroker` enforces fail-closed at the I/O boundary.

---

## 6. DevIOBroker and File Operation Verification (Verification D)

Real file operations were executed in an isolated temporary directory outside the repository.

| Test | Result |
|---|---|
| Authorized `write_text()` | PASS — file written |
| Authorized `read_text()` | PASS — content retrieved correctly |
| No-handle `read_file()` | PASS — raises `DevIOBrokerError` |
| No-handle `write_text()` | PASS — raises `DevIOBrokerError` |
| Post-revocation `read_text()` | PASS — blocked by `DevIOBrokerError` after `revoke_task()` |

**Authorization call order confirmed:** `_authorize_path()` is the first statement in every I/O method body. If it raises, the actual I/O operation is never reached.

**Revocation effectiveness:** `revoke_task(tok)` removes the token from the registry. The next `authorize()` call on the still-held `LiveAuthHandle` calls `registry.resolve_scope(task_token)` which returns `None`, raising `LiveAuthError`. `DevIOBroker` catches this and raises `DevIOBrokerError`. Confirmed by real execution.

**Broker test gap (acknowledged):** The existing `test_dev1_4_io_broker.py` tests do not exercise real filesystem operations — they mock `authorize()`. The limitation is documented. The real-operation tests performed in this audit are not committed to the test suite. *(TEST COVERAGE DEFICIENCY — low severity, non-blocking)*

---

## 7. Revocation Verification

```python
# LiveAuthHandle.authorize() — lines 146–155 of live_auth_handle.py
# 3. LIVE registry resolution — this is where revocation is enforced
live_scope: Optional["WorkScope"] = self.registry.resolve_scope(
    self.context.task_token
)
if live_scope is None:
    raise LiveAuthError(
        f"WorkScope for task {self.context.task_id!r} is not available "
        f"(revoked, expired, or never registered). ..."
    )
```

**Revocation guarantee:** Pre-operation check at the authorization boundary. Revocation is effective at the next `authorize()` call. Already-in-progress operations are not interrupted. This is correctly documented in `live_auth_handle.py` module docstring.

**Verified:** `revoke_task()` → `revoke_scope()` → `registry.pop(token, None)` under lock. The handle holds only a reference to the registry; re-resolution at every authorize() call enforces revocation.

---

## 8. Registry Rollback Verification (Verification E)

### Source: `register_scope()` lines 178–193 of `work_scope_registry.py`

```python
try:
    self._registry[token] = (work_scope, expiry)   # tentative insert
    _registered = True
    self._audit_event(                              # audit under the lock
        AuditEventType.SCOPE_REGISTERED, ...)
except BaseException:
    # Always attempt cleanup — token is known even if _registered
    # was not set (e.g. KeyboardInterrupt during __setitem__).
    self._registry.pop(token, None)                # UNCONDITIONAL POP
    raise
```

**Control flow for each scenario:**

| Scenario | What happens | Rollback? |
|---|---|---|
| KI during `__setitem__` | `_registered=False`, KI before audit, `except BaseException` triggered, `pop()` unconditional | ✅ Token removed |
| Audit fails, `require_audit=True` | Audit raises `AuditWriteError` → `except BaseException` → `pop()` → re-raise | ✅ Token removed |
| Audit fails, `require_audit=False` | `_audit_event()` swallows exception → no exception → try block completes normally → no except | ✅ Token RETAINED (best-effort) |
| Duplicate token | `ValueError` raised BEFORE try block (line 171) | N/A — never inserted |

**T-C3-11 executed:** PASS — `len(registry._registry) == 0` after `KeyboardInterrupt`, lock released.  
**T-C3-1 assertion:** Correctly asserts `len == initial_len + 1` for `require_audit=False` (registration succeeds despite audit failure).  
**T-C3-5:** `require_audit=True` with audit failure raises `AuditWriteError` and rolls back.

Lock release: Protected by `with self._lock:` context manager. Any exception exits the `with` block which calls `release()`. **CONFIRMED CORRECT.**

---

## 9. Test Quality Assessment (Verification F)

| Test | Assessment |
|---|---|
| **T-C1-INT** (`test_handle_non_dict_metadata_returns_failure`) | **GOOD.** Real `handle()` called on real controller. No broad exception suppression. Asserts `success is False` explicitly. `_dev_store=None` correctly initialized. |
| **T-INT-1** (`test_dev_wiring_chain`) | **GOOD.** Now exercises production `attach_dev_store()` path. Asserts `_dev_store is store` and `_dev_registry is registry`. Also validates backward-compat `attach_dev_registry()`. |
| **T-C3-11** (`test_rollback_on_keyboard_interrupt`) | **GOOD.** Uses `InterruptingDict` that inserts THEN raises KI. Verifies `len == 0`. Verifies lock release. Meaningfully proves unconditional-pop rollback. |
| **S-6** (`test_revoke_task_delegates`) | **WEAK.** Asserts `assert tok in reg._registry` (pre-revocation). Post-revocation assertion: `assert post_scope is None or getattr(post_scope, 'state', None) is not None`. The second branch (`state is not None`) is tautological — any `WorkScope` has a `state` attribute. Should assert `post_scope is None`. *(TEST COVERAGE DEFICIENCY — low severity)* |
| **S-7** (`test_resolve_scope_delegates`) | **ACCEPTABLE.** Asserts `scope is None or isinstance(scope, WorkScope)`. Since `create_task` succeeds, scope will be a `WorkScope` — the None branch never fires. Weak but not tautological. |
| **T-C4-2** (`test_registry_consistent_after_concurrent_ops`) | **GOOD.** `assert tok in registry._registry` for each successful token. No `assert True`. |
| **A-6** (`test_register_scope_triggers_audit`) | **GOOD.** `assert audit.append.called` and `assert tok in registry._registry`. Real assertions. |
| **DevIOBroker tests** | **TEST COVERAGE DEFICIENCY.** Tests mock `authorize()` and verify it was called. No real filesystem operations in the test suite. Acknowledged; not a security defect. |

---

## 10. Actual Test Execution Results

All commands used `PYTHONDONTWRITEBYTECODE=1`, `python -B`, `--no-header -p no:cacheprovider`.

### DEV-1.4 suite
```
Command: python -B -m pytest tests/test_dev1_4_*.py -v --no-header -p no:cacheprovider
Collected: 105 tests
Passed: 105
Failed: 0
Skipped: 0
Warnings: 0
Duration: 3.58s
```

### DEV-1 / DEV-1.2 / agent_controller / skill_manager regression
```
Command: python -B -m pytest tests/test_dev1_scope.py tests/test_dev1_2_security.py
                              tests/test_agent_controller.py tests/test_skill_manager.py -q
Collected: 226 tests
Passed: 225
Failed: 0
Skipped: 1 (pre-existing)
Duration: 47.71s
```

### Phase 25D-4 regression
```
Command: python -B -m pytest tests/test_phase25d4_full.py tests/test_phase25d4a_approval_state.py
                              tests/test_phase25d4h.py tests/test_phase25d4i.py -q
Collected: 210 tests
Passed: 210
Failed: 0
Warnings: 1 (pre-existing WinError 5 on concurrent os.replace() — unrelated to DEV-1.4)
Duration: 7.76s
```

### KI rollback targeted run
```
Command: python -B -m pytest tests/test_dev1_4_task_store.py::test_rollback_on_keyboard_interrupt
                              tests/test_dev1_4_task_store.py::test_registry_rollback_on_exception
                              tests/test_dev1_4_task_store.py::test_require_audit_raises_audit_write_error -v
Passed: 3 / 3
```

**Total: 540 tests executed, 540 passed, 0 failed, 1 skipped (pre-existing), 1 warning (pre-existing).**

---

## 11. Git Preservation Assessment

**Pre-audit and post-audit git status: IDENTICAL.**

- HEAD: `e489b173b772a0dcc41738d377d782706a79910b` — UNCHANGED
- `core/external_api/` diff: 0 lines
- No new files created in the repository
- No files staged, modified, or committed during this audit
- All 13 modified tracked files and all untracked entries preserved

**main.py discrepancy:** `main.py` appears as modified despite Phase 1.2.8 reportedly not listing it. This is explained by the DEV-1.4 implementation adding lines 305–318 (development subsystem wiring). This is a legitimate authorized change, not an unexpected modification.

---

## 12. Findings and Severity Table

| ID | Classification | File / Function | Description | Severity | Blocks Acceptance? |
|---|---|---|---|---|---|
| F-1 | DOCUMENTATION INCONSISTENCY | Corrective report, handle() | Report says "`issue_task_context(work_scope)`" is called; actual call is `issue_context(token, agent_id, request_id)` on `DevelopmentTaskStore`. Functionally correct. | Low | No |
| F-2 | DOCUMENTATION INCONSISTENCY | Corrective report | Report uses "dispatch_id" as a named concept; actual per-dispatch identifier is `context_id` (uuid4 in `issue_task_context`). No `dispatch_id` field exists. | Low | No |
| F-3 | TEST COVERAGE DEFICIENCY | `test_dev1_4_task_store.py::test_revoke_task_delegates` (S-6) | Post-revocation assertion is weakly correct (`post_scope is None or state is not None`). Second branch is tautological. Should be `assert post_scope is None`. | Low | No |
| F-4 | TEST COVERAGE DEFICIENCY | `test_dev1_4_io_broker.py` | No test exercises a real filesystem operation. All tests mock `authorize()`. | Low | No |
| F-5 | PARTIALLY VERIFIED | `attach_dev_store()` | No input type validation (accepts `Any`). Consistent with other `attach_*` methods. Duck-typed. | Info | No |
| F-6 | PARTIALLY VERIFIED | Full `ORBITRuntime` startup | Full runtime construction with dev enabled was not exercised (requires complete subsystem environment). Component-level identity verified instead. | Info | No |
| F-7 | CONFIRMED CORRECT | `work_scope_registry.py::register_scope()` | Rollback is unconditional (`pop(token, None)` without `_registered` guard). KI scenario verified. | — | — |
| F-8 | CONFIRMED CORRECT | `agent_controller.py::attach_dev_store()` | Method exists, sets `_dev_store` and `_dev_registry`, correct identity preserved. | — | — |
| F-9 | CONFIRMED CORRECT | `agent_controller.py::handle()` | Live-auth chain correctly implemented: `issue_context → ScopeEnforcer → create_live_handle → SkillContext`. Fail-closed. | — | — |
| F-10 | CONFIRMED CORRECT | `io_broker.py` | `_authorize_path()` called before every I/O operation. No fallback path. | — | — |
| F-11 | CONFIRMED CORRECT | `main.py` lines 305–318 | Dev wiring block correctly guarded, real objects, `require_audit=True`. | — | — |

---

## 13. Final Acceptance Verdict

> **ACCEPTED — READY FOR NEXT DEVELOPMENT MILESTONE**

**Rationale:**
- All claimed corrections are present in source and verified functionally
- 540 tests across all suites pass with zero failures
- Real file I/O through the full authorization chain (create_task → issue_context → create_live_handle → DevIOBroker) confirmed in isolated temp directory
- Real revocation effectiveness confirmed
- Registry rollback confirmed both by T-C3-11 and by inline execution
- Repository integrity preserved — no audit-introduced changes
- Two documentation inconsistencies and two low-severity test coverage gaps do not affect production correctness

---

## 14. Recommended Next Action

1. **Fix S-6** (`test_revoke_task_delegates`): Change `assert post_scope is None or getattr(post_scope, 'state', None) is not None` to `assert post_scope is None`.

2. **Add real-I/O broker tests**: Add at least one integration test that creates a real `DevIOBroker` with a real `LiveAuthHandle`, performs an actual file read/write in a temp directory, and verifies that the operation fails after revocation.

3. **Clarify dispatch identity naming**: Update documentation/comments to consistently use `context_id` (the uuid4 generated in `issue_task_context`) as the per-dispatch trusted identifier. Remove references to `dispatch_id` as a separate concept in DEV-1.4 documentation.

4. **Consider `attach_dev_store()` type validation**: Add `isinstance(store, DevelopmentTaskStore)` check with a clear `TypeError` for misconfiguration detection, consistent with `DevelopmentTaskStore.__init__`'s registry validation.

5. **Proceed to next milestone**: The DEV-1.4 security foundation is correctly implemented and production-ready within its stated threat model boundaries (cooperative skills, process-level trust).
