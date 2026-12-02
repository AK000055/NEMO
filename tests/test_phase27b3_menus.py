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
from core.uia_adapter import UIAAdapter, UIASecurityError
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
    decode_frame,
    encode_frame,
    validate_execute_payload,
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


# ---------------------------------------------------------------------------
# 4. Hierarchical Menu Path Activation vs Global Ambiguity & Security Tests
# ---------------------------------------------------------------------------

def _build_branching_menu_harness(monkeypatch, *, add_duplicate_in_same_submenu: bool = False):
    """Build multi-branch menu hierarchy where global CSV resolves AMBIGUOUS_ELEMENT (3 matches)."""
    from core.uia_worker import UIAWorkerProcess, _MTACOMExecutor
    from core.uia_contracts import UIAOperationRequest

    executor = _MTACOMExecutor()
    invoked_ids: List[str] = []
    expanded_menus: set[int] = set()
    menu_nodes: Dict[int, Dict[str, Any]] = {}
    children_by_parent: Dict[int, List[int]] = {}
    pat_objs: Dict[Tuple[int, int], Tuple[ctypes.c_void_p, Any]] = {}

    rel_cb_t = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    hr0_cb_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
    hr_intp_cb_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))
    release_fn = rel_cb_t(lambda _p: 0)

    root_elem, _keep_root = _make_fake_com_object({2: release_fn})
    root_addr = int(root_elem.value)
    menu_nodes[root_addr] = {
        "obj": root_elem,
        "keep": _keep_root,
        "info": {
            "name": "Main",
            "automation_id": "main_menu",
            "control_type": "Menu",
            "class_name": "Menu",
            "hwnd": 700,
            "process_id": 9100,
            "process_name": "menuapp.exe",
            "depth": 1,
            "runtime_id": [42, 700, 1],
            "supported_patterns": [],
            "is_password": False,
        },
    }
    expanded_menus.add(root_addr)

    rid_seq = {"n": 10}

    def _add(parent: Optional[int], name: str, auto_id: str, patterns: List[str]) -> int:
        rid_seq["n"] += 1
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
                "runtime_id": [42, 700, rid_seq["n"]],
                "supported_patterns": list(patterns),
                "is_password": False,
                "is_enabled": True,
                "expand_collapse_state": 0 if "ExpandCollapsePattern" in patterns else 3,
            },
        }
        if parent is not None:
            children_by_parent.setdefault(parent, []).append(addr)
        if "ExpandCollapsePattern" in patterns:
            def _exp(_p, a=addr):
                expanded_menus.add(a)
                menu_nodes[a]["info"]["expand_collapse_state"] = 1
                return com_defs.S_OK
            def _col(_p, a=addr):
                expanded_menus.discard(a)
                menu_nodes[a]["info"]["expand_collapse_state"] = 0
                return com_defs.S_OK
            def _st(_p, out_s, a=addr):
                out_s[0] = 1 if a in expanded_menus else 0
                return com_defs.S_OK
            eo, ek = _make_fake_com_object({2: release_fn, 3: hr0_cb_t(_exp), 4: hr0_cb_t(_col), 5: hr_intp_cb_t(_st)})
            pat_objs[(addr, com_defs.UIA_ExpandCollapsePatternId)] = (eo, ek)
        if "InvokePattern" in patterns:
            def _inv(_p, aid=auto_id):
                invoked_ids.append(aid)
                return com_defs.S_OK
            io, ik = _make_fake_com_object({2: release_fn, 3: hr0_cb_t(_inv)})
            pat_objs[(addr, com_defs.UIA_InvokePatternId)] = (io, ik)
        return addr

    # Branch 1: File -> Export -> CSV (target leaf)
    file_a = _add(root_addr, "File", "m_file", ["ExpandCollapsePattern"])
    export_a = _add(file_a, "Export", "m_export", ["ExpandCollapsePattern"])
    target_csv = _add(export_a, "CSV", "m_file_export_csv", ["InvokePattern"])
    _add(export_a, "PDF", "m_file_export_pdf", ["InvokePattern"])

    # Branch 2: Help -> Import -> CSV (different branch, identical leaf label)
    help_a = _add(root_addr, "Help", "m_help", ["ExpandCollapsePattern"])
    import_a = _add(help_a, "Import", "m_help_import", ["ExpandCollapsePattern"])
    _add(import_a, "CSV", "m_help_import_csv", ["InvokePattern"])

    # Branch 3: Tools -> CSV (top-level submenu with identical leaf label)
    tools_a = _add(root_addr, "Tools", "m_tools", ["ExpandCollapsePattern"])
    _add(tools_a, "CSV", "m_tools_csv", ["InvokePattern"])

    # Branch 4: Edit -> DupSub -> two distinct CSV commands inside the SAME submenu
    edit_a = _add(root_addr, "Edit", "m_edit", ["ExpandCollapsePattern"])
    dup_a = _add(edit_a, "DupSub", "m_dup_sub", ["ExpandCollapsePattern"])
    _add(dup_a, "CSV", "m_dup_csv_1", ["InvokePattern"])
    _add(dup_a, "CSV", "m_dup_csv_2", ["InvokePattern"])

    if add_duplicate_in_same_submenu:
        _add(export_a, "CSV", "m_file_export_csv_dup", ["InvokePattern"])

    monkeypatch.setattr(com_defs, "release_com", lambda _p: None)
    monkeypatch.setattr(
        executor,
        "_check_window_menu_safety",
        lambda hwnd, loc=None: (
            (None, 0, (UIAOperationStatus.ACCESS_DENIED, "Cross-window locator hwnd mismatch"))
            if (loc is not None and loc.hwnd is not None and loc.hwnd != hwnd)
            else (
                (None, 0, (UIAOperationStatus.TARGET_UNAVAILABLE, "Process PID mismatch"))
                if (loc is not None and loc.pid is not None and loc.pid != 9100)
                else (
                    (None, 0, (UIAOperationStatus.TARGET_UNAVAILABLE, "Process name mismatch"))
                    if (loc is not None and loc.process_name and loc.process_name.lower() != "menuapp.exe")
                    else ("menuapp.exe", 9100, None)
                )
            )
        ),
    )
    monkeypatch.setattr(executor, "_get_window_element", lambda hwnd: (root_elem, None))

    def _resolve_once(hwnd, loc, cancel_handle=None, cancel_flag=None):
        if loc.hwnd is not None and loc.hwnd != hwnd:
            return None, None, (UIAOperationStatus.ACCESS_DENIED, "Cross-window locator hwnd mismatch")
        if loc.pid is not None and loc.pid != 9100:
            return None, None, (UIAOperationStatus.TARGET_UNAVAILABLE, "PID mismatch")
        if loc.automation_id == "main_menu":
            return root_elem, dict(menu_nodes[root_addr]["info"]), None
        # Global unrestricted search for CSV finds 3+ elements -> AMBIGUOUS_ELEMENT
        if loc.element_name == "CSV":
            return None, None, (
                UIAOperationStatus.AMBIGUOUS_ELEMENT,
                "Ambiguous locator: matched 3 elements with require_unique=True",
            )
        return None, None, (UIAOperationStatus.ELEMENT_NOT_FOUND, "No element matching locator found")

    monkeypatch.setattr(executor, "resolve_element_once", _resolve_once)
    monkeypatch.setattr(
        executor,
        "_get_pattern",
        lambda p_el, pid, pname: (pat_objs[(int(p_el.value), pid)][0], None)
        if (int(p_el.value), pid) in pat_objs
        else (None, (UIAOperationStatus.UNSUPPORTED_PATTERN, com_defs.E_NOTIMPL, f"No {pname}")),
    )
    monkeypatch.setattr(executor._probe, "probe_property", lambda p_el, prop_id: True)
    monkeypatch.setattr(
        executor._probe,
        "probe_expand_collapse_pattern",
        lambda p_el: {
            "supported": (int(p_el.value), com_defs.UIA_ExpandCollapsePatternId) in pat_objs,
            "expand_collapse_state": menu_nodes[int(p_el.value)]["info"]["expand_collapse_state"],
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

    def _collect(p_scope, hwnd, *, target_pid, proc_name, max_depth=3, max_items=100, **kw):
        s_addr = int(p_scope.value)
        if s_addr not in expanded_menus:
            return [], False, None
        cids = children_by_parent.get(s_addr, [])[:max_items]
        return [(menu_nodes[cid]["obj"], dict(menu_nodes[cid]["info"])) for cid in cids], False, None

    monkeypatch.setattr(executor, "_collect_menu_children", _collect)

    def _run_worker_request(req: UIAOperationRequest, *, grant_permit: bool = True) -> Tuple[List[Tuple[str, Dict[str, Any]]], Dict[str, Any]]:
        proc = UIAWorkerProcess(pipe_name="test-pipe", estop_event_name="", nonce="n", parent_pid=1)
        frames: List[Tuple[str, Dict[str, Any]]] = []

        def _fake_send(mtype, payload, msg_id=None):
            frames.append((mtype.value, dict(payload)))
            if mtype == MessageType.PREPARED:
                rid = payload["request_id"]
                with proc._op_lock:
                    ev, box = proc._permit_events[rid]
                    box["granted"] = bool(grant_permit)
                    ev.set()

        monkeypatch.setattr(proc, "_send", _fake_send)
        wire = encode_frame(
            MessageType.EXECUTE,
            {"request": req.to_dict(), "requires_permit": True},
            msg_id="msg-1",
        )
        decoded = decode_frame(wire[4:])
        proc._execute_single_request(
            executor,
            str(decoded["msg_id"]),
            dict(decoded["payload"]),
        )
        res_frames = [p for mt, p in frames if mt == MessageType.RESULT.value]
        assert len(res_frames) == 1
        return frames, res_frames[0]

    return {
        "executor": executor,
        "menu_nodes": menu_nodes,
        "target_csv_addr": target_csv,
        "invoked_ids": invoked_ids,
        "run_worker": _run_worker_request,
    }


def test_m5_hierarchical_menu_activation_resolves_across_multiple_csv_branches(monkeypatch):
    h = _build_branching_menu_harness(monkeypatch)
    mf = build_menu_manifest(
        hwnd=700,
        menu_path=["File", "Export", "CSV"],
        root_locator={"hwnd": 700, "automation_id": "main_menu", "process_id": 9100},
        activate_leaf=True,
    )
    step1 = mf.steps[1]
    assert step1.operation_type == "activate_menu_item"
    assert step1.get_arguments()["root_locator"]["automation_id"] == "main_menu"
    assert step1.get_locator().pid == 9100

    # Global lookup alone fails AMBIGUOUS_ELEMENT (3 matches), proving bug prerequisite
    _, _, g_err = h["executor"].resolve_element_once(700, step1.get_locator())
    assert g_err is not None and g_err[0] == UIAOperationStatus.AMBIGUOUS_ELEMENT

    # Worker hierarchical menu_path execution resolves File -> Export -> CSV accurately
    req = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        locator=step1.get_locator(),
        arguments=step1.get_arguments(),
    )
    frames, res = h["run_worker"](req, grant_permit=True)
    assert [mt for mt, _ in frames] == [MessageType.PREPARED.value, MessageType.RESULT.value]
    prep_info = frames[0][1]["element_info"]
    assert prep_info["automation_id"] == "m_file_export_csv"
    assert prep_info["menu_path"] == ["File", "Export", "CSV"]
    assert res["status"] == UIAOperationStatus.SUCCESS.value
    assert res["may_have_mutated"] is True
    assert h["invoked_ids"] == ["m_file_export_csv"]


def test_m5_collect_menu_children_deduplicates_runtime_id_only(monkeypatch):
    executor = _MTACOMExecutor()
    rel_cb_t = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    release_fn = rel_cb_t(lambda _p: 0)
    monkeypatch.setattr(com_defs, "release_com", lambda _p: None)

    scope_obj, _k0 = _make_fake_com_object({2: release_fn})
    a_obj, _k1 = _make_fake_com_object({2: release_fn})
    b_obj, _k2 = _make_fake_com_object({2: release_fn})
    c_obj, _k3 = _make_fake_com_object({2: release_fn})
    d_obj, _k4 = _make_fake_com_object({2: release_fn})
    root_obj, _k5 = _make_fake_com_object({2: release_fn})

    # a_obj and b_obj share runtime_id (WPF duplicate projection of same element);
    # c_obj and d_obj have distinct runtime_ids (true duplicate menu commands)
    sib = {
        int(scope_obj.value): a_obj,
        int(a_obj.value): b_obj,
        int(b_obj.value): c_obj,
        int(c_obj.value): d_obj,
    }
    first_c = {int(scope_obj.value): a_obj}
    infos = {
        int(a_obj.value): {"name": "CSV", "automation_id": "csv_1", "control_type": "MenuItem", "runtime_id": [7, 1, 99], "process_id": 1},
        int(b_obj.value): {"name": "CSV", "automation_id": "csv_1", "control_type": "MenuItem", "runtime_id": [7, 1, 99], "process_id": 1},
        int(c_obj.value): {"name": "Dup", "automation_id": "dup_1", "control_type": "MenuItem", "runtime_id": [7, 1, 101], "process_id": 1},
        int(d_obj.value): {"name": "Dup", "automation_id": "dup_2", "control_type": "MenuItem", "runtime_id": [7, 1, 102], "process_id": 1},
    }

    fc_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    ns_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    root_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))

    def _fc(_w, cur, out):
        ch = first_c.get(int(cur))
        out[0] = ch.value if ch else None
        return com_defs.S_OK if ch else com_defs.E_FAIL

    def _ns(_w, cur, out):
        nxt = sib.get(int(cur)) if int(cur) != int(scope_obj.value) else None
        out[0] = nxt.value if nxt else None
        return com_defs.S_OK if nxt else com_defs.E_FAIL

    walker_obj, _kw = _make_fake_com_object({2: release_fn, 3: ctypes.c_void_p(0), 4: fc_t(_fc), 6: ns_t(_ns)})
    uia_obj, _ku = _make_fake_com_object({2: release_fn, 5: root_t(lambda _u, out: (out.__setitem__(0, root_obj.value) or com_defs.S_OK))})
    monkeypatch.setattr(executor, "_ensure_automation", lambda: (uia_obj, walker_obj))
    monkeypatch.setattr(executor, "_read_locator_probe_info", lambda p, h, d, read_runtime_id=True: dict(infos[int(p.value)]))

    cands, _tr, c_err = executor._collect_menu_children(scope_obj, 700, target_pid=1, proc_name="app.exe", include_transient_popups=False)
    assert c_err is None
    assert [p["automation_id"] for _, p in cands] == ["csv_1", "dup_1", "dup_2"]


