"""
NEMO Phase 27B.3 Milestone 4 Tests — Bounded Hierarchical Menu Navigation.

Covers:
1. Protocol bounds, password/PIN path bans, and risk classification
   (find_menu_items=SAFE, navigate_menu_path=LOW, activate_menu_item=DANGEROUS).
2. MenuPatternHandler fingerprint sensitivity & build_menu_manifest separation of
   pure menu navigation (`menu_navigate`) vs consequential leaf activation (`menu_activate`).
3. Worker _MTACOMExecutor hierarchical COM traversal:
   - find_menu_items bounded discovery without invoking consequential items
   - navigate_menu_path across dynamic / transient submenus & same-PID popups
   - ambiguous menu label detection (AMBIGUOUS_ELEMENT)
   - non-expandable submenu failure (UNSUPPORTED_PATTERN)
   - prepare_menu_activation + execute_activate_menu_item (InvokePattern & TogglePattern)
   - strict no-keyboard-shortcut substitution and COM Release() cleanup.
4. End-to-end two-turn AgentController + build_menu_manifest durable confirmation.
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
from core.skills.manager import SkillManager
from core.skills.uia_skill import UIASkill
from core.tool_registry import ORBIT_REGISTRY, RiskLevel
from core.uia_adapter import UIAAdapter
from core.uia_audit import UIAAuditLogger
from core.uia_contracts import (
    UIAContractError,
    UIALocator,
    UIAOperationResult,
    UIAOperationStatus,
    UIAPatternType,
)
from core.uia_engine import (
    MenuPatternHandler,
    PHASE27B3_ALLOWED_OPERATIONS,
    RequestInterpreter,
    UIAInteractionEngine,
    get_operation_risk,
)
from core.uia_manifest import (
    UIAManifestStep,
    UIAOperationManifest,
    build_menu_manifest,
)
from core.uia_worker import _MTACOMExecutor
from core.uia_worker_client import _CONSEQUENTIAL_OPS
from core.uia_worker_protocol import (
    ALLOWED_IPC_OPERATIONS,
    MessageType,
    ProtocolError,
    build_message,
)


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


# ---------------------------------------------------------------------------
# 1. Protocol, Risk Classification & Manifest Builder Boundaries
# ---------------------------------------------------------------------------

def test_m4_protocol_risk_and_tool_registry():
    assert "find_menu_items" in ALLOWED_IPC_OPERATIONS
    assert "navigate_menu_path" in ALLOWED_IPC_OPERATIONS
    assert "activate_menu_item" in ALLOWED_IPC_OPERATIONS
    assert "find_menu_items" in PHASE27B3_ALLOWED_OPERATIONS
    assert "navigate_menu_path" in PHASE27B3_ALLOWED_OPERATIONS
    assert "activate_menu_item" in PHASE27B3_ALLOWED_OPERATIONS

    assert get_operation_risk("find_menu_items") == "SAFE"
    assert get_operation_risk("navigate_menu_path") == "LOW"
    assert get_operation_risk("activate_menu_item") == "DANGEROUS"
    assert "activate_menu_item" in _CONSEQUENTIAL_OPS
    assert "find_menu_items" not in _CONSEQUENTIAL_OPS
    assert "navigate_menu_path" not in _CONSEQUENTIAL_OPS

    assert ORBIT_REGISTRY.get_tool("uia::find_menu_items").risk == RiskLevel.SAFE
    assert ORBIT_REGISTRY.get_tool("uia::navigate_menu_path").risk == RiskLevel.LOW
    assert ORBIT_REGISTRY.get_tool("uia::activate_menu_item").risk == RiskLevel.DANGEROUS

    # Protocol rejects >6 level menu_path
    with pytest.raises(ProtocolError):
        build_message(
            MessageType.EXECUTE,
            {
                "request": {
                    "operation_type": "navigate_menu_path",
                    "locator": {"hwnd": 700, "control_type": "MenuBar", "name": "App"},
                    "arguments": {"menu_path": ["A", "B", "C", "D", "E", "F", "G"]},
                }
            },
        )

    # RequestInterpreter enforces password ban & depth limits
    with pytest.raises(UIAContractError, match="prohibited"):
        RequestInterpreter.interpret(
            "navigate_menu_path",
            hwnd=700,
            arguments={"menu_path": ["Security", "Change Password"]},
        )


def test_m4_build_menu_manifest_separates_navigation_vs_activation():
    nav_mf = build_menu_manifest(
        hwnd=700,
        menu_path=["File", "Recent"],
        activate_leaf=False,
    )
    assert nav_mf.overall_risk_level == "LOW"
    assert nav_mf.requires_confirmation is False
    assert len(nav_mf.steps) == 1
    assert nav_mf.steps[0].boundary == "menu_navigate"
    assert nav_mf.execution_constraints["navigation_only"] is True

    act_mf = build_menu_manifest(
        hwnd=700,
        menu_path=["File", "Export", "CSV"],
        activate_leaf=True,
    )
    assert act_mf.overall_risk_level == "DANGEROUS"
    assert act_mf.requires_confirmation is True
    assert len(act_mf.steps) == 2
    assert act_mf.steps[0].operation_type == "navigate_menu_path"
    assert act_mf.steps[0].risk_level == "LOW"
    assert act_mf.steps[0].boundary == "menu_navigate"
    assert act_mf.steps[1].operation_type == "activate_menu_item"
    assert act_mf.steps[1].risk_level == "DANGEROUS"
    assert act_mf.steps[1].boundary == "menu_activate"

    # Menu navigate step with consequential operation MUST fail closed
    with pytest.raises(UIAContractError, match="menu_navigate"):
        UIAOperationManifest(
            manifest_id="mf-bad-menu",
            plan_id="plan-bad-menu",
            steps=(
                UIAManifestStep(
                    step_index=0,
                    operation_type="activate_menu_item",
                    pattern="InvokePattern",
                    locator_summary="File -> Delete",
                    risk_level="DANGEROUS",
                    boundary="menu_navigate",
                    locator={"hwnd": 700, "name": "Delete"},
                ),
            ),
            overall_risk_level="DANGEROUS",
            requires_confirmation=True,
        ).validate()


def test_m4_menu_fingerprint_sensitivity():
    req1 = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        arguments={"menu_path": ["File", "SecretExportItem"]},
    )
    req2 = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        arguments={"menu_path": ["File", "OtherItem"]},
    )
    einfo = {
        "hwnd": 700,
        "process_id": 9100,
        "automation_id": "mnu_export",
        "control_type": "MenuItem",
        "name": "SecretExportItem",
        "runtime_id": [42, 700, 12],
    }
    fp1 = MenuPatternHandler.build_confirmation_fingerprint(req1, element_info=einfo)
    fp2 = MenuPatternHandler.build_confirmation_fingerprint(req2, element_info=einfo)
    assert "SecretExportItem" not in fp1
    assert fp1 != fp2


# ---------------------------------------------------------------------------
# 2. Worker _MTACOMExecutor Hierarchical Dynamic Menu COM Tests
# ---------------------------------------------------------------------------

def test_m4_worker_dynamic_menus_ambiguity_and_leaf_activation(monkeypatch):
    executor = _MTACOMExecutor()
    released: List[int] = []
    invoked_leaves: List[str] = []
    toggled_leaves: List[str] = []
    expanded_menus: set[int] = set()

    rel_cb_t = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    hr0_cb_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
    hr_intp_cb_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))

    def _on_release(this_p):
        released.append(int(this_p))
        return 0

    release_fn = rel_cb_t(_on_release)
    root_elem, _keep_root = _make_fake_com_object({2: release_fn})

    # Dynamic menu hierarchy:
    # MenuBar -> ["File", "Edit", "Help", "Duplicate", "Duplicate"]
    # Expanding "File" dynamically populates ["Open", "Export" (submenu), "Save" (Invoke), "CheckOpt" (Toggle)]
    # Expanding "Export" dynamically populates ["PDF" (Invoke), "CSV" (Invoke)]
    menu_nodes: Dict[int, Dict[str, Any]] = {}
    children_by_parent: Dict[int, List[int]] = {}
    pat_objs: Dict[Tuple[int, int], Tuple[ctypes.c_void_p, Any]] = {}

    def _add_node(parent_addr: Optional[int], name: str, *, auto_id: str, patterns: List[str], leaf_mode: str = "invoke") -> int:
        e_obj, keep_e = _make_fake_com_object({2: release_fn})
        addr = int(e_obj.value)
        menu_nodes[addr] = {
            "obj": e_obj,
            "keep": keep_e,
            "info": {
                "name": name,
                "automation_id": auto_id,
                "control_type": "MenuItem",
                "class_name": "MenuItem",
                "hwnd": 700,
                "process_id": 9100,
                "process_name": "menuapp.exe",
                "depth": 2,
                "runtime_id": [42, 700, addr & 0xFFFF],
                "supported_patterns": list(patterns),
                "is_password": False,
                "expand_collapse_state": 0 if "ExpandCollapsePattern" in patterns else 3,
            },
        }
        if parent_addr is not None:
            children_by_parent.setdefault(parent_addr, []).append(addr)

        if "ExpandCollapsePattern" in patterns:
            def _do_exp(this_p, node_a=addr):
                expanded_menus.add(node_a)
                menu_nodes[node_a]["info"]["expand_collapse_state"] = 1
                return com_defs.S_OK

            def _do_col(this_p, node_a=addr):
                expanded_menus.discard(node_a)
                menu_nodes[node_a]["info"]["expand_collapse_state"] = 0
                return com_defs.S_OK

            def _get_ec(this_p, out_s, node_a=addr):
                out_s[0] = 1 if node_a in expanded_menus else 0
                return com_defs.S_OK

            ec_o, ec_k = _make_fake_com_object(
                {2: release_fn, 3: hr0_cb_t(_do_exp), 4: hr0_cb_t(_do_col), 5: hr_intp_cb_t(_get_ec)}
            )
            pat_objs[(addr, com_defs.UIA_ExpandCollapsePatternId)] = (ec_o, ec_k)

        if "InvokePattern" in patterns:
            def _do_inv(this_p, nm=name):
                invoked_leaves.append(nm)
                return com_defs.S_OK

            inv_o, inv_k = _make_fake_com_object({2: release_fn, 3: hr0_cb_t(_do_inv)})
            pat_objs[(addr, com_defs.UIA_InvokePatternId)] = (inv_o, inv_k)

        if "TogglePattern" in patterns:
            tog_state = {"val": 0}

            def _do_tog(this_p, nm=name):
                tog_state["val"] = 1 if tog_state["val"] == 0 else 0
                toggled_leaves.append(nm)
                return com_defs.S_OK

            def _get_tog(this_p, out_t):
                out_t[0] = tog_state["val"]
                return com_defs.S_OK

            tog_o, tog_k = _make_fake_com_object({2: release_fn, 3: hr0_cb_t(_do_tog), 4: hr_intp_cb_t(_get_tog)})
            pat_objs[(addr, com_defs.UIA_TogglePatternId)] = (tog_o, tog_k)

        return addr

    root_addr = int(root_elem.value)
    file_addr = _add_node(root_addr, "File", auto_id="m_file", patterns=["ExpandCollapsePattern"])
    _add_node(root_addr, "Edit", auto_id="m_edit", patterns=["ExpandCollapsePattern"])
    _add_node(root_addr, "Duplicate", auto_id="m_dup1", patterns=["ExpandCollapsePattern"])
    _add_node(root_addr, "Duplicate", auto_id="m_dup2", patterns=["ExpandCollapsePattern"])
    _add_node(root_addr, "FlatLeaf", auto_id="m_leaf_only", patterns=["InvokePattern"])

    _add_node(file_addr, "Open", auto_id="m_open", patterns=["InvokePattern"])
    export_addr = _add_node(file_addr, "Export", auto_id="m_export", patterns=["ExpandCollapsePattern"])
    save_addr = _add_node(file_addr, "Save", auto_id="m_save", patterns=["InvokePattern"])
    _add_node(file_addr, "AutoSave", auto_id="m_autosave", patterns=["TogglePattern"])

    csv_addr = _add_node(export_addr, "CSV", auto_id="m_csv", patterns=["InvokePattern"])
    _add_node(export_addr, "PDF", auto_id="m_pdf", patterns=["InvokePattern"])

    monkeypatch.setattr(com_defs, "release_com", lambda p: released.append(int(p.value if hasattr(p, "value") else p)) if p else None)
    monkeypatch.setattr(executor, "_check_window_menu_safety", lambda hwnd, loc=None: ("menuapp.exe", 9100, None))
    monkeypatch.setattr(executor, "_get_window_element", lambda hwnd: (root_elem, None))

    def _fake_get_pat(p_el, pid, pname):
        key = (int(p_el.value), pid)
        if key in pat_objs:
            return pat_objs[key][0], None
        return None, (UIAOperationStatus.UNSUPPORTED_PATTERN, com_defs.E_NOTIMPL, f"No {pname}")

    monkeypatch.setattr(executor, "_get_pattern", _fake_get_pat)
    monkeypatch.setattr(executor._probe, "probe_property", lambda p_el, prop_id: True)
    monkeypatch.setattr(
        executor._probe,
        "probe_expand_collapse_pattern",
        lambda p_el: {
            "supported": (int(p_el.value), com_defs.UIA_ExpandCollapsePatternId) in pat_objs,
            "expand_collapse_state": menu_nodes[int(p_el.value)]["info"]["expand_collapse_state"]
            if (int(p_el.value), com_defs.UIA_ExpandCollapsePatternId) in pat_objs
            else 3,
            "is_leaf_node": (int(p_el.value), com_defs.UIA_ExpandCollapsePatternId) not in pat_objs,
        },
    )
    monkeypatch.setattr(
        executor._probe,
        "probe_patterns",
        lambda p_el, ptypes, verify_qi=False: {
            UIAPatternType.INVOKE: (int(p_el.value), com_defs.UIA_InvokePatternId) in pat_objs,
            UIAPatternType.TOGGLE: (int(p_el.value), com_defs.UIA_TogglePatternId) in pat_objs,
        },
    )
    monkeypatch.setattr(
        executor,
        "_read_element_info_and_runtime_id",
        lambda p_el, hwnd, depth: dict(menu_nodes[int(p_el.value)]["info"]),
    )

    def _fake_collect(p_scope, hwnd, *, target_pid, proc_name, max_depth=3, max_items=100, **kw):
        s_addr = int(p_scope.value)
        # Dynamic visibility: children of a MenuItem only exist once expanded!
        if s_addr in menu_nodes and s_addr not in expanded_menus:
            return [], False, None
        child_ids = children_by_parent.get(s_addr, [])[:max_items]
        out = [(menu_nodes[cid]["obj"], dict(menu_nodes[cid]["info"])) for cid in child_ids]
        return out, len(children_by_parent.get(s_addr, [])) > len(out), None

    monkeypatch.setattr(executor, "_collect_menu_children", _fake_collect)

    loc = UIALocator(hwnd=700, control_type="MenuBar", element_name="App")

    # 1. Pure discovery finds top-level items & NEVER invokes leaves
    st_f, _, _, _, ver_f = executor.execute_find_menu_items(700, loc, {"max_items": 50})
    assert st_f == UIAOperationStatus.SUCCESS
    assert [x["name"] for x in ver_f["items"]] == ["File", "Edit", "Duplicate", "Duplicate", "FlatLeaf"]
    assert invoked_leaves == []
    assert toggled_leaves == []

    # 2. Ambiguous menu item fails closed with AMBIGUOUS_ELEMENT
    st_amb, _, msg_amb, _, _ = executor.execute_navigate_menu_path(
        700, loc, {"menu_path": ["Duplicate"]}
    )
    assert st_amb == UIAOperationStatus.AMBIGUOUS_ELEMENT
    assert invoked_leaves == []

    # 3. Non-expandable leaf treated as expandable submenu fails with UNSUPPORTED_PATTERN
    st_ns, _, _, _, _ = executor.execute_navigate_menu_path(
        700, loc, {"menu_path": ["FlatLeaf", "Sub"]}
    )
    assert st_ns == UIAOperationStatus.UNSUPPORTED_PATTERN
    assert invoked_leaves == []

    def _reset_menus() -> None:
        expanded_menus.clear()
        for nd in menu_nodes.values():
            if "ExpandCollapsePattern" in (nd["info"].get("supported_patterns") or []):
                nd["info"]["expand_collapse_state"] = 0

    # 4. Bounded multi-level dynamic submenu navigation opens File -> Export without invoking CSV/PDF!
    _reset_menus()
    st_nav, _, _, nav_el, ver_nav = executor.execute_navigate_menu_path(
        700, loc, {"menu_path": ["File", "Export"], "expand_last": True}
    )
    assert st_nav == UIAOperationStatus.SUCCESS
    assert ver_nav["traversed_path"] == ["File", "Export"]
    assert ver_nav["invoked_consequential"] is False
    assert [x["name"] for x in ver_nav["submenu_items"]] == ["CSV", "PDF"]
    assert invoked_leaves == []

    # 5. Prepare & Activate consequential InvokePattern leaf along multi-level dynamic path
    _reset_menus()
    prep_err, p_leaf, leaf_info, owned = executor.prepare_menu_activation(
        700, loc, {"menu_path": ["File", "Export", "CSV"]}
    )
    assert prep_err is None
    assert p_leaf is not None and int(p_leaf.value) == csv_addr
    assert invoked_leaves == []  # Still NOT invoked until after MUTATION_PERMIT!
    st_act, _, _, ver_act = executor.execute_activate_menu_item(
        p_leaf, leaf_info, {"menu_path": ["File", "Export", "CSV"]}
    )
    assert st_act == UIAOperationStatus.SUCCESS
    assert ver_act["activated"] is True
    assert ver_act["activation_pattern"] == "InvokePattern"
    assert invoked_leaves == ["CSV"]

    # 6. Prepare & Activate checkable TogglePattern leaf menu item
    _reset_menus()
    prep_err2, p_tog, tog_info, _ = executor.prepare_menu_activation(
        700, loc, {"menu_path": ["File", "AutoSave"]}
    )
    assert prep_err2 is None
    st_tog, _, _, ver_tog = executor.execute_activate_menu_item(
        p_tog, tog_info, {"menu_path": ["File", "AutoSave"]}
    )
    assert st_tog == UIAOperationStatus.SUCCESS
    assert ver_tog["activation_pattern"] == "TogglePattern"
    assert toggled_leaves == ["AutoSave"]
    assert len(released) > 0


# ---------------------------------------------------------------------------
# 3. End-to-End AgentController Two-Turn Menu Manifest Execution
# ---------------------------------------------------------------------------

def test_m4_agent_controller_two_turn_menu_manifest(tmp_path: Path):
    audit = UIAAuditLogger(log_path=tmp_path / "m4_ac.jsonl")
    store = DurableConfirmationStore(data_dir=tmp_path / "m4_confirm")
    dispatched: List[Tuple[str, Any]] = []

    class _FakeMenuWorkerClient:
        def execute(self, request, *, auth_context=None, confirmation_store=None, cancellation_token=None, emergency_stop=None, audit_logger=None, confirmation_validator=None):
            dispatched.append((request.operation_type, dict(request.arguments or {})))
            mp = (request.arguments or {}).get("menu_path")
            elem = {
                "hwnd": 700,
                "process_id": 9100,
                "process_name": "menuapp.exe",
                "automation_id": request.locator.automation_id or "m_csv",
                "name": str(mp[-1]) if mp else (request.locator.element_name or "CSV"),
                "control_type": "MenuItem",
                "is_password": False,
                "runtime_id": [42, 700, 12],
                "supported_patterns": ["InvokePattern"],
            }
            if mp:
                elem["menu_path"] = list(mp)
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
                verified_state={"operation": request.operation_type, "activated": True},
            )

    worker = _FakeMenuWorkerClient()
    skill = UIASkill(adapter=UIAAdapter(audit_logger=audit), audit_logger=audit, worker_client=worker)
    sm = SkillManager()
    sm.registry.register(skill)

    ir = types.SimpleNamespace(
        classify=lambda text, **kw: IntentResult(
            intent="uia.execute_manifest",
            confidence=0.99,
            reason="m4_test",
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

    mf = build_menu_manifest(hwnd=700, menu_path=["File", "Export", "CSV"], activate_leaf=True)
    resp1 = ctrl.handle(AgentRequest(text="export CSV from File menu", metadata={"manifest": mf.to_dict()}), runtime=runtime)
    assert resp1.needs_confirmation is True
    assert dispatched == []

    resp2 = ctrl.handle(
        AgentRequest(
            text="export CSV from File menu",
            metadata={
                "confirmed": True,
                "confirmed_intent": "uia.execute_manifest",
                "confirmation_token": resp1.metadata["confirmation_token"],
                "binding_id": resp1.metadata["binding_id"],
                "plan_id": resp1.metadata["plan_id"],
                "step_id": resp1.metadata["step_id"],
                "operation_fingerprint": resp1.metadata["operation_fingerprint"],
            },
        ),
        runtime=runtime,
    )
    assert resp2.success is True
    assert [op for op, _ in dispatched] == ["navigate_menu_path", "activate_menu_item"]
