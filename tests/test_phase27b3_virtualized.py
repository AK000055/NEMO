"""
NEMO Phase 27B.3 Milestone 2 Tests — Virtualized Element Support.

Covers:
1. COM vtable/IID/property ID constants and VARIANT helpers in core/uia_com_defs.py.
2. Protocol schema bounds for find_virtualized_item / realize_virtualized_item.
3. Engine RequestInterpreter, RiskLevel.LOW classification, UIASkill, ToolRegistry.
4. Worker _MTACOMExecutor ItemContainerPattern::FindItemByProperty and
   VirtualizedItemPattern::Realize() with fresh post-realization resolution,
   ambiguity detection, stale/recycled element detection, password ban,
   bounded scan cap, and abort checks.
"""

from __future__ import annotations

import ctypes
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import uia_com_defs as com_defs
from core.skills.base import SkillContext, SkillRequest
from core.skills.uia_skill import UIASkill
from core.tool_registry import ORBIT_REGISTRY, RiskLevel
from core.uia_adapter import (
    UIAAdapter,
    UIAElementInfo,
    UIALocatorError,
    UIAPatternNotSupportedError,
    UIASecurityError,
)
from core.uia_audit import UIAAuditLogger
from core.uia_contracts import (
    UIAContractError,
    UIALocator,
    UIAOperationResult,
    UIAOperationStatus,
    UIAPatternType,
)
from core.uia_engine import (
    PHASE27B3_ALLOWED_OPERATIONS,
    RequestInterpreter,
    UIAInteractionEngine,
    get_operation_risk,
)
from core.uia_manifest import UIAManifestStep, UIAOperationManifest
from core.uia_worker import _MTACOMExecutor
from core.uia_worker_protocol import (
    ALLOWED_IPC_OPERATIONS,
    MessageType,
    ProtocolError,
    build_message,
)


# ---------------------------------------------------------------------------
# 1. COM Constants & Probes
# ---------------------------------------------------------------------------

def test_m2_com_constants_and_probes():
    assert com_defs.UIA_ItemContainerPatternId == 10019
    assert com_defs.UIA_VirtualizedItemPatternId == 10020
    assert com_defs.UIA_IsItemContainerPatternAvailablePropertyId == 30108
    assert com_defs.UIA_IsVirtualizedItemPatternAvailablePropertyId == 30109
    assert com_defs.IUIAutomationElementArrayVtbl.get_Length == 3
    assert com_defs.IUIAutomationElementArrayVtbl.GetElement == 4
    assert com_defs.IUIAutomationItemContainerPatternVtbl.FindItemByProperty == 3
    assert com_defs.IUIAutomationVirtualizedItemPatternVtbl.Realize == 3

    if sys.platform == "win32":
        v_empty = com_defs.make_empty_variant()
        assert v_empty.vt == com_defs.VT_EMPTY
        com_defs.clear_variant(v_empty)

        v_bstr = com_defs.make_bstr_variant("Item 450")
        assert v_bstr.vt == com_defs.VT_BSTR
        assert v_bstr.payload.bstrVal
        assert ctypes.wstring_at(v_bstr.payload.bstrVal) == "Item 450"
        com_defs.clear_variant(v_bstr)

    # Probe with mock COM bridge
    class _FakeBridge:
        def __init__(self, supported_pids):
            self.supported = set(supported_pids)
            self.released = []

        def get_current_pattern(self, element_ptr, pid):
            if pid in self.supported:
                return com_defs.S_OK, ctypes.c_void_p(0xBEEF)
            return com_defs.E_NOTIMPL, ctypes.c_void_p()

        def query_interface(self, pat_ptr, iid):
            return com_defs.S_OK, ctypes.c_void_p(0xCAFE)

        def release(self, ptr):
            self.released.append(ptr)

        def get_current_property_value(self, elem_ptr, prop_id):
            return com_defs.S_OK, None

    bridge = _FakeBridge([com_defs.UIA_ItemContainerPatternId, com_defs.UIA_VirtualizedItemPatternId])
    probe = com_defs.UIACapabilityProbe(com_bridge=bridge)
    assert probe.probe_item_container_pattern(ctypes.c_void_p(0x1))["supported"] is True
    assert probe.probe_virtualized_item_pattern(ctypes.c_void_p(0x1))["supported"] is True
    assert len(bridge.released) >= 2