def test_m5_duplicate_leaf_within_same_submenu_fails_closed_no_activation(monkeypatch):
    h = _build_branching_menu_harness(monkeypatch, add_duplicate_in_same_submenu=True)
    mf = build_menu_manifest(
        hwnd=700,
        menu_path=["File", "Export", "CSV"],
        root_locator={"hwnd": 700, "automation_id": "main_menu", "process_id": 9100},
        activate_leaf=True,
    )
    req = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        locator=mf.steps[1].get_locator(),
        arguments=mf.steps[1].get_arguments(),
    )
    frames, res = h["run_worker"](req, grant_permit=True)
    assert [mt for mt, _ in frames] == [MessageType.RESULT.value]
    assert res["status"] == UIAOperationStatus.AMBIGUOUS_ELEMENT.value
    assert res["may_have_mutated"] is False
    assert h["invoked_ids"] == []

    # Same-submenu duplicate on Edit -> DupSub -> CSV must also fail AMBIGUOUS_ELEMENT
    req2 = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        locator={"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem", "pid": 9100},
        arguments={"menu_path": ["Edit", "DupSub", "CSV"], "root_locator": {"hwnd": 700, "automation_id": "main_menu", "pid": 9100}},
    )
    frames2, res2 = h["run_worker"](req2, grant_permit=True)
    assert [mt for mt, _ in frames2] == [MessageType.RESULT.value]
    assert res2["status"] == UIAOperationStatus.AMBIGUOUS_ELEMENT.value
    assert res2["may_have_mutated"] is False
    assert h["invoked_ids"] == []


