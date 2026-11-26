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
from core.uia_com_defs import UIACapabilityProbe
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

log = logging.getLogger("nemo.uia_engine")


# Only Phase 27A parity operations are permitted in Phase 27B.1.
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

_OPERATION_PATTERN_MAP: Dict[str, UIAPatternType] = {
    "discover_windows": UIAPatternType.NONE,
    "inspect_window": UIAPatternType.NONE,
    "inspect_element": UIAPatternType.NONE,
    "set_focus": UIAPatternType.FOCUS,
    "invoke_element": UIAPatternType.INVOKE,
    "set_value": UIAPatternType.VALUE,
}

_REQUIRED_PATTERN_NAME: Dict[str, Optional[str]] = {
    "discover_windows": None,
    "inspect_window": None,
    "inspect_element": None,
    "set_focus": None,
    "invoke_element": "InvokePattern",
    "set_value": "ValuePattern",
}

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
        if norm not in PHASE27B1_ALLOWED_OPERATIONS:
            raise UIAPatternNotSupportedError(
                f"UIA operation {norm!r} is outside Phase 27B.1 supported parity operations"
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

        if norm in ("inspect_window", "inspect_element", "set_focus", "invoke_element", "set_value"):
            if contract_loc.hwnd is None:
                raise UIALocatorError(f"{norm} requires target 'hwnd'")

        if norm in ("inspect_element", "set_focus", "invoke_element", "set_value"):
            if not contract_loc.is_specific_enough():
                raise UIALocatorError(
                    f"Locator for {norm} is too vague — specify automation_id, runtime_id, "
                    "or (hwnd/pid + name/control_type+class_name)"
                )

        if norm == "set_value":
            if "value" not in req_args or req_args["value"] is None:
                raise UIAContractError("set_value requires non-None 'value'")
            req_args["value"] = str(req_args["value"])

        if norm == "inspect_window":
            max_depth = int(req_args.get("max_depth", 5))
            req_args["max_depth"] = max(1, min(max_depth, 8))

        if norm == "discover_windows" and "max_count" in req_args:
            req_args["max_count"] = max(1, min(int(req_args["max_count"]), 50))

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


_HANDLER_REGISTRY: Dict[str, BasePatternHandler] = {
    "discover_windows": DiscoverWindowsHandler(),
    "inspect_window": InspectWindowHandler(),
    "inspect_element": InspectElementHandler(),
    "set_focus": FocusHandler(),
    "invoke_element": InvokePatternHandler(),
    "set_value": ValuePatternHandler(),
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

        if request.operation_type in ("invoke_element", "set_value"):
            # Stage 2: Single-walk element resolution on mock adapter
            hwnd = int(request.locator.hwnd)  # type: ignore[arg-type]
            leg_loc = to_legacy_locator(request.locator)
            resolved = self._adapter.resolve_element(hwnd, leg_loc, cancellation_token=cancellation_token)
            elem_dict = dict(resolved.__dict__)
            elem_dict["is_untrusted"] = True

            # Stage 3: Capability probe (password ban + pattern check)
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


__all__ = [
    "BasePatternHandler",
    "DiscoverWindowsHandler",
    "ErrorMapper",
    "FocusHandler",
    "InspectElementHandler",
    "InspectWindowHandler",
    "InvokePatternHandler",
    "PHASE27B1_ALLOWED_OPERATIONS",
    "RequestInterpreter",
    "StateVerifier",
    "UIAInteractionEngine",
    "ValuePatternHandler",
    "get_shared_worker_client",
    "legacy_element_from_dict",
    "shutdown_shared_worker_client",
    "to_contract_locator",
    "to_legacy_locator",
]
