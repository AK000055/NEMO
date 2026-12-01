"""
core/uia_com_defs.py
====================
NEMO Phase 27B.1 (M1) — Centralized Windows UI Automation COM definitions and
lightweight UIACapabilityProbe.

Authoritative GUIDs, pattern IDs, property IDs, control type IDs, HRESULTs,
and COM vtable slot indices verified against Windows UIAutomationCore.dll and
Phase 27A (`core/uia_adapter.py`).

Prohibition:
  - Do NOT import `uiautomation`, `pywinauto`, or `comtypes`.
  - Uses `ctypes` and standard library only.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import POINTER, Structure, byref, c_double, c_int, c_long, c_ubyte, c_ulong, c_void_p, wintypes
from enum import IntEnum
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from core.uia_adapter import UIA_CONTROL_TYPE_NAMES, UIA_PATTERN_NAMES
from core.uia_contracts import UIAPatternType


# ---------------------------------------------------------------------------
# GUID structure and construction
# ---------------------------------------------------------------------------

class GUID(Structure):
    """Win32 GUID structure compatible with CoCreateInstance / QueryInterface."""

    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", c_ubyte * 8),
    ]

    def __str__(self) -> str:
        d4 = "".join(f"{b:02X}" for b in self.Data4)
        return f"{{{self.Data1:08X}-{self.Data2:04X}-{self.Data3:04X}-{d4[:4]}-{d4[4:]}}}"


def guid_from_string(guid_str: str) -> GUID:
    """Parse '{XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX}' into a ctypes GUID."""
    clean = guid_str.strip().strip("{}").replace("-", "")
    if len(clean) != 32:
        raise ValueError(f"Invalid GUID string: {guid_str!r}")
    data1 = int(clean[0:8], 16)
    data2 = int(clean[8:12], 16)
    data3 = int(clean[12:16], 16)
    data4_bytes = bytes.fromhex(clean[16:32])
    return GUID(data1, data2, data3, (c_ubyte * 8)(*data4_bytes))


# ---------------------------------------------------------------------------
# Authoritative CLSIDs and IIDs (verified against UIAutomationCore.dll TypeLib)
# ---------------------------------------------------------------------------

CLSID_CUIAutomation_STR = "{FF48DBA4-60EF-4201-AA87-54103EEF594E}"
IID_IUnknown_STR = "{00000000-0000-0000-C000-000000000046}"
IID_IUIAutomation_STR = "{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}"
IID_IUIAutomationElement_STR = "{D22108AA-8AC5-49A5-837B-37BBB3D7591E}"
IID_IUIAutomationElementArray_STR = "{14314595-B4BC-4055-95F2-58F2E42C9855}"
IID_IUIAutomationTreeWalker_STR = "{4042C624-389C-4AFC-A630-9DF854A541FC}"

IID_IUIAutomationInvokePattern_STR = "{FB377FBE-8EA6-46D5-9C73-6499642D3059}"
IID_IUIAutomationSelectionPattern_STR = "{5ED5202E-B2AC-47A6-B638-4B0BF140D78E}"
IID_IUIAutomationValuePattern_STR = "{A94CD8B1-0844-4CD6-9D2D-640537AB39E9}"
IID_IUIAutomationScrollPattern_STR = "{88F4D42A-E881-459D-A77C-73BBBB7E02DC}"
IID_IUIAutomationExpandCollapsePattern_STR = "{619BE086-1F4E-4EE4-BAFA-210128738730}"
IID_IUIAutomationGridPattern_STR = "{414C3CDC-856B-4F5B-8538-3131C6302550}"
IID_IUIAutomationGridItemPattern_STR = "{78F8EF57-66C3-4E09-BD7C-E79B2004894D}"
IID_IUIAutomationSelectionItemPattern_STR = "{A8EFA66A-0FDA-421A-9194-38021F3578EA}"
IID_IUIAutomationTablePattern_STR = "{620E691C-EA96-4710-A850-754B24CE2417}"
IID_IUIAutomationTableItemPattern_STR = "{0B964EB3-EF2E-4464-9C79-61D61737A27E}"
IID_IUIAutomationTogglePattern_STR = "{94CF8058-9B8D-4AB9-8BFD-4CD0A33C8C70}"
IID_IUIAutomationScrollItemPattern_STR = "{B488300F-D015-4F19-9C29-BB595E3645EF}"
IID_IUIAutomationItemContainerPattern_STR = "{C690FDB2-27A8-423C-812D-429773C9084E}"
IID_IUIAutomationVirtualizedItemPattern_STR = "{6BA3D7A6-04CF-4F11-8793-A8D1CDE9969F}"

CLSID_CUIAutomation = guid_from_string(CLSID_CUIAutomation_STR)
IID_IUnknown = guid_from_string(IID_IUnknown_STR)
IID_IUIAutomation = guid_from_string(IID_IUIAutomation_STR)
IID_IUIAutomationElement = guid_from_string(IID_IUIAutomationElement_STR)
IID_IUIAutomationElementArray = guid_from_string(IID_IUIAutomationElementArray_STR)
IID_IUIAutomationTreeWalker = guid_from_string(IID_IUIAutomationTreeWalker_STR)
IID_IUIAutomationInvokePattern = guid_from_string(IID_IUIAutomationInvokePattern_STR)
IID_IUIAutomationSelectionPattern = guid_from_string(IID_IUIAutomationSelectionPattern_STR)
IID_IUIAutomationValuePattern = guid_from_string(IID_IUIAutomationValuePattern_STR)
IID_IUIAutomationScrollPattern = guid_from_string(IID_IUIAutomationScrollPattern_STR)
IID_IUIAutomationExpandCollapsePattern = guid_from_string(IID_IUIAutomationExpandCollapsePattern_STR)
IID_IUIAutomationGridPattern = guid_from_string(IID_IUIAutomationGridPattern_STR)
IID_IUIAutomationGridItemPattern = guid_from_string(IID_IUIAutomationGridItemPattern_STR)
IID_IUIAutomationSelectionItemPattern = guid_from_string(IID_IUIAutomationSelectionItemPattern_STR)
IID_IUIAutomationTablePattern = guid_from_string(IID_IUIAutomationTablePattern_STR)
IID_IUIAutomationTableItemPattern = guid_from_string(IID_IUIAutomationTableItemPattern_STR)
IID_IUIAutomationTogglePattern = guid_from_string(IID_IUIAutomationTogglePattern_STR)
IID_IUIAutomationScrollItemPattern = guid_from_string(IID_IUIAutomationScrollItemPattern_STR)
IID_IUIAutomationItemContainerPattern = guid_from_string(IID_IUIAutomationItemContainerPattern_STR)
IID_IUIAutomationVirtualizedItemPattern = guid_from_string(IID_IUIAutomationVirtualizedItemPattern_STR)


# ---------------------------------------------------------------------------
# Pattern IDs & Mapping
# ---------------------------------------------------------------------------

UIA_InvokePatternId = 10000
UIA_SelectionPatternId = 10001
UIA_ValuePatternId = 10002
UIA_RangeValuePatternId = 10003
UIA_ScrollPatternId = 10004
UIA_ExpandCollapsePatternId = 10005
UIA_GridPatternId = 10006
UIA_GridItemPatternId = 10007
UIA_MultipleViewPatternId = 10008
UIA_WindowPatternId = 10009
UIA_SelectionItemPatternId = 10010
UIA_DockPatternId = 10011
UIA_TablePatternId = 10012
UIA_TableItemPatternId = 10013
UIA_TextPatternId = 10014
UIA_TogglePatternId = 10015
UIA_TransformPatternId = 10016
UIA_ScrollItemPatternId = 10017
UIA_LegacyIAccessiblePatternId = 10018
UIA_ItemContainerPatternId = 10019
UIA_VirtualizedItemPatternId = 10020
UIA_SynchronizedInputPatternId = 10021

PATTERN_TYPE_TO_ID: Dict[UIAPatternType, int] = {
    UIAPatternType.INVOKE: UIA_InvokePatternId,
    UIAPatternType.SELECTION: UIA_SelectionPatternId,
    UIAPatternType.VALUE: UIA_ValuePatternId,
    UIAPatternType.SCROLL: UIA_ScrollPatternId,
    UIAPatternType.EXPAND_COLLAPSE: UIA_ExpandCollapsePatternId,
    UIAPatternType.GRID: UIA_GridPatternId,
    UIAPatternType.GRID_ITEM: UIA_GridItemPatternId,
    UIAPatternType.SELECTION_ITEM: UIA_SelectionItemPatternId,
    UIAPatternType.TABLE: UIA_TablePatternId,
    UIAPatternType.TABLE_ITEM: UIA_TableItemPatternId,
    UIAPatternType.TOGGLE: UIA_TogglePatternId,
    UIAPatternType.SCROLL_ITEM: UIA_ScrollItemPatternId,
    UIAPatternType.ITEM_CONTAINER: UIA_ItemContainerPatternId,
    UIAPatternType.VIRTUALIZED_ITEM: UIA_VirtualizedItemPatternId,
}

PATTERN_ID_TO_TYPE: Dict[int, UIAPatternType] = {
    pid: ptype for ptype, pid in PATTERN_TYPE_TO_ID.items()
}

PATTERN_TYPE_TO_IID: Dict[UIAPatternType, GUID] = {
    UIAPatternType.INVOKE: IID_IUIAutomationInvokePattern,
    UIAPatternType.SELECTION: IID_IUIAutomationSelectionPattern,
    UIAPatternType.VALUE: IID_IUIAutomationValuePattern,
    UIAPatternType.SCROLL: IID_IUIAutomationScrollPattern,
    UIAPatternType.EXPAND_COLLAPSE: IID_IUIAutomationExpandCollapsePattern,
    UIAPatternType.GRID: IID_IUIAutomationGridPattern,
    UIAPatternType.GRID_ITEM: IID_IUIAutomationGridItemPattern,
    UIAPatternType.SELECTION_ITEM: IID_IUIAutomationSelectionItemPattern,
    UIAPatternType.TABLE: IID_IUIAutomationTablePattern,
    UIAPatternType.TABLE_ITEM: IID_IUIAutomationTableItemPattern,
    UIAPatternType.TOGGLE: IID_IUIAutomationTogglePattern,
    UIAPatternType.SCROLL_ITEM: IID_IUIAutomationScrollItemPattern,
    UIAPatternType.ITEM_CONTAINER: IID_IUIAutomationItemContainerPattern,
    UIAPatternType.VIRTUALIZED_ITEM: IID_IUIAutomationVirtualizedItemPattern,
}

# Canonical Phase 27A pattern string names for probe results
PATTERN_ID_TO_NAME: Dict[int, str] = dict(UIA_PATTERN_NAMES)
CONTROL_TYPE_ID_TO_NAME: Dict[int, str] = dict(UIA_CONTROL_TYPE_NAMES)
CONTROL_TYPE_NAME_TO_ID: Dict[str, int] = {
    name.lower(): cid for cid, name in UIA_CONTROL_TYPE_NAMES.items()
}


# ---------------------------------------------------------------------------
# UIA Property IDs (UIAutomationClient.h)
# ---------------------------------------------------------------------------

UIA_RuntimeIdPropertyId = 30000
UIA_BoundingRectanglePropertyId = 30001
UIA_ProcessIdPropertyId = 30002
UIA_ControlTypePropertyId = 30003
UIA_LocalizedControlTypePropertyId = 30004
UIA_NamePropertyId = 30005
UIA_AcceleratorKeyPropertyId = 30006
UIA_AccessKeyPropertyId = 30007
UIA_HasKeyboardFocusPropertyId = 30008
UIA_IsKeyboardFocusablePropertyId = 30009
UIA_IsEnabledPropertyId = 30010
UIA_AutomationIdPropertyId = 30011
UIA_ClassNamePropertyId = 30012
UIA_HelpTextPropertyId = 30013
UIA_IsControlElementPropertyId = 30016
UIA_IsContentElementPropertyId = 30017
UIA_IsPasswordPropertyId = 30019
UIA_NativeWindowHandlePropertyId = 30020
UIA_IsOffscreenPropertyId = 30022
UIA_ValueValuePropertyId = 30045
UIA_ValueIsReadOnlyPropertyId = 30046
UIA_ExpandCollapseExpandCollapseStatePropertyId = 30070
UIA_ToggleToggleStatePropertyId = 30086
# Verified directly against UIAutomationCore.dll TypeLib (UIA_PropertyIds enum)
UIA_ScrollHorizontalScrollPercentPropertyId = 30053
UIA_ScrollHorizontalViewSizePropertyId = 30054
UIA_ScrollVerticalScrollPercentPropertyId = 30055
UIA_ScrollVerticalViewSizePropertyId = 30056
UIA_ScrollHorizontallyScrollablePropertyId = 30057
UIA_ScrollVerticallyScrollablePropertyId = 30058
UIA_IsExpandCollapsePatternAvailablePropertyId = 30028
UIA_IsSelectionItemPatternAvailablePropertyId = 30036
UIA_IsSelectionPatternAvailablePropertyId = 30037
UIA_SelectionSelectionPropertyId = 30059
UIA_SelectionCanSelectMultiplePropertyId = 30060
UIA_SelectionIsSelectionRequiredPropertyId = 30061
UIA_SelectionItemIsSelectedPropertyId = 30079
UIA_SelectionItemSelectionContainerPropertyId = 30080
UIA_IsItemContainerPatternAvailablePropertyId = 30108
UIA_IsVirtualizedItemPatternAvailablePropertyId = 30109

# ScrollPattern sentinel when an axis is not scrolled (UIAutomationClient.h)
UIA_ScrollPatternNoScroll = -1.0


# ---------------------------------------------------------------------------
# UIA Pattern Enums (verified against UIAutomationClient TypeLib v1.0)
# ---------------------------------------------------------------------------

class ScrollAmount(IntEnum):
    """
    Windows UIA ScrollAmount enum.
    Source: UIAutomationCore.dll / UIAutomationClient TypeLib v1.0
    ({944DE083-8FB8-45CF-BCB7-C477ACB2F897}).
    Note: NoScroll (-1) is the sentinel used by SetScrollPercent / NEMO args.
    """

    NoScroll = -1
    NO_SCROLL = -1
    LargeDecrement = 0
    LARGE_DECREMENT = 0
    SmallDecrement = 1
    SMALL_DECREMENT = 1
    NoAmount = 2
    NoChange = 2
    NO_AMOUNT = 2
    NO_CHANGE = 2
    LargeIncrement = 3
    LARGE_INCREMENT = 3
    SmallIncrement = 4
    SMALL_INCREMENT = 4


class ExpandCollapseState(IntEnum):
    """
    Windows UIA ExpandCollapseState enum.
    Source: UIAutomationCore.dll / UIAutomationClient TypeLib v1.0.
    """

    Collapsed = 0
    COLLAPSED = 0
    Expanded = 1
    EXPANDED = 1
    PartiallyExpanded = 2
    PARTIALLY_EXPANDED = 2
    LeafNode = 3
    LEAF_NODE = 3


class ToggleState(IntEnum):
    """
    Windows UIA ToggleState enum.
    Source: UIAutomationCore.dll / UIAutomationClient TypeLib v1.0.
    """

    Off = 0
    OFF = 0
    On = 1
    ON = 1
    Indeterminate = 2
    INDETERMINATE = 2


# ---------------------------------------------------------------------------
# HRESULT Constants & Helpers
# ---------------------------------------------------------------------------

S_OK = 0x00000000
S_FALSE = 0x00000001
E_NOTIMPL = 0x80004001
E_NOINTERFACE = 0x80004002
E_POINTER = 0x80004003
E_ABORT = 0x80004004
E_FAIL = 0x80004005
E_ACCESSDENIED = 0x80070005
E_INVALIDARG = 0x80070057
RPC_E_CHANGED_MODE = 0x80010106
RPC_E_DISCONNECTED = 0x80010108
RPC_S_SERVER_UNAVAILABLE = 0x800706BA

# UIA-specific HRESULTs (UIAutomationCore.h)
UIA_E_ELEMENTNOTENABLED = 0x80040200
UIA_E_ELEMENTNOTAVAILABLE = 0x80040201
UIA_E_NOCLICKABLEPOINT = 0x80040202
UIA_E_PROXYASSEMBLYNOTLOADED = 0x80040203
UIA_E_TIMEOUT = 0x80040204
UIA_E_INVALIDOPERATION = 0x80131509

COINIT_MULTITHREADED = 0x0
COINIT_APARTMENTTHREADED = 0x2
CLSCTX_INPROC_SERVER = 0x1


def hr_to_uint32(hr: int) -> int:
    """Convert signed ctypes c_long HRESULT into unsigned 32-bit int."""
    return int(hr) & 0xFFFFFFFF


def hr_failed(hr: int) -> bool:
    """Return True if HRESULT indicates failure (sign bit set)."""
    return (int(hr) & 0x80000000) != 0


def is_unsupported_hresult(hr: int) -> bool:
    """Return True when HRESULT represents unsupported pattern / interface."""
    return hr_to_uint32(hr) in (E_NOTIMPL, E_NOINTERFACE)


def is_stale_hresult(hr: int) -> bool:
    """Return True when HRESULT indicates a stale or disconnected COM target."""
    return hr_to_uint32(hr) in (
        UIA_E_ELEMENTNOTAVAILABLE,
        RPC_E_DISCONNECTED,
        RPC_S_SERVER_UNAVAILABLE,
    )


# ---------------------------------------------------------------------------
# COM VTable Indices (verified against UIAutomationClient.h & Phase 27A)
# ---------------------------------------------------------------------------

class IUnknownVtbl:
    QueryInterface = 0
    AddRef = 1
    Release = 2


class IUIAutomationVtbl:
    CompareElements = 3
    CompareRuntimeIds = 4
    GetRootElement = 5
    ElementFromHandle = 6
    ElementFromPoint = 7
    GetFocusedElement = 8
    GetRootElementBuildCache = 9
    ElementFromHandleBuildCache = 10
    ElementFromPointBuildCache = 11
    GetFocusedElementBuildCache = 12
    CreateTreeWalker = 13
    get_ControlViewWalker = 14
    get_ContentViewWalker = 15
    get_RawViewWalker = 16


class IUIAutomationTreeWalkerVtbl:
    GetParentElement = 3
    GetFirstChildElement = 4
    GetLastChildElement = 5
    GetNextSiblingElement = 6
    GetPreviousSiblingElement = 7
    NormalizeElement = 8


class IUIAutomationElementVtbl:
    SetFocus = 3
    GetRuntimeId = 4
    FindFirst = 5
    FindAll = 6
    FindFirstBuildCache = 7
    FindAllBuildCache = 8
    BuildUpdatedCache = 9
    GetCurrentPropertyValue = 10
    GetCurrentPropertyValueEx = 11
    GetCachedPropertyValue = 12
    GetCachedPropertyValueEx = 13
    GetCurrentPatternAs = 14
    GetCachedPatternAs = 15
    GetCurrentPattern = 16
    GetCachedPattern = 17
    GetCachedParent = 18
    GetCachedChildren = 19
    get_CurrentProcessId = 20
    get_CurrentControlType = 21
    get_CurrentLocalizedControlType = 22
    get_CurrentName = 23
    get_CurrentAcceleratorKey = 24
    get_CurrentAccessKey = 25
    get_CurrentHasKeyboardFocus = 26
    get_CurrentIsKeyboardFocusable = 27
    get_CurrentIsEnabled = 28
    get_CurrentAutomationId = 29
    get_CurrentClassName = 30
    get_CurrentHelpText = 31
    get_CurrentCulture = 32
    get_CurrentIsControlElement = 33
    get_CurrentIsContentElement = 34
    get_CurrentIsPassword = 35
    get_CurrentNativeWindowHandle = 36
    get_CurrentItemType = 37
    get_CurrentIsOffscreen = 38
    get_CurrentOrientation = 39
    get_CurrentFrameworkId = 40
    get_CurrentIsRequiredForForm = 41
    get_CurrentItemStatus = 42
    get_CurrentBoundingRectangle = 43


class IUIAutomationInvokePatternVtbl:
    Invoke = 3


class IUIAutomationValuePatternVtbl:
    SetValue = 3
    get_CurrentValue = 4
    get_CurrentIsReadOnly = 5
    get_CachedValue = 6
    get_CachedIsReadOnly = 7


class IUIAutomationScrollPatternVtbl:
    """
    COM vtable slot indices for IUIAutomationScrollPattern.
    Source: Windows SDK UIAutomationClient.h / UIAutomationCore.dll TypeLib v1.0
    (IID {88F4D42A-E881-459D-A77C-73BBBB7E02DC}, inherits IUnknown 0..2).
    """

    Scroll = 3
    SetScrollPercent = 4
    get_CurrentHorizontalScrollPercent = 5
    get_CurrentVerticalScrollPercent = 6
    get_CurrentHorizontalViewSize = 7
    get_CurrentVerticalViewSize = 8
    get_CurrentHorizontallyScrollable = 9
    get_CurrentVerticallyScrollable = 10
    get_CachedHorizontalScrollPercent = 11
    get_CachedVerticalScrollPercent = 12
    get_CachedHorizontalViewSize = 13
    get_CachedVerticalViewSize = 14
    get_CachedHorizontallyScrollable = 15
    get_CachedVerticallyScrollable = 16
    # SDK convenience aliases matching spec names
    get_HorizontalScrollPercent = 5
    get_VerticalScrollPercent = 6
    get_HorizontalViewSize = 7
    get_VerticalViewSize = 8
    get_HorizontallyScrollable = 9
    get_VerticallyScrollable = 10


class IUIAutomationScrollItemPatternVtbl:
    """
    COM vtable slot indices for IUIAutomationScrollItemPattern.
    Source: Windows SDK UIAutomationClient.h / UIAutomationCore.dll TypeLib v1.0
    (IID {B488300F-D015-4F19-9C29-BB595E3645EF}, inherits IUnknown 0..2).
    """

    ScrollIntoView = 3


class IUIAutomationExpandCollapsePatternVtbl:
    """
    COM vtable slot indices for IUIAutomationExpandCollapsePattern.
    Source: Windows SDK UIAutomationClient.h / UIAutomationCore.dll TypeLib v1.0
    (IID {619BE086-1F4E-4EE4-BAFA-210128738730}, inherits IUnknown 0..2).
    """

    Expand = 3
    Collapse = 4
    get_CurrentExpandCollapseState = 5
    get_CachedExpandCollapseState = 6


class IUIAutomationTogglePatternVtbl:
    """
    COM vtable slot indices for IUIAutomationTogglePattern.
    Source: Windows SDK UIAutomationClient.h / UIAutomationCore.dll TypeLib v1.0
    (IID {94CF8058-9B8D-4AB9-8BFD-4CD0A33C8C70}, inherits IUnknown 0..2).
    """

    Toggle = 3
    get_CurrentToggleState = 4
    get_CachedToggleState = 5


class IUIAutomationElementArrayVtbl:
    """
    COM vtable slot indices for IUIAutomationElementArray.
    Source: Windows SDK UIAutomationClient.h / UIAutomationCore.dll TypeLib v1.0
    (IID {14314595-B4BC-4055-95F2-58F2E42C9855}, inherits IUnknown 0..2).
    """

    get_Length = 3
    GetElement = 4


class IUIAutomationItemContainerPatternVtbl:
    """
    COM vtable slot indices for IUIAutomationItemContainerPattern.
    Source: Windows SDK UIAutomationClient.h / UIAutomationCore.dll TypeLib v1.0
    (IID {C690FDB2-27A8-423C-812D-429773C9084E}, inherits IUnknown 0..2).
    """

    FindItemByProperty = 3


class IUIAutomationVirtualizedItemPatternVtbl:
    """
    COM vtable slot indices for IUIAutomationVirtualizedItemPattern.
    Source: Windows SDK UIAutomationClient.h / UIAutomationCore.dll TypeLib v1.0
    (IID {6BA3D7A6-04CF-4F11-8793-A8D1CDE9969F}, inherits IUnknown 0..2).
    """

    Realize = 3


class IUIAutomationSelectionPatternVtbl:
    """
    COM vtable slot indices for IUIAutomationSelectionPattern.
    Source: Windows SDK UIAutomationClient.h / UIAutomationCore.dll TypeLib v1.0
    (IID {5ED5202E-B2AC-47A6-B638-4B0BF140D78E}, inherits IUnknown 0..2).
    """

    GetCurrentSelection = 3
    get_CurrentCanSelectMultiple = 4
    get_CurrentIsSelectionRequired = 5
    GetCachedSelection = 6
    get_CachedCanSelectMultiple = 7
    get_CachedIsSelectionRequired = 8


class IUIAutomationSelectionItemPatternVtbl:
    """
    COM vtable slot indices for IUIAutomationSelectionItemPattern.
    Source: Windows SDK UIAutomationClient.h / UIAutomationCore.dll TypeLib v1.0
    (IID {A8EFA66A-0FDA-421A-9194-38021F3578EA}, inherits IUnknown 0..2).
    """

    Select = 3
    AddToSelection = 4
    RemoveFromSelection = 5
    get_CurrentIsSelected = 6
    get_CurrentSelectionContainer = 7
    get_CachedIsSelected = 8
    get_CachedSelectionContainer = 9


# ---------------------------------------------------------------------------
# VARIANT & SAFEARRAY ctypes helpers (Windows 64-bit / 32-bit safe)
# ---------------------------------------------------------------------------

VT_EMPTY = 0
VT_NULL = 1
VT_I2 = 2
VT_I4 = 3
VT_R4 = 4
VT_R8 = 5
VT_BSTR = 8
VT_DISPATCH = 9
VT_BOOL = 11
VT_VARIANT = 12
VT_UNKNOWN = 13
VT_I1 = 16
VT_UI1 = 17
VT_UI2 = 18
VT_UI4 = 19
VT_I8 = 20
VT_UI8 = 21
VT_INT = 22
VT_UINT = 23
VT_ARRAY = 0x2000


class _VariantPayload(ctypes.Union):
    _fields_ = [
        ("llVal", ctypes.c_longlong),
        ("lVal", ctypes.c_long),
        ("iVal", ctypes.c_short),
        ("bVal", ctypes.c_ubyte),
        ("boolVal", ctypes.c_short),
        ("fltVal", ctypes.c_float),
        ("dblVal", ctypes.c_double),
        ("bstrVal", c_void_p),
        ("punkVal", c_void_p),
        ("parray", c_void_p),
        ("_pad", ctypes.c_ubyte * 16),
    ]


class VARIANT(Structure):
    """COM VARIANT layout compatible with oleaut32 VariantInit / VariantClear."""

    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("wReserved1", ctypes.c_ushort),
        ("wReserved2", ctypes.c_ushort),
        ("wReserved3", ctypes.c_ushort),
        ("payload", _VariantPayload),
    ]


def release_com(p_obj: Any) -> None:
    """Safely call IUnknown::Release (vtable slot 2) on a ctypes COM pointer."""
    if p_obj is None:
        return
    addr = getattr(p_obj, "value", None)
    if not addr:
        return
    try:
        vtbl = ctypes.cast(p_obj, POINTER(POINTER(c_void_p))).contents
        release_fn = ctypes.WINFUNCTYPE(c_ulong, c_void_p)(vtbl[IUnknownVtbl.Release])
        release_fn(p_obj)
    except Exception:
        pass


def make_empty_variant() -> VARIANT:
    """Allocate a VT_EMPTY COM VARIANT."""
    var = VARIANT()
    if sys.platform == "win32":
        oleaut32 = ctypes.windll.oleaut32
        oleaut32.VariantInit.argtypes = [POINTER(VARIANT)]
        oleaut32.VariantInit(byref(var))
    var.vt = VT_EMPTY
    return var


def make_bstr_variant(value: str) -> VARIANT:
    """Allocate a VT_BSTR COM VARIANT; caller MUST call `clear_variant(var)`."""
    var = make_empty_variant()
    if sys.platform == "win32":
        oleaut32 = ctypes.windll.oleaut32
        oleaut32.SysAllocString.argtypes = [ctypes.c_wchar_p]
        oleaut32.SysAllocString.restype = c_void_p
        bstr_ptr = oleaut32.SysAllocString(str(value))
        var.vt = VT_BSTR
        var.payload.bstrVal = bstr_ptr
    else:
        var.vt = VT_BSTR
    return var


def make_int32_variant(value: int) -> VARIANT:
    """Allocate a VT_I4 COM VARIANT."""
    var = make_empty_variant()
    var.vt = VT_I4
    var.payload.lVal = int(value)
    return var


def clear_variant(var: Optional[VARIANT]) -> None:
    """Safely release any COM resources owned by a VARIANT."""
    if var is None:
        return
    if sys.platform == "win32":
        try:
            oleaut32 = ctypes.windll.oleaut32
            oleaut32.VariantClear.argtypes = [POINTER(VARIANT)]
            oleaut32.VariantClear.restype = c_long
            oleaut32.VariantClear(byref(var))
        except Exception:
            pass


def read_bstr_call(com_getter: Any, p_obj: Any) -> str:
    """Invoke a COM getter taking (this, BSTR*) -> HRESULT and free returned BSTR."""
    oleaut32 = ctypes.windll.oleaut32
    oleaut32.SysFreeString.argtypes = [c_void_p]
    bstr_ptr = c_void_p()
    try:
        hr = com_getter(p_obj, byref(bstr_ptr))
        if not hr_failed(hr) and bstr_ptr.value:
            return ctypes.wstring_at(bstr_ptr.value)
        return ""
    finally:
        if bstr_ptr.value:
            oleaut32.SysFreeString(bstr_ptr)


def read_safearray_int32(psa: c_void_p, destroy: bool = True) -> List[int]:
    """Read a 1-D COM SAFEARRAY of VT_I4 / VT_INT values into a Python list[int]."""
    if not psa or not getattr(psa, "value", None):
        return []
    oleaut32 = ctypes.windll.oleaut32
    oleaut32.SafeArrayGetLBound.argtypes = [c_void_p, ctypes.c_uint, POINTER(c_long)]
    oleaut32.SafeArrayGetLBound.restype = c_long
    oleaut32.SafeArrayGetUBound.argtypes = [c_void_p, ctypes.c_uint, POINTER(c_long)]
    oleaut32.SafeArrayGetUBound.restype = c_long
    oleaut32.SafeArrayGetElement.argtypes = [c_void_p, POINTER(c_long), c_void_p]
    oleaut32.SafeArrayGetElement.restype = c_long
    oleaut32.SafeArrayDestroy.argtypes = [c_void_p]
    oleaut32.SafeArrayDestroy.restype = c_long

    out: List[int] = []
    try:
        lb = c_long(0)
        ub = c_long(-1)
        if hr_failed(oleaut32.SafeArrayGetLBound(psa, 1, byref(lb))):
            return []
        if hr_failed(oleaut32.SafeArrayGetUBound(psa, 1, byref(ub))):
            return []
        for idx in range(lb.value, ub.value + 1):
            c_idx = c_long(idx)
            val = c_int(0)
            hr = oleaut32.SafeArrayGetElement(psa, byref(c_idx), byref(val))
            if not hr_failed(hr):
                out.append(int(val.value))
        return out
    finally:
        if destroy and getattr(psa, "value", None):
            try:
                oleaut32.SafeArrayDestroy(psa)
            except Exception:
                pass


def read_safearray_double(psa: c_void_p, destroy: bool = True) -> List[float]:
    """Read a 1-D COM SAFEARRAY of VT_R8 values (e.g. BoundingRectangle) into list[float]."""
    if not psa or not getattr(psa, "value", None):
        return []
    oleaut32 = ctypes.windll.oleaut32
    oleaut32.SafeArrayGetLBound.argtypes = [c_void_p, ctypes.c_uint, POINTER(c_long)]
    oleaut32.SafeArrayGetLBound.restype = c_long
    oleaut32.SafeArrayGetUBound.argtypes = [c_void_p, ctypes.c_uint, POINTER(c_long)]
    oleaut32.SafeArrayGetUBound.restype = c_long
    oleaut32.SafeArrayGetElement.argtypes = [c_void_p, POINTER(c_long), c_void_p]
    oleaut32.SafeArrayGetElement.restype = c_long
    oleaut32.SafeArrayDestroy.argtypes = [c_void_p]
    oleaut32.SafeArrayDestroy.restype = c_long

    out: List[float] = []
    try:
        lb = c_long(0)
        ub = c_long(-1)
        if hr_failed(oleaut32.SafeArrayGetLBound(psa, 1, byref(lb))):
            return []
        if hr_failed(oleaut32.SafeArrayGetUBound(psa, 1, byref(ub))):
            return []
        for idx in range(lb.value, ub.value + 1):
            c_idx = c_long(idx)
            val = c_double(0.0)
            hr = oleaut32.SafeArrayGetElement(psa, byref(c_idx), byref(val))
            if not hr_failed(hr):
                out.append(float(val.value))
        return out
    finally:
        if destroy and getattr(psa, "value", None):
            try:
                oleaut32.SafeArrayDestroy(psa)
            except Exception:
                pass


def variant_to_python(var: VARIANT) -> Any:
    """Decode common UIA VARIANT types into JSON-safe Python primitives."""
    vt = int(var.vt)
    if vt in (VT_EMPTY, VT_NULL):
        return None
    if vt == VT_BOOL:
        # VARIANT_TRUE is -1 (0xFFFF), VARIANT_FALSE is 0
        return bool(var.payload.boolVal != 0)
    if vt in (VT_I2,):
        return int(var.payload.iVal)
    if vt in (VT_I4, VT_INT):
        return int(var.payload.lVal)
    if vt in (VT_I8,):
        return int(var.payload.llVal)
    if vt == VT_R4:
        return float(var.payload.fltVal)
    if vt == VT_R8:
        return float(var.payload.dblVal)
    if vt == VT_BSTR:
        ptr = var.payload.bstrVal
        return ctypes.wstring_at(ptr) if ptr else ""
    if vt == (VT_ARRAY | VT_I4) or vt == (VT_ARRAY | VT_INT):
        if var.payload.parray:
            return read_safearray_int32(c_void_p(var.payload.parray), destroy=False)
        return []
    if vt == (VT_ARRAY | VT_R8):
        if var.payload.parray:
            return read_safearray_double(c_void_p(var.payload.parray), destroy=False)
        return []
    return None


# ---------------------------------------------------------------------------
# Lightweight UIACapabilityProbe (Stage 3 of UIAInteractionEngine)
# ---------------------------------------------------------------------------

class UIACapabilityProbe:
    """
    Stateless COM pattern & property prober for an already-resolved element pointer.

    Uses `IUIAutomationElement::GetCurrentPattern` and optional `QueryInterface`
    check without raising on `E_NOTIMPL` / `E_NOINTERFACE`. Always calls
    `Release()` on every acquired pattern COM interface inside `finally`.
    """

    def __init__(self, com_bridge: Optional[Any] = None) -> None:
        """
        Args:
            com_bridge: Optional testing/mock bridge implementing
                `get_current_pattern(element_ptr, pattern_id) -> (hr, pattern_ptr)`,
                `query_interface(pattern_ptr, iid) -> (hr, qi_ptr)`,
                `release(ptr)`, and `get_current_property_value(element_ptr, prop_id) -> (hr, value)`.
                If None, real ctypes COM vtable calls are used on Windows.
        """
        self._bridge = com_bridge

    def probe_patterns(
        self,
        element_ptr: Any,
        pattern_types: Optional[Iterable[UIAPatternType]] = None,
        verify_qi: bool = True,
    ) -> Dict[UIAPatternType, bool]:
        """
        Probe which requested UIA patterns are supported by `element_ptr`.

        Never raises on `E_NOTIMPL`, `E_NOINTERFACE`, or generic unsupported HRs;
        releases all acquired pattern COM pointers in `finally` blocks.
        """
        targets = list(
            pattern_types
            if pattern_types is not None
            else (UIAPatternType.INVOKE, UIAPatternType.VALUE)
        )
        results: Dict[UIAPatternType, bool] = {}

        for ptype in targets:
            if ptype == UIAPatternType.FOCUS:
                # Focus is an element method (IUIAutomationElement::SetFocus),
                # not a separate pattern interface; check IsKeyboardFocusable when possible.
                focusable = self.probe_property(element_ptr, UIA_IsKeyboardFocusablePropertyId)
                results[ptype] = True if focusable is None else bool(focusable)
                continue

            pat_id = PATTERN_TYPE_TO_ID.get(ptype)
            if pat_id is None:
                results[ptype] = False
                continue

            results[ptype] = self._probe_single_pattern(
                element_ptr,
                pat_id,
                PATTERN_TYPE_TO_IID.get(ptype) if verify_qi else None,
            )
        return results

    def _probe_single_pattern(
        self,
        element_ptr: Any,
        pattern_id: int,
        iid: Optional[GUID],
    ) -> bool:
        if self._bridge is not None:
            return self._probe_single_pattern_bridge(element_ptr, pattern_id, iid)

        if element_ptr is None or not getattr(element_ptr, "value", None):
            return False

        p_pat = c_void_p()
        p_qi = c_void_p()
        try:
            elem_vtbl = ctypes.cast(element_ptr, POINTER(POINTER(c_void_p))).contents
            get_current_pattern = ctypes.WINFUNCTYPE(
                c_long, c_void_p, c_int, POINTER(c_void_p)
            )(elem_vtbl[IUIAutomationElementVtbl.GetCurrentPattern])
            hr = get_current_pattern(element_ptr, int(pattern_id), byref(p_pat))
            if hr_failed(hr) or not p_pat.value:
                return False

            if iid is not None:
                pat_vtbl = ctypes.cast(p_pat, POINTER(POINTER(c_void_p))).contents
                query_interface = ctypes.WINFUNCTYPE(
                    c_long, c_void_p, POINTER(GUID), POINTER(c_void_p)
                )(pat_vtbl[IUnknownVtbl.QueryInterface])
                qi_hr = query_interface(p_pat, byref(iid), byref(p_qi))
                if hr_failed(qi_hr) or not p_qi.value:
                    return False
            return True
        except Exception:
            return False
        finally:
            if p_qi.value:
                release_com(p_qi)
            if p_pat.value:
                release_com(p_pat)

    def _probe_single_pattern_bridge(
        self,
        element_ptr: Any,
        pattern_id: int,
        iid: Optional[GUID],
    ) -> bool:
        p_pat = None
        p_qi = None
        try:
            hr, p_pat = self._bridge.get_current_pattern(element_ptr, pattern_id)
            if hr_failed(hr) or not p_pat:
                return False
            if iid is not None and hasattr(self._bridge, "query_interface"):
                qi_hr, p_qi = self._bridge.query_interface(p_pat, iid)
                if hr_failed(qi_hr) or not p_qi:
                    return False
            return True
        except Exception:
            return False
        finally:
            if p_qi is not None:
                self._bridge.release(p_qi)
            if p_pat is not None:
                self._bridge.release(p_pat)

    def probe_property(self, element_ptr: Any, property_id: int) -> Optional[Any]:
        """
        Read a single current UIA property via `GetCurrentPropertyValue`.
        Returns None when unavailable, unsupported, or on COM error.
        """
        if self._bridge is not None and hasattr(self._bridge, "get_current_property_value"):
            try:
                hr, val = self._bridge.get_current_property_value(element_ptr, property_id)
                return None if hr_failed(hr) else val
            except Exception:
                return None

        if element_ptr is None or not getattr(element_ptr, "value", None):
            return None

        oleaut32 = ctypes.windll.oleaut32
        oleaut32.VariantInit.argtypes = [POINTER(VARIANT)]
        oleaut32.VariantClear.argtypes = [POINTER(VARIANT)]
        oleaut32.VariantClear.restype = c_long

        var = VARIANT()
        oleaut32.VariantInit(byref(var))
        try:
            elem_vtbl = ctypes.cast(element_ptr, POINTER(POINTER(c_void_p))).contents
            get_prop = ctypes.WINFUNCTYPE(
                c_long, c_void_p, c_int, POINTER(VARIANT)
            )(elem_vtbl[IUIAutomationElementVtbl.GetCurrentPropertyValue])
            hr = get_prop(element_ptr, int(property_id), byref(var))
            if hr_failed(hr):
                return None
            return variant_to_python(var)
        except Exception:
            return None
        finally:
            try:
                oleaut32.VariantClear(byref(var))
            except Exception:
                pass

    def probe_scroll_pattern(self, element_ptr: Any) -> Dict[str, Any]:
        """Probe ScrollPattern / ScrollItemPattern support and current scroll metrics."""
        pats = self.probe_patterns(
            element_ptr,
            [UIAPatternType.SCROLL, UIAPatternType.SCROLL_ITEM],
            verify_qi=True,
        )
        supported = bool(pats.get(UIAPatternType.SCROLL, False))
        scroll_item_supported = bool(pats.get(UIAPatternType.SCROLL_ITEM, False))
        if not supported:
            return {
                "supported": False,
                "scroll_item_supported": scroll_item_supported,
                "horizontally_scrollable": False,
                "vertically_scrollable": False,
                "horizontal_scroll_percent": None,
                "vertical_scroll_percent": None,
                "horizontal_view_size": None,
                "vertical_view_size": None,
            }
        return {
            "supported": True,
            "scroll_item_supported": scroll_item_supported,
            "horizontally_scrollable": bool(
                self.probe_property(element_ptr, UIA_ScrollHorizontallyScrollablePropertyId) or False
            ),
            "vertically_scrollable": bool(
                self.probe_property(element_ptr, UIA_ScrollVerticallyScrollablePropertyId) or False
            ),
            "horizontal_scroll_percent": self.probe_property(
                element_ptr, UIA_ScrollHorizontalScrollPercentPropertyId
            ),
            "vertical_scroll_percent": self.probe_property(
                element_ptr, UIA_ScrollVerticalScrollPercentPropertyId
            ),
            "horizontal_view_size": self.probe_property(
                element_ptr, UIA_ScrollHorizontalViewSizePropertyId
            ),
            "vertical_view_size": self.probe_property(
                element_ptr, UIA_ScrollVerticalViewSizePropertyId
            ),
        }

    def probe_scroll_item_pattern(self, element_ptr: Any) -> bool:
        """Probe whether `element_ptr` supports ScrollItemPattern."""
        pats = self.probe_patterns(element_ptr, [UIAPatternType.SCROLL_ITEM], verify_qi=True)
        return bool(pats.get(UIAPatternType.SCROLL_ITEM, False))

    def probe_expand_collapse_pattern(self, element_ptr: Any) -> Dict[str, Any]:
        """Probe ExpandCollapsePattern support and current ExpandCollapseState."""
        pats = self.probe_patterns(element_ptr, [UIAPatternType.EXPAND_COLLAPSE], verify_qi=True)
        supported = bool(pats.get(UIAPatternType.EXPAND_COLLAPSE, False))
        state = (
            self.probe_property(element_ptr, UIA_ExpandCollapseExpandCollapseStatePropertyId)
            if supported
            else None
        )
        return {
            "supported": supported,
            "expand_collapse_state": int(state) if state is not None else None,
            "is_leaf_node": state == int(ExpandCollapseState.LeafNode),
        }

    def probe_toggle_pattern(self, element_ptr: Any) -> Dict[str, Any]:
        """Probe TogglePattern support and current ToggleState."""
        pats = self.probe_patterns(element_ptr, [UIAPatternType.TOGGLE], verify_qi=True)
        supported = bool(pats.get(UIAPatternType.TOGGLE, False))
        state = (
            self.probe_property(element_ptr, UIA_ToggleToggleStatePropertyId)
            if supported
            else None
        )
        return {
            "supported": supported,
            "toggle_state": int(state) if state is not None else None,
        }

    def probe_item_container_pattern(self, element_ptr: Any) -> Dict[str, Any]:
        """Probe whether `element_ptr` supports ItemContainerPattern."""
        pats = self.probe_patterns(element_ptr, [UIAPatternType.ITEM_CONTAINER], verify_qi=True)
        return {
            "supported": bool(pats.get(UIAPatternType.ITEM_CONTAINER, False)),
        }

    def probe_virtualized_item_pattern(self, element_ptr: Any) -> Dict[str, Any]:
        """Probe whether `element_ptr` supports VirtualizedItemPattern."""
        pats = self.probe_patterns(element_ptr, [UIAPatternType.VIRTUALIZED_ITEM], verify_qi=True)
        return {
            "supported": bool(pats.get(UIAPatternType.VIRTUALIZED_ITEM, False)),
        }

    def probe_selection_pattern(self, element_ptr: Any) -> Dict[str, Any]:
        """Probe SelectionPattern support and container capabilities."""
        pats = self.probe_patterns(element_ptr, [UIAPatternType.SELECTION], verify_qi=True)
        supported = bool(pats.get(UIAPatternType.SELECTION, False))
        can_multi = (
            self.probe_property(element_ptr, UIA_SelectionCanSelectMultiplePropertyId)
            if supported
            else None
        )
        req_sel = (
            self.probe_property(element_ptr, UIA_SelectionIsSelectionRequiredPropertyId)
            if supported
            else None
        )
        return {
            "supported": supported,
            "can_select_multiple": bool(can_multi) if can_multi is not None else None,
            "is_selection_required": bool(req_sel) if req_sel is not None else None,
        }

    def probe_selection_item_pattern(self, element_ptr: Any) -> Dict[str, Any]:
        """Probe SelectionItemPattern support and current IsSelected flag."""
        pats = self.probe_patterns(element_ptr, [UIAPatternType.SELECTION_ITEM], verify_qi=True)
        supported = bool(pats.get(UIAPatternType.SELECTION_ITEM, False))
        is_sel = (
            self.probe_property(element_ptr, UIA_SelectionItemIsSelectedPropertyId)
            if supported
            else None
        )
        return {
            "supported": supported,
            "is_selected": bool(is_sel) if is_sel is not None else None,
        }