def test_m5_missing_menu_path_stale_target_and_wrong_hwnd_pid_rejected(monkeypatch):
    h = _build_branching_menu_harness(monkeypatch)

    # 1. Missing intermediate submenu segment
    req_missing = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        locator={"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem", "pid": 9100},
        arguments={"menu_path": ["File", "MissingSub", "CSV"], "root_locator": {"hwnd": 700, "automation_id": "main_menu", "pid": 9100}},
    )
    _, res_missing = h["run_worker"](req_missing, grant_permit=True)
    assert res_missing["status"] == UIAOperationStatus.ELEMENT_NOT_FOUND.value
    assert h["invoked_ids"] == []

    # 2. Missing root_locator must fail closed (never falls back to global lookup)
    req_bad_root = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        locator={"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem", "pid": 9100},
        arguments={"menu_path": ["File", "Export", "CSV"], "root_locator": {"hwnd": 700, "automation_id": "nonexistent_menu", "pid": 9100}},
    )
    _, res_bad_root = h["run_worker"](req_bad_root, grant_permit=True)
    assert res_bad_root["status"] == UIAOperationStatus.ELEMENT_NOT_FOUND.value
    assert h["invoked_ids"] == []

    # 3. Empty menu_path rejected cleanly by RequestInterpreter
    with pytest.raises(UIAContractError):
        RequestInterpreter.interpret(
            "activate_menu_item",
            hwnd=700,
            locator={"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem"},
            arguments={"menu_path": []},
        )

    # 4. Wrong HWND / PID / process_name rejections
    with pytest.raises(Exception):
        RequestInterpreter.interpret(
            "activate_menu_item",
            hwnd=700,
            locator={"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem"},
            arguments={"menu_path": ["File", "Export", "CSV"], "root_locator": {"hwnd": 999, "automation_id": "main_menu"}},
        )
    req_wrong_pid = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        locator={"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem", "pid": 1234},
        arguments={"menu_path": ["File", "Export", "CSV"], "root_locator": {"hwnd": 700, "automation_id": "main_menu", "pid": 1234}},
    )
    _, res_wpid = h["run_worker"](req_wrong_pid, grant_permit=True)
    assert res_wpid["status"] == UIAOperationStatus.TARGET_UNAVAILABLE.value
    assert h["invoked_ids"] == []

    req_wrong_proc = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        locator={"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem", "process_name": "evil.exe"},
        arguments={"menu_path": ["File", "Export", "CSV"], "root_locator": {"hwnd": 700, "automation_id": "main_menu"}},
    )
    _, res_wproc = h["run_worker"](req_wrong_proc, grant_permit=True)
    assert res_wproc["status"] == UIAOperationStatus.TARGET_UNAVAILABLE.value
    assert h["invoked_ids"] == []

    # 5. Stale target detected on post-MUTATION_PERMIT revalidation (zero Invoke())
    orig_read = h["executor"]._read_element_info_and_runtime_id
    target_reads = {"n": 0}

    def _stale_after_prepared(p_el, hwnd, depth):
        if int(p_el.value) == h["target_csv_addr"]:
            target_reads["n"] += 1
            if target_reads["n"] >= 2:
                raise RuntimeError("STALE:0x80040201")
        return orig_read(p_el, hwnd, depth)

    monkeypatch.setattr(h["executor"], "_read_element_info_and_runtime_id", _stale_after_prepared)
    req_stale = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        locator={"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem", "pid": 9100},
        arguments={"menu_path": ["File", "Export", "CSV"], "root_locator": {"hwnd": 700, "automation_id": "main_menu", "pid": 9100}},
    )
    frames_stale, res_stale = h["run_worker"](req_stale, grant_permit=True)
    assert [mt for mt, _ in frames_stale] == [MessageType.PREPARED.value, MessageType.RESULT.value]
    assert res_stale["status"] == UIAOperationStatus.STALE_ELEMENT.value
    assert res_stale["may_have_mutated"] is False
    assert h["invoked_ids"] == []