# ---------------------------------------------------------------------------
# 2. Protocol & Risk Classification
# ---------------------------------------------------------------------------

def test_m2_protocol_schema_validation():
    assert "find_virtualized_item" in ALLOWED_IPC_OPERATIONS
    assert "realize_virtualized_item" in ALLOWED_IPC_OPERATIONS
    assert "find_virtualized_item" in PHASE27B3_ALLOWED_OPERATIONS
    assert "realize_virtualized_item" in PHASE27B3_ALLOWED_OPERATIONS

    # Valid payload
    msg = build_message(
        MessageType.EXECUTE,
        {
            "request": {
                "operation_type": "find_virtualized_item",
                "locator": {"hwnd": 100, "automation_id": "vlist"},
                "arguments": {"target_name": "Row 99", "max_items": 100, "realize": True},
            }
        },
    )
    assert msg["payload"]["request"]["operation_type"] == "find_virtualized_item"

    # Bounds enforcement
    for bad_args in (
        {"max_items": 0},
        {"max_items": 201},
        {"max_items": True},
        {"realize": "yes"},
        {"index": -1},
        {"index": True},
    ):
        with pytest.raises(ProtocolError):
            build_message(
                MessageType.EXECUTE,
                {
                    "request": {
                        "operation_type": "find_virtualized_item",
                        "locator": {"hwnd": 100, "automation_id": "vlist"},
                        "arguments": bad_args,
                    }
                },
            )


def test_m2_risk_classification_and_tool_registry():
    assert get_operation_risk("find_virtualized_item") == "LOW"
    assert get_operation_risk("realize_virtualized_item") == "LOW"

    for name in ("uia::find_virtualized_item", "uia::realize_virtualized_item"):
        td = ORBIT_REGISTRY.get_tool(name)
        assert td is not None
        assert td.risk == RiskLevel.LOW


# ---------------------------------------------------------------------------
# 3. Engine / Mock Backend / UIASkill / Manifest
# ---------------------------------------------------------------------------

class _StubVirtualBackend:
    def __init__(self, elem: UIAElementInfo) -> None:
        self._elem = elem

    def discover_windows(self, max_count: int = 50):
        return []

    def get_process_name(self, hwnd: int) -> str:
        return "vapp.exe"

    def inspect_window_elements(self, hwnd: int, max_depth: int = 8, max_elements: int = 200):
        return [self._elem] if hwnd == 500 else []


def _make_mock_adapter_with_virtual(tmp_path: Path, *, is_password: bool = False, support_ic: bool = True, support_vi: bool = True) -> UIAAdapter:
    audit = UIAAuditLogger(log_path=tmp_path / "m2_audit.jsonl")
    pats = []
    if support_ic:
        pats.append("ItemContainerPattern")
    if support_vi:
        pats.append("VirtualizedItemPattern")
    elem = UIAElementInfo(
        name="PasswordField" if is_password else "Item 150",
        control_type="Edit" if is_password else "ListItem",
        automation_id="item_150",
        class_name="ListBoxItem",
        hwnd=500,
        process_id=7001,
        is_enabled=True,
        is_offscreen=not support_vi,
        value=None,
        depth=1,
        is_password=is_password,
        supported_patterns=pats,
    )
    adapter = UIAAdapter(backend=_StubVirtualBackend(elem), audit_logger=audit)
    adapter._available = True
    return adapter


