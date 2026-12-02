"""
core/uia_engine.py
==================
NEMO Phase 27B.1 (M4) — Hybrid UIAInteractionEngine.

Architecture (Phase 27B.0 Decision 1):
  6-stage pipeline + stateless per-pattern handlers:
    1. RequestInterpreter  — validates Phase 27B.1 op allowlist, locator bounds, and builds UIAOperationRequest
    2. ElementResolver     — single-walk resolution (on worker or injected mock adapter)
    3. UIACapabilityProbe  — verifies pattern support and password safety before mutation
    4. PatternHandler      — stateless per-pattern execution handler (worker IPC or mock adapter)
    5. StateVerifier       — enforces post-operation state verification and untrusted tagging
    6. ErrorMapper         — maps failures/INDETERMINATE safely without silent retries

Governance stays strictly in NEMO parent; the worker process is an untrusted
execution sandbox only.
"""

from __future__ import annotations

import atexit
import logging
import sys
import threading
import time
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from core.uia_adapter import (
    UIAAdapter,
    UIAAmbiguousLocatorError,
    UIACancelledError,
    UIAElementInfo,
    UIAElementNotFoundError,
    UIAEmergencyStopError,
    UIAError,
    UIALocator as LegacyUIALocator,
    UIALocatorError,
    UIANotAvailableError,
    UIAPatternNotSupportedError,
    UIASecurityError,
    UIAStaleElementError,
    UIAWindowInfo,
    _CtypesUIABackend,
    _is_emergency_stop_active,
    compute_uia_operation_fingerprint,
)
from core.uia_com_defs import (
    ExpandCollapseState,
    ScrollAmount,
    ToggleState,
    UIACapabilityProbe,
    UIA_ScrollPatternNoScroll,
)
from core.uia_contracts import (
    AuthContext,
    UIAContractError,
    UIAIndeterminateError,
    UIALocator,
    UIAOperationRequest,
    UIAOperationResult,
    UIAOperationStatus,
    UIAPatternType,
)
from core.uia_worker_client import UIAWorkerClient

import hashlib
import hmac
import json
import math

log = logging.getLogger("nemo.uia_engine")


# Phase 27A parity operations (retained for backwards-compatible exports/tests).
PHASE27B1_ALLOWED_OPERATIONS: FrozenSet[str] = frozenset(
    {
        "discover_windows",
        "inspect_window",
        "inspect_element",
        "set_focus",
        "invoke_element",
        "set_value",
    }
)

# Phase 27B.2 operations: Phase 27B.1 + Scroll / ScrollItem / ExpandCollapse / Toggle.
PHASE27B2_ALLOWED_OPERATIONS: FrozenSet[str] = PHASE27B1_ALLOWED_OPERATIONS | frozenset(
    {
        "scroll_vertical",
        "scroll_horizontal",
        "set_scroll_percent",
        "scroll_into_view",
        "get_scroll_state",
        "expand",
        "collapse",
        "toggle_expand",
        "get_expand_state",
        "set_toggle_state",
        "toggle",
        "get_toggle_state",
    }
)

# Phase 27B.3 operations: Phase 27B.2 + M2 Virtualized + M3 Selection + M4 Menu Navigation.
PHASE27B3_ALLOWED_OPERATIONS: FrozenSet[str] = PHASE27B2_ALLOWED_OPERATIONS | frozenset(
    {
        "find_virtualized_item",
        "realize_virtualized_item",
        "get_selection",
        "get_selection_capabilities",
        "select_item",
        "add_to_selection",
        "remove_from_selection",
        "select_combobox_item",
        "find_menu_items",
        "navigate_menu_path",
        "activate_menu_item",
    }
)

_OPERATION_PATTERN_MAP: Dict[str, UIAPatternType] = {
    "discover_windows": UIAPatternType.NONE,
    "inspect_window": UIAPatternType.NONE,
    "inspect_element": UIAPatternType.NONE,
    "set_focus": UIAPatternType.FOCUS,
    "invoke_element": UIAPatternType.INVOKE,
    "set_value": UIAPatternType.VALUE,
    "scroll_vertical": UIAPatternType.SCROLL,
    "scroll_horizontal": UIAPatternType.SCROLL,
    "set_scroll_percent": UIAPatternType.SCROLL,
    "scroll_into_view": UIAPatternType.SCROLL_ITEM,
    "get_scroll_state": UIAPatternType.SCROLL,
    "expand": UIAPatternType.EXPAND_COLLAPSE,
    "collapse": UIAPatternType.EXPAND_COLLAPSE,
    "toggle_expand": UIAPatternType.EXPAND_COLLAPSE,
    "get_expand_state": UIAPatternType.EXPAND_COLLAPSE,
    "set_toggle_state": UIAPatternType.TOGGLE,
    "toggle": UIAPatternType.TOGGLE,
    "get_toggle_state": UIAPatternType.TOGGLE,
    "find_virtualized_item": UIAPatternType.ITEM_CONTAINER,
    "realize_virtualized_item": UIAPatternType.VIRTUALIZED_ITEM,
    "get_selection": UIAPatternType.SELECTION,
    "get_selection_capabilities": UIAPatternType.SELECTION,
    "select_item": UIAPatternType.SELECTION_ITEM,
    "add_to_selection": UIAPatternType.SELECTION_ITEM,
    "remove_from_selection": UIAPatternType.SELECTION_ITEM,
    "select_combobox_item": UIAPatternType.SELECTION_ITEM,
    "find_menu_items": UIAPatternType.NONE,
    "navigate_menu_path": UIAPatternType.EXPAND_COLLAPSE,
    "activate_menu_item": UIAPatternType.INVOKE,
}

_REQUIRED_PATTERN_NAME: Dict[str, Optional[str]] = {
    "discover_windows": None,
    "inspect_window": None,
    "inspect_element": None,
    "set_focus": None,
    "invoke_element": "InvokePattern",
    "set_value": "ValuePattern",
    "scroll_vertical": "ScrollPattern",
    "scroll_horizontal": "ScrollPattern",
    "set_scroll_percent": "ScrollPattern",
    "scroll_into_view": "ScrollItemPattern",
    "get_scroll_state": "ScrollPattern",
    "expand": "ExpandCollapsePattern",
    "collapse": "ExpandCollapsePattern",
    "toggle_expand": "ExpandCollapsePattern",
    "get_expand_state": "ExpandCollapsePattern",
    "set_toggle_state": "TogglePattern",
    "toggle": "TogglePattern",
    "get_toggle_state": "TogglePattern",
    "find_virtualized_item": "ItemContainerPattern",
    "realize_virtualized_item": "VirtualizedItemPattern",
    "get_selection": None,  # supports SelectionPattern OR SelectionItemPattern
    "get_selection_capabilities": None,
    "select_item": "SelectionItemPattern",
    "add_to_selection": "SelectionItemPattern",
    "remove_from_selection": "SelectionItemPattern",
    "select_combobox_item": None,  # ComboBox uses ExpandCollapsePattern + child SelectionItemPattern
    "find_menu_items": None,
    "navigate_menu_path": None,  # traverses ExpandCollapsePattern submenus dynamically
    "activate_menu_item": None,  # leaf MenuItem uses InvokePattern OR TogglePattern
}

# Authoritative UIA operation -> canonical RiskLevel string ("SAFE"|"LOW"|"DANGEROUS")
# Any unknown or unmapped operation MUST fail closed to "DANGEROUS".
OPERATION_RISK_LEVEL: Dict[str, str] = {
    "discover_windows": "SAFE",
    "inspect_window": "SAFE",
    "inspect_element": "SAFE",
    "get_scroll_state": "SAFE",
    "get_expand_state": "SAFE",
    "get_toggle_state": "SAFE",
    "get_selection": "SAFE",
    "get_selection_capabilities": "SAFE",
    "find_menu_items": "SAFE",
    "set_focus": "LOW",
    "scroll_vertical": "LOW",
    "scroll_horizontal": "LOW",
    "set_scroll_percent": "LOW",
    "scroll_into_view": "LOW",
    "expand": "LOW",
    "collapse": "LOW",
    "toggle_expand": "LOW",
    "find_virtualized_item": "LOW",
    "realize_virtualized_item": "LOW",
    "navigate_menu_path": "LOW",
    "invoke_element": "DANGEROUS",
    "set_value": "DANGEROUS",
    "toggle": "DANGEROUS",
    "set_toggle_state": "DANGEROUS",
    "select_item": "DANGEROUS",
    "add_to_selection": "DANGEROUS",
    "remove_from_selection": "DANGEROUS",
    "select_combobox_item": "DANGEROUS",
    "activate_menu_item": "DANGEROUS",
    "execute_manifest": "DANGEROUS",
}


def get_operation_risk(action: str) -> str:
    """Return canonical risk tier for UIA operation, failing closed to DANGEROUS."""
    norm = str(action or "").replace("uia::", "").replace("uia.", "").strip().lower()
    return OPERATION_RISK_LEVEL.get(norm, "DANGEROUS")

_SCROLL_AMOUNT_ALIASES: Dict[str, ScrollAmount] = {
    "0": ScrollAmount.LARGE_DECREMENT,
    "large_decrement": ScrollAmount.LARGE_DECREMENT,
    "largedecrement": ScrollAmount.LARGE_DECREMENT,
    "page_up": ScrollAmount.LARGE_DECREMENT,
    "page_left": ScrollAmount.LARGE_DECREMENT,
    "1": ScrollAmount.SMALL_DECREMENT,
    "small_decrement": ScrollAmount.SMALL_DECREMENT,
    "smalldecrement": ScrollAmount.SMALL_DECREMENT,
    "line_up": ScrollAmount.SMALL_DECREMENT,
    "line_left": ScrollAmount.SMALL_DECREMENT,
    "up": ScrollAmount.SMALL_DECREMENT,
    "left": ScrollAmount.SMALL_DECREMENT,
    "2": ScrollAmount.NO_AMOUNT,
    "no_amount": ScrollAmount.NO_AMOUNT,
    "noamount": ScrollAmount.NO_AMOUNT,
    "no_change": ScrollAmount.NO_AMOUNT,
    "none": ScrollAmount.NO_AMOUNT,
    "3": ScrollAmount.LARGE_INCREMENT,
    "large_increment": ScrollAmount.LARGE_INCREMENT,
    "largeincrement": ScrollAmount.LARGE_INCREMENT,
    "page_down": ScrollAmount.LARGE_INCREMENT,
    "page_right": ScrollAmount.LARGE_INCREMENT,
    "4": ScrollAmount.SMALL_INCREMENT,
    "small_increment": ScrollAmount.SMALL_INCREMENT,
    "smallincrement": ScrollAmount.SMALL_INCREMENT,
    "line_down": ScrollAmount.SMALL_INCREMENT,
    "line_right": ScrollAmount.SMALL_INCREMENT,
    "down": ScrollAmount.SMALL_INCREMENT,
    "right": ScrollAmount.SMALL_INCREMENT,
}


def parse_scroll_amount(value: Any, *, default: Optional[ScrollAmount] = None) -> ScrollAmount:
    """Parse an integer or string alias into a validated Windows UIA ScrollAmount."""
    if value is None:
        if default is not None:
            return default
        raise UIAContractError("scroll amount cannot be None")
    if isinstance(value, ScrollAmount):
        return value
    if isinstance(value, bool):
        raise UIAContractError(f"Invalid boolean scroll amount: {value!r}")
    if isinstance(value, int):
        try:
            return ScrollAmount(value)
        except ValueError as exc:
            raise UIAContractError(f"Invalid ScrollAmount integer: {value!r}") from exc
    if isinstance(value, str):
        key = value.strip().lower().replace("-", "_").replace(" ", "_")
        if key in _SCROLL_AMOUNT_ALIASES:
            return _SCROLL_AMOUNT_ALIASES[key]
    raise UIAContractError(f"Invalid scroll amount: {value!r}")


def validate_scroll_percent(value: Any, field_name: str = "percentage") -> float:
    """Validate scroll percentage is in [0.0, 100.0] or exact NoScroll (-1.0)."""
    if isinstance(value, bool) or value is None:
        raise UIAContractError(f"Invalid {field_name}: {value!r}")
    try:
        pct = float(value)
    except (TypeError, ValueError) as exc:
        raise UIAContractError(f"Invalid numeric {field_name}: {value!r}") from exc
    if not math.isfinite(pct):
        raise UIAContractError(f"Non-finite {field_name}: {value!r}")
    if pct == UIA_ScrollPatternNoScroll:
        return UIA_ScrollPatternNoScroll
    if pct < 0.0 or pct > 100.0:
        raise UIAContractError(
            f"{field_name} must be in [0.0, 100.0] or -1.0 (NoScroll), got {pct}"
        )
    return pct


def parse_toggle_state(value: Any) -> int:
    """Parse an integer or string alias into ToggleState (0=Off, 1=On, 2=Indeterminate)."""
    if isinstance(value, bool) or value is None:
        raise UIAContractError(f"Invalid toggle state: {value!r}")
    if isinstance(value, int):
        try:
            return int(ToggleState(value))
        except ValueError as exc:
            raise UIAContractError(f"Invalid ToggleState integer: {value!r}") from exc
    if isinstance(value, str):
        low = value.strip().lower()
        mapping = {
            "0": 0,
            "off": 0,
            "unchecked": 0,
            "false": 0,
            "1": 1,
            "on": 1,
            "checked": 1,
            "true": 1,
            "2": 2,
            "indeterminate": 2,
            "mixed": 2,
        }
        if low in mapping:
            return mapping[low]
    raise UIAContractError(f"Invalid toggle state: {value!r}")

