# NEMO Phase 27B.2 — Navigation and Control Pattern Implementation Report

**Date:** 2026-11-27  
**Branch:** `vision-v2`  
**Pre-Task HEAD (Phase 27B.1 Base):** `f8cbbc9d8085aa8f73725bd525e8790268124cc2`  
**Post-Test Code HEAD (Commit 5):** `03e96e652382beaa9377425c1d1ef6e77a711521`  
**Platform:** Windows (`win32`), Python `3.13.14`, `ctypes` (`UIAutomationCore.dll`)  
**Status:** Complete & Verified  

---

## 1. Executive Summary

Phase 27B.2 extends NEMO's out-of-process Windows UI Automation (UIA) worker architecture (`Phase 27B.1`) with four UIA control patterns across three capability areas plus the multi-step manifest confirmation foundation:

1. **Scroll & ScrollItem Patterns (`ScrollPatternHandler`, `UIA_ScrollPatternId=10004`, `UIA_ScrollItemPatternId=10017`):**
   - Operations: `scroll_vertical`, `scroll_horizontal`, `set_scroll_percent`, `scroll_into_view`, `get_scroll_state` (`LOW` / `SAFE`, no durable confirmation required).
   - Enforces percentage validation (`0.0..100.0` or `-1.0` `UIA_ScrollPatternNoScroll`), scrollability checks (`HorizontallyScrollable` / `VerticallyScrollable` -> `UNSUPPORTED_PATTERN` when false), `±2.0%` post-mutation state verification for `set_scroll_percent`, and `ScrollIntoView` bounding-rectangle / scroll-percent verification without coordinate-scroll fallback.
2. **ExpandCollapse Pattern (`ExpandCollapsePatternHandler`, `UIA_ExpandCollapsePatternId=10005`):**
   - Operations: `expand`, `collapse`, `toggle_expand`, `get_expand_state` (`LOW` / `SAFE`, no durable confirmation required).
   - Always reads `ExpandCollapseState` before acting; denies `LeafNode` (`3`) immediately with `UNSUPPORTED_PATTERN`; treats already-expanded (`expand`) and already-collapsed (`collapse`) states as idempotent `SUCCESS` no-ops without executing COM mutation methods; verifies post-state (`Expanded`/`PartiallyExpanded` or `Collapsed`).
3. **Toggle Pattern (`TogglePatternHandler`, `UIA_TogglePatternId=10015`):**
   - Operations: `get_toggle_state` (`READ_ONLY` / `SAFE`) and consequential `toggle` / `set_toggle_state` (`DANGEROUS`, `requires_mutation_permit=True`).
   - Enforces parent-only two-phase `PREPARED -> MUTATION_PERMIT` handshake with transition-bound SHA-256 confirmation fingerprint (`TogglePatternHandler.build_confirmation_fingerprint`: `process_name + hwnd + automation_id + current_state + desired_state + operation_type`).
   - Supports tri-state (`Off=0`, `On=1`, `Indeterminate=2`) multi-step transitions on `set_toggle_state` (capped at at most 2 sequential `Toggle()` calls when transitioning across 3 states), rejects `RadioButton` / unsupported controls with `UNSUPPORTED_PATTERN`, rejects live TOCTOU state changes between `PREPARED` and confirmation consumption (`security_error`), and fails closed into `INDETERMINATE` (`may_have_mutated=True`, `requires_reinspection=True`) on post-dispatch crashes/hangs.
4. **Multi-Step Manifest Foundation (`core/uia_manifest.py`):**
   - Adds frozen `UIAManifestStep` and `UIAOperationManifest` (`create`, `validate`, `is_expired`, `compute_fingerprint`, `to_stage75_metadata`) so multi-step plans (such as `expand` -> `invoke`/`toggle`) promote the whole manifest to `DANGEROUS` + `requires_confirmation=True` and produce sanitized Stage 7.5 metadata without exposing tokens, fingerprints, or raw locators.

---

## 2. Commit History (Phase 27B.2)

Runtime/secret artifacts (`data/`, `.env`, `test_output.txt`, `.agents/`) remain untracked/unstaged, and no remote push was performed.

