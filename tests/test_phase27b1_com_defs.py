"""
tests/test_phase27b1_com_defs.py
================================
Unit and live-COM probe verification for M1 (`core/uia_com_defs.py`).
"""

from __future__ import annotations

import ctypes
import sys

from core import uia_com_defs as com_defs
from core.uia_contracts import UIAPatternType


class _FakeCOMBridge:
    def __init__(self, patterns=None, qi_fail=None, props=None):
        self.patterns = patterns or {}
        self.qi_fail = set(qi_fail or ())
        self.props = props or {}
        self.acquired = []
        self.released = []

    def get_current_pattern(self, elem_ptr, pattern_id):
        if pattern_id not in self.patterns:
            return com_defs.E_NOTIMPL, None
        hr, token = self.patterns[pattern_id]
        if not com_defs.hr_failed(hr) and token is not None:
            self.acquired.append(token)
        return hr, token

    def query_interface(self, pat_ptr, iid):
        iid_str = str(iid)
        if iid_str in self.qi_fail:
            return com_defs.E_NOINTERFACE, None
        qi_token = f"{pat_ptr}:qi"
        self.acquired.append(qi_token)
        return com_defs.S_OK, qi_token

    def release(self, ptr):
        self.released.append(ptr)

    def get_current_property_value(self, elem_ptr, prop_id):
        if prop_id not in self.props:
            return com_defs.E_NOTIMPL, None
        return com_defs.S_OK, self.props[prop_id]


def test_guid_and_vtable_definitions():
    assert str(com_defs.CLSID_CUIAutomation) == "{FF48DBA4-60EF-4201-AA87-54103EEF594E}"
    assert str(com_defs.IID_IUIAutomation) == "{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}"
    assert str(com_defs.IID_IUIAutomationElement) == "{D22108AA-8AC5-49A5-837B-37BBB3D7591E}"
    assert com_defs.PATTERN_TYPE_TO_ID[UIAPatternType.INVOKE] == 10000
    assert com_defs.PATTERN_TYPE_TO_ID[UIAPatternType.VALUE] == 10002
    assert com_defs.IUIAutomationElementVtbl.SetFocus == 3
    assert com_defs.IUIAutomationElementVtbl.GetRuntimeId == 4
    assert com_defs.IUIAutomationElementVtbl.GetCurrentPattern == 16
    assert com_defs.IUIAutomationValuePatternVtbl.SetValue == 3
    assert com_defs.IUIAutomationValuePatternVtbl.get_CurrentValue == 4
    assert com_defs.IUIAutomationValuePatternVtbl.get_CurrentIsReadOnly == 5


def test_hresult_helpers():
    assert com_defs.is_unsupported_hresult(com_defs.E_NOTIMPL) is True
    assert com_defs.is_unsupported_hresult(-0x7FFFBFFF) is True  # signed E_NOTIMPL
    assert com_defs.is_unsupported_hresult(-0x7FFFBFFE) is True  # signed E_NOINTERFACE
    assert com_defs.is_stale_hresult(com_defs.UIA_E_ELEMENTNOTAVAILABLE) is True
    assert com_defs.is_stale_hresult(-0x7FFBFDFF) is True  # signed UIA_E_ELEMENTNOTAVAILABLE
    assert com_defs.hr_failed(com_defs.S_OK) is False
    assert com_defs.hr_failed(com_defs.E_ACCESSDENIED) is True


def test_capability_probe_handles_unsupported_and_releases_all_pointers():
    bridge = _FakeCOMBridge(
        patterns={
            com_defs.UIA_InvokePatternId: (com_defs.S_OK, "pat_invoke"),
            com_defs.UIA_ValuePatternId: (com_defs.E_NOTIMPL, None),
            com_defs.UIA_TogglePatternId: (com_defs.S_OK, "pat_toggle"),
        },
        qi_fail={com_defs.IID_IUIAutomationTogglePattern_STR},
        props={
            com_defs.UIA_IsKeyboardFocusablePropertyId: True,
            com_defs.UIA_NamePropertyId: "OK",
        },
    )
    probe = com_defs.UIACapabilityProbe(com_bridge=bridge)
    res = probe.probe_patterns(
        element_ptr="elem1",
        pattern_types=[
            UIAPatternType.INVOKE,
            UIAPatternType.VALUE,
            UIAPatternType.TOGGLE,
            UIAPatternType.FOCUS,
        ],
    )
    assert res == {
        UIAPatternType.INVOKE: True,
        UIAPatternType.VALUE: False,
        UIAPatternType.TOGGLE: False,
        UIAPatternType.FOCUS: True,
    }
    assert sorted(bridge.acquired) == sorted(bridge.released)
    assert probe.probe_property("elem1", com_defs.UIA_NamePropertyId) == "OK"
    assert probe.probe_property("elem1", com_defs.UIA_HelpTextPropertyId) is None


def test_live_com_root_element_probe():
    if sys.platform != "win32":
        return

    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx(None, com_defs.COINIT_MULTITHREADED)
    ole32.CoCreateInstance.restype = ctypes.c_long

    p_uia = ctypes.c_void_p()
    p_root = ctypes.c_void_p()
    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(com_defs.CLSID_CUIAutomation),
            None,
            com_defs.CLSCTX_INPROC_SERVER,
            ctypes.byref(com_defs.IID_IUIAutomation),
            ctypes.byref(p_uia),
        )
        assert not com_defs.hr_failed(hr) and p_uia.value

        uia_vtbl = ctypes.cast(p_uia, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_root = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
            uia_vtbl[com_defs.IUIAutomationVtbl.GetRootElement]
        )
        hr_root = get_root(p_uia, ctypes.byref(p_root))
        assert not com_defs.hr_failed(hr_root) and p_root.value

        probe = com_defs.UIACapabilityProbe()
        patterns = probe.probe_patterns(
            p_root, [UIAPatternType.INVOKE, UIAPatternType.VALUE]
        )
        assert set(patterns.keys()) == {UIAPatternType.INVOKE, UIAPatternType.VALUE}
        assert isinstance(patterns[UIAPatternType.INVOKE], bool)
        assert isinstance(patterns[UIAPatternType.VALUE], bool)

        name = probe.probe_property(p_root, com_defs.UIA_NamePropertyId)
        ctype = probe.probe_property(p_root, com_defs.UIA_ControlTypePropertyId)
        assert isinstance(name, str)
        assert isinstance(ctype, int)
    finally:
        com_defs.release_com(p_root)
        com_defs.release_com(p_uia)