_SHARED_CLIENT_LOCK = threading.Lock()
_SHARED_WORKER_CLIENT: Optional[UIAWorkerClient] = None


def get_shared_worker_client(
    *,
    emergency_stop: Optional[Any] = None,
    audit_logger: Optional[Any] = None,
) -> UIAWorkerClient:
    """Return the persistent process-wide UIAWorkerClient (1 lazy worker, recycled at 1,000 ops)."""
    global _SHARED_WORKER_CLIENT
    with _SHARED_CLIENT_LOCK:
        if _SHARED_WORKER_CLIENT is None:
            _SHARED_WORKER_CLIENT = UIAWorkerClient(
                emergency_stop=emergency_stop,
                audit_logger=audit_logger,
            )
            atexit.register(shutdown_shared_worker_client)
        else:
            if emergency_stop is not None and getattr(_SHARED_WORKER_CLIENT, "_emergency_stop", None) is None:
                _SHARED_WORKER_CLIENT._emergency_stop = emergency_stop
            if audit_logger is not None and getattr(_SHARED_WORKER_CLIENT, "_audit_logger", None) is None:
                _SHARED_WORKER_CLIENT._audit_logger = audit_logger
        return _SHARED_WORKER_CLIENT


def shutdown_shared_worker_client() -> None:
    """Gracefully shut down the shared UIA worker client if initialized."""
    global _SHARED_WORKER_CLIENT
    with _SHARED_CLIENT_LOCK:
        if _SHARED_WORKER_CLIENT is not None:
            try:
                _SHARED_WORKER_CLIENT.shutdown(graceful=True)
            except Exception:
                pass
            _SHARED_WORKER_CLIENT = None


def to_contract_locator(locator: Any, *, hwnd_override: Optional[int] = None) -> UIALocator:
    """Convert a legacy Phase 27A locator or dict into a validated Phase 27B.1 UIALocator."""
    if isinstance(locator, UIALocator):
        if hwnd_override is not None and locator.hwnd != hwnd_override:
            return UIALocator(
                hwnd=int(hwnd_override),
                pid=locator.pid,
                process_name=locator.process_name,
                expected_window_title=locator.expected_window_title,
                automation_id=locator.automation_id,
                control_type=locator.control_type,
                element_name=locator.element_name,
                class_name=locator.class_name,
                parent_scope=locator.parent_scope,
                index=locator.index,
                runtime_id=locator.runtime_id,
                require_unique=locator.require_unique,
            )
        return locator
    if isinstance(locator, dict):
        data = dict(locator)
        if hwnd_override is not None:
            data["hwnd"] = int(hwnd_override)
        return UIALocator.from_dict(data)
    if locator is None:
        return UIALocator(hwnd=int(hwnd_override) if hwnd_override is not None else None, require_unique=False)
    return UIALocator.from_legacy(locator, hwnd_override=hwnd_override)


def to_legacy_locator(locator: UIALocator) -> LegacyUIALocator:
    """Convert a Phase 27B.1 UIALocator to a Phase 27A LegacyUIALocator."""
    return LegacyUIALocator(
        process_id=locator.pid,
        hwnd=locator.hwnd,
        control_type=str(locator.control_type) if locator.control_type is not None else None,
        automation_id=locator.automation_id,
        name=locator.element_name,
        class_name=locator.class_name,
        index=locator.index,
    )


def legacy_element_from_dict(elem_info: Dict[str, Any], *, fallback_hwnd: int = 0) -> UIAElementInfo:
    """Build a Phase 27A UIAElementInfo from worker/adapter dict metadata."""
    return UIAElementInfo(
        control_type=str(elem_info.get("control_type") or ""),
        name=str(elem_info.get("name") or ""),
        automation_id=str(elem_info.get("automation_id") or ""),
        class_name=str(elem_info.get("class_name") or ""),
        is_enabled=bool(elem_info.get("is_enabled", True)),
        is_offscreen=bool(elem_info.get("is_offscreen", False)),
        is_password=bool(elem_info.get("is_password", False)),
        supported_patterns=list(elem_info.get("supported_patterns") or []),
        value=elem_info.get("value"),
        hwnd=int(elem_info.get("hwnd") or fallback_hwnd),
        process_id=int(elem_info.get("process_id") or 0),
        depth=int(elem_info.get("depth") or 0),
        is_stale=bool(elem_info.get("is_stale", False)),
    )


# ---------------------------------------------------------------------------
# Stage 1: RequestInterpreter
# ---------------------------------------------------------------------------


class RequestInterpreter:
    """Validate operation allowlist, arguments, and locator into UIAOperationRequest."""

    @staticmethod
    def interpret(
        action: str,
        *,
        hwnd: Optional[int] = None,
        locator: Optional[Any] = None,
        arguments: Optional[Dict[str, Any]] = None,
        deadline_ms: int = 5000,
        verify_state_after: bool = True,
    ) -> UIAOperationRequest:
        norm = str(action or "").replace("uia::", "").replace("uia.", "").strip().lower()
        if norm not in PHASE27B3_ALLOWED_OPERATIONS:
            raise UIAPatternNotSupportedError(
                f"UIA operation {norm!r} is outside Phase 27B.3 supported operations"
            )

        req_args = dict(arguments or {})
        parsed_hwnd: Optional[int] = None
        if hwnd is not None:
            if isinstance(hwnd, bool):
                raise UIALocatorError(f"Invalid boolean hwnd for {norm}")
            try:
                parsed_hwnd = int(hwnd)
            except (TypeError, ValueError) as exc:
                raise UIALocatorError(f"Invalid hwnd {hwnd!r} for {norm}") from exc

        contract_loc = to_contract_locator(locator, hwnd_override=parsed_hwnd)

        if norm != "discover_windows":
            if contract_loc.hwnd is None:
                raise UIALocatorError(f"{norm} requires target 'hwnd'")

        _menu_with_path = (
            norm in ("navigate_menu_path", "activate_menu_item")
            and isinstance(req_args.get("menu_path"), (list, tuple))
            and len(req_args["menu_path"]) >= 1
        )
        if norm not in ("discover_windows", "inspect_window", "find_menu_items") and not _menu_with_path:
            if not contract_loc.is_specific_enough():
                raise UIALocatorError(
                    f"Locator for {norm} is too vague — specify automation_id, runtime_id, "
                    "or (hwnd/pid + name/control_type+class_name)"
                )

        if norm == "set_value":
            if "value" not in req_args or req_args["value"] is None:
                raise UIAContractError("set_value requires non-None 'value'")
            req_args["value"] = str(req_args["value"])

        if norm in ("scroll_vertical", "scroll_horizontal"):
            raw_amt = req_args.get("amount") if "amount" in req_args else req_args.get("direction")
            amt = parse_scroll_amount(raw_amt, default=ScrollAmount.SMALL_INCREMENT)
            req_args["amount"] = int(amt)
            if "steps" in req_args and req_args["steps"] is not None:
                steps_val = req_args["steps"]
                if isinstance(steps_val, bool) or not isinstance(steps_val, int):
                    raise UIAContractError(f"scroll steps must be an integer, got {steps_val!r}")
                if steps_val < 1 or steps_val > 50:
                    raise UIAContractError(f"scroll steps must be in [1, 50], got {steps_val}")

        if norm == "set_scroll_percent":
            if (
                "horizontal_percent" not in req_args
                and "vertical_percent" not in req_args
            ):
                raise UIAContractError(
                    "set_scroll_percent requires 'horizontal_percent' and/or 'vertical_percent'"
                )
            h_raw = req_args.get("horizontal_percent", UIA_ScrollPatternNoScroll)
            v_raw = req_args.get("vertical_percent", UIA_ScrollPatternNoScroll)
            h_pct = UIA_ScrollPatternNoScroll if h_raw is None else validate_scroll_percent(h_raw, "horizontal_percent")
            v_pct = UIA_ScrollPatternNoScroll if v_raw is None else validate_scroll_percent(v_raw, "vertical_percent")
            if h_pct == UIA_ScrollPatternNoScroll and v_pct == UIA_ScrollPatternNoScroll:
                raise UIAContractError(
                    "set_scroll_percent requires at least one percentage in [0.0, 100.0]"
                )
            req_args["horizontal_percent"] = float(h_pct)
            req_args["vertical_percent"] = float(v_pct)

        if norm == "set_toggle_state":
            raw_desired = (
                req_args.get("desired_state")
                if "desired_state" in req_args
                else req_args.get("state")
            )
            req_args["desired_state"] = parse_toggle_state(raw_desired)

        if norm == "inspect_window":
            max_depth = int(req_args.get("max_depth", 5))
            req_args["max_depth"] = max(1, min(max_depth, 8))

        if norm == "discover_windows" and "max_count" in req_args:
            req_args["max_count"] = max(1, min(int(req_args["max_count"]), 50))

        if norm in ("find_virtualized_item", "realize_virtualized_item"):
            if "max_items" in req_args and req_args["max_items"] is not None:
                mi = req_args["max_items"]
                if isinstance(mi, bool) or not isinstance(mi, int) or mi < 1:
                    raise UIAContractError(f"Invalid max_items for {norm}: {mi!r}")
                req_args["max_items"] = min(int(mi), 200)
            else:
                req_args["max_items"] = 50
            if "realize" in req_args and req_args["realize"] is not None:
                if not isinstance(req_args["realize"], bool):
                    raise UIAContractError(f"{norm} 'realize' parameter must be bool")
            if "index" in req_args and req_args["index"] is not None:
                ix = req_args["index"]
                if isinstance(ix, bool) or not isinstance(ix, int) or ix < 0:
                    raise UIAContractError(f"Invalid index for {norm}: {ix!r}")
            if "container_locator" in req_args and req_args["container_locator"] is not None:
                cloc = to_contract_locator(req_args["container_locator"], hwnd_override=parsed_hwnd)
                if not cloc.is_specific_enough():
                    raise UIALocatorError(f"container_locator for {norm} is too vague")
                req_args["container_locator"] = cloc.to_dict()

        if norm in (
            "get_selection",
            "get_selection_capabilities",
            "select_item",
            "add_to_selection",
            "remove_from_selection",
            "select_combobox_item",
        ):
            if "max_items" in req_args and req_args["max_items"] is not None:
                mi = req_args["max_items"]
                if isinstance(mi, bool) or not isinstance(mi, int) or mi < 1:
                    raise UIAContractError(f"Invalid max_items for {norm}: {mi!r}")
                req_args["max_items"] = min(int(mi), 200)
            if "index" in req_args and req_args["index"] is not None:
                ix = req_args["index"]
                if isinstance(ix, bool) or not isinstance(ix, int) or ix < 0:
                    raise UIAContractError(f"Invalid index for {norm}: {ix!r}")
            for _bkey in ("collapse_after", "realize_if_virtualized"):
                if _bkey in req_args and req_args[_bkey] is not None and not isinstance(req_args[_bkey], bool):
                    raise UIAContractError(f"{norm} '{_bkey}' must be bool")
            if norm == "select_combobox_item":
                has_selector = any(
                    req_args.get(k) is not None
                    for k in ("item_name", "target_name", "target_automation_id", "index")
                )
                is_direct_item = bool(
                    contract_loc.runtime_id
                    or str(contract_loc.control_type or "").lower() in ("listitem", "comboboxitem")
                )
                if not has_selector and not is_direct_item:
                    raise UIAContractError(
                        "select_combobox_item requires item_name, target_name, target_automation_id, or index"
                    )

        if norm in ("find_menu_items", "navigate_menu_path", "activate_menu_item"):
            if "menu_path" in req_args and req_args["menu_path"] is not None:
                raw_mp = req_args["menu_path"]
                if isinstance(raw_mp, str):
                    segs = [s.strip() for s in raw_mp.split(">") if s.strip()]
                elif isinstance(raw_mp, (list, tuple)):
                    segs = [str(s).strip() for s in raw_mp if str(s).strip()]
                else:
                    raise UIAContractError(f"menu_path must be list or str, got {type(raw_mp).__name__}")
                if not (1 <= len(segs) <= 6):
                    raise UIAContractError("menu_path must contain 1..6 bounded segments")
                for seg in segs:
                    if any(term in seg.lower() for term in ("password", "passwd", "passcode", "pin")):
                        raise UIAContractError(f"Menu path segment {seg!r} is prohibited by security policy")
                req_args["menu_path"] = segs
            elif norm == "navigate_menu_path":
                raise UIAContractError("navigate_menu_path requires 'menu_path'")
            if "max_items" in req_args and req_args["max_items"] is not None:
                mi = req_args["max_items"]
                if isinstance(mi, bool) or not isinstance(mi, int) or mi < 1:
                    raise UIAContractError(f"Invalid max_items for {norm}: {mi!r}")
                req_args["max_items"] = min(int(mi), 200)
            if "max_depth" in req_args and req_args["max_depth"] is not None:
                md = req_args["max_depth"]
                if isinstance(md, bool) or not isinstance(md, int) or md < 1:
                    raise UIAContractError(f"Invalid max_depth for {norm}: {md!r}")
                req_args["max_depth"] = min(int(md), 6)
            if "collapse_after" in req_args and req_args["collapse_after"] is not None and not isinstance(req_args["collapse_after"], bool):
                raise UIAContractError(f"{norm} 'collapse_after' must be bool")
            if "root_locator" in req_args and req_args["root_locator"] is not None:
                raw_rl = req_args["root_locator"]
                if not isinstance(raw_rl, dict):
                    raise UIAContractError(f"{norm} 'root_locator' must be a dict")
                rl_dict = dict(raw_rl)
                if rl_dict.get("hwnd") is None:
                    rl_dict["hwnd"] = contract_loc.hwnd
                root_loc_obj = UIALocator.from_dict(rl_dict)
                if root_loc_obj.hwnd is not None and contract_loc.hwnd is not None and root_loc_obj.hwnd != contract_loc.hwnd:
                    raise UIASecurityError("Menu root_locator hwnd mismatch against request hwnd")
                if root_loc_obj.pid is not None and contract_loc.pid is not None and root_loc_obj.pid != contract_loc.pid:
                    raise UIASecurityError("Menu root_locator pid mismatch against request pid")
                if (
                    root_loc_obj.process_name
                    and contract_loc.process_name
                    and root_loc_obj.process_name.lower() != contract_loc.process_name.lower()
                ):
                    raise UIASecurityError("Menu root_locator process_name mismatch against request process_name")
                req_args["root_locator"] = root_loc_obj.to_dict()

        return UIAOperationRequest.create(
            operation_type=norm,
            control_pattern=_OPERATION_PATTERN_MAP[norm],
            locator=contract_loc,
            arguments=req_args,
            deadline_ms=int(deadline_ms),
            verify_state_after=bool(verify_state_after),
        )