def test_m2_engine_and_skill_mock_execution(tmp_path: Path):
    adapter = _make_mock_adapter_with_virtual(tmp_path)
    audit = adapter._audit_logger
    skill = UIASkill(adapter=adapter, audit_logger=audit)
    ctx = SkillContext(runtime=None)

    req1 = SkillRequest(
        text="find virtualized item",
        intent="uia.find_virtualized_item",
        confidence=0.99,
        action="find_virtualized_item",
        action_args={"hwnd": 500, "automation_id": "item_150", "target_name": "Item 150", "max_items": 150},
    )
    assert skill.can_handle(req1)
    resp1 = skill.execute(req1, ctx)
    assert resp1.success is True
    assert resp1.data["verified_state"]["realized"] is True

    req2 = SkillRequest(
        text="realize virtualized item",
        intent="uia.realize_virtualized_item",
        confidence=0.99,
        action="realize_virtualized_item",
        action_args={"hwnd": 500, "automation_id": "item_150"},
    )
    resp2 = skill.execute(req2, ctx)
    assert resp2.success is True
    assert resp2.data["verified_state"]["reread_fresh"] is True

    # Unsupported pattern fails closed
    bad_adapter = _make_mock_adapter_with_virtual(tmp_path / "u", support_ic=False, support_vi=False)
    bad_engine = UIAInteractionEngine(adapter=bad_adapter, audit_logger=bad_adapter._audit_logger)
    with pytest.raises(UIAPatternNotSupportedError):
        bad_engine.execute_action("find_virtualized_item", hwnd=500, locator={"automation_id": "item_150"})
    with pytest.raises(UIAPatternNotSupportedError):
        bad_engine.execute_action("realize_virtualized_item", hwnd=500, locator={"automation_id": "item_150"})

    # Password control strictly denied
    pwd_adapter = _make_mock_adapter_with_virtual(tmp_path / "p", is_password=True)
    pwd_engine = UIAInteractionEngine(adapter=pwd_adapter, audit_logger=pwd_adapter._audit_logger)
    with pytest.raises(UIASecurityError):
        pwd_engine.execute_action("find_virtualized_item", hwnd=500, locator={"automation_id": "item_150"})


def test_m2_request_interpreter_bounds_and_container_locator():
    req = RequestInterpreter.interpret(
        "find_virtualized_item",
        hwnd=500,
        locator={"automation_id": "list_ctrl"},
        arguments={"max_items": 999, "container_locator": {"automation_id": "outer_list"}},
    )
    assert req.arguments["max_items"] == 200  # Clamped cleanly to bounded 200 cap
    assert req.arguments["container_locator"]["hwnd"] == 500

    with pytest.raises(UIALocatorError, match="container_locator"):
        RequestInterpreter.interpret(
            "find_virtualized_item",
            hwnd=500,
            locator={"automation_id": "list_ctrl"},
            arguments={"container_locator": {"hwnd": 500}},  # Too vague
        )


def test_m2_manifest_step_virtualized_risk():
    step = UIAManifestStep(
        step_index=0,
        operation_type="realize_virtualized_item",
        pattern="VirtualizedItemPattern",
        locator_summary="ListItem 'Row 500'",
        risk_level="LOW",
        locator={"hwnd": 500, "automation_id": "row_500"},
    )
    mf = UIAOperationManifest(
        manifest_id="mf-virt-1",
        plan_id="plan-virt-1",
        steps=(step,),
        overall_risk_level="LOW",
        requires_confirmation=False,
    )
    mf.validate()


# ---------------------------------------------------------------------------
# 4. Worker _MTACOMExecutor Fake COM VTable Tests
# ---------------------------------------------------------------------------

def _make_fake_com_object(method_map: Dict[int, Any]) -> Tuple[Any, ctypes.Array]:
    """
    Build a genuine C-compatible COM object memory layout:
    obj_ptr -> vtbl_ptr -> array of ctypes WINFUNCTYPE function pointers.
    Keeps callbacks referenced in returned tuple so GC cannot collect them.
    """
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
    # Keep everything alive inside tuple
    return obj_ptr, (obj_storage, vtbl_ptr, vtbl, keepalive)


