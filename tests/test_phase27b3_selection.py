"""
NEMO Phase 27B.3 Milestone 3 Tests — List, Multi-Select, and ComboBox Selection Patterns.

Covers:
1. COM SelectionPattern & SelectionItemPattern vtable slots, IIDs, properties, and probes.
2. Protocol validation, risk tiers (SAFE reads vs DANGEROUS mutations), and ToolRegistry.
3. Selection-transition SHA-256 fingerprint binding and durable two-phase confirmation
   across UIAInteractionEngine, UIASkill, ToolRegistry, and AgentController.
4. Worker _MTACOMExecutor real ctypes COM execution for:
   - get_selection & get_selection_capabilities
   - select_item (single-select & container-scoped lookup)
   - add_to_selection (rejects CanSelectMultiple=False pre-permit; succeeds multi-select)
   - remove_from_selection (rejects last selected item when IsSelectionRequired=True)
   - select_combobox_item (safe Expand discovery, Select(), verify, Collapse())
   - post-selection verification failure detection & COM Release() cleanup.
"""

from __future__ import annotations

import ctypes
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import uia_com_defs as com_defs
from core.agent_controller import AgentController, AgentRequest
from core.decision_router import DecisionRouter
from core.durable_confirmation_store import DurableConfirmationStore
from core.intent_router import IntentResult
from core.skills.base import SkillContext, SkillRequest
from core.skills.manager import SkillManager
from core.skills.uia_skill import UIASkill
from core.tool_registry import ORBIT_REGISTRY, RiskLevel
from core.uia_adapter import (
    UIAAdapter,
    UIAElementInfo,
    UIAPatternNotSupportedError,
    UIASecurityError,
)
from core.uia_audit import UIAAuditLogger
from core.uia_contracts import UIAContractError, UIAOperationResult, UIAOperationStatus
from core.uia_engine import (
    PHASE27B3_ALLOWED_OPERATIONS,
    RequestInterpreter,
    SelectionPatternHandler,
    UIAInteractionEngine,
    get_operation_risk,
)
from core.uia_worker import _MTACOMExecutor
from core.uia_worker_client import _CONSEQUENTIAL_OPS
from core.uia_worker_protocol import (
    ALLOWED_IPC_OPERATIONS,
    MessageType,
    ProtocolError,
    build_message,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_fake_com_object(method_map: Dict[int, Any]) -> Tuple[ctypes.c_void_p, Tuple[Any, ...]]:
    max_slot = max(method_map.keys()) + 1
    vtbl_type = ctypes.c_void_p * max_slot
    vtbl = vtbl_type()
    keepalive = []
    for slot, cb in method_map.items():
        keepalive.append(cb)
        vtbl[slot] = ctypes.cast(cb, ctypes.c_void_p).value
    vtbl_ptr = ctypes.cast(ctypes.pointer(vtbl), ctypes.POINTER(ctypes.c_void_p))
    obj_storage = ctypes.pointer(vtbl_ptr)
    obj_ptr = ctypes.c_void_p(ctypes.addressof(obj_storage.contents))
    return obj_ptr, (obj_storage, vtbl_ptr, vtbl, keepalive)


class _StubSelBackend:
    def __init__(self, elem: UIAElementInfo) -> None:
        self._elem = elem

    def discover_windows(self, max_count: int = 50):
        return []

    def get_process_name(self, hwnd: int) -> str:
        return "selapp.exe"

    def inspect_window_elements(self, hwnd: int, max_depth: int = 8, max_elements: int = 200):
        return [self._elem] if hwnd == 600 else []


# ---------------------------------------------------------------------------
# 1. COM Definitions, Protocol, Risk Tiers, Fingerprint Binding
# ---------------------------------------------------------------------------

def test_m3_com_definitions_and_probes():
    assert com_defs.UIA_SelectionPatternId == 10001
    assert com_defs.UIA_SelectionItemPatternId == 10010
    assert com_defs.UIA_SelectionCanSelectMultiplePropertyId == 30060
    assert com_defs.UIA_SelectionIsSelectionRequiredPropertyId == 30061
    assert com_defs.UIA_SelectionItemIsSelectedPropertyId == 30079
    assert com_defs.IUIAutomationSelectionPatternVtbl.GetCurrentSelection == 3
    assert com_defs.IUIAutomationSelectionPatternVtbl.get_CurrentCanSelectMultiple == 4
    assert com_defs.IUIAutomationSelectionPatternVtbl.get_CurrentIsSelectionRequired == 5
    assert com_defs.IUIAutomationSelectionItemPatternVtbl.Select == 3
    assert com_defs.IUIAutomationSelectionItemPatternVtbl.AddToSelection == 4
    assert com_defs.IUIAutomationSelectionItemPatternVtbl.RemoveFromSelection == 5
    assert com_defs.IUIAutomationSelectionItemPatternVtbl.get_CurrentIsSelected == 6
    assert com_defs.IUIAutomationSelectionItemPatternVtbl.get_CurrentSelectionContainer == 7

    class _FakeBridge:
        def get_current_pattern(self, element_ptr, pid):
            if pid in (com_defs.UIA_SelectionPatternId, com_defs.UIA_SelectionItemPatternId):
                return com_defs.S_OK, ctypes.c_void_p(0xB1)
            return com_defs.E_NOTIMPL, ctypes.c_void_p()

        def query_interface(self, pat_ptr, iid):
            return com_defs.S_OK, ctypes.c_void_p(0xB2)

        def release(self, ptr):
            pass

        def get_current_property_value(self, elem_ptr, prop_id):
            mapping = {
                com_defs.UIA_SelectionCanSelectMultiplePropertyId: True,
                com_defs.UIA_SelectionIsSelectionRequiredPropertyId: False,
                com_defs.UIA_SelectionItemIsSelectedPropertyId: True,
            }
            return com_defs.S_OK, mapping.get(prop_id)

    probe = com_defs.UIACapabilityProbe(com_bridge=_FakeBridge())
    sp = probe.probe_selection_pattern(ctypes.c_void_p(0x1))
    assert sp["supported"] is True
    assert sp["can_select_multiple"] is True
    assert sp["is_selection_required"] is False
    sip = probe.probe_selection_item_pattern(ctypes.c_void_p(0x1))
    assert sip["supported"] is True
    assert sip["is_selected"] is True


def test_m3_protocol_risk_and_tool_registry():
    reads = ("get_selection", "get_selection_capabilities")
    writes = ("select_item", "add_to_selection", "remove_from_selection", "select_combobox_item")
    for op in reads:
        assert op in ALLOWED_IPC_OPERATIONS
        assert op in PHASE27B3_ALLOWED_OPERATIONS
        assert op not in _CONSEQUENTIAL_OPS
        assert get_operation_risk(op) == "SAFE"
        td = ORBIT_REGISTRY.get_tool(f"uia::{op}")
        assert td is not None and td.risk == RiskLevel.SAFE

    for op in writes:
        assert op in ALLOWED_IPC_OPERATIONS
        assert op in PHASE27B3_ALLOWED_OPERATIONS
        assert op in _CONSEQUENTIAL_OPS
        assert get_operation_risk(op) == "DANGEROUS"
        td = ORBIT_REGISTRY.get_tool(f"uia::{op}")
        assert td is not None and td.risk == RiskLevel.DANGEROUS

    # Protocol schema rejects invalid selection args
    with pytest.raises(ProtocolError):
        build_message(
            MessageType.EXECUTE,
            {
                "request": {
                    "operation_type": "select_combobox_item",
                    "locator": {"hwnd": 100, "automation_id": "cmb"},
                    "arguments": {"collapse_after": "yes"},
                }
            },
        )
    with pytest.raises(UIAContractError):
        RequestInterpreter.interpret(
            "select_combobox_item",
            hwnd=100,
            locator={"automation_id": "cmb"},
            arguments={},
        )


def test_m3_selection_fingerprint_binding_sensitivity():
    req = RequestInterpreter.interpret(
        "select_combobox_item",
        hwnd=600,
        locator={"automation_id": "cmb_region", "name": "Region"},
        arguments={"item_name": "SecretOption_XYZ"},
    )
    einfo = {
        "hwnd": 600,
        "process_id": 8801,
        "automation_id": "cmb_region",
        "control_type": "ComboBox",
        "name": "Region",
        "runtime_id": [42, 600],
        "pre_is_selected": False,
    }
    fp1 = SelectionPatternHandler.build_confirmation_fingerprint(req, element_info=einfo)
    assert "SecretOption_XYZ" not in fp1

    req_other_item = RequestInterpreter.interpret(
        "select_combobox_item",
        hwnd=600,
        locator={"automation_id": "cmb_region", "name": "Region"},
        arguments={"item_name": "OtherOption"},
    )
    fp2 = SelectionPatternHandler.build_confirmation_fingerprint(req_other_item, element_info=einfo)
    assert fp1 != fp2

    req_add = RequestInterpreter.interpret(
        "add_to_selection",
        hwnd=600,
        locator={"automation_id": "item_2"},
    )
    req_rem = RequestInterpreter.interpret(
        "remove_from_selection",
        hwnd=600,
        locator={"automation_id": "item_2"},
    )
    assert (
        SelectionPatternHandler.build_confirmation_fingerprint(req_add, element_info=einfo)
        != SelectionPatternHandler.build_confirmation_fingerprint(req_rem, element_info=einfo)
    )


# ---------------------------------------------------------------------------
# 2. End-to-End Two-Turn AgentController + UIASkill + WorkerClient Double
# ---------------------------------------------------------------------------

def test_m3_two_turn_selection_and_readonly_via_agent_controller(tmp_path: Path):
    audit = UIAAuditLogger(log_path=tmp_path / "m3_ac.jsonl")
    store = DurableConfirmationStore(data_dir=tmp_path / "m3_confirm")
    dispatched: List[str] = []

    class _FakeSelWorkerClient:
        def execute(self, request, *, auth_context=None, confirmation_store=None, cancellation_token=None, emergency_stop=None, audit_logger=None, confirmation_validator=None):
            dispatched.append(request.operation_type)
            elem = {
                "hwnd": 600,
                "process_id": 8801,
                "process_name": "selapp.exe",
                "automation_id": request.locator.automation_id or "cmb_country",
                "name": request.locator.element_name or "Country",
                "control_type": "ComboBox" if request.operation_type == "select_combobox_item" else "ListItem",
                "is_password": False,
                "runtime_id": [42, 600, 1],
                "pre_is_selected": False,
                "supported_patterns": ["ExpandCollapsePattern", "SelectionPattern", "SelectionItemPattern"],
            }
            if request.operation_type in _CONSEQUENTIAL_OPS and confirmation_validator is not None:
                verdict = confirmation_validator(elem, request)
                if not verdict.get("authorized"):
                    return UIAOperationResult(
                        request_id=request.request_id,
                        operation_id=request.operation_id,
                        status=UIAOperationStatus(verdict.get("status", UIAOperationStatus.CONFIRMATION_REQUIRED.value)),
                        may_have_mutated=False,
                        requires_reinspection=False,
                        element_info=elem,
                        error_message=verdict.get("reason", "Confirmation required"),
                    )
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.SUCCESS,
                may_have_mutated=request.operation_type in _CONSEQUENTIAL_OPS,
                requires_reinspection=False,
                element_info=elem,
                verified_state={
                    "operation": request.operation_type,
                    "is_selected": request.operation_type != "remove_from_selection",
                    "selected_items": [{"name": "Canada"}],
                    "count": 1,
                },
            )

    worker = _FakeSelWorkerClient()
    skill = UIASkill(adapter=UIAAdapter(audit_logger=audit), audit_logger=audit, worker_client=worker)
    sm = SkillManager()
    sm.registry.register(skill)

    # Read-only SAFE check
    ctx = SkillContext(runtime=None, confirmation_store=store)
    r_ro = skill.execute(
        SkillRequest(
            text="get selection",
            intent="uia.get_selection",
            confidence=0.99,
            action="get_selection",
            action_args={"hwnd": 600, "automation_id": "lst_countries"},
        ),
        ctx,
    )
    assert r_ro.success is True
    assert r_ro.data["verified_state"]["count"] == 1

    # Consequential two-turn via AgentController
    cur_intent = {"val": "uia.select_combobox_item"}
    ir = types.SimpleNamespace(
        classify=lambda text, **kw: IntentResult(
            intent=cur_intent["val"],
            confidence=0.99,
            reason="m3_test",
            method="rule",
            source="test",
            entities=[],
        )
    )
    ctrl = AgentController(
        intent_router=ir,
        decision_router=DecisionRouter(),
        provider_manager=types.SimpleNamespace(),
        autonomous_planner=types.SimpleNamespace(),
        execution_monitor=types.SimpleNamespace(),
        memory=types.SimpleNamespace(),
        context_engine=types.SimpleNamespace(),
        durable_confirmation_store=store,
    )
    ctrl.attach_skill_manager(sm)
    runtime = types.SimpleNamespace()

    resp1 = ctrl.handle(
        AgentRequest(
            text="select Canada in country dropdown",
            metadata={"hwnd": 600, "automation_id": "cmb_country", "item_name": "Canada"},
        ),
        runtime=runtime,
    )
    assert resp1.needs_confirmation is True
    tok = resp1.metadata["confirmation_token"]
    resp2 = ctrl.handle(
        AgentRequest(
            text="select Canada in country dropdown",
            metadata={
                "hwnd": 600,
                "automation_id": "cmb_country",
                "item_name": "Canada",
                "confirmed": True,
                "confirmed_intent": "uia.select_combobox_item",
                "confirmation_token": tok,
                "binding_id": tok,
                "plan_id": resp1.metadata["plan_id"],
                "step_id": resp1.metadata["step_id"],
                "operation_fingerprint": resp1.metadata["operation_fingerprint"],
            },
        ),
        runtime=runtime,
    )
    assert resp2.success is True
    assert resp2.execution_summary["status"] == "success"