# ---------------------------------------------------------------------------
# Stage 4: Stateless Per-Pattern Handlers
# ---------------------------------------------------------------------------


class BasePatternHandler(ABC):
    """Stateless per-pattern execution handler."""

    operation_type: str = ""
    required_pattern: Optional[str] = None

    def check_capability(self, elem_info: Dict[str, Any], request: UIAOperationRequest) -> None:
        """Stage 3 check on resolved element capabilities (password + required pattern)."""
        if self.operation_type == "set_value" and bool(elem_info.get("is_password", False)):
            raise UIASecurityError("Cannot set value on password control")
        if self.required_pattern is not None:
            patterns = list(elem_info.get("supported_patterns") or [])
            if self.required_pattern not in patterns:
                raise UIAPatternNotSupportedError(
                    f"Element '{elem_info.get('name', '')}' does not support {self.required_pattern} "
                    f"(patterns: {patterns})"
                )

    @abstractmethod
    def execute_mock(
        self,
        adapter: UIAAdapter,
        request: UIAOperationRequest,
        *,
        cancellation_token: Optional[Any] = None,
    ) -> UIAOperationResult:
        """Execute operation on an injected Phase 27A mock/custom UIAAdapter."""


class DiscoverWindowsHandler(BasePatternHandler):
    operation_type = "discover_windows"
    required_pattern = None

    def execute_mock(
        self,
        adapter: UIAAdapter,
        request: UIAOperationRequest,
        *,
        cancellation_token: Optional[Any] = None,
    ) -> UIAOperationResult:
        t0 = time.perf_counter()
        windows = adapter.discover_windows(cancellation_token=cancellation_token)
        win_dicts = [w.__dict__ for w in windows]
        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=False,
            requires_reinspection=False,
            verified_state={
                "operation": "discover_windows",
                "windows": win_dicts,
                "count": len(win_dicts),
                "is_untrusted": True,
            },
            execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


class InspectWindowHandler(BasePatternHandler):
    operation_type = "inspect_window"
    required_pattern = None

    def execute_mock(
        self,
        adapter: UIAAdapter,
        request: UIAOperationRequest,
        *,
        cancellation_token: Optional[Any] = None,
    ) -> UIAOperationResult:
        t0 = time.perf_counter()
        hwnd = int(request.locator.hwnd)  # type: ignore[arg-type]
        max_depth = int(request.arguments.get("max_depth", 5))
        tree = adapter.inspect_window(hwnd, max_depth=max_depth, cancellation_token=cancellation_token)
        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=False,
            requires_reinspection=False,
            verified_state={
                "operation": "inspect_window",
                "tree": tree,
            },
            execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


class InspectElementHandler(BasePatternHandler):
    operation_type = "inspect_element"
    required_pattern = None

    def execute_mock(
        self,
        adapter: UIAAdapter,
        request: UIAOperationRequest,
        *,
        cancellation_token: Optional[Any] = None,
    ) -> UIAOperationResult:
        t0 = time.perf_counter()
        hwnd = int(request.locator.hwnd)  # type: ignore[arg-type]
        leg_loc = to_legacy_locator(request.locator)
        info = adapter.inspect_element(hwnd, leg_loc, cancellation_token=cancellation_token)
        elem_d = dict(info.get("element") or {})
        elem_d["is_untrusted"] = True
        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=False,
            requires_reinspection=False,
            element_info=elem_d,
            verified_state={
                "operation": "inspect_element",
                "element": elem_d,
            },
            execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


class FocusHandler(BasePatternHandler):
    operation_type = "set_focus"
    required_pattern = None

    def execute_mock(
        self,
        adapter: UIAAdapter,
        request: UIAOperationRequest,
        *,
        cancellation_token: Optional[Any] = None,
    ) -> UIAOperationResult:
        t0 = time.perf_counter()
        hwnd = int(request.locator.hwnd)  # type: ignore[arg-type]
        leg_loc = to_legacy_locator(request.locator)
        res = adapter.set_focus(hwnd, leg_loc, cancellation_token=cancellation_token)
        elem_d = dict(res.get("element") or {})
        elem_d["is_untrusted"] = True
        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=False,
            requires_reinspection=False,
            element_info=elem_d,
            verified_state={
                "operation": "set_focus",
                "has_keyboard_focus": bool(res.get("success", True)),
            },
            execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


class InvokePatternHandler(BasePatternHandler):
    operation_type = "invoke_element"
    required_pattern = "InvokePattern"

    def execute_mock(
        self,
        adapter: UIAAdapter,
        request: UIAOperationRequest,
        *,
        cancellation_token: Optional[Any] = None,
    ) -> UIAOperationResult:
        t0 = time.perf_counter()
        hwnd = int(request.locator.hwnd)  # type: ignore[arg-type]
        leg_loc = to_legacy_locator(request.locator)
        res = adapter.invoke_element(hwnd, leg_loc, cancellation_token=cancellation_token)
        elem_d = dict(res.get("element") or {})
        elem_d["is_untrusted"] = True
        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=True,
            requires_reinspection=False,
            element_info=elem_d,
            verified_state={
                "operation": "invoke_element",
                "invoked": bool(res.get("success", True)),
            },
            execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


class ValuePatternHandler(BasePatternHandler):
    operation_type = "set_value"
    required_pattern = "ValuePattern"

    def execute_mock(
        self,
        adapter: UIAAdapter,
        request: UIAOperationRequest,
        *,
        cancellation_token: Optional[Any] = None,
    ) -> UIAOperationResult:
        t0 = time.perf_counter()
        hwnd = int(request.locator.hwnd)  # type: ignore[arg-type]
        leg_loc = to_legacy_locator(request.locator)
        val = str(request.arguments.get("value", ""))
        res = adapter.set_value(hwnd, leg_loc, val, cancellation_token=cancellation_token)
        elem_d = dict(res.get("element") or {})
        elem_d["is_untrusted"] = True
        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=True,
            requires_reinspection=False,
            element_info=elem_d,
            verified_state={
                "operation": "set_value",
                "value_matched": bool(res.get("success", True)),
            },
            execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


def _resolve_mock_method(adapter: UIAAdapter, op: str) -> Optional[Callable[..., Any]]:
    """Resolve mock backend operation from adapter or its injected _backend."""
    fn = getattr(adapter, op, None)
    if callable(fn):
        return fn
    backend = getattr(adapter, "_backend", None)
    if backend is not None:
        bfn = getattr(backend, op, None)
        if callable(bfn):
            return bfn
    return None