def test_m5_durable_confirmation_no_bypass_and_indeterminate_loop_halt(tmp_path: Path, monkeypatch):
    from core.agent_loop import AgentLoop, ExecutionContext
    from core.autonomous_planner import ExecutionPlan, PlanStep

    h = _build_branching_menu_harness(monkeypatch)
    audit = UIAAuditLogger(log_path=tmp_path / "m5_menu_audit.jsonl")
    store = DurableConfirmationStore(data_dir=tmp_path / "m5_menu_confirm")

    class _WorkerBackedClient:
        def __init__(self) -> None:
            self.crash_after_dispatch_on: Optional[int] = None
            self.calls: List[str] = []

        def execute(self, request, *, auth_context=None, confirmation_store=None, cancellation_token=None, emergency_stop=None, audit_logger=None, confirmation_validator=None):
            self.calls.append(request.operation_type)
            if self.crash_after_dispatch_on == len(self.calls):
                return UIAOperationResult(
                    request_id=request.request_id,
                    operation_id=request.operation_id,
                    status=UIAOperationStatus.INDETERMINATE,
                    may_have_mutated=True,
                    requires_reinspection=True,
                    error_message="Worker died after MUTATION_DISPATCHED on menu leaf",
                )
            if request.operation_type == "navigate_menu_path":
                st, _hr, msg, out_e, ver = h["executor"].execute_navigate_menu_path(
                    int(request.locator.hwnd or 700),
                    request.locator,
                    dict(request.arguments or {}),
                )
                return UIAOperationResult(
                    request_id=request.request_id,
                    operation_id=request.operation_id,
                    status=st,
                    may_have_mutated=False,
                    requires_reinspection=False,
                    element_info=out_e,
                    error_message=msg,
                    verified_state=ver,
                )
            m_err, p_t, m_info, _owned = h["executor"].prepare_menu_activation(
                int(request.locator.hwnd or 700),
                request.locator,
                dict(request.arguments or {}),
                leaf_locator=request.locator,
            )
            if m_err or p_t is None:
                st_m, _hr_m, msg_m = m_err if m_err else (UIAOperationStatus.ELEMENT_NOT_FOUND, 0, "Not found")
                return UIAOperationResult(
                    request_id=request.request_id,
                    operation_id=request.operation_id,
                    status=st_m,
                    may_have_mutated=False,
                    requires_reinspection=False,
                    element_info=m_info,
                    error_message=msg_m,
                )
            if confirmation_validator is not None:
                v = confirmation_validator(m_info, request)
                if not v.get("authorized"):
                    return UIAOperationResult(
                        request_id=request.request_id,
                        operation_id=request.operation_id,
                        status=UIAOperationStatus(v.get("status", UIAOperationStatus.CONFIRMATION_REQUIRED.value)),
                        may_have_mutated=False,
                        requires_reinspection=False,
                        element_info=m_info,
                        error_message=v.get("reason", "Denied"),
                    )
            st_a, _hr_a, msg_a, ver_a = h["executor"].execute_activate_menu_item(p_t, m_info, dict(request.arguments or {}))
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=st_a,
                may_have_mutated=(st_a == UIAOperationStatus.SUCCESS),
                requires_reinspection=False,
                element_info=m_info,
                error_message=msg_a,
                verified_state=ver_a,
            )

    client = _WorkerBackedClient()
    skill = UIASkill(adapter=UIAAdapter(audit_logger=audit), audit_logger=audit, worker_client=client)
    sm = SkillManager()
    sm.registry.register(skill)
    ir = types.SimpleNamespace(
        classify=lambda text, **kw: IntentResult(
            intent="uia.execute_manifest",
            confidence=0.99,
            reason="m5_menu",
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

    mf = build_menu_manifest(
        hwnd=700,
        menu_path=["File", "Export", "CSV"],
        root_locator={"hwnd": 700, "automation_id": "main_menu", "process_id": 9100},
        activate_leaf=True,
    )

    # Path B boolean bypass (without durable token) MUST fail closed
    resp_path_b = ctrl.handle(
        AgentRequest(text="export csv", metadata={"confirmed": True, "manifest": mf.to_dict()}),
        runtime=runtime,
    )
    assert resp_path_b.needs_confirmation is True
    assert h["invoked_ids"] == []

    # Turn 1 -> durable token issued; Turn 2 -> activates exact File -> Export -> CSV
    r1 = ctrl.handle(AgentRequest(text="export csv", metadata={"manifest": mf.to_dict()}), runtime=runtime)
    assert r1.needs_confirmation is True
    assert h["invoked_ids"] == []

    r2 = ctrl.handle(
        AgentRequest(
            text="export csv",
            metadata={
                "confirmed": True,
                "confirmed_intent": "uia.execute_manifest",
                "confirmation_token": r1.metadata["confirmation_token"],
                "binding_id": r1.metadata["binding_id"],
                "plan_id": r1.metadata["plan_id"],
                "step_id": r1.metadata["step_id"],
                "operation_fingerprint": r1.metadata["operation_fingerprint"],
            },
        ),
        runtime=runtime,
    )
    assert r2.success is True
    assert r2.execution_summary["completed_count"] == 2
    assert h["invoked_ids"] == ["m_file_export_csv"]

    # Replay MUST fail closed with zero extra invocations
    r3 = ctrl.handle(
        AgentRequest(
            text="export csv",
            metadata={
                "confirmed": True,
                "confirmed_intent": "uia.execute_manifest",
                "confirmation_token": r1.metadata["confirmation_token"],
                "binding_id": r1.metadata["binding_id"],
                "plan_id": r1.metadata["plan_id"],
                "step_id": r1.metadata["step_id"],
                "operation_fingerprint": r1.metadata["operation_fingerprint"],
            },
        ),
        runtime=runtime,
    )
    assert r3.success is False
    assert h["invoked_ids"] == ["m_file_export_csv"]

    # INDETERMINATE after MUTATION_DISPATCHED halts controller & AgentLoop without retry
    client.calls.clear()
    client.crash_after_dispatch_on = 2
    mf2 = build_menu_manifest(
        hwnd=700,
        menu_path=["File", "Export", "CSV"],
        root_locator={"hwnd": 700, "automation_id": "main_menu", "process_id": 9100},
        activate_leaf=True,
    )
    ra1 = ctrl.handle(AgentRequest(text="export csv", metadata={"manifest": mf2.to_dict()}), runtime=runtime)
    assert ra1.needs_confirmation is True
    ra2 = ctrl.handle(
        AgentRequest(
            text="export csv",
            metadata={
                "confirmed": True,
                "confirmed_intent": "uia.execute_manifest",
                "confirmation_token": ra1.metadata["confirmation_token"],
                "binding_id": ra1.metadata["binding_id"],
                "plan_id": ra1.metadata["plan_id"],
                "step_id": ra1.metadata["step_id"],
                "operation_fingerprint": ra1.metadata["operation_fingerprint"],
            },
        ),
        runtime=runtime,
    )
    assert ra2.success is False
    assert ra2.execution_summary["status"] == "indeterminate"
    assert ra2.execution_summary["may_have_mutated"] is True
    assert ra2.execution_summary["requires_reinspection"] is True
    assert client.calls == ["navigate_menu_path", "activate_menu_item"]

    # AgentLoop also aborts cleanly on INDETERMINATE without retrying
    loop_calls = {"n": 0}
    def _loop_run(cmd):
        loop_calls["n"] += 1
        return {
            "status": "indeterminate",
            "may_have_mutated": True,
            "requires_reinspection": True,
            "message": "Worker died after MUTATION_DISPATCHED",
        }
    loop = AgentLoop()
    plan = ExecutionPlan(
        goal="activate File Export CSV",
        summary="activate menu item",
        estimated_steps=1,
        estimated_duration=1.0,
        confidence=1.0,
        requires_confirmation=True,
        reasoning="m5 indeterminate safety test",
        steps=[
            PlanStep(
                id=1,
                engine="uia",
                action="uia.activate_menu_item",
                description="activate menu item",
                parameters={"requires_confirmation": False},
                can_retry=True,
            )
        ],
    )
    loop_res = loop.run_goal(
        "activate File Export CSV",
        plan,
        ExecutionContext(
            runtime=types.SimpleNamespace(run=_loop_run),
            confirmation_fn=lambda _desc: True,
        ),
    )
    assert loop_res["status"] == "indeterminate"
    assert loop_res["may_have_mutated"] is True
    assert loop_res["requires_reinspection"] is True
    assert loop_calls["n"] == 1
    assert audit.verify_chain() == (True, [])


def test_m5_protocol_and_manifest_root_locator_validation_no_nameerror(tmp_path: Path, monkeypatch):
    """
    Explicit regression test proving `UIALocator` is imported & available in
    `core/uia_worker_protocol.py` (no NameError in `validate_execute_payload`),
    and verifying valid/missing/malformed/cross-HWND/cross-PID/cross-process
    `root_locator` paths plus fail-closed no-activation/no-mutation behavior.
    """
    import core.uia_worker_protocol as proto

    assert hasattr(proto, "UIALocator")
    assert proto.UIALocator is UIALocator

    h = _build_branching_menu_harness(monkeypatch, add_duplicate_in_same_submenu=False)

    # 1 & 6. Valid root_locator (including process_id alias) + identity propagation through full IPC framing
    mf_valid = build_menu_manifest(
        hwnd=700,
        menu_path=["File", "Export", "CSV"],
        root_locator={
            "hwnd": 700,
            "automation_id": "main_menu",
            "process_id": 9100,
            "process_name": "menuapp.exe",
            "expected_window_title": "TestApp",
        },
        activate_leaf=True,
    )
    step_nav, step_act = mf_valid.steps
    assert step_nav.operation_type == "navigate_menu_path"
    assert step_act.operation_type == "activate_menu_item"

    act_loc = step_act.get_locator()
    assert act_loc is not None
    assert act_loc.hwnd == 700
    assert act_loc.pid == 9100
    assert act_loc.process_name == "menuapp.exe"
    assert act_loc.expected_window_title == "TestApp"
    assert step_act.get_arguments()["root_locator"]["automation_id"] == "main_menu"
    assert step_act.get_arguments()["root_locator"]["process_id"] == 9100

    req_act = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        locator=act_loc,
        arguments=step_act.get_arguments(),
    )
    # Must encode, decode, and validate cleanly WITHOUT NameError
    wire = encode_frame(MessageType.EXECUTE, {"request": req_act.to_dict(), "requires_permit": True})
    decoded = decode_frame(wire[4:])
    validate_execute_payload(decoded["payload"])
    # Also verify un-normalized raw IPC frame using 'process_id' directly in root_locator
    raw_exec_payload = {
        "request": {
            "operation_type": "activate_menu_item",
            "locator": {"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem", "pid": 9100},
            "arguments": {
                "menu_path": ["File", "Export", "CSV"],
                "root_locator": {"hwnd": 700, "automation_id": "main_menu", "process_id": 9100},
            },
        }
    }
    validate_execute_payload(raw_exec_payload)
    build_message(MessageType.EXECUTE, raw_exec_payload)

    # 7. Full framed execution resolves File -> Export -> CSV despite Help/Tools CSV siblings
    frames_ok, res_ok = h["run_worker"](req_act, grant_permit=True)
    assert [mt for mt, _ in frames_ok] == [MessageType.PREPARED.value, MessageType.RESULT.value]
    assert res_ok["status"] == UIAOperationStatus.SUCCESS.value
    assert res_ok["may_have_mutated"] is True
    assert h["invoked_ids"] == ["m_file_export_csv"]

    # 2. Missing / omitted root_locator still validates and executes cleanly
    h["invoked_ids"].clear()
    mf_no_root = build_menu_manifest(
        hwnd=700,
        menu_path=["File", "Export", "CSV"],
        root_locator=None,
        activate_leaf=True,
    )
    assert "root_locator" not in mf_no_root.steps[1].get_arguments()
    req_no_root = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        locator=mf_no_root.steps[1].get_locator(),
        arguments=mf_no_root.steps[1].get_arguments(),
    )
    _, res_no_root = h["run_worker"](req_no_root, grant_permit=True)
    assert res_no_root["status"] == UIAOperationStatus.SUCCESS.value
    assert h["invoked_ids"] == ["m_file_export_csv"]

    # 3. Invalid root_locator structure fails closed (no NameError masking, raises ProtocolError / UIAContractError)
    h["invoked_ids"].clear()
    for bad_rl in ("not_a_dict", 123, {"unknown_key": "x"}, {"index": -1}, {"hwnd": True}, {"runtime_id": ["bad"]}):
        with pytest.raises(ProtocolError) as exc_info:
            encode_frame(
                MessageType.EXECUTE,
                {
                    "request": {
                        "operation_type": "activate_menu_item",
                        "locator": {"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem"},
                        "arguments": {"menu_path": ["File", "Export", "CSV"], "root_locator": bad_rl},
                    }
                },
            )
        assert "UIALocator" not in str(exc_info.value) or "Unknown UIALocator" in str(exc_info.value)
        assert "is not defined" not in str(exc_info.value)

        with pytest.raises(UIAContractError):
            build_menu_manifest(hwnd=700, menu_path=["File", "Export", "CSV"], root_locator=bad_rl)  # type: ignore[arg-type]

        with pytest.raises(UIAContractError):
            RequestInterpreter.interpret(
                "activate_menu_item",
                hwnd=700,
                locator={"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem"},
                arguments={"menu_path": ["File", "Export", "CSV"], "root_locator": bad_rl},
            )
    assert h["invoked_ids"] == []

    # 4. Cross-HWND mismatch rejected at manifest, interpreter, protocol, and worker layers
    with pytest.raises(UIAContractError, match="hwnd"):
        build_menu_manifest(hwnd=700, menu_path=["File", "Export", "CSV"], root_locator={"hwnd": 999, "automation_id": "main_menu"})
    with pytest.raises(UIASecurityError, match="hwnd"):
        RequestInterpreter.interpret(
            "activate_menu_item",
            hwnd=700,
            locator={"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem"},
            arguments={"menu_path": ["File", "Export", "CSV"], "root_locator": {"hwnd": 999, "automation_id": "main_menu"}},
        )
    with pytest.raises(ProtocolError, match="hwnd"):
        encode_frame(
            MessageType.EXECUTE,
            {
                "request": {
                    "operation_type": "activate_menu_item",
                    "locator": {"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem"},
                    "arguments": {"menu_path": ["File", "Export", "CSV"], "root_locator": {"hwnd": 999, "automation_id": "main_menu"}},
                }
            },
        )
    err_w_hwnd, _, _, _ = h["executor"].prepare_menu_activation(
        700,
        UIALocator(hwnd=700, element_name="CSV", control_type="MenuItem"),
        {"menu_path": ["File", "Export", "CSV"], "root_locator": {"hwnd": 999, "automation_id": "main_menu"}},
    )
    assert err_w_hwnd is not None and err_w_hwnd[0] == UIAOperationStatus.ACCESS_DENIED
    assert h["invoked_ids"] == []

    # 5 & 9 & 10. Cross-PID and cross-process_name mismatches fail closed with zero activation and may_have_mutated=False
    with pytest.raises(UIASecurityError, match="pid"):
        RequestInterpreter.interpret(
            "activate_menu_item",
            hwnd=700,
            locator={"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem", "pid": 9100},
            arguments={"menu_path": ["File", "Export", "CSV"], "root_locator": {"hwnd": 700, "automation_id": "main_menu", "process_id": 1234}},
        )
    with pytest.raises(ProtocolError, match="pid"):
        encode_frame(
            MessageType.EXECUTE,
            {
                "request": {
                    "operation_type": "activate_menu_item",
                    "locator": {"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem", "pid": 9100},
                    "arguments": {"menu_path": ["File", "Export", "CSV"], "root_locator": {"hwnd": 700, "automation_id": "main_menu", "process_id": 1234}},
                }
            },
        )
    with pytest.raises(ProtocolError, match="process_name"):
        encode_frame(
            MessageType.EXECUTE,
            {
                "request": {
                    "operation_type": "activate_menu_item",
                    "locator": {"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem", "process_name": "menuapp.exe"},
                    "arguments": {"menu_path": ["File", "Export", "CSV"], "root_locator": {"hwnd": 700, "automation_id": "main_menu", "process_name": "evil.exe"}},
                }
            },
        )
    req_bad_root_pid = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        locator={"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem"},
        arguments={"menu_path": ["File", "Export", "CSV"], "root_locator": {"hwnd": 700, "automation_id": "main_menu", "pid": 1234}},
    )
    _, res_bad_pid = h["run_worker"](req_bad_root_pid, grant_permit=True)
    assert res_bad_pid["status"] == UIAOperationStatus.TARGET_UNAVAILABLE.value
    assert res_bad_pid["may_have_mutated"] is False
    assert h["invoked_ids"] == []

    # 8. Duplicate CSV inside the same submenu (Edit -> DupSub -> CSV) stays AMBIGUOUS_ELEMENT
    req_dup = RequestInterpreter.interpret(
        "activate_menu_item",
        hwnd=700,
        locator={"hwnd": 700, "element_name": "CSV", "control_type": "MenuItem", "pid": 9100},
        arguments={"menu_path": ["Edit", "DupSub", "CSV"], "root_locator": {"hwnd": 700, "automation_id": "main_menu", "pid": 9100}},
    )
    _, res_dup = h["run_worker"](req_dup, grant_permit=True)
    assert res_dup["status"] == UIAOperationStatus.AMBIGUOUS_ELEMENT.value
    assert res_dup["may_have_mutated"] is False
    assert h["invoked_ids"] == []