| Order | Commit | Scope | Message |
| :---: | :--- | :--- | :--- |
| Base | `f8cbbc9d8085aa8f73725bd525e8790268124cc2` | Phase 27B.1 HEAD | `docs(uia-27b1): document Phase 27B.1 implementation and acceptance` |
| 1 | `2e73298169ae2a5110a6ad1b2cd447bd70f0bbf6` | COM defs, protocol, adapter, engine, worker, scroll unit tests | `feat(uia-27b2): implement scrolling patterns` |
| 2 | `a367f7aef460bd97fcc6110fea2921f68be31c2c` | Skill routing, tool registry (`uia::*`), expand/collapse tests | `feat(uia-27b2): implement expand/collapse pattern` |
| 3 | `67ceecc63a57b3f6cd7f7fa6da5d5a5a8922c6af` | Transition-bound `MUTATION_PERMIT` auth, toggle unit tests | `feat(uia-27b2): implement toggle pattern with state-bound confirmation` |
| 4 | `1d2ae93be77b38bc48af770f657ef70ca69b83fe` | `core/uia_manifest.py`, manifest unit tests | `feat(uia-27b2): add UIAOperationManifest confirmation foundation` |
| 5 | `03e96e652382beaa9377425c1d1ef6e77a711521` | Live Win32 COM/IPC/governance tests + 27B.1 migration update | `test(uia-27b2): add live Windows control verification` |
| 6 | *(Final docs commit)* | This acceptance report | `docs(uia-27b2): document Phase 27B.2 implementation and acceptance` |

Net code & test change across Commits 1–5 (`git diff --stat f8cbbc9..HEAD -- core/ tests/`): **15 files changed, 4,897 insertions(+), 70 deletions(-)**.

---

## 3. Implementation Details & Live Windows Verification Findings

### 3.1 COM Definitions & Windows TypeLib Property ID Correction

In `core/uia_com_defs.py`, vtable bindings (`IUIAutomationScrollPatternVtbl`, `IUIAutomationScrollItemPatternVtbl`, `IUIAutomationExpandCollapsePatternVtbl`, `IUIAutomationTogglePatternVtbl`), helper `read_safearray_double`, and `UIACapabilityProbe` probe methods (`probe_scroll_pattern`, `probe_scroll_item_pattern`, `probe_expand_collapse_pattern`, `probe_toggle_pattern`) were added alongside `ScrollAmount`, `ExpandCollapseState`, and `ToggleState` enums.

Live Windows 11 COM verification against `UIAutomationCore.dll` caught an important discrepancy between initial draft property IDs (`30101..30106`) and the authoritative Windows SDK `UIA_PropertyIds` TypeLib values (where `30101` returned an empty `BSTR` causing `float('')` failures):

- `UIA_ScrollHorizontalScrollPercentPropertyId = 30053`
- `UIA_ScrollHorizontalViewSizePropertyId = 30054`
- `UIA_ScrollVerticalScrollPercentPropertyId = 30055`
- `UIA_ScrollVerticalViewSizePropertyId = 30056`
- `UIA_ScrollHorizontallyScrollablePropertyId = 30057`
- `UIA_ScrollVerticallyScrollablePropertyId = 30058`
- `UIA_ExpandCollapseExpandCollapseStatePropertyId = 30070`
- `UIA_ToggleToggleStatePropertyId = 30086`

Additionally, type guards (`isinstance(..., (int, float))` / `isinstance(..., (bool, int))`) were added in `core/uia_worker.py` so unexpected `VARIANT` types never crash element metadata serialization.

### 3.2 BFS Resolution Optimization (`core/uia_worker.py`)

During live testing of a 60-item Win32 `LISTBOX` (`scroll_into_view`), probing full pattern metadata and scroll properties on every non-matching element during BFS exceeded the `5000 ms` request deadline. Separating `_read_locator_probe_info` (reading only locator-matching properties while traversing) from `_read_element_info_and_runtime_id` (probing patterns and scroll/expand/toggle state only on `_matches_locator` matches) reduced `scroll_into_view` latency from `>5000 ms` timeout to **`321.18 ms`**.

### 3.3 Registered Tools & Governance Surface

All 12 Phase 27B.2 tools are registered in `core/tool_registry.py` (`ORBIT_REGISTRY`) and routed via `core/skills/uia_skill.py` (`UIASkill`) and `core/uia_engine.py` (`UIAInteractionEngine`):
- **Read/Navigation (`RiskLevel.SAFE`):** `uia::scroll_vertical`, `uia::scroll_horizontal`, `uia::set_scroll_percent`, `uia::scroll_into_view`, `uia::get_scroll_state`, `uia::expand`, `uia::collapse`, `uia::toggle_expand`, `uia::get_expand_state`, `uia::get_toggle_state`
- **Consequential (`RiskLevel.DANGEROUS`, `MUTATION_PERMIT` + `DurableConfirmationStore`):** `uia::toggle`, `uia::set_toggle_state`