class ScrollPatternHandler(BasePatternHandler):
    """Stateless handler for ScrollPattern and ScrollItemPattern (LOW risk)."""

    pattern = UIAPatternType.SCROLL
    operation_type = "scroll"
    required_pattern = "ScrollPattern"
    risk_level = "LOW"
    requires_mutation_permit = False
    operations = [
        "scroll_vertical",
        "scroll_horizontal",
        "set_scroll_percent",
        "scroll_into_view",
        "get_scroll_state",
    ]

    def prepare(self, element_info: Dict[str, Any], operation: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Stage 3 capability check on resolved element for Scroll/ScrollItem operations."""
        req_pat = "ScrollItemPattern" if operation == "scroll_into_view" else "ScrollPattern"
        patterns = list(element_info.get("supported_patterns") or [])
        if req_pat not in patterns:
            return {
                "supported": False,
                "status": UIAOperationStatus.UNSUPPORTED_PATTERN,
                "required_pattern": req_pat,
                "reason": f"Element does not support {req_pat}",
            }

        if operation == "scroll_vertical" and element_info.get("vertically_scrollable") is False:
            return {
                "supported": False,
                "status": UIAOperationStatus.UNSUPPORTED_PATTERN,
                "required_pattern": req_pat,
                "reason": "Element is not vertically scrollable",
            }
        if operation == "scroll_horizontal" and element_info.get("horizontally_scrollable") is False:
            return {
                "supported": False,
                "status": UIAOperationStatus.UNSUPPORTED_PATTERN,
                "required_pattern": req_pat,
                "reason": "Element is not horizontally scrollable",
            }
        if operation == "set_scroll_percent":
            h_pct = validate_scroll_percent(
                args.get("horizontal_percent", UIA_ScrollPatternNoScroll),
                "horizontal_percent",
            )
            v_pct = validate_scroll_percent(
                args.get("vertical_percent", UIA_ScrollPatternNoScroll),
                "vertical_percent",
            )
            if h_pct != UIA_ScrollPatternNoScroll and element_info.get("horizontally_scrollable") is False:
                return {
                    "supported": False,
                    "status": UIAOperationStatus.UNSUPPORTED_PATTERN,
                    "required_pattern": req_pat,
                    "reason": "Element is not horizontally scrollable",
                }
            if v_pct != UIA_ScrollPatternNoScroll and element_info.get("vertically_scrollable") is False:
                return {
                    "supported": False,
                    "status": UIAOperationStatus.UNSUPPORTED_PATTERN,
                    "required_pattern": req_pat,
                    "reason": "Element is not vertically scrollable",
                }

        return {
            "supported": True,
            "status": UIAOperationStatus.SUCCESS,
            "required_pattern": req_pat,
            "operation": operation,
            "requires_mutation_permit": False,
        }

    def execute_on_worker(self, request: UIAOperationRequest) -> Dict[str, Any]:
        """Build worker IPC payload for Scroll/ScrollItem operations."""
        return {
            "request": request.to_dict(),
            "requires_permit": False,
            "cancel_event_name": "",
        }

    def verify_state(
        self,
        pre_state: Dict[str, Any],
        post_state: Dict[str, Any],
        operation: str,
        args: Dict[str, Any],
    ) -> bool:
        """Stage 5 post-scroll state verification (±2% tolerance on SetScrollPercent)."""
        if operation == "get_scroll_state":
            return isinstance(post_state, dict)

        if operation == "set_scroll_percent":
            h_req = args.get("horizontal_percent", UIA_ScrollPatternNoScroll)
            v_req = args.get("vertical_percent", UIA_ScrollPatternNoScroll)
            if h_req is not None and float(h_req) != UIA_ScrollPatternNoScroll:
                actual_h = post_state.get("horizontal_scroll_percent")
                if actual_h is None or isinstance(actual_h, bool) or float(actual_h) < 0.0:
                    return False
                if abs(float(actual_h) - float(h_req)) > 2.0:
                    return False
            if v_req is not None and float(v_req) != UIA_ScrollPatternNoScroll:
                actual_v = post_state.get("vertical_scroll_percent")
                if actual_v is None or isinstance(actual_v, bool) or float(actual_v) < 0.0:
                    return False
                if abs(float(actual_v) - float(v_req)) > 2.0:
                    return False
            return True

        if operation == "scroll_into_view":
            if post_state.get("is_offscreen") is False:
                return True
            if (
                post_state.get("vertical_scroll_percent") is not None
                and post_state.get("vertical_scroll_percent") != pre_state.get("vertical_scroll_percent")
            ) or (
                post_state.get("horizontal_scroll_percent") is not None
                and post_state.get("horizontal_scroll_percent") != pre_state.get("horizontal_scroll_percent")
            ):
                return True
            rect = post_state.get("bounding_rectangle")
            if isinstance(rect, (list, tuple)) and len(rect) == 4:
                return float(rect[2]) > 0.0 and float(rect[3]) > 0.0
            return bool(post_state.get("in_viewport", False))

        if operation == "scroll_vertical":
            return post_state.get("vertical_scroll_percent") is not None or bool(post_state.get("scrolled", False))
        if operation == "scroll_horizontal":
            return post_state.get("horizontal_scroll_percent") is not None or bool(post_state.get("scrolled", False))
        return False

    def execute_mock(
        self,
        adapter: UIAAdapter,
        request: UIAOperationRequest,
        *,
        cancellation_token: Optional[Any] = None,
    ) -> UIAOperationResult:
        t0 = time.perf_counter()
        hwnd = int(request.locator.hwnd)  # type: ignore[arg-type]
        leg_loc = to_legacy_locator(request.locator)
        resolved = adapter.resolve_element(hwnd, leg_loc, cancellation_token=cancellation_token)
        elem_d = dict(resolved.__dict__)
        elem_d["is_untrusted"] = True

        prep = self.prepare(elem_d, request.operation_type, request.arguments)
        if not prep.get("supported"):
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.UNSUPPORTED_PATTERN,
                may_have_mutated=False,
                requires_reinspection=False,
                element_info=elem_d,
                error_message=str(prep.get("reason") or "Scroll pattern unsupported"),
                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        op = request.operation_type
        method = _resolve_mock_method(adapter, op)
        if callable(method):
            res = method(hwnd, leg_loc, **request.arguments)
            verified = dict(res.get("verified_state") or res or {})
            verified.setdefault("operation", op)
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.SUCCESS,
                may_have_mutated=op != "get_scroll_state",
                requires_reinspection=False,
                element_info=elem_d,
                verified_state=verified,
                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        verified = {
            "operation": op,
            "horizontal_scroll_percent": 0.0,
            "vertical_scroll_percent": 0.0,
            "horizontally_scrollable": False,
            "vertically_scrollable": True,
        }
        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=op != "get_scroll_state",
            requires_reinspection=False,
            element_info=elem_d,
            verified_state=verified,
            execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


class ExpandCollapsePatternHandler(BasePatternHandler):
    """Stateless handler for ExpandCollapsePattern (LOW risk navigation)."""

    pattern = UIAPatternType.EXPAND_COLLAPSE
    operation_type = "expand"
    required_pattern = "ExpandCollapsePattern"
    risk_level = "LOW"
    requires_mutation_permit = False
    operations = ["expand", "collapse", "toggle_expand", "get_expand_state"]

    def prepare(self, element_info: Dict[str, Any], operation: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Stage 3 check: probe ExpandCollapsePattern, reject LeafNode, detect no-op."""
        patterns = list(element_info.get("supported_patterns") or [])
        if "ExpandCollapsePattern" not in patterns:
            return {
                "supported": False,
                "status": UIAOperationStatus.UNSUPPORTED_PATTERN,
                "reason": "Element does not support ExpandCollapsePattern",
            }
        state = element_info.get("expand_collapse_state")
        if state == ExpandCollapseState.LEAF_NODE or state == int(ExpandCollapseState.LEAF_NODE):
            if operation != "get_expand_state":
                return {
                    "supported": False,
                    "status": UIAOperationStatus.UNSUPPORTED_PATTERN,
                    "expand_collapse_state": int(ExpandCollapseState.LEAF_NODE),
                    "reason": "Element is a LeafNode and cannot expand or collapse",
                }
            return {
                "supported": True,
                "status": UIAOperationStatus.SUCCESS,
                "expand_collapse_state": int(ExpandCollapseState.LEAF_NODE),
                "is_leaf_node": True,
                "noop": True,
            }

        noop = False
        if operation == "expand" and state == int(ExpandCollapseState.EXPANDED):
            noop = True
        elif operation == "collapse" and state == int(ExpandCollapseState.COLLAPSED):
            noop = True

        return {
            "supported": True,
            "status": UIAOperationStatus.SUCCESS,
            "expand_collapse_state": state,
            "noop": noop,
            "requires_mutation_permit": False,
        }

    def execute_on_worker(self, request: UIAOperationRequest) -> Dict[str, Any]:
        return {
            "request": request.to_dict(),
            "requires_permit": False,
            "cancel_event_name": "",
        }

    def verify_state(
        self,
        pre_state: Dict[str, Any],
        post_state: Dict[str, Any],
        operation: str,
        args: Dict[str, Any],
    ) -> bool:
        if operation == "get_expand_state":
            return isinstance(post_state, dict) and "expand_collapse_state" in post_state
        post_val = post_state.get("expand_collapse_state")
        if operation == "expand":
            return post_val in (int(ExpandCollapseState.EXPANDED), int(ExpandCollapseState.PARTIALLY_EXPANDED))
        if operation == "collapse":
            return post_val == int(ExpandCollapseState.COLLAPSED)
        if operation == "toggle_expand":
            pre_val = pre_state.get("expand_collapse_state")
            if pre_val == int(ExpandCollapseState.COLLAPSED):
                return post_val in (int(ExpandCollapseState.EXPANDED), int(ExpandCollapseState.PARTIALLY_EXPANDED))
            if pre_val in (int(ExpandCollapseState.EXPANDED), int(ExpandCollapseState.PARTIALLY_EXPANDED)):
                return post_val == int(ExpandCollapseState.COLLAPSED)
        return False

    def execute_mock(
        self,
        adapter: UIAAdapter,
        request: UIAOperationRequest,
        *,
        cancellation_token: Optional[Any] = None,
    ) -> UIAOperationResult:
        t0 = time.perf_counter()
        hwnd = int(request.locator.hwnd)  # type: ignore[arg-type]
        leg_loc = to_legacy_locator(request.locator)
        resolved = adapter.resolve_element(hwnd, leg_loc, cancellation_token=cancellation_token)
        elem_d = dict(resolved.__dict__)
        elem_d["is_untrusted"] = True

        prep = self.prepare(elem_d, request.operation_type, request.arguments)
        if not prep.get("supported"):
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.UNSUPPORTED_PATTERN,
                may_have_mutated=False,
                requires_reinspection=False,
                element_info=elem_d,
                error_message=str(prep.get("reason") or "ExpandCollapsePattern unsupported"),
                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        op = request.operation_type
        if prep.get("noop"):
            st = prep.get("expand_collapse_state")
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.SUCCESS,
                may_have_mutated=False,
                requires_reinspection=False,
                element_info=elem_d,
                verified_state={
                    "operation": op,
                    "expand_collapse_state": st,
                    "noop": True,
                    "already_in_state": op != "get_expand_state",
                },
                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        method = _resolve_mock_method(adapter, op)
        if callable(method):
            res = method(hwnd, leg_loc)
            verified = dict(res.get("verified_state") or res or {})
            verified.setdefault("operation", op)
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.SUCCESS,
                may_have_mutated=op != "get_expand_state",
                requires_reinspection=False,
                element_info=elem_d,
                verified_state=verified,
                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        cur_st = elem_d.get("expand_collapse_state", int(ExpandCollapseState.COLLAPSED))
        if op == "expand":
            new_st = int(ExpandCollapseState.EXPANDED)
        elif op == "collapse":
            new_st = int(ExpandCollapseState.COLLAPSED)
        elif op == "toggle_expand":
            new_st = (
                int(ExpandCollapseState.EXPANDED)
                if cur_st == int(ExpandCollapseState.COLLAPSED)
                else int(ExpandCollapseState.COLLAPSED)
            )
        else:
            new_st = cur_st

        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=op != "get_expand_state",
            requires_reinspection=False,
            element_info=elem_d,
            verified_state={
                "operation": op,
                "expand_collapse_state": new_st,
                "pre_expand_collapse_state": cur_st,
                "noop": False,
            },
            execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


class TogglePatternHandler(BasePatternHandler):
    """Stateless handler for TogglePattern (DANGEROUS state mutation)."""

    pattern = UIAPatternType.TOGGLE
    operation_type = "toggle"
    required_pattern = "TogglePattern"
    risk_level = "DANGEROUS"
    requires_mutation_permit = True
    operations = ["set_toggle_state", "toggle", "get_toggle_state"]

    def prepare(self, element_info: Dict[str, Any], operation: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Stage 3 check: probe TogglePattern and inspect current ToggleState."""
        patterns = list(element_info.get("supported_patterns") or [])
        if "TogglePattern" not in patterns:
            return {
                "supported": False,
                "status": UIAOperationStatus.UNSUPPORTED_PATTERN,
                "reason": (
                    f"Element ({element_info.get('control_type', '')}) does not support TogglePattern"
                ),
            }
        current_state = element_info.get("toggle_state")
        if operation == "get_toggle_state":
            return {
                "supported": True,
                "status": UIAOperationStatus.SUCCESS,
                "toggle_state": current_state,
                "requires_mutation_permit": False,
                "noop": False,
            }

        desired_state: Optional[int] = None
        noop = False
        if operation == "set_toggle_state":
            desired_state = parse_toggle_state(
                args.get("desired_state") if "desired_state" in args else args.get("state")
            )
            if current_state is not None and int(current_state) == desired_state:
                noop = True

        return {
            "supported": True,
            "status": UIAOperationStatus.SUCCESS,
            "toggle_state": current_state,
            "desired_state": desired_state,
            "requires_mutation_permit": not noop,
            "noop": noop,
        }

    @staticmethod
    def build_confirmation_fingerprint(
        request: UIAOperationRequest,
        current_state: int,
        desired_state: int,
        *,
        element_info: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        SHA-256 of canonical JSON:
        process_name + hwnd + automation_id + current_state + desired_state + operation_type.
        Binds confirmation to the exact state transition, not just the element.
        """
        elem = element_info or {}
        proc_name = str(elem.get("process_name") or request.locator.process_name or "")
        hwnd_val = int(request.locator.hwnd or elem.get("hwnd") or 0)
        auto_id = str(elem.get("automation_id") or request.locator.automation_id or "")
        payload = {
            "process_name": proc_name,
            "hwnd": hwnd_val,
            "automation_id": auto_id,
            "current_state": int(current_state),
            "desired_state": int(desired_state),
            "operation_type": str(request.operation_type),
        }
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def execute_on_worker(self, request: UIAOperationRequest) -> Dict[str, Any]:
        return {
            "request": request.to_dict(),
            "requires_permit": request.operation_type in ("set_toggle_state", "toggle"),
            "cancel_event_name": "",
        }

    def verify_state(
        self,
        pre_state: Dict[str, Any],
        post_state: Dict[str, Any],
        operation: str,
        args: Dict[str, Any],
    ) -> bool:
        if operation == "get_toggle_state":
            return isinstance(post_state, dict) and "toggle_state" in post_state
        post_val = post_state.get("toggle_state")
        if post_val not in (0, 1, 2):
            return False
        if operation == "set_toggle_state":
            desired = parse_toggle_state(
                args.get("desired_state") if "desired_state" in args else args.get("state")
            )
            return post_val == desired
        if operation == "toggle":
            pre_val = pre_state.get("toggle_state")
            return pre_val is None or post_val != pre_val
        return False

    def execute_mock(
        self,
        adapter: UIAAdapter,
        request: UIAOperationRequest,
        *,
        cancellation_token: Optional[Any] = None,
    ) -> UIAOperationResult:
        t0 = time.perf_counter()
        hwnd = int(request.locator.hwnd)  # type: ignore[arg-type]
        leg_loc = to_legacy_locator(request.locator)
        resolved = adapter.resolve_element(hwnd, leg_loc, cancellation_token=cancellation_token)
        elem_d = dict(resolved.__dict__)
        elem_d["is_untrusted"] = True

        prep = self.prepare(elem_d, request.operation_type, request.arguments)
        if not prep.get("supported"):
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.UNSUPPORTED_PATTERN,
                may_have_mutated=False,
                requires_reinspection=False,
                element_info=elem_d,
                error_message=str(prep.get("reason") or "TogglePattern unsupported"),
                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        op = request.operation_type
        if op == "set_toggle_state" and prep.get("noop"):
            st = int(prep["toggle_state"])
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.SUCCESS,
                may_have_mutated=False,
                requires_reinspection=False,
                element_info=elem_d,
                verified_state={
                    "operation": op,
                    "toggle_state": st,
                    "desired_state": st,
                    "noop": True,
                    "already_in_state": True,
                },
                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        method = _resolve_mock_method(adapter, op)
        if callable(method):
            res = method(hwnd, leg_loc, **request.arguments)
            verified = dict(res.get("verified_state") or res or {})
            verified.setdefault("operation", op)
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.SUCCESS,
                may_have_mutated=op != "get_toggle_state",
                requires_reinspection=False,
                element_info=elem_d,
                verified_state=verified,
                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        cur_st = int(elem_d.get("toggle_state") if elem_d.get("toggle_state") is not None else 0)
        if op == "get_toggle_state":
            new_st = cur_st
        elif op == "set_toggle_state":
            new_st = parse_toggle_state(request.arguments.get("desired_state"))
        else:
            new_st = 1 if cur_st == 0 else 0

        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=op != "get_toggle_state",
            requires_reinspection=False,
            element_info=elem_d,
            verified_state={
                "operation": op,
                "toggle_state": new_st,
                "pre_toggle_state": cur_st,
                "noop": False,
            },
            execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


class VirtualizedItemHandler(BasePatternHandler):
    """
    Stateless handler for ItemContainerPattern & VirtualizedItemPattern (LOW risk).

    Supports bounded virtualized item resolution within containers (`find_virtualized_item`)
    and explicit item realization followed by fresh post-realization resolution
    (`realize_virtualized_item`). Never performs consequential mutations.
    """

    pattern = UIAPatternType.ITEM_CONTAINER
    operation_type = "find_virtualized_item"
    required_pattern = None
    risk_level = "LOW"
    operations = ["find_virtualized_item", "realize_virtualized_item"]

    def check_capability(self, elem_info: Dict[str, Any], request: UIAOperationRequest) -> None:
        if bool(elem_info.get("is_password", False)):
            raise UIASecurityError("Password control prohibited for virtualized UIA access")
        req_pat = _REQUIRED_PATTERN_NAME.get(request.operation_type)
        if req_pat is not None:
            patterns = list(elem_info.get("supported_patterns") or [])
            if req_pat not in patterns:
                raise UIAPatternNotSupportedError(
                    f"Element ({elem_info.get('control_type', '')}) does not support {req_pat}"
                )

    def validate_args(self, request: UIAOperationRequest) -> None:
        args = request.arguments or {}
        if "max_items" in args and args["max_items"] is not None:
            mi = args["max_items"]
            if isinstance(mi, bool) or not isinstance(mi, int) or not (1 <= mi <= 200):
                raise UIAContractError(f"max_items must be an int in [1, 200], got {mi!r}")
        if "realize" in args and args["realize"] is not None and not isinstance(args["realize"], bool):
            raise UIAContractError("realize must be a bool")

    def execute_mock(
        self,
        adapter: UIAAdapter,
        request: UIAOperationRequest,
        *,
        cancellation_token: Optional[Any] = None,
    ) -> UIAOperationResult:
        t0 = time.perf_counter()
        hwnd = int(request.locator.hwnd)  # type: ignore[arg-type]
        leg_loc = to_legacy_locator(request.locator)
        resolved = adapter.resolve_element(hwnd, leg_loc, cancellation_token=cancellation_token)
        elem_d = dict(resolved.__dict__)
        elem_d["is_untrusted"] = True
        self.check_capability(elem_d, request)
        self.validate_args(request)
        if request.operation_type == "find_virtualized_item":
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.SUCCESS,
                may_have_mutated=False,
                requires_reinspection=False,
                element_info=elem_d,
                verified_state={
                    "operation": "find_virtualized_item",
                    "found_via": "ItemContainerPattern",
                    "realized": bool((request.arguments or {}).get("realize", True)),
                    "runtime_id": list(elem_d.get("runtime_id") or []),
                },
                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )
        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=False,
            requires_reinspection=False,
            element_info=elem_d,
            verified_state={
                "operation": "realize_virtualized_item",
                "realized": True,
                "reread_fresh": True,
                "runtime_id": list(elem_d.get("runtime_id") or []),
            },
            execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


class SelectionPatternHandler(BasePatternHandler):
    """
    Stateless handler for SelectionPattern & SelectionItemPattern (M3).

    - get_selection / get_selection_capabilities: SAFE read-only queries.
    - select_item / add_to_selection / remove_from_selection / select_combobox_item:
      DANGEROUS state mutations enforcing capability checks, two-phase
      PREPARED -> MUTATION_PERMIT gating, and selection-transition SHA-256
      fingerprints.
    """

    pattern = UIAPatternType.SELECTION_ITEM
    operation_type = "select_item"
    required_pattern = None
    risk_level = "DANGEROUS"
    requires_mutation_permit = True
    operations = [
        "get_selection",
        "get_selection_capabilities",
        "select_item",
        "add_to_selection",
        "remove_from_selection",
        "select_combobox_item",
    ]

    def prepare(self, element_info: Dict[str, Any], operation: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Stage 3 check: password ban + SelectionPattern / SelectionItemPattern capability validation."""
        if bool(element_info.get("is_password", False)):
            raise UIASecurityError("Password control prohibited for selection operations")
        patterns = list(element_info.get("supported_patterns") or [])
        op = str(operation or "").strip().lower()

        if op in ("get_selection", "get_selection_capabilities"):
            if "SelectionPattern" not in patterns and "SelectionItemPattern" not in patterns:
                return {
                    "supported": False,
                    "status": UIAOperationStatus.UNSUPPORTED_PATTERN,
                    "reason": (
                        f"Element ({element_info.get('control_type', '')}) supports neither "
                        "SelectionPattern nor SelectionItemPattern"
                    ),
                }
            return {"supported": True, "status": UIAOperationStatus.SUCCESS, "requires_mutation_permit": False}

        if op == "select_combobox_item":
            has_combo = "ExpandCollapsePattern" in patterns or "SelectionPattern" in patterns or "SelectionItemPattern" in patterns
            if not has_combo:
                return {
                    "supported": False,
                    "status": UIAOperationStatus.UNSUPPORTED_PATTERN,
                    "reason": "ComboBox control lacks ExpandCollapsePattern/SelectionPattern/SelectionItemPattern",
                }
            return {"supported": True, "status": UIAOperationStatus.SUCCESS, "requires_mutation_permit": True}

        # select_item / add_to_selection / remove_from_selection
        has_container_lookup = any(
            args.get(k) is not None
            for k in ("target_name", "item_name", "target_automation_id", "index")
        )
        if "SelectionItemPattern" not in patterns and not (has_container_lookup and ("SelectionPattern" in patterns or "ItemContainerPattern" in patterns)):
            return {
                "supported": False,
                "status": UIAOperationStatus.UNSUPPORTED_PATTERN,
                "reason": f"Element ({element_info.get('control_type', '')}) does not support SelectionItemPattern",
            }
        if op == "add_to_selection" and element_info.get("can_select_multiple") is False:
            return {
                "supported": False,
                "status": UIAOperationStatus.UNSUPPORTED_PATTERN,
                "reason": "Container does not support multiple selection (CanSelectMultiple=False)",
            }
        if op == "remove_from_selection" and element_info.get("is_selection_required") is True:
            cnt = element_info.get("pre_selection_count", element_info.get("selected_count"))
            is_sel = bool(element_info.get("pre_is_selected", element_info.get("is_selected", False)))
            if is_sel and cnt is not None and int(cnt) <= 1:
                return {
                    "supported": False,
                    "status": UIAOperationStatus.FAILED,
                    "reason": "Cannot remove last selected item when IsSelectionRequired=True",
                }
        return {"supported": True, "status": UIAOperationStatus.SUCCESS, "requires_mutation_permit": True}

    def check_capability(self, elem_info: Dict[str, Any], request: UIAOperationRequest) -> None:
        prep = self.prepare(elem_info, request.operation_type, request.arguments or {})
        if not prep.get("supported"):
            st = prep.get("status")
            reason = str(prep.get("reason") or "Selection capability check failed")
            if st == UIAOperationStatus.FAILED:
                raise UIAContractError(reason)
            raise UIAPatternNotSupportedError(reason)

    @staticmethod
    def build_confirmation_fingerprint(
        request: UIAOperationRequest,
        *,
        element_info: Optional[Dict[str, Any]] = None,
        request_id: Optional[str] = None,
    ) -> str:
        """
        Compute canonical SHA-256 confirmation fingerprint binding container/item
        HWND, PID, AutomationId, ControlType, RuntimeId, hashed element name,
        requested item selector, and selection transition (desired_selected).
        """
        einfo = dict(element_info or {})
        args = dict(request.arguments or {})
        norm_op = str(request.operation_type or "").strip().lower()
        raw_name = einfo.get("name")
        if raw_name is None:
            raw_name = getattr(request.locator, "element_name", None)
        elem_name_hash = (
            hashlib.sha256(str(raw_name).encode("utf-8")).hexdigest()
            if raw_name is not None
            else None
        )
        req_item = args.get("target_name") if args.get("target_name") is not None else args.get("item_name")
        req_item_hash = (
            hashlib.sha256(str(req_item).encode("utf-8")).hexdigest()
            if req_item is not None
            else None
        )
        pre_sel_raw = einfo.get("pre_is_selected", einfo.get("is_selected"))
        payload = {
            "action": norm_op,
            "hwnd": int(einfo.get("hwnd") or getattr(request.locator, "hwnd", 0) or 0),
            "process_id": int(einfo.get("process_id") or getattr(request.locator, "pid", 0) or 0),
            "automation_id": str(einfo.get("automation_id") or getattr(request.locator, "automation_id", "") or ""),
            "control_type": str(einfo.get("control_type") or ""),
            "element_name_hash": elem_name_hash,
            "runtime_id": list(einfo.get("runtime_id") or getattr(request.locator, "runtime_id", None) or []),
            "pre_is_selected": bool(pre_sel_raw) if pre_sel_raw is not None else None,
            "desired_selected": False if norm_op == "remove_from_selection" else True,
            "item_name_hash": req_item_hash,
            "target_automation_id": str(args.get("target_automation_id") or ""),
            "target_index": int(args["index"]) if args.get("index") is not None else None,
            "request_id": str(request_id) if request_id else None,
        }
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def execute_mock(
        self,
        adapter: UIAAdapter,
        request: UIAOperationRequest,
        *,
        cancellation_token: Optional[Any] = None,
    ) -> UIAOperationResult:
        t0 = time.perf_counter()
        hwnd = int(request.locator.hwnd)  # type: ignore[arg-type]
        leg_loc = to_legacy_locator(request.locator)
        resolved = adapter.resolve_element(hwnd, leg_loc, cancellation_token=cancellation_token)
        elem_d = dict(resolved.__dict__)
        elem_d["is_untrusted"] = True

        prep = self.prepare(elem_d, request.operation_type, request.arguments or {})
        if not prep.get("supported"):
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=prep.get("status", UIAOperationStatus.UNSUPPORTED_PATTERN),
                may_have_mutated=False,
                requires_reinspection=False,
                element_info=elem_d,
                error_message=str(prep.get("reason") or "Selection unsupported"),
                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        op = request.operation_type
        if op in ("get_selection", "get_selection_capabilities"):
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.SUCCESS,
                may_have_mutated=False,
                requires_reinspection=False,
                element_info=elem_d,
                verified_state={
                    "operation": op,
                    "supports_selection": "SelectionPattern" in (elem_d.get("supported_patterns") or []),
                    "supports_selection_item": "SelectionItemPattern" in (elem_d.get("supported_patterns") or []),
                    "can_select_multiple": elem_d.get("can_select_multiple"),
                    "is_selection_required": elem_d.get("is_selection_required"),
                    "is_selected": elem_d.get("is_selected"),
                    "selected_items": list(elem_d.get("selected_items") or []),
                    "count": len(elem_d.get("selected_items") or []),
                },
                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        want_sel = op != "remove_from_selection"
        pre_sel = bool(elem_d.get("is_selected", False))
        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=True,
            requires_reinspection=False,
            element_info=elem_d,
            verified_state={
                "operation": op,
                "is_selected": want_sel,
                "pre_is_selected": pre_sel,
                "selected_name": str((request.arguments or {}).get("item_name") or (request.arguments or {}).get("target_name") or elem_d.get("name") or ""),
                "collapsed_after": bool((request.arguments or {}).get("collapse_after", True)) if op == "select_combobox_item" else False,
            },
            execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


class MenuPatternHandler(BasePatternHandler):
    """
    Stateless handler for hierarchical UIA menus (M4).

    - find_menu_items: SAFE read-only discovery (optional Expand() submenu disclosure only).
    - navigate_menu_path: LOW bounded submenu traversal (Expand() ONLY, NEVER invokes leaves).
    - activate_menu_item: DANGEROUS consequential leaf activation via InvokePattern or
      TogglePattern after PREPARED -> MUTATION_PERMIT and durable confirmation/manifest.
    """

    pattern = UIAPatternType.INVOKE
    operation_type = "activate_menu_item"
    required_pattern = None
    risk_level = "DANGEROUS"
    requires_mutation_permit = True
    operations = ["find_menu_items", "navigate_menu_path", "activate_menu_item"]

    def prepare(self, element_info: Dict[str, Any], operation: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if bool(element_info.get("is_password", False)):
            raise UIASecurityError("Password control prohibited in menu operations")
        op = str(operation or "").strip().lower()
        pats = list(element_info.get("supported_patterns") or [])
        if op == "find_menu_items":
            return {"supported": True, "status": UIAOperationStatus.SUCCESS, "requires_mutation_permit": False}
        if op == "navigate_menu_path":
            return {"supported": True, "status": UIAOperationStatus.SUCCESS, "requires_mutation_permit": False}
        if "InvokePattern" not in pats and "TogglePattern" not in pats:
            return {
                "supported": False,
                "status": UIAOperationStatus.UNSUPPORTED_PATTERN,
                "reason": f"MenuItem ({element_info.get('name', '')}) supports neither InvokePattern nor TogglePattern",
            }
        return {"supported": True, "status": UIAOperationStatus.SUCCESS, "requires_mutation_permit": True}

    def check_capability(self, elem_info: Dict[str, Any], request: UIAOperationRequest) -> None:
        prep = self.prepare(elem_info, request.operation_type, request.arguments or {})
        if not prep.get("supported"):
            raise UIAPatternNotSupportedError(str(prep.get("reason") or "Menu pattern unsupported"))

    @staticmethod
    def build_confirmation_fingerprint(
        request: UIAOperationRequest,
        *,
        element_info: Optional[Dict[str, Any]] = None,
        request_id: Optional[str] = None,
    ) -> str:
        """SHA-256 fingerprint binding exact menu_path, leaf MenuItem identity, HWND & PID."""
        einfo = dict(element_info or {})
        args = dict(request.arguments or {})
        raw_name = einfo.get("name") if einfo.get("name") is not None else getattr(request.locator, "element_name", None)
        path_list = [str(s) for s in (args.get("menu_path") or einfo.get("menu_path") or [])]
        path_hashes = [hashlib.sha256(s.encode("utf-8")).hexdigest() for s in path_list]
        payload = {
            "action": "activate_menu_item",
            "hwnd": int(einfo.get("hwnd") or getattr(request.locator, "hwnd", 0) or 0),
            "process_id": int(einfo.get("process_id") or getattr(request.locator, "pid", 0) or 0),
            "automation_id": str(einfo.get("automation_id") or getattr(request.locator, "automation_id", "") or ""),
            "control_type": str(einfo.get("control_type") or "MenuItem"),
            "leaf_name_hash": hashlib.sha256(str(raw_name).encode("utf-8")).hexdigest() if raw_name is not None else None,
            "runtime_id": list(einfo.get("runtime_id") or getattr(request.locator, "runtime_id", None) or []),
            "menu_path_hashes": path_hashes,
            "request_id": str(request_id) if request_id else None,
        }
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def execute_mock(
        self,
        adapter: UIAAdapter,
        request: UIAOperationRequest,
        *,
        cancellation_token: Optional[Any] = None,
    ) -> UIAOperationResult:
        t0 = time.perf_counter()
        hwnd = int(request.locator.hwnd)  # type: ignore[arg-type]
        leg_loc = to_legacy_locator(request.locator)
        resolved = adapter.resolve_element(hwnd, leg_loc, cancellation_token=cancellation_token)
        elem_d = dict(resolved.__dict__)
        elem_d["is_untrusted"] = True
        self.check_capability(elem_d, request)
        op = request.operation_type
        menu_path = list((request.arguments or {}).get("menu_path") or [])
        if op == "find_menu_items":
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.SUCCESS,
                may_have_mutated=False,
                requires_reinspection=False,
                element_info=elem_d,
                verified_state={
                    "operation": "find_menu_items",
                    "items": [{"name": elem_d.get("name", ""), "control_type": elem_d.get("control_type", "MenuItem")}],
                    "count": 1,
                    "truncated": False,
                },
                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )
        if op == "navigate_menu_path":
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.SUCCESS,
                may_have_mutated=False,
                requires_reinspection=False,
                element_info=elem_d,
                verified_state={
                    "operation": "navigate_menu_path",
                    "traversed_path": menu_path,
                    "invoked_consequential": False,
                    "submenu_items": [],
                },
                execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )
        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=True,
            requires_reinspection=False,
            element_info=elem_d,
            verified_state={
                "operation": "activate_menu_item",
                "activated": True,
                "menu_path": menu_path,
                "activation_pattern": "InvokePattern" if "InvokePattern" in (elem_d.get("supported_patterns") or []) else "TogglePattern",
            },
            execution_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


_HANDLER_REGISTRY: Dict[str, BasePatternHandler] = {
    "discover_windows": DiscoverWindowsHandler(),
    "inspect_window": InspectWindowHandler(),
    "inspect_element": InspectElementHandler(),
    "set_focus": FocusHandler(),
    "invoke_element": InvokePatternHandler(),
    "set_value": ValuePatternHandler(),
    "scroll_vertical": ScrollPatternHandler(),
    "scroll_horizontal": ScrollPatternHandler(),
    "set_scroll_percent": ScrollPatternHandler(),
    "scroll_into_view": ScrollPatternHandler(),
    "get_scroll_state": ScrollPatternHandler(),
    "expand": ExpandCollapsePatternHandler(),
    "collapse": ExpandCollapsePatternHandler(),
    "toggle_expand": ExpandCollapsePatternHandler(),
    "get_expand_state": ExpandCollapsePatternHandler(),
    "set_toggle_state": TogglePatternHandler(),
    "toggle": TogglePatternHandler(),
    "get_toggle_state": TogglePatternHandler(),
    "find_virtualized_item": VirtualizedItemHandler(),
    "realize_virtualized_item": VirtualizedItemHandler(),
    "get_selection": SelectionPatternHandler(),
    "get_selection_capabilities": SelectionPatternHandler(),
    "select_item": SelectionPatternHandler(),
    "add_to_selection": SelectionPatternHandler(),
    "remove_from_selection": SelectionPatternHandler(),
    "select_combobox_item": SelectionPatternHandler(),
    "find_menu_items": MenuPatternHandler(),
    "navigate_menu_path": MenuPatternHandler(),
    "activate_menu_item": MenuPatternHandler(),
}


# ---------------------------------------------------------------------------
# Stage 5 & 6: StateVerifier & ErrorMapper + UIAInteractionEngine
# ---------------------------------------------------------------------------


class StateVerifier:
    """Stage 5: Verify post-op state integrity and enforce untrusted provenance."""

    @staticmethod
    def verify(result: UIAOperationResult) -> UIAOperationResult:
        if result.element_info is not None:
            result.element_info["is_untrusted"] = True
        if result.status == UIAOperationStatus.SUCCESS:
            if not isinstance(result.verified_state, dict):
                return UIAOperationResult(
                    request_id=result.request_id,
                    operation_id=result.operation_id,
                    status=UIAOperationStatus.FAILED,
                    may_have_mutated=result.may_have_mutated,
                    requires_reinspection=True,
                    element_info=result.element_info,
                    error_message="Post-operation StateVerifier missing verified_state",
                    last_known_state=result.last_known_state,
                    execution_ms=result.execution_ms,
                )
        return result


class ErrorMapper:
    """Stage 6: Convert UIAOperationResult / errors to legacy Phase 27A payloads or exceptions."""

    @staticmethod
    def raise_for_result(result: UIAOperationResult, action: str) -> None:
        msg = result.error_message or f"UIA operation '{action}' failed ({result.status.value})"
        if result.status == UIAOperationStatus.INDETERMINATE:
            raise UIAIndeterminateError(result)
        if result.status == UIAOperationStatus.EMERGENCY_STOP:
            raise UIAEmergencyStopError(msg)
        if result.status == UIAOperationStatus.CANCELLED:
            raise UIACancelledError(msg)
        if result.status == UIAOperationStatus.ACCESS_DENIED:
            raise UIASecurityError(msg)
        if result.status == UIAOperationStatus.ELEMENT_NOT_FOUND:
            raise UIAElementNotFoundError(msg)
        if result.status == UIAOperationStatus.AMBIGUOUS_ELEMENT:
            raise UIAAmbiguousLocatorError(msg)
        if result.status == UIAOperationStatus.STALE_ELEMENT:
            raise UIAStaleElementError(msg)
        if result.status == UIAOperationStatus.UNSUPPORTED_PATTERN:
            raise UIAPatternNotSupportedError(msg)
        if result.status == UIAOperationStatus.TARGET_UNAVAILABLE:
            raise UIALocatorError(msg)
        raise UIAError(msg)

    @staticmethod
    def to_legacy_payload(result: UIAOperationResult, *, action: str, hwnd: Optional[int]) -> Any:
        vs = result.verified_state or {}
        if action == "discover_windows":
            return list(vs.get("windows") or [])
        if action == "inspect_window":
            tree = dict(vs.get("tree") or {})
            tree["is_untrusted"] = True
            return tree
        if action == "inspect_element":
            elem = dict(result.element_info or vs.get("element") or {})
            elem["is_untrusted"] = True
            return {
                "success": True,
                "action": "inspect_element",
                "element": elem,
                "is_untrusted": True,
            }
        elem = dict(result.element_info or {})
        if elem:
            elem["is_untrusted"] = True
        return {
            "success": True,
            "action": action,
            "hwnd": int(hwnd) if hwnd is not None else elem.get("hwnd"),
            "element": elem,
            "verified_state": vs,
            "is_untrusted": True,
        }


class UIAInteractionEngine:
    """
    Hybrid 6-stage UIA Interaction Engine.

    Routes live Windows UIA calls through the dedicated supervised MTA worker
    process (`UIAWorkerClient`) while supporting injected mock `UIAAdapter`
    backends for deterministic unit tests.
    """

    def __init__(
        self,
        *,
        worker_client: Optional[UIAWorkerClient] = None,
        adapter: Optional[UIAAdapter] = None,
        emergency_stop: Optional[Any] = None,
        audit_logger: Optional[Any] = None,
        approved_app_names: Optional[Iterable[str]] = None,
    ) -> None:
        self._worker_client = worker_client
        self._adapter = adapter
        self._emergency_stop = emergency_stop
        self._audit_logger = audit_logger
        self._capability_probe = UIACapabilityProbe()
        self.scroll_handler = _HANDLER_REGISTRY["scroll_vertical"]
        self.expand_collapse_handler = _HANDLER_REGISTRY["expand"]
        self.toggle_handler = _HANDLER_REGISTRY["toggle"]
        self.virtualized_handler = _HANDLER_REGISTRY["find_virtualized_item"]
        self.selection_handler = _HANDLER_REGISTRY["select_item"]
        self.menu_handler = _HANDLER_REGISTRY["activate_menu_item"]
        if approved_app_names is not None:
            self._approved_app_names: Set[str] = {
                str(a).lower().strip() for a in approved_app_names if str(a).strip()
            }
        elif adapter is not None:
            self._approved_app_names = set(getattr(adapter, "_approved_app_names", set()) or set())
        else:
            self._approved_app_names = set()

    def _resolve_process_name(self, hwnd: int) -> str:
        """Resolve process executable name for *hwnd* parent-side."""
        if sys.platform != "win32":
            return "unknown"
        try:
            import win32process
            _, pid = win32process.GetWindowThreadProcessId(int(hwnd))
            if pid == 0:
                return "System"
            import psutil
            return psutil.Process(pid).name()
        except Exception:
            return ""

    def _is_process_approved(self, process_name: str) -> bool:
        if not self._approved_app_names:
            return True
        p_name = (process_name or "").lower().strip()
        if not p_name:
            return False
        return any(app in p_name for app in self._approved_app_names)

    def uses_worker(self) -> bool:
        """Return True when real Windows worker execution should be used."""
        if self._worker_client is not None:
            return True
        if sys.platform != "win32":
            return False
        if self._adapter is None:
            return True
        if not getattr(self._adapter, "_available", True):
            return False
        backend = getattr(self._adapter, "_backend", None)
        return backend is None or isinstance(backend, _CtypesUIABackend)

    def _resolve_worker_client(self, emergency_stop: Optional[Any], audit_logger: Optional[Any]) -> UIAWorkerClient:
        if self._worker_client is not None:
            if emergency_stop is not None and getattr(self._worker_client, "_emergency_stop", None) is None:
                self._worker_client._emergency_stop = emergency_stop
            if audit_logger is not None and getattr(self._worker_client, "_audit_logger", None) is None:
                self._worker_client._audit_logger = audit_logger
            return self._worker_client
        return get_shared_worker_client(emergency_stop=emergency_stop, audit_logger=audit_logger)

    def execute_request(
        self,
        request: UIAOperationRequest,
        *,
        auth_context: Optional[AuthContext] = None,
        confirmation_store: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
        emergency_stop: Optional[Any] = None,
        audit_logger: Optional[Any] = None,
        confirmation_validator: Optional[Callable[[Dict[str, Any], UIAOperationRequest], Dict[str, Any]]] = None,
    ) -> UIAOperationResult:
        """Run a validated UIAOperationRequest through Stages 2-6."""
        estop = emergency_stop if emergency_stop is not None else self._emergency_stop
        audit = audit_logger or self._audit_logger

        if request.operation_type not in _HANDLER_REGISTRY:
            raise UIAPatternNotSupportedError(
                f"Operation {request.operation_type!r} is not supported in Phase 27B.1"
            )
        handler = _HANDLER_REGISTRY[request.operation_type]

        # Pre-flight governance checks (parent side)
        if _is_emergency_stop_active(estop):
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.EMERGENCY_STOP,
                may_have_mutated=False,
                requires_reinspection=False,
                error_message="EmergencyStop active",
            )
        if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", lambda: False)():
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.CANCELLED,
                may_have_mutated=False,
                requires_reinspection=False,
                error_message=str(getattr(cancellation_token, "reason", "Cancelled")),
            )

        if self.uses_worker():
            # Enforce parent-side application allowlist before dispatching to worker
            if self._approved_app_names and request.locator.hwnd is not None:
                proc_name = self._resolve_process_name(int(request.locator.hwnd))
                if not self._is_process_approved(proc_name):
                    return UIAOperationResult(
                        request_id=request.request_id,
                        operation_id=request.operation_id,
                        status=UIAOperationStatus.ACCESS_DENIED,
                        may_have_mutated=False,
                        requires_reinspection=False,
                        error_message=(
                            f"Process '{proc_name}' (hwnd {request.locator.hwnd}) is not in "
                            f"approved application allowlist: {sorted(self._approved_app_names)}"
                        ),
                    )

            client = self._resolve_worker_client(estop, audit)
            res = client.execute(
                request,
                auth_context=auth_context,
                confirmation_store=confirmation_store,
                cancellation_token=cancellation_token,
                emergency_stop=estop,
                audit_logger=audit,
                confirmation_validator=confirmation_validator,
            )
            if (
                res.status == UIAOperationStatus.SUCCESS
                and self._approved_app_names
                and request.operation_type == "discover_windows"
                and isinstance(res.verified_state, dict)
            ):
                wins = [
                    w for w in (res.verified_state.get("windows") or [])
                    if self._is_process_approved(str(w.get("process_name") or ""))
                ]
                res.verified_state["windows"] = wins
                res.verified_state["count"] = len(wins)
            return StateVerifier.verify(res)

        # Injected mock-backend UIAAdapter path (Phase 27A unit test compatibility)
        assert self._adapter is not None
        if estop is not None and getattr(self._adapter, "_emergency_stop", None) is None:
            self._adapter._emergency_stop = estop

        if request.operation_type in (
            "invoke_element",
            "set_value",
            "toggle",
            "set_toggle_state",
            "select_item",
            "add_to_selection",
            "remove_from_selection",
            "select_combobox_item",
            "activate_menu_item",
        ):
            # Stage 2: Single-walk element resolution on mock adapter
            hwnd = int(request.locator.hwnd)  # type: ignore[arg-type]
            leg_loc = to_legacy_locator(request.locator)
            resolved = self._adapter.resolve_element(hwnd, leg_loc, cancellation_token=cancellation_token)
            elem_dict = dict(resolved.__dict__)
            elem_dict["is_untrusted"] = True

            # Stage 3: Capability probe (password ban + pattern check)
            if request.operation_type in ("toggle", "set_toggle_state"):
                prep = handler.prepare(elem_dict, request.operation_type, request.arguments)  # type: ignore[attr-defined]
                if not prep.get("supported"):
                    raise UIAPatternNotSupportedError(
                        str(prep.get("reason") or "Element does not support TogglePattern")
                    )
                if prep.get("noop"):
                    res = handler.execute_mock(self._adapter, request, cancellation_token=cancellation_token)
                    return StateVerifier.verify(res)
            else:
                handler.check_capability(elem_dict, request)

            # Parent governance gate BEFORE mock mutation
            if confirmation_validator is not None:
                verdict = confirmation_validator(elem_dict, request)
                if not verdict.get("authorized"):
                    return UIAOperationResult(
                        request_id=request.request_id,
                        operation_id=request.operation_id,
                        status=UIAOperationStatus(
                            verdict.get("status", UIAOperationStatus.CONFIRMATION_REQUIRED.value)
                        ),
                        may_have_mutated=False,
                        requires_reinspection=False,
                        element_info=elem_dict,
                        error_message=str(verdict.get("reason", "Confirmation required")),
                    )

        res = handler.execute_mock(self._adapter, request, cancellation_token=cancellation_token)
        return StateVerifier.verify(res)

    def execute_action(
        self,
        action: str,
        *,
        hwnd: Optional[int] = None,
        locator: Optional[Any] = None,
        arguments: Optional[Dict[str, Any]] = None,
        deadline_ms: int = 5000,
        auth_context: Optional[AuthContext] = None,
        confirmation_store: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
        emergency_stop: Optional[Any] = None,
        audit_logger: Optional[Any] = None,
        confirmation_validator: Optional[Callable[[Dict[str, Any], UIAOperationRequest], Dict[str, Any]]] = None,
    ) -> UIAOperationResult:
        """Full 6-stage pipeline from raw action/args -> UIAOperationResult."""
        request = RequestInterpreter.interpret(
            action,
            hwnd=hwnd,
            locator=locator,
            arguments=arguments,
            deadline_ms=deadline_ms,
        )
        return self.execute_request(
            request,
            auth_context=auth_context,
            confirmation_store=confirmation_store,
            cancellation_token=cancellation_token,
            emergency_stop=emergency_stop,
            audit_logger=audit_logger,
            confirmation_validator=confirmation_validator,
        )

    def execute_manifest(
        self,
        manifest: Any,
        *,
        confirmation_token: Optional[str] = None,
        binding_id: Optional[str] = None,
        plan_id: Optional[str] = None,
        step_id: Optional[str] = None,
        expected_fingerprint: Optional[str] = None,
        confirmation_store: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
        emergency_stop: Optional[Any] = None,
        audit_logger: Optional[Any] = None,
        confirmed_flag: bool = False,
        deadline_ms: int = 5000,
    ) -> Any:
        """Execute an immutable multi-step UIAOperationManifest through this engine."""
        executor = UIAManifestExecutor(self)
        return executor.execute(
            manifest,
            confirmation_token=confirmation_token,
            binding_id=binding_id,
            plan_id=plan_id,
            step_id=step_id,
            expected_fingerprint=expected_fingerprint,
            confirmation_store=confirmation_store,
            cancellation_token=cancellation_token,
            emergency_stop=emergency_stop,
            audit_logger=audit_logger,
            confirmed_flag=confirmed_flag,
            deadline_ms=deadline_ms,
        )


def _matches_expected_state(
    actual: Optional[Dict[str, Any]],
    expected: Optional[Any],
) -> Tuple[bool, str]:
    """Compare verified step state against expected_post_state requirements."""
    if not expected:
        return True, ""
    if not isinstance(actual, dict):
        return False, "Missing verified_state after operation"
    for k, exp_v in expected.items():
        if k not in actual or actual.get(k) != exp_v:
            return False, f"expected_post_state mismatch for {k!r}: expected {exp_v!r}, got {actual.get(k)!r}"
    return True, ""


class UIAManifestExecutor:
    """
    Governed sequential runtime orchestrator for immutable UIAOperationManifests.

    Security invariants:
      - Manifest integrity, risk floors, boundaries, and TTL are re-validated before
        and during execution.
      - Single-use DurableConfirmationStore token binds to `manifest.compute_fingerprint()`
        and is consumed atomically in the parent BEFORE dispatching any step of a
        consequential manifest.
      - Worker process never sees confirmation tokens or parent AuthContext; every
        consequential step STILL goes through the two-phase PREPARED -> MUTATION_PERMIT
        target-identity verification gate.
      - Never retries an INDETERMINATE step and never falsely claims rollback.
    """

    def __init__(self, engine: UIAInteractionEngine) -> None:
        self._engine = engine

    def execute(
        self,
        manifest: Any,
        *,
        confirmation_token: Optional[str] = None,
        binding_id: Optional[str] = None,
        plan_id: Optional[str] = None,
        step_id: Optional[str] = None,
        expected_fingerprint: Optional[str] = None,
        confirmation_store: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
        emergency_stop: Optional[Any] = None,
        audit_logger: Optional[Any] = None,
        confirmed_flag: bool = False,
        deadline_ms: int = 5000,
    ) -> Any:
        from core.durable_confirmation_store import ConsumeOutcome, DurableConfirmationStore
        from core.uia_manifest import (
            UIAManifestExecutionResult,
            UIAManifestStepResult,
            UIAOperationManifest,
            canonical_step_risk,
        )

        t0 = time.perf_counter()
        if not isinstance(manifest, UIAOperationManifest):
            manifest = UIAOperationManifest.from_dict(manifest)
        manifest.validate()

        manifest_fp = manifest.compute_fingerprint()
        approved_seq = tuple(s.operation_type for s in manifest.steps)
        estop = emergency_stop if emergency_stop is not None else self._engine._emergency_stop
        audit = audit_logger or self._engine._audit_logger

        # Pre-flight EmergencyStop & CancellationToken checks
        if _is_emergency_stop_active(estop):
            if audit is not None:
                try:
                    audit.log_emergency_stop(action="execute_manifest", reason="EmergencyStop active before manifest")
                except Exception:
                    pass
            return UIAManifestExecutionResult(
                manifest_id=manifest.manifest_id,
                plan_id=manifest.plan_id,
                manifest_fingerprint=manifest_fp,
                overall_status=UIAOperationStatus.EMERGENCY_STOP,
                may_have_mutated=False,
                requires_reinspection=False,
                total_steps=len(manifest.steps),
                approved_sequence=approved_seq,
                error_message="EmergencyStop active before manifest execution",
                execution_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", lambda: False)():
            reason = str(getattr(cancellation_token, "reason", "Cancelled before manifest execution"))
            if audit is not None:
                try:
                    audit.log_cancellation(action="execute_manifest", reason=reason)
                except Exception:
                    pass
            return UIAManifestExecutionResult(
                manifest_id=manifest.manifest_id,
                plan_id=manifest.plan_id,
                manifest_fingerprint=manifest_fp,
                overall_status=UIAOperationStatus.CANCELLED,
                may_have_mutated=False,
                requires_reinspection=False,
                total_steps=len(manifest.steps),
                approved_sequence=approved_seq,
                error_message=reason,
                execution_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # Validate manifest expiry BEFORE execution
        if manifest.is_expired():
            if audit is not None:
                try:
                    audit.log_auth_denied(
                        action="execute_manifest",
                        reason="manifest_expired",
                        token_value=confirmation_token or binding_id,
                        fingerprint=manifest_fp,
                    )
                except Exception:
                    pass
            return UIAManifestExecutionResult(
                manifest_id=manifest.manifest_id,
                plan_id=manifest.plan_id,
                manifest_fingerprint=manifest_fp,
                overall_status=UIAOperationStatus.ACCESS_DENIED,
                may_have_mutated=False,
                requires_reinspection=False,
                total_steps=len(manifest.steps),
                approved_sequence=approved_seq,
                error_message="Manifest expired; fresh inspection and durable approval required",
                execution_ms=(time.perf_counter() - t0) * 1000.0,
            )

        tok = confirmation_token or binding_id
        # Validate optional caller-supplied fingerprint match
        if expected_fingerprint is not None and not hmac.compare_digest(str(expected_fingerprint), manifest_fp):
            if audit is not None:
                try:
                    audit.log_auth_denied(
                        action="execute_manifest",
                        reason="manifest_fingerprint_mismatch",
                        token_value=str(tok or ""),
                        fingerprint=manifest_fp,
                    )
                except Exception:
                    pass
            raise UIASecurityError("Manifest fingerprint mismatch — manifest modified after approval")

        if manifest.requires_confirmation:
            if not tok:
                if audit is not None:
                    try:
                        audit.log_auth_request(
                            action="execute_manifest",
                            risk_level=manifest.overall_risk_level,
                            fingerprint=manifest_fp,
                            request_id=manifest.manifest_id,
                        )
                        if confirmed_flag:
                            audit.log_auth_denied(
                                action="execute_manifest",
                                reason="boolean_confirmation_disabled_durable_required",
                                fingerprint=manifest_fp,
                            )
                    except Exception:
                        pass
                return UIAManifestExecutionResult(
                    manifest_id=manifest.manifest_id,
                    plan_id=manifest.plan_id,
                    manifest_fingerprint=manifest_fp,
                    overall_status=UIAOperationStatus.CONFIRMATION_REQUIRED,
                    may_have_mutated=False,
                    requires_reinspection=False,
                    total_steps=len(manifest.steps),
                    approved_sequence=approved_seq,
                    error_message="Manifest contains consequential actions and requires durable confirmation",
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )

            if plan_id is not None and str(plan_id) != manifest.plan_id:
                if audit is not None:
                    try:
                        audit.log_auth_denied(
                            action="execute_manifest",
                            reason="manifest_plan_id_mismatch",
                            token_value=str(tok),
                            fingerprint=manifest_fp,
                        )
                    except Exception:
                        pass
                raise UIASecurityError("Confirmation plan_id does not match manifest.plan_id")

            eff_plan_id = manifest.plan_id
            eff_step_id = str(step_id or manifest.manifest_id)
            store = confirmation_store if confirmation_store is not None else DurableConfirmationStore()
            outcome = store.consume(
                binding_id=str(tok),
                plan_id=eff_plan_id,
                step_id=eff_step_id,
                operation_fingerprint=manifest_fp,
            )
            if outcome == ConsumeOutcome.FINGERPRINT_MISMATCH:
                if audit is not None:
                    try:
                        audit.log_auth_denied(
                            action="execute_manifest",
                            reason="durable_manifest_fingerprint_mismatch",
                            token_value=str(tok),
                            fingerprint=manifest_fp,
                        )
                    except Exception:
                        pass
                raise UIASecurityError(
                    "Manifest confirmation fingerprint mismatch — steps, order, or parameters tampered"
                )
            if outcome != ConsumeOutcome.CONSUMED:
                if audit is not None:
                    try:
                        audit.log_auth_denied(
                            action="execute_manifest",
                            reason=f"manifest_confirmation_rejected:{outcome.value}",
                            token_value=str(tok),
                            fingerprint=manifest_fp,
                        )
                    except Exception:
                        pass
                return UIAManifestExecutionResult(
                    manifest_id=manifest.manifest_id,
                    plan_id=manifest.plan_id,
                    manifest_fingerprint=manifest_fp,
                    overall_status=UIAOperationStatus.ACCESS_DENIED,
                    may_have_mutated=False,
                    requires_reinspection=False,
                    total_steps=len(manifest.steps),
                    approved_sequence=approved_seq,
                    error_message=f"Manifest confirmation rejected: {outcome.value}",
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )

            if audit is not None:
                try:
                    audit.log_auth_granted(
                        action="execute_manifest",
                        token_value=str(tok),
                        fingerprint=manifest_fp,
                        plan_id=eff_plan_id,
                        step_id=eff_step_id,
                    )
                except Exception:
                    pass

        if audit is not None:
            try:
                audit.log_exec_start(
                    action="execute_manifest",
                    fingerprint=manifest_fp,
                )
            except Exception:
                pass

        completed_results: List[UIAManifestStepResult] = []
        any_prior_mutation = False

        for step in manifest.steps:
            # Verify runtime expiry & integrity before every step
            if manifest.compute_fingerprint() != manifest_fp:
                raise UIASecurityError("Manifest integrity mutated during execution")

            if manifest.is_expired():
                return UIAManifestExecutionResult(
                    manifest_id=manifest.manifest_id,
                    plan_id=manifest.plan_id,
                    manifest_fingerprint=manifest_fp,
                    overall_status=UIAOperationStatus.TIMEOUT,
                    may_have_mutated=any_prior_mutation,
                    requires_reinspection=any_prior_mutation,
                    total_steps=len(manifest.steps),
                    approved_sequence=approved_seq,
                    completed_steps=tuple(completed_results),
                    failed_step_index=step.step_index,
                    partial_completion=len(completed_results) > 0,
                    rollback_performed=False,
                    error_message=f"Manifest expired before step {step.step_index} ({step.operation_type})",
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )

            if _is_emergency_stop_active(estop):
                return UIAManifestExecutionResult(
                    manifest_id=manifest.manifest_id,
                    plan_id=manifest.plan_id,
                    manifest_fingerprint=manifest_fp,
                    overall_status=UIAOperationStatus.EMERGENCY_STOP,
                    may_have_mutated=any_prior_mutation,
                    requires_reinspection=any_prior_mutation,
                    total_steps=len(manifest.steps),
                    approved_sequence=approved_seq,
                    completed_steps=tuple(completed_results),
                    failed_step_index=step.step_index,
                    partial_completion=len(completed_results) > 0,
                    rollback_performed=False,
                    error_message=f"EmergencyStop tripped before step {step.step_index} ({step.operation_type})",
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )

            if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", lambda: False)():
                return UIAManifestExecutionResult(
                    manifest_id=manifest.manifest_id,
                    plan_id=manifest.plan_id,
                    manifest_fingerprint=manifest_fp,
                    overall_status=UIAOperationStatus.CANCELLED,
                    may_have_mutated=any_prior_mutation,
                    requires_reinspection=any_prior_mutation,
                    total_steps=len(manifest.steps),
                    approved_sequence=approved_seq,
                    completed_steps=tuple(completed_results),
                    failed_step_index=step.step_index,
                    partial_completion=len(completed_results) > 0,
                    rollback_performed=False,
                    error_message=f"Cancelled before step {step.step_index} ({step.operation_type})",
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )

            step_locator = step.get_locator()
            step_hwnd = step_locator.hwnd if step_locator is not None else None
            step_args = step.get_arguments()

            if step.operation_type != "discover_windows" and step_locator is None:
                return UIAManifestExecutionResult(
                    manifest_id=manifest.manifest_id,
                    plan_id=manifest.plan_id,
                    manifest_fingerprint=manifest_fp,
                    overall_status=UIAOperationStatus.FAILED,
                    may_have_mutated=any_prior_mutation,
                    requires_reinspection=any_prior_mutation,
                    total_steps=len(manifest.steps),
                    approved_sequence=approved_seq,
                    completed_steps=tuple(completed_results),
                    failed_step_index=step.step_index,
                    partial_completion=len(completed_results) > 0,
                    rollback_performed=False,
                    error_message=f"Manifest step {step.step_index} ({step.operation_type}) missing structured locator",
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )

            def _make_step_validator(bound_step: Any, bound_loc: Optional[UIALocator], bound_args: Dict[str, Any]):
                def _validate_step_at_prepared(elem_info: Dict[str, Any], _req_obj: Any) -> Dict[str, Any]:
                    if _is_emergency_stop_active(estop):
                        return {
                            "authorized": False,
                            "status": UIAOperationStatus.EMERGENCY_STOP.value,
                            "reason": "EmergencyStop active at manifest step PREPARED gate",
                        }
                    if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", lambda: False)():
                        return {
                            "authorized": False,
                            "status": UIAOperationStatus.CANCELLED.value,
                            "reason": "Cancelled at manifest step PREPARED gate",
                        }
                    if bool(elem_info.get("is_password", False)):
                        return {
                            "authorized": False,
                            "status": UIAOperationStatus.ACCESS_DENIED.value,
                            "reason": "Password control prohibited by manifest security boundary",
                        }
                    op_low = str(bound_step.operation_type or "").lower()
                    args_dict = bound_args or {}
                    is_scoped_selection = (
                        op_low in ("select_combobox_item", "select_item", "add_to_selection", "remove_from_selection")
                        and any(args_dict.get(k) is not None for k in ("item_name", "target_name", "target_automation_id", "index"))
                        and isinstance(elem_info.get("selection_container"), dict)
                    )
                    menu_path_arg = (
                        [str(s).strip() for s in (args_dict.get("menu_path") or []) if str(s).strip()]
                        if isinstance(args_dict.get("menu_path"), list)
                        else []
                    )
                    is_scoped_menu = op_low == "activate_menu_item" and bool(menu_path_arg)
                    if bound_loc is not None:
                        if bound_loc.hwnd is not None and int(elem_info.get("hwnd") or 0) != int(bound_loc.hwnd):
                            return {
                                "authorized": False,
                                "status": UIAOperationStatus.ACCESS_DENIED.value,
                                "reason": "Resolved element HWND mismatch against approved manifest step",
                            }
                        resolved_aid = str(elem_info.get("automation_id") or "")
                        if is_scoped_menu:
                            resolved_path = elem_info.get("menu_path")
                            leaf_want = menu_path_arg[-1]
                            leaf_raw_name = str(elem_info.get("name") or "").strip()
                            leaf_clean_name = leaf_raw_name.replace("&", "").strip()
                            if (
                                str(elem_info.get("control_type") or "").lower() != "menuitem"
                                or resolved_path != menu_path_arg
                                or (
                                    leaf_want != leaf_raw_name and leaf_want != leaf_clean_name and leaf_want != resolved_aid
                                )
                            ):
                                return {
                                    "authorized": False,
                                    "status": UIAOperationStatus.ACCESS_DENIED.value,
                                    "reason": "Resolved menu leaf drifted from approved menu_path",
                                }
                        elif bound_loc.automation_id:
                            container_aid = str((elem_info.get("selection_container") or {}).get("automation_id") or "")
                            if is_scoped_selection:
                                target_aid_arg = args_dict.get("target_automation_id")
                                if target_aid_arg and resolved_aid != str(target_aid_arg):
                                    return {
                                        "authorized": False,
                                        "status": UIAOperationStatus.ACCESS_DENIED.value,
                                        "reason": "Resolved selection item automation_id drifted from target_automation_id",
                                    }
                                if resolved_aid != bound_loc.automation_id and container_aid != bound_loc.automation_id:
                                    return {
                                        "authorized": False,
                                        "status": UIAOperationStatus.ACCESS_DENIED.value,
                                        "reason": "Resolved automation_id drifted from approved manifest step",
                                    }
                            elif resolved_aid != bound_loc.automation_id:
                                return {
                                    "authorized": False,
                                    "status": UIAOperationStatus.ACCESS_DENIED.value,
                                    "reason": "Resolved automation_id drifted from approved manifest step",
                                }
                        if bound_loc.pid is not None and int(elem_info.get("process_id") or 0) != int(bound_loc.pid):
                            return {
                                "authorized": False,
                                "status": UIAOperationStatus.TARGET_UNAVAILABLE.value,
                                "reason": "Target PID changed/reused since manifest approval",
                            }
                        if bound_loc.process_name:
                            actual_pname = str(elem_info.get("process_name") or "").lower()
                            if actual_pname and actual_pname != bound_loc.process_name.lower():
                                return {
                                    "authorized": False,
                                    "status": UIAOperationStatus.TARGET_UNAVAILABLE.value,
                                    "reason": "Target process_name changed since manifest approval",
                                }
                        if (
                            not is_scoped_selection
                            and not is_scoped_menu
                            and bound_loc.runtime_id
                            and elem_info.get("runtime_id") is not None
                        ):
                            if list(elem_info.get("runtime_id") or []) != list(bound_loc.runtime_id):
                                return {
                                    "authorized": False,
                                    "status": UIAOperationStatus.STALE_ELEMENT.value,
                                    "reason": "Target runtime_id drifted since manifest approval",
                                }
                    pre_ok, pre_err = _matches_expected_state(elem_info, bound_step.expected_pre_state)
                    if not pre_ok:
                        return {
                            "authorized": False,
                            "status": UIAOperationStatus.FAILED.value,
                            "reason": f"Pre-state mismatch: {pre_err}",
                        }
                    return {"authorized": True, "fingerprint": manifest_fp}
                return _validate_step_at_prepared

            is_step_consequential = (
                canonical_step_risk(step.operation_type) in ("DANGEROUS", "CRITICAL")
                or step.risk_level in ("DANGEROUS", "CRITICAL")
            )
            step_validator = _make_step_validator(step, step_locator, step_args) if is_step_consequential else None

            try:
                step_res: UIAOperationResult = self._engine.execute_action(
                    step.operation_type,
                    hwnd=step_hwnd,
                    locator=step_locator,
                    arguments=step_args,
                    deadline_ms=deadline_ms,
                    cancellation_token=cancellation_token,
                    emergency_stop=estop,
                    audit_logger=audit,
                    confirmation_validator=step_validator,
                )
            except Exception as step_exc:
                step_is_indet = isinstance(step_exc, UIAIndeterminateError)
                final_stat = (
                    UIAOperationStatus.INDETERMINATE
                    if step_is_indet
                    else UIAOperationStatus.FAILED
                )
                return UIAManifestExecutionResult(
                    manifest_id=manifest.manifest_id,
                    plan_id=manifest.plan_id,
                    manifest_fingerprint=manifest_fp,
                    overall_status=final_stat,
                    may_have_mutated=any_prior_mutation or step_is_indet,
                    requires_reinspection=any_prior_mutation or step_is_indet,
                    total_steps=len(manifest.steps),
                    approved_sequence=approved_seq,
                    completed_steps=tuple(completed_results),
                    failed_step_index=step.step_index,
                    partial_completion=len(completed_results) > 0,
                    rollback_performed=False,
                    error_message=str(step_exc),
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )

            if step_res.may_have_mutated:
                any_prior_mutation = True

            if step_res.status != UIAOperationStatus.SUCCESS:
                out_status = step_res.status
                return UIAManifestExecutionResult(
                    manifest_id=manifest.manifest_id,
                    plan_id=manifest.plan_id,
                    manifest_fingerprint=manifest_fp,
                    overall_status=out_status,
                    may_have_mutated=any_prior_mutation or step_res.may_have_mutated,
                    requires_reinspection=(
                        any_prior_mutation
                        or step_res.requires_reinspection
                        or out_status == UIAOperationStatus.INDETERMINATE
                    ),
                    total_steps=len(manifest.steps),
                    approved_sequence=approved_seq,
                    completed_steps=tuple(completed_results),
                    failed_step_index=step.step_index,
                    partial_completion=len(completed_results) > 0,
                    rollback_performed=False,
                    error_message=step_res.error_message or f"Step {step.step_index} failed ({out_status.value})",
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )

            post_ok, post_err = _matches_expected_state(step_res.verified_state, step.expected_post_state)
            if not post_ok:
                return UIAManifestExecutionResult(
                    manifest_id=manifest.manifest_id,
                    plan_id=manifest.plan_id,
                    manifest_fingerprint=manifest_fp,
                    overall_status=UIAOperationStatus.FAILED,
                    may_have_mutated=True,
                    requires_reinspection=True,
                    total_steps=len(manifest.steps),
                    approved_sequence=approved_seq,
                    completed_steps=tuple(completed_results),
                    failed_step_index=step.step_index,
                    partial_completion=len(completed_results) > 0,
                    rollback_performed=False,
                    error_message=f"Step {step.step_index} post-verification failed: {post_err}",
                    execution_ms=(time.perf_counter() - t0) * 1000.0,
                )

            completed_results.append(
                UIAManifestStepResult(
                    step_index=step.step_index,
                    step_id=step.step_id,
                    operation_type=step.operation_type,
                    status=step_res.status,
                    may_have_mutated=step_res.may_have_mutated,
                    requires_reinspection=step_res.requires_reinspection,
                    verified_state=step_res.verified_state,
                    execution_ms=step_res.execution_ms or 0.0,
                )
            )

        if audit is not None:
            try:
                audit.log_exec_success(
                    action="execute_manifest",
                    outcome_summary=f"completed:{len(completed_results)}/{len(manifest.steps)}",
                    fingerprint=manifest_fp,
                )
            except Exception:
                pass

        return UIAManifestExecutionResult(
            manifest_id=manifest.manifest_id,
            plan_id=manifest.plan_id,
            manifest_fingerprint=manifest_fp,
            overall_status=UIAOperationStatus.SUCCESS,
            may_have_mutated=any_prior_mutation,
            requires_reinspection=False,
            total_steps=len(manifest.steps),
            approved_sequence=approved_seq,
            completed_steps=tuple(completed_results),
            failed_step_index=None,
            partial_completion=False,
            rollback_performed=False,
            execution_ms=(time.perf_counter() - t0) * 1000.0,
        )


__all__ = [
    "BasePatternHandler",
    "DiscoverWindowsHandler",
    "ErrorMapper",
    "ExpandCollapsePatternHandler",
    "FocusHandler",
    "InspectElementHandler",
    "InspectWindowHandler",
    "InvokePatternHandler",
    "MenuPatternHandler",
    "OPERATION_RISK_LEVEL",
    "PHASE27B1_ALLOWED_OPERATIONS",
    "PHASE27B2_ALLOWED_OPERATIONS",
    "PHASE27B3_ALLOWED_OPERATIONS",
    "SelectionPatternHandler",
    "VirtualizedItemHandler",
    "RequestInterpreter",
    "ScrollPatternHandler",
    "StateVerifier",
    "TogglePatternHandler",
    "UIAInteractionEngine",
    "UIAManifestExecutor",
    "ValuePatternHandler",
    "get_operation_risk",
    "get_shared_worker_client",
    "legacy_element_from_dict",
    "parse_scroll_amount",
    "parse_toggle_state",
    "shutdown_shared_worker_client",
    "to_contract_locator",
    "to_legacy_locator",
    "validate_scroll_percent",
]