# ---------------------------------------------------------------------------
# 3. Worker _MTACOMExecutor Real COM VTable Selection Tests
# ---------------------------------------------------------------------------

def test_m3_worker_selection_single_multi_and_combobox_com(monkeypatch):
    executor = _MTACOMExecutor()
    released_addrs: List[int] = []
    state: Dict[str, Any] = {
        "can_multi": False,
        "sel_required": True,
        "selected": [0],  # item index 0 starts selected
        "combo_expanded": False,
        "force_select_noop_bug": False,
    }

    rel_cb_t = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    hr0_cb_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
    hr_intp_cb_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))
    hr_ptrp_cb_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    arr_getel_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))

    def _on_release(this_ptr):
        released_addrs.append(int(this_ptr))
        return 0

    release_fn = rel_cb_t(_on_release)

    item_names = ["Alpha", "Beta", "Gamma"]
    elem_infos: Dict[int, Dict[str, Any]] = {}
    elem_objs: List[Tuple[ctypes.c_void_p, Any]] = []
    sel_item_pats: Dict[int, Tuple[ctypes.c_void_p, Any]] = {}
    elem_idx_by_pat: Dict[int, int] = {}

    # ElementArray factory
    arr_objs = []

    def _make_arr_ptr(indices: List[int]) -> ctypes.c_void_p:
        def _get_len(this_p, out_len):
            out_len[0] = len(indices)
            return com_defs.S_OK

        def _get_el(this_p, idx, out_ptr):
            out_ptr[0] = int(elem_objs[indices[idx]][0].value)
            return com_defs.S_OK

        a_obj, keep = _make_fake_com_object(
            {2: release_fn, 3: hr_intp_cb_t(_get_len), 4: arr_getel_t(_get_el)}
        )
        arr_objs.append((a_obj, keep))
        return a_obj

    container_elem, _keep_cont_el = _make_fake_com_object({2: release_fn})
    combobox_elem, _keep_cmb_el = _make_fake_com_object({2: release_fn})

    def _make_sel_pat(is_multi_container: bool = True):
        def _get_cur_sel(this_p, pp_arr):
            arr_p = _make_arr_ptr(list(state["selected"]))
            pp_arr[0] = int(arr_p.value)
            return com_defs.S_OK

        def _get_can_multi(this_p, out_b):
            out_b[0] = 1 if state["can_multi"] else 0
            return com_defs.S_OK

        def _get_req(this_p, out_b):
            out_b[0] = 1 if state["sel_required"] else 0
            return com_defs.S_OK

        return _make_fake_com_object(
            {
                2: release_fn,
                3: hr_ptrp_cb_t(_get_cur_sel),
                4: hr_intp_cb_t(_get_can_multi),
                5: hr_intp_cb_t(_get_req),
            }
        )

    sel_pat_obj, _keep_sp = _make_sel_pat()

    # ExpandCollapse for ComboBox
    def _cb_expand(this_p):
        state["combo_expanded"] = True
        return com_defs.S_OK

    def _cb_collapse(this_p):
        state["combo_expanded"] = False
        return com_defs.S_OK

    def _cb_get_state(this_p, out_st):
        out_st[0] = 1 if state["combo_expanded"] else 0
        return com_defs.S_OK

    ec_pat_obj, _keep_ec = _make_fake_com_object(
        {2: release_fn, 3: hr0_cb_t(_cb_expand), 4: hr0_cb_t(_cb_collapse), 5: hr_intp_cb_t(_cb_get_state)}
    )

    for idx, nm in enumerate(item_names):
        e_obj, keep_e = _make_fake_com_object({2: release_fn})
        e_addr = int(e_obj.value)
        elem_infos[e_addr] = {
            "name": nm,
            "automation_id": f"item_{idx}",
            "control_type": "ListItem",
            "class_name": "ListBoxItem",
            "hwnd": 600,
            "process_id": 8801,
            "process_name": "selapp.exe",
            "depth": 2,
            "runtime_id": [42, 600, idx],
            "supported_patterns": ["SelectionItemPattern"],
            "is_password": False,
        }
        elem_objs.append((e_obj, keep_e))

        def _make_si_callbacks(item_i: int):
            def _do_select(this_p):
                if not state["force_select_noop_bug"]:
                    state["selected"] = [item_i]
                return com_defs.S_OK

            def _do_add(this_p):
                if item_i not in state["selected"]:
                    state["selected"].append(item_i)
                return com_defs.S_OK

            def _do_rem(this_p):
                state["selected"] = [x for x in state["selected"] if x != item_i]
                return com_defs.S_OK

            def _get_isel(this_p, out_b):
                out_b[0] = 1 if item_i in state["selected"] else 0
                return com_defs.S_OK

            def _get_cont(this_p, pp_c):
                pp_c[0] = int(container_elem.value)
                return com_defs.S_OK

            return _make_fake_com_object(
                {
                    2: release_fn,
                    3: hr0_cb_t(_do_select),
                    4: hr0_cb_t(_do_add),
                    5: hr0_cb_t(_do_rem),
                    6: hr_intp_cb_t(_get_isel),
                    7: hr_ptrp_cb_t(_get_cont),
                }
            )

        si_obj, keep_si = _make_si_callbacks(idx)
        sel_item_pats[e_addr] = (si_obj, keep_si)
        elem_idx_by_pat[int(si_obj.value)] = idx

    monkeypatch.setattr(com_defs, "release_com", lambda p: released_addrs.append(int(p.value if hasattr(p, "value") else p)) if p else None)
    monkeypatch.setattr(executor, "get_process_name", lambda h: "selapp.exe")

    def _fake_get_pat(p_el, pid, pname):
        addr = int(p_el.value)
        if pid == com_defs.UIA_SelectionPatternId and addr == int(container_elem.value):
            return sel_pat_obj, None
        if pid == com_defs.UIA_SelectionItemPatternId and addr in sel_item_pats:
            return sel_item_pats[addr][0], None
        if pid == com_defs.UIA_ExpandCollapsePatternId and addr == int(combobox_elem.value):
            return ec_pat_obj, None
        return None, (UIAOperationStatus.UNSUPPORTED_PATTERN, com_defs.E_NOTIMPL, f"No {pname}")

    monkeypatch.setattr(executor, "_get_pattern", _fake_get_pat)
    monkeypatch.setattr(
        executor._probe,
        "probe_selection_pattern",
        lambda p_c: {
            "supported": True,
            "can_select_multiple": state["can_multi"],
            "is_selection_required": state["sel_required"],
        },
    )
    monkeypatch.setattr(
        executor,
        "_read_locator_probe_info",
        lambda p_el, hwnd, depth, read_runtime_id=True: (
            elem_infos.get(int(p_el.value))
            or {
                "name": "List",
                "automation_id": "lst",
                "control_type": "List",
                "class_name": "ListBox",
                "hwnd": hwnd,
                "process_id": 8801,
                "depth": depth,
                "runtime_id": [42, 600, 99],
            }
        ),
    )

    def _fake_subtree(p_root, root_info, hwnd, *, target_name=None, target_auto_id=None, target_ctype=None, index=None, **kw):
        # ComboBox only shows items when expanded
        if int(p_root.value) == int(combobox_elem.value) and not state["combo_expanded"]:
            return None, None, (UIAOperationStatus.ELEMENT_NOT_FOUND, "Collapsed combo has no visible popup items")
        for e_obj, _ in elem_objs:
            info = elem_infos[int(e_obj.value)]
            if (target_name is None or info["name"] == target_name) and (
                target_auto_id is None or info["automation_id"] == target_auto_id
            ):
                return e_obj, dict(info), None
        return None, None, (UIAOperationStatus.ELEMENT_NOT_FOUND, "Not found")

    monkeypatch.setattr(executor, "_resolve_child_item_in_subtree", _fake_subtree)

    container_info = {
        "name": "List",
        "automation_id": "lst",
        "control_type": "List",
        "hwnd": 600,
        "process_id": 8801,
        "process_name": "selapp.exe",
        "supported_patterns": ["SelectionPattern"],
    }
    combobox_info = {
        "name": "Country",
        "automation_id": "cmb",
        "control_type": "ComboBox",
        "hwnd": 600,
        "process_id": 8801,
        "process_name": "selapp.exe",
        "expand_collapse_state": 0,
        "supported_patterns": ["ExpandCollapsePattern", "SelectionPattern"],
    }

    # 1. Read selection & capabilities
    st, _, _, ver_ro = executor.execute_selection_readonly(container_elem, container_info, 600, "get_selection")
    assert st == UIAOperationStatus.SUCCESS
    assert ver_ro["count"] == 1
    assert ver_ro["selected_items"][0]["name"] == "Alpha"
    assert ver_ro["can_select_multiple"] is False

    # 2. Single-select: add_to_selection MUST reject CanSelectMultiple=False before MUTATION_PERMIT
    err_add, _, _, _ = executor.prepare_selection_target(
        elem_objs[1][0], dict(elem_infos[int(elem_objs[1][0].value)]), 600, "add_to_selection", {}
    )
    assert err_add is not None
    assert err_add[0] == UIAOperationStatus.UNSUPPORTED_PATTERN
    assert "CanSelectMultiple=False" in err_add[2]

    # 3. Single-select: remove_from_selection MUST reject removing last selected when IsSelectionRequired=True
    err_rem, _, _, _ = executor.prepare_selection_target(
        elem_objs[0][0], dict(elem_infos[int(elem_objs[0][0].value)]), 600, "remove_from_selection", {}
    )
    assert err_rem is not None
    assert "IsSelectionRequired=True" in err_rem[2]

    # 4. Multi-select: add_to_selection + remove_from_selection both succeed & verify counts
    state["can_multi"] = True
    state["sel_required"] = False
    err_add_ok, p_t2, info_t2, _ = executor.prepare_selection_target(
        elem_objs[1][0], dict(elem_infos[int(elem_objs[1][0].value)]), 600, "add_to_selection", {}
    )
    assert err_add_ok is None
    st_a, _, _, ver_a = executor.execute_selection_mutation(p_t2, info_t2, 600, "add_to_selection")
    assert st_a == UIAOperationStatus.SUCCESS
    assert ver_a["is_selected"] is True
    assert ver_a["selected_count"] == 2

    err_rem_ok, p_r2, info_r2, _ = executor.prepare_selection_target(
        elem_objs[1][0], dict(elem_infos[int(elem_objs[1][0].value)]), 600, "remove_from_selection", {}
    )
    assert err_rem_ok is None
    st_r, _, _, ver_r = executor.execute_selection_mutation(p_r2, info_r2, 600, "remove_from_selection")
    assert st_r == UIAOperationStatus.SUCCESS
    assert ver_r["is_selected"] is False
    assert ver_r["selected_count"] == 1

    # 5. ComboBox safe workflow: Expand -> find Gamma -> Select -> verify -> Collapse
    err_cmb, p_cmb_item, info_cmb_item, ctx_cmb = executor.prepare_selection_target(
        combobox_elem, dict(combobox_info), 600, "select_combobox_item", {"item_name": "Gamma"}
    )
    assert err_cmb is None
    assert ctx_cmb["expanded_by_us"] is True
    assert state["combo_expanded"] is True
    st_c, _, _, ver_c = executor.execute_selection_mutation(
        p_cmb_item,
        info_cmb_item,
        600,
        "select_combobox_item",
        p_combobox=ctx_cmb["p_combobox"],
        collapse_after=True,
        expanded_by_us=ctx_cmb["expanded_by_us"],
    )
    assert st_c == UIAOperationStatus.SUCCESS
    assert ver_c["is_selected"] is True
    assert ver_c["expanded_for_discovery"] is True
    assert ver_c["collapsed_after"] is True
    assert state["combo_expanded"] is False
    assert state["selected"] == [2]

    # 6. Post-selection mismatch detection (Select succeeds in COM but IsSelected stays False)
    state["force_select_noop_bug"] = True
    state["selected"] = [0]
    st_bad, _, emsg_bad, ver_bad = executor.execute_selection_mutation(
        elem_objs[2][0], dict(elem_infos[int(elem_objs[2][0].value)]), 600, "select_item"
    )
    assert st_bad == UIAOperationStatus.FAILED
    assert "mismatch" in (emsg_bad or "").lower()
    assert len(released_addrs) > 0