---

## 4. Measured Live Windows Control Timings

Captured directly from `tests/test_phase27b2_live.py` (`-v -s`) against real Win32 GUI controls (`LISTBOX`, multiline `EDIT`, `COMBOBOX`, `SysTreeView32`, `CheckBox`, `TriState CheckBox`, `RadioButton`, `Button`) in an isolated GUI target process via the persistent MTA `UIAWorkerClient`:

| Operation / Scenario | Control Type | Measured Latency | Observed Outcome |
| :--- | :--- | :---: | :--- |
| `get_scroll_state` | Win32 `LISTBOX` (60 items) | `879.40 ms` | Read initial `0.0%` vertical scroll, `vertically_scrollable=True` |
| `scroll_vertical` (`small_increment`) | Win32 `LISTBOX` | `2268.80 ms` | Scrolled down, post-percent `> 0.0%` verified |
| `set_scroll_percent` (`vertical=50.0`) | Win32 `LISTBOX` | `2350.02 ms` | Verified within `±2.0%` tolerance (`[27B2_LIVE_SCROLL_TIMINGS]`) |
| `scroll_into_view` (off-screen item) | Win32 `LISTBOX` | `321.18 ms` | `ScrollItemPattern.ScrollIntoView` succeeded & verified |
| `scroll_horizontal` (`small_increment`) | Win32 `EDIT` (`ES_MULTILINE \| WS_HSCROLL`) | `2287.73 ms` | Horizontal scroll succeeded & verified |
| `expand` | Win32 `COMBOBOX` (`CBS_DROPDOWNLIST`) | `2381.31 ms` | State transitioned `Collapsed (0)` -> `Expanded (1)` |
| `collapse` (after `expand`) | Win32 `COMBOBOX` (`CBS_DROPDOWNLIST`) | `2359.49 ms` | State transitioned `Expanded (1)` -> `Collapsed (0)` |
| `collapse` (already collapsed) | Win32 `COMBOBOX` (`CBS_DROPDOWNLIST`) | *(included in test)* | Idempotent no-op `SUCCESS`, `no_op=True` |
| `expand` (parent node) | Win32 `SysTreeView32` | `2335.75 ms` | Tree node transitioned `Collapsed (0)` -> `Expanded (1)` |
| `toggle` (2-turn confirmation) | Win32 `BUTTON` (`BS_AUTOCHECKBOX`) | `2296.07 ms` | Confirmation issued via `DurableConfirmationStore`, toggled `Off (0)` -> `On (1)` |
| `set_toggle_state` (`0 -> 2` tri-state) | Win32 `BUTTON` (`BS_AUTO3STATE`) | `4349.15 ms` | Executed two sequential `Toggle()` steps (`0 -> 1 -> 2`), verified `Indeterminate (2)` |
| `toggle` on `RadioButton` / `Button` | Win32 `BS_AUTORADIOBUTTON` / `BS_PUSHBUTTON` | *(verified)* | Rejected cleanly with `UNSUPPORTED_PATTERN` |
| TOCTOU state-flip defense | Win32 `BUTTON` (`BS_AUTOCHECKBOX`) | *(verified)* | Out-of-band state flip before confirmation consumption rejected with `security_error` |
| Post-dispatch crash / hang recovery | Win32 `BUTTON` + crash injection via `AgentLoop` | *(verified)* | Worker killed, `UIAOperationStatus.INDETERMINATE` (`may_have_mutated=True`, `requires_reinspection=True`), zero silent retry |

---

## 5. Verification & Regression Test Results

### 5.1 Test Suites Executed