def test_m2_worker_item_container_and_realize_com_flow(monkeypatch):
    """
    Exercise real ctypes WINFUNCTYPE vtable invocation in _MTACOMExecutor for
    ItemContainerPattern::FindItemByProperty and VirtualizedItemPattern::Realize
    including ambiguity detection, bounded max_items truncation, fresh post-realization
    re-resolution, stale item recycling detection, and COM Release() cleanup.
    """
    executor = _MTACOMExecutor()
    released_addrs: List[int] = []
    realize_calls: List[int] = []
    item_state: Dict[int, Dict[str, Any]] = {}

    release_cb_type = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    realize_cb_type = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
    find_cb_type = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
        com_defs.VARIANT,
        ctypes.POINTER(ctypes.c_void_p),
    )

    def _on_release(this_ptr):
        released_addrs.append(int(this_ptr))
        return 0

    release_fn = release_cb_type(_on_release)

    # Create 3 fake item pointers + 1 VirtualizedItemPattern pointer
    realize_hr = com_defs.S_OK
    recycle_target_on_realize = False

    def _on_realize(this_ptr):
        realize_calls.append(int(this_ptr))
        if com_defs.hr_failed(realize_hr):
            return realize_hr
        for addr, st in item_state.items():
            st["realized"] = True
            st["is_offscreen"] = False
            st["bounding_rect"] = [10.0, 20.0, 120.0, 24.0]
            st["runtime_id"] = [42, 999, addr & 0xFFFF]
            if recycle_target_on_realize and st["name"] == "TargetRow":
                st["name"] = "RecycledOtherRow"
        return com_defs.S_OK

    vitem_obj, _keep_vitem = _make_fake_com_object(
        {2: release_fn, 3: realize_cb_type(_on_realize)}
    )

    items_specs = [
        {"name": "Row 1", "automation_id": "r1", "control_type": "ListItem", "is_offscreen": True, "runtime_id": [42, 1], "bounding_rect": [0, 0, 0, 0]},
        {"name": "Duplicate", "automation_id": "dup_1", "control_type": "ListItem", "is_offscreen": True, "runtime_id": [42, 2], "bounding_rect": [0, 0, 0, 0]},
        {"name": "Duplicate", "automation_id": "dup_2", "control_type": "ListItem", "is_offscreen": True, "runtime_id": [42, 3], "bounding_rect": [0, 0, 0, 0]},
        {"name": "TargetRow", "automation_id": "target_450", "control_type": "ListItem", "is_offscreen": True, "runtime_id": [42, 450], "bounding_rect": [0, 0, 0, 0]},
    ]
    item_objs = []
    for spec in items_specs:
        elem_obj, keep_e = _make_fake_com_object({2: release_fn})
        item_state[int(elem_obj.value)] = dict(spec)
        item_objs.append((elem_obj, keep_e))

    item_addrs = [int(o.value) for (o, _) in item_objs]
    indexed_not_impl = True

    def _on_find(this_ptr, p_start_after, prop_id, var_val, pp_found):
        if prop_id != 0 and indexed_not_impl:
            pp_found[0] = None
            return com_defs.E_NOTIMPL
        start_addr = int(p_start_after) if p_start_after else None
        if start_addr is None:
            next_idx = 0
        else:
            try:
                next_idx = item_addrs.index(start_addr) + 1
            except ValueError:
                pp_found[0] = None
                return com_defs.S_OK
        if prop_id == com_defs.UIA_NamePropertyId and var_val.vt == com_defs.VT_BSTR:
            want = ctypes.wstring_at(var_val.payload.bstrVal) if var_val.payload.bstrVal else ""
            while next_idx < len(item_addrs) and item_state[item_addrs[next_idx]]["name"] != want:
                next_idx += 1
        if next_idx >= len(item_addrs):
            pp_found[0] = None
            return com_defs.S_OK
        pp_found[0] = item_addrs[next_idx]
        return com_defs.S_OK

    ic_obj, _keep_ic = _make_fake_com_object(
        {2: release_fn, 3: find_cb_type(_on_find)}
    )
    container_obj, _keep_cont = _make_fake_com_object({2: release_fn})

    # Patch release_com, _get_pattern, _probe, _read_locator_probe_info, _read_element_info_and_runtime_id, resolve_element_once
    monkeypatch.setattr(com_defs, "release_com", lambda p: released_addrs.append(int(p.value if hasattr(p, "value") else p)) if p else None)

    def _fake_get_pattern(p_elem, pat_id, pat_name):
        if pat_id == com_defs.UIA_ItemContainerPatternId:
            return ic_obj, None
        if pat_id == com_defs.UIA_VirtualizedItemPatternId:
            return vitem_obj, None
        return None, (UIAOperationStatus.UNSUPPORTED_PATTERN, com_defs.E_NOTIMPL, f"No {pat_name}")

    monkeypatch.setattr(executor, "_get_pattern", _fake_get_pattern)
    monkeypatch.setattr(executor, "get_process_name", lambda h: "vapp.exe")
    monkeypatch.setattr(
        executor._probe,
        "probe_virtualized_item_pattern",
        lambda p_elem: {"supported": True},
    )
    monkeypatch.setattr(
        executor,
        "_read_locator_probe_info",
        lambda p_elem, hwnd, depth, read_runtime_id=True: {
            **item_state[int(p_elem.value)],
            "hwnd": hwnd,
            "process_id": 7001,
            "depth": depth,
            "class_name": "ListBoxItem",
        },
    )
    monkeypatch.setattr(
        executor,
        "_read_element_info_and_runtime_id",
        lambda p_elem, hwnd, depth: {
            **item_state[int(p_elem.value)],
            "hwnd": hwnd,
            "process_id": 7001,
            "depth": depth,
            "class_name": "ListBoxItem",
            "supported_patterns": ["VirtualizedItemPattern", "SelectionItemPattern"],
            "is_password": False,
        },
    )
    monkeypatch.setattr(
        executor,
        "resolve_element_once",
        lambda hwnd, loc, cancel_handle=None, cancel_flag=None: (None, None, (UIAOperationStatus.ELEMENT_NOT_FOUND, "deep")),
    )

    container_info = {
        "name": "VirtualList",
        "control_type": "List",
        "hwnd": 500,
        "process_id": 7001,
        "process_name": "vapp.exe",
        "depth": 2,
        "supported_patterns": ["ItemContainerPattern"],
    }

    # Case 1: Bounded enumeration (max_items=2 truncates 4 items)
    st, hr, msg, _elem, ver = executor.execute_find_virtualized_item(
        container_obj, container_info, 500, arguments={"max_items": 2}
    )
    assert st == UIAOperationStatus.SUCCESS
    assert ver["count"] == 2
    assert ver["truncated"] is True

    # Case 2: Ambiguous match without index -> AMBIGUOUS_ELEMENT
    st2, _hr2, _msg2, _elem2, _ver2 = executor.execute_find_virtualized_item(
        container_obj, container_info, 500, arguments={"target_name": "Duplicate", "max_items": 50}
    )
    assert st2 == UIAOperationStatus.AMBIGUOUS_ELEMENT

    # Case 3: Exact match + Realize() + fresh post-realization resolution!
    indexed_not_impl = False  # Exercise indexed BSTR VARIANT lookup path too!
    st3, _hr3, _msg3, fresh_el, ver3 = executor.execute_find_virtualized_item(
        container_obj,
        container_info,
        500,
        arguments={"target_name": "TargetRow", "realize": True, "max_items": 50},
    )
    assert st3 == UIAOperationStatus.SUCCESS
    assert ver3["realized"] is True
    assert ver3["reread_fresh"] is True
    assert ver3["is_offscreen"] is False
    assert fresh_el["bounding_rect"] == [10.0, 20.0, 120.0, 24.0]
    assert len(realize_calls) == 1

    # Case 4: Recycled/drifted virtualized item detected as STALE_ELEMENT
    recycle_target_on_realize = True
    item_state[item_addrs[3]]["name"] = "TargetRow"
    st4, _hr4, msg4, _el4, _ver4 = executor.execute_find_virtualized_item(
        container_obj,
        container_info,
        500,
        arguments={"target_name": "TargetRow", "realize": True, "max_items": 50},
    )
    assert st4 == UIAOperationStatus.STALE_ELEMENT
    assert "recycled" in (msg4 or "").lower()

    # Case 5: Stale HRESULT from Realize() -> STALE_ELEMENT
    recycle_target_on_realize = False
    item_state[item_addrs[3]]["name"] = "TargetRow"
    realize_hr = com_defs.UIA_E_ELEMENTNOTAVAILABLE
    st5, _hr5, _msg5, _el5, _ver5 = executor.execute_realize_virtualized_item(
        item_objs[3][0],
        {"name": "TargetRow", "automation_id": "target_450", "hwnd": 500, "process_id": 7001, "runtime_id": [42, 450]},
        500,
    )
    assert st5 == UIAOperationStatus.STALE_ELEMENT
    assert len(released_addrs) > 0