| Suite / Command Scope | Passed | Failed | Skipped | Duration |
| :--- | :---: | :---: | :---: | :---: |
| Phase 27B.2 Dedicated Suite (`test_phase27b2_scroll.py`, `test_phase27b2_expand_collapse.py`, `test_phase27b2_toggle.py`, `test_phase27b2_manifest.py`, `test_phase27b2_live.py`) | **19** | **0** | **0** | `40.78s` |
| Core + Phase 26–27B.2 Regression Suite (5 `phase27b2` + 7 `phase27b1` + 2 `phase27a` + `test_phase26i_hardening.py` + `test_agent_loop.py` + `test_release_candidate.py`) | **417** | **0** | **1** | `148.35s` |
| Phase 25D & Dev 1.4 Regression Suite (`tests/test_phase25d*.py` + `tests/test_dev1_4_*.py`) | **420** | **0** | **0** | `237.26s` |
| Repository Test Collection (`python -m pytest --collect-only -q`) | **7,920 collected** | — | — | `58.40s` |

*(The single skip in the 417-pass regression run is the pre-existing Phase 27A test `tests/test_phase27a_uia.py::test_live_inspect_existing_window`.)*

### 5.2 Static Security & Integrity Audit

- **Banned Imports & Unsafe Flags:** `Select-String` scan for `import uiautomation/pywinauto/comtypes`, `from uiautomation/pywinauto/comtypes`, `ORBIT_SKIP_CONFIRM`, and `shell=True` across `core/uia_*.py`, `core/skills/uia_skill.py`, `core/tool_registry.py`, and `tests/test_phase27b2_*.py` returned **0 matches**.
- **Docstring Integrity:** `UIAAdapter.__doc__` preserves `"COM BLOCKING NOTE"` (`COM_BLOCKING_NOTE_PRESENT= True`).
- **Protected Directories:** `git diff --stat -- core/external_api core/development` returned empty.

---

## 6. Acceptance Verdicts & Phase 27B.3 Readiness

- **VERDICT A — ScrollPattern & ScrollItemPattern: PASS.** All 5 scroll operations (`scroll_vertical`, `scroll_horizontal`, `set_scroll_percent`, `scroll_into_view`, `get_scroll_state`) validate bounds (`0.0..100.0` or `-1.0`), enforce scrollability capabilities (`UNSUPPORTED_PATTERN`), verify post-scroll state (`±2.0%` tolerance / `ScrollIntoView` visibility), use authoritative Windows TypeLib property IDs (`30053..30058`), and pass unit + live Win32 `LISTBOX`/`EDIT` verification.
- **VERDICT B — ExpandCollapsePattern & TogglePattern: PASS.** `ExpandCollapsePatternHandler` rejects `LeafNode` (`3`), performs idempotent no-op `SUCCESS` when already in target state, and passes live `COMBOBOX` + `SysTreeView32` verification. `TogglePatternHandler` enforces `DANGEROUS` two-phase `PREPARED -> MUTATION_PERMIT` governance bound to transition SHA-256 fingerprints, rejects `RadioButton` / non-toggleable buttons, prevents TOCTOU replay, handles tri-state `0 -> 2` transitions, and fails closed into `INDETERMINATE` without retry.
- **VERDICT C — Phase 27B.3 Readiness & UIAOperationManifest: PASS.** `core/uia_manifest.py` provides validated, immutable, fingerprintable multi-step manifest primitives (`UIAManifestStep`, `UIAOperationManifest`) promoting any consequential step to `overall_risk_level >= DANGEROUS` and sanitized Stage 7.5 metadata. Zero regressions across all 837 regression assertions (`417 + 420`) and 19 new Phase 27B.2 tests.

### Known Limitations / Phase 27B.3 Notes
1. **BFS Full-Subtree Traversal Latency:** `_resolve_element` walks child elements to verify uniqueness (`require_unique=True`), resulting in ~2.2–2.3s cross-process COM proxy/mutation time on 60+ control windows (`~321 ms` for `scroll_into_view` after separating `_read_locator_probe_info`). Phase 27B.3 `SelectionItemPattern`, `ItemContainerPattern`, and `VirtualizedItemPattern` implementations should consider bounded container-scoped lookup (`FindItemByProperty`) to keep large virtualized lists responsive within default deadlines.
2. **TypeLib Verification Requirement:** All future UIA pattern/property ID additions for Phase 27B.3+ should be checked directly against `UIAutomationCore.dll` TypeLib enums on Windows before committing.
3. **Manifest End-to-End Plan Execution Wiring:** `UIAOperationManifest` is implemented, validated, and unit-tested in Phase 27B.2 as the confirmation foundation; multi-step runtime plan execution (`expand` -> `select`/`invoke` orchestrator) will consume it in Phase 27B.3 (`Menu Navigation`).
