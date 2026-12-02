"""
core/uia_contracts.py
=====================
NEMO Phase 27B.1 — Core UI Automation Contracts and IPC-Safe Data Models.

Defines the strict boundary between NEMO's authoritative parent process
(governance, DurableConfirmationStore, EmergencyStop, UIAAuditLogger) and
the untrusted out-of-process COM MTA worker.

Security & correctness invariants:
  - UIAOperationRequest is immutable and strictly JSON-serializable.
  - AuthContext, CancellationToken, EmergencyStop, DurableConfirmationStore,
    AuditLog, SkillContext, and raw COM pointers NEVER cross IPC.
  - UIALocator defaults to require_unique=True (never silently picks first match).
  - UIAOperationResult enforces:
      * status == INDETERMINATE => may_have_mutated is True
      * status == SUCCESS => verified_state is populated
  - All element_info payloads from UIA are tagged as untrusted content.
"""

from __future__ import annotations

import ctypes
import json
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple, Union


PROTOCOL_VERSION: str = "27b1"
MAX_ARGUMENT_BYTES: int = 65_536
MAX_ARGUMENT_KEYS: int = 32
MAX_DEADLINE_MS: int = 120_000
MIN_DEADLINE_MS: int = 50
MAX_STRING_FIELD_LEN: int = 500
MAX_RUNTIME_ID_LEN: int = 64
MAX_LOCATOR_DEPTH: int = 4


class UIAContractError(ValueError):
    """Raised when a UIA contract fails validation or invariant enforcement."""


class UIAIPCSerializationError(UIAContractError):
    """Raised when a forbidden parent-only or runtime object is serialized."""


class UIAPatternType(str, Enum):
    """Centralized UIA pattern identifiers supported or stubbed in Phase 27B."""

    NONE = "none"  # Discovery / tree inspection / property-only ops
    INVOKE = "invoke"
    VALUE = "value"
    FOCUS = "focus"

    # Future stubs (Phase 27B.2 - 27B.5 — not implemented in 27B.1)
    SELECTION = "selection"
    SELECTION_ITEM = "selection_item"
    SCROLL = "scroll"
    SCROLL_ITEM = "scroll_item"
    EXPAND_COLLAPSE = "expand_collapse"
    TOGGLE = "toggle"
    GRID = "grid"
    GRID_ITEM = "grid_item"
    TABLE = "table"
    TABLE_ITEM = "table_item"
    ITEM_CONTAINER = "item_container"
    VIRTUALIZED_ITEM = "virtualized_item"


class UIAOperationStatus(str, Enum):
    """Normalized outcome statuses for UIA operations."""

    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    UNSUPPORTED_PATTERN = "UNSUPPORTED_PATTERN"
    ELEMENT_NOT_FOUND = "ELEMENT_NOT_FOUND"
    AMBIGUOUS_ELEMENT = "AMBIGUOUS_ELEMENT"
    STALE_ELEMENT = "STALE_ELEMENT"
    ACCESS_DENIED = "ACCESS_DENIED"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    CANCELLED = "CANCELLED"
    EMERGENCY_STOP = "EMERGENCY_STOP"
    TIMEOUT = "TIMEOUT"
    INDETERMINATE = "INDETERMINATE"
    TARGET_UNAVAILABLE = "TARGET_UNAVAILABLE"


class MutationDispatchState(str, Enum):
    """Parent-tracked operation lifecycle states across the worker dispatch handshake."""

    RECEIVED = "RECEIVED"
    VALIDATED = "VALIDATED"
    PREPARED = "PREPARED"
    AUTHORIZED = "AUTHORIZED"
    MUTATION_DISPATCH_ARMED = "MUTATION_DISPATCH_ARMED"
    MUTATION_DISPATCHED = "MUTATION_DISPATCHED"
    COM_RETURNED = "COM_RETURNED"
    STATE_VERIFIED = "STATE_VERIFIED"
    COMPLETED = "COMPLETED"


# Pre-dispatch states where a failure guarantees no COM mutation occurred.
PRE_MUTATION_STATES = frozenset({
    MutationDispatchState.RECEIVED.value,
    MutationDispatchState.VALIDATED.value,
    MutationDispatchState.PREPARED.value,
    MutationDispatchState.AUTHORIZED.value,
    MutationDispatchState.MUTATION_DISPATCH_ARMED.value,
})

# Post-dispatch states where worker death or timeout MUST yield INDETERMINATE.
POST_MUTATION_ARMED_STATES = frozenset({
    MutationDispatchState.MUTATION_DISPATCHED.value,
    MutationDispatchState.COM_RETURNED.value,
    MutationDispatchState.STATE_VERIFIED.value,
})


_FORBIDDEN_TYPE_NAMES = frozenset({
    "AuthContext",
    "CancellationToken",
    "EmergencyStop",
    "DurableConfirmationStore",
    "AuditLog",
    "UIAAuditLogger",
    "SkillContext",
    "LiveAuthHandle",
    "WorkScope",
})

_FORBIDDEN_ARG_KEYS = frozenset({
    "auth_context",
    "auth",
    "cancellation_token",
    "emergency_stop",
    "confirmation_store",
    "audit_log",
    "audit_logger",
    "skill_context",
    "com_ptr",
    "element_ptr",
    "uia_root",
    "confirmation_token",
    "binding_id",
})


def _is_forbidden_runtime_object(obj: Any) -> bool:
    """Return True if *obj* is a parent-only governance object or raw ctypes pointer."""
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return False
    if isinstance(obj, (ctypes._SimpleCData, ctypes.Array, ctypes.Structure, ctypes.Union)):
        return True
    if type(obj).__name__ in _FORBIDDEN_TYPE_NAMES:
        return True
    # Catch ctypes POINTER(...) instances
    if hasattr(obj, "contents") and hasattr(obj, "_type_"):
        return True
    return False


def _validate_json_value(value: Any, *, depth: int = 0, path: str = "value") -> Any:
    """Validate that *value* contains only bounded JSON-serializable primitives."""
    if depth > 6:
        raise UIAIPCSerializationError(f"Nested depth exceeded in {path}")
    if _is_forbidden_runtime_object(value):
        raise UIAIPCSerializationError(
            f"Forbidden runtime/governance object at {path}: {type(value).__name__}"
        )
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (list, tuple)):
        if len(value) > 256:
            raise UIAContractError(f"List too large at {path}: {len(value)}")
        return [
            _validate_json_value(item, depth=depth + 1, path=f"{path}[{idx}]")
            for idx, item in enumerate(value)
        ]
    if isinstance(value, dict):
        if len(value) > MAX_ARGUMENT_KEYS:
            raise UIAContractError(f"Too many keys at {path}: {len(value)}")
        out: Dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise UIAIPCSerializationError(f"Non-string dict key at {path}: {type(k).__name__}")
            if k.lower() in _FORBIDDEN_ARG_KEYS:
                raise UIAIPCSerializationError(f"Forbidden governance/IPC key in {path}: {k!r}")
            out[k] = _validate_json_value(v, depth=depth + 1, path=f"{path}.{k}")
        return out
    raise UIAIPCSerializationError(
        f"Non-JSON-serializable type at {path}: {type(value).__name__}"
    )


def _check_optional_str(val: Any, field_name: str, max_len: int = MAX_STRING_FIELD_LEN) -> Optional[str]:
    if val is None:
        return None
    if not isinstance(val, str):
        raise UIAContractError(f"{field_name} must be a string or None, got {type(val).__name__}")
    if len(val) > max_len:
        raise UIAContractError(f"{field_name} exceeds max length {max_len}")
    return val


def _check_optional_int(val: Any, field_name: str) -> Optional[int]:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int):
        raise UIAContractError(f"{field_name} must be an integer or None, got {type(val).__name__}")
    return val


@dataclass
class UIALocator:
    """
    Serializable, unambiguous UI element locator.

    Extends Phase 27A UIALocator with runtime_id, parent_scope, process_name,
    expected_window_title, and explicit require_unique=True default.
    """

    hwnd: Optional[int] = None
    pid: Optional[int] = None
    process_name: Optional[str] = None
    expected_window_title: Optional[str] = None
    automation_id: Optional[str] = None
    control_type: Optional[Union[int, str]] = None
    element_name: Optional[str] = None
    class_name: Optional[str] = None
    parent_scope: Optional["UIALocator"] = None
    index: Optional[int] = None
    runtime_id: Optional[List[int]] = None
    require_unique: bool = True

    def __post_init__(self) -> None:
        self.hwnd = _check_optional_int(self.hwnd, "hwnd")
        self.pid = _check_optional_int(self.pid, "pid")
        self.process_name = _check_optional_str(self.process_name, "process_name")
        self.expected_window_title = _check_optional_str(
            self.expected_window_title, "expected_window_title"
        )
        self.automation_id = _check_optional_str(self.automation_id, "automation_id")
        self.element_name = _check_optional_str(self.element_name, "element_name")
        self.class_name = _check_optional_str(self.class_name, "class_name")
        if self.control_type is not None:
            if isinstance(self.control_type, bool) or not isinstance(self.control_type, (int, str)):
                raise UIAContractError(
                    f"control_type must be int, str, or None, got {type(self.control_type).__name__}"
                )
            if isinstance(self.control_type, str) and len(self.control_type) > MAX_STRING_FIELD_LEN:
                raise UIAContractError("control_type string exceeds max length")
        if self.index is not None:
            idx = _check_optional_int(self.index, "index")
            if idx is not None and idx < 0:
                raise UIAContractError(f"index must be >= 0, got {idx}")
        if not isinstance(self.require_unique, bool):
            raise UIAContractError("require_unique must be a bool")
        if self.runtime_id is not None:
            if not isinstance(self.runtime_id, list) or len(self.runtime_id) > MAX_RUNTIME_ID_LEN:
                raise UIAContractError("runtime_id must be a bounded list of integers")
            cleaned_rid: List[int] = []
            for item in self.runtime_id:
                if isinstance(item, bool) or not isinstance(item, int):
                    raise UIAContractError("runtime_id items must be integers")
                cleaned_rid.append(int(item))
            self.runtime_id = cleaned_rid
        if self.parent_scope is not None:
            if not isinstance(self.parent_scope, UIALocator):
                raise UIAContractError("parent_scope must be a UIALocator")
            depth = 0
            cur = self.parent_scope
            while cur is not None:
                depth += 1
                if depth > MAX_LOCATOR_DEPTH:
                    raise UIAContractError(f"parent_scope depth exceeds {MAX_LOCATOR_DEPTH}")
                cur = cur.parent_scope

    # Phase 27A compatibility aliases
    @property
    def process_id(self) -> Optional[int]:
        return self.pid

    @property
    def name(self) -> Optional[str]:
        return self.element_name

    def is_specific_enough(self) -> bool:
        """
        Return True if locator is specific enough to avoid unbounded desktop scans.
        Matches Phase 27A semantics while also supporting runtime_id.
        """
        if self.runtime_id:
            return True
        if self.automation_id:
            return True
        if self.element_name and (self.hwnd is not None or self.pid is not None):
            return True
        if self.control_type is not None and self.class_name and (self.hwnd is not None or self.pid is not None):
            return True
        return False

    def to_dict(self) -> Dict[str, Any]:
        """Serialize locator to a plain JSON-safe dict (no COM pointers)."""
        return {
            "hwnd": self.hwnd,
            "pid": self.pid,
            "process_name": self.process_name,
            "expected_window_title": self.expected_window_title,
            "automation_id": self.automation_id,
            "control_type": self.control_type,
            "element_name": self.element_name,
            "class_name": self.class_name,
            "parent_scope": self.parent_scope.to_dict() if self.parent_scope is not None else None,
            "index": self.index,
            "runtime_id": list(self.runtime_id) if self.runtime_id is not None else None,
            "require_unique": self.require_unique,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any], *, _depth: int = 0) -> "UIALocator":
        """Deserialize and validate a UIALocator dict."""
        if not isinstance(data, dict):
            raise UIAContractError("UIALocator payload must be a dict")
        if _depth > MAX_LOCATOR_DEPTH:
            raise UIAContractError(f"parent_scope depth exceeds {MAX_LOCATOR_DEPTH}")

        allowed = {
            "hwnd",
            "pid",
            "process_id",
            "process_name",
            "expected_window_title",
            "automation_id",
            "control_type",
            "element_name",
            "name",
            "class_name",
            "parent_scope",
            "index",
            "runtime_id",
            "require_unique",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise UIAContractError(f"Unknown UIALocator fields: {sorted(unknown)}")

        pid = data.get("pid") if data.get("pid") is not None else data.get("process_id")
        elem_name = data.get("element_name") if data.get("element_name") is not None else data.get("name")
        parent_raw = data.get("parent_scope")
        parent = cls.from_dict(parent_raw, _depth=_depth + 1) if parent_raw is not None else None

        return cls(
            hwnd=data.get("hwnd"),
            pid=pid,
            process_name=data.get("process_name"),
            expected_window_title=data.get("expected_window_title"),
            automation_id=data.get("automation_id"),
            control_type=data.get("control_type"),
            element_name=elem_name,
            class_name=data.get("class_name"),
            parent_scope=parent,
            index=data.get("index"),
            runtime_id=data.get("runtime_id"),
            require_unique=data.get("require_unique", True),
        )

    @classmethod
    def from_legacy(cls, legacy: Any, *, hwnd_override: Optional[int] = None) -> "UIALocator":
        """Convert a Phase 27A core.uia_adapter.UIALocator to a Phase 27B.1 UIALocator."""
        if isinstance(legacy, cls):
            return legacy
        idx = getattr(legacy, "index", None)
        return cls(
            hwnd=hwnd_override if hwnd_override is not None else getattr(legacy, "hwnd", None),
            pid=getattr(legacy, "process_id", None),
            automation_id=getattr(legacy, "automation_id", None),
            control_type=getattr(legacy, "control_type", None),
            element_name=getattr(legacy, "name", None),
            class_name=getattr(legacy, "class_name", None),
            index=idx,
            require_unique=(idx is None),
        )


def select_unique_match(matches: List[Any], locator: UIALocator) -> Tuple[Optional[Any], Optional[UIAOperationStatus], Optional[str]]:
    """
    Enforce locator uniqueness semantics on candidate matches.

    Returns (chosen_element, error_status, error_message).
    When locator.require_unique is True (the default), >1 matches NEVER pick first.
    """
    if not matches:
        return None, UIAOperationStatus.ELEMENT_NOT_FOUND, "No element matching locator found"
    if len(matches) == 1:
        return matches[0], None, None
    if locator.require_unique:
        return (
            None,
            UIAOperationStatus.AMBIGUOUS_ELEMENT,
            f"Ambiguous locator: matched {len(matches)} elements with require_unique=True",
        )
    if locator.index is not None:
        if 0 <= locator.index < len(matches):
            return matches[locator.index], None, None
        return (
            None,
            UIAOperationStatus.ELEMENT_NOT_FOUND,
            f"Locator index {locator.index} out of range for {len(matches)} matches",
        )
    return (
        None,
        UIAOperationStatus.AMBIGUOUS_ELEMENT,
        f"Ambiguous locator: matched {len(matches)} elements without index",
    )


@dataclass(frozen=True)
class AuthContext:
    """
    Parent-only authorization context.

    NEVER serialized to IPC and NEVER accessible to the worker process.
    """

    binding_id: str
    operation_fingerprint: str
    confirmation_token: Optional[str] = None
    risk_level: str = "DANGEROUS"
    authorized_by: str = "durable_confirmation_store"
    authorized_at: float = field(default_factory=time.time)
    plan_id: Optional[str] = None
    step_id: Optional[str] = None
    fp_request_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:  # pragma: no cover - explicit poison pill
        raise UIAIPCSerializationError(
            "AuthContext is parent-only and must NEVER be serialized for IPC"
        )


@dataclass(frozen=True)
class UIAOperationRequest:
    """
    Immutable, JSON-serializable operation request sent from parent to worker.

    Explicitly excludes CancellationToken, EmergencyStop, DurableConfirmationStore,
    AuditLog, SkillContext, AuthContext, and COM pointers.
    """

    request_id: str
    operation_id: str
    operation_type: str
    control_pattern: UIAPatternType
    locator: UIALocator
    arguments: Dict[str, Any] = field(default_factory=dict)
    deadline_ms: int = 5000
    verify_state_after: bool = True
    protocol_version: str = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.request_id, str) or not self.request_id.strip():
            raise UIAContractError("request_id must be a non-empty string")
        if not isinstance(self.operation_id, str) or not self.operation_id.strip():
            raise UIAContractError("operation_id must be a non-empty string")
        if not isinstance(self.operation_type, str) or not self.operation_type.strip():
            raise UIAContractError("operation_type must be a non-empty string")
        if len(self.operation_type) > 64:
            raise UIAContractError("operation_type exceeds max length 64")

        if isinstance(self.control_pattern, str) and not isinstance(self.control_pattern, UIAPatternType):
            object.__setattr__(self, "control_pattern", UIAPatternType(self.control_pattern))
        elif not isinstance(self.control_pattern, UIAPatternType):
            raise UIAContractError(
                f"control_pattern must be UIAPatternType, got {type(self.control_pattern).__name__}"
            )

        if not isinstance(self.locator, UIALocator):
            raise UIAContractError("locator must be a UIALocator instance")

        if not isinstance(self.arguments, dict):
            raise UIAContractError("arguments must be a dict")
        validated_args = _validate_json_value(self.arguments, path="arguments")
        encoded_args = json.dumps(validated_args, ensure_ascii=True, separators=(",", ":"))
        if len(encoded_args.encode("utf-8")) > MAX_ARGUMENT_BYTES:
            raise UIAContractError(
                f"arguments payload exceeds max {MAX_ARGUMENT_BYTES} bytes"
            )
        object.__setattr__(self, "arguments", validated_args)

        if isinstance(self.deadline_ms, bool) or not isinstance(self.deadline_ms, int):
            raise UIAContractError("deadline_ms must be an integer")
        if not (MIN_DEADLINE_MS <= self.deadline_ms <= MAX_DEADLINE_MS):
            raise UIAContractError(
                f"deadline_ms must be between {MIN_DEADLINE_MS} and {MAX_DEADLINE_MS}, got {self.deadline_ms}"
            )

        if not isinstance(self.verify_state_after, bool):
            raise UIAContractError("verify_state_after must be a bool")

        if self.protocol_version != PROTOCOL_VERSION:
            raise UIAContractError(
                f"Unsupported protocol_version {self.protocol_version!r}; expected {PROTOCOL_VERSION!r}"
            )

    @classmethod
    def create(
        cls,
        *,
        operation_type: str,
        control_pattern: UIAPatternType,
        locator: UIALocator,
        arguments: Optional[Dict[str, Any]] = None,
        deadline_ms: int = 5000,
        verify_state_after: bool = True,
        request_id: Optional[str] = None,
        operation_id: Optional[str] = None,
    ) -> "UIAOperationRequest":
        return cls(
            request_id=request_id or str(uuid.uuid4()),
            operation_id=operation_id or f"op-{uuid.uuid4().hex[:12]}",
            operation_type=operation_type,
            control_pattern=control_pattern,
            locator=locator,
            arguments=dict(arguments or {}),
            deadline_ms=deadline_ms,
            verify_state_after=verify_state_after,
            protocol_version=PROTOCOL_VERSION,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "operation_id": self.operation_id,
            "operation_type": self.operation_type,
            "control_pattern": self.control_pattern.value,
            "locator": self.locator.to_dict(),
            "arguments": dict(self.arguments),
            "deadline_ms": self.deadline_ms,
            "verify_state_after": self.verify_state_after,
            "protocol_version": self.protocol_version,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "UIAOperationRequest":
        if not isinstance(data, dict):
            raise UIAContractError("UIAOperationRequest payload must be a dict")
        required = {
            "request_id",
            "operation_id",
            "operation_type",
            "control_pattern",
            "locator",
            "arguments",
            "deadline_ms",
            "verify_state_after",
            "protocol_version",
        }
        missing = required - set(data.keys())
        if missing:
            raise UIAContractError(f"Missing required UIAOperationRequest fields: {sorted(missing)}")
        unknown = set(data.keys()) - required
        if unknown:
            raise UIAContractError(f"Unknown UIAOperationRequest fields: {sorted(unknown)}")
        return cls(
            request_id=data["request_id"],
            operation_id=data["operation_id"],
            operation_type=data["operation_type"],
            control_pattern=UIAPatternType(data["control_pattern"]),
            locator=UIALocator.from_dict(data["locator"]),
            arguments=data["arguments"],
            deadline_ms=data["deadline_ms"],
            verify_state_after=data["verify_state_after"],
            protocol_version=data["protocol_version"],
        )

    @classmethod
    def from_json(cls, raw: str) -> "UIAOperationRequest":
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise UIAContractError(f"Invalid JSON for UIAOperationRequest: {exc}") from exc
        return cls.from_dict(data)


@dataclass
class UIAOperationResult:
    """
    Structured result returned by the UIA worker and/or interaction engine.

    Enforces critical safety invariants:
      - status == INDETERMINATE => may_have_mutated MUST be True.
      - status == SUCCESS => verified_state MUST be populated (non-None dict).
    """

    request_id: str
    operation_id: str
    status: UIAOperationStatus
    may_have_mutated: bool
    requires_reinspection: bool
    element_info: Optional[Dict[str, Any]] = None
    error_code: Optional[int] = None
    error_message: Optional[str] = None
    last_known_state: Optional[str] = None
    verified_state: Optional[Dict[str, Any]] = None
    execution_ms: Optional[float] = None

    def __post_init__(self) -> None:
        if not isinstance(self.request_id, str) or not self.request_id.strip():
            raise UIAContractError("request_id must be a non-empty string")
        if not isinstance(self.operation_id, str) or not self.operation_id.strip():
            raise UIAContractError("operation_id must be a non-empty string")
        if isinstance(self.status, str) and not isinstance(self.status, UIAOperationStatus):
            self.status = UIAOperationStatus(self.status)
        elif not isinstance(self.status, UIAOperationStatus):
            raise UIAContractError(f"Invalid status type: {type(self.status).__name__}")

        if not isinstance(self.may_have_mutated, bool):
            raise UIAContractError("may_have_mutated must be a bool")
        if not isinstance(self.requires_reinspection, bool):
            raise UIAContractError("requires_reinspection must be a bool")

        # Critical safety invariants
        if self.status == UIAOperationStatus.INDETERMINATE and not self.may_have_mutated:
            raise UIAContractError(
                "INDETERMINATE result MUST have may_have_mutated=True"
            )
        if self.status == UIAOperationStatus.SUCCESS and not isinstance(self.verified_state, dict):
            raise UIAContractError(
                "SUCCESS result MUST have verified_state populated"
            )

        if self.element_info is not None:
            if not isinstance(self.element_info, dict):
                raise UIAContractError("element_info must be a dict or None")
            elem_copy = _validate_json_value(self.element_info, path="element_info")
            elem_copy["is_untrusted"] = True
            self.element_info = elem_copy

        if self.verified_state is not None:
            if not isinstance(self.verified_state, dict):
                raise UIAContractError("verified_state must be a dict or None")
            self.verified_state = _validate_json_value(self.verified_state, path="verified_state")

        if self.error_code is not None:
            self.error_code = _check_optional_int(self.error_code, "error_code")
        if self.error_message is not None:
            self.error_message = _check_optional_str(
                self.error_message, "error_message", max_len=2000
            )
        if self.last_known_state is not None:
            self.last_known_state = _check_optional_str(
                self.last_known_state, "last_known_state", max_len=128
            )
        if self.execution_ms is not None:
            if isinstance(self.execution_ms, bool) or not isinstance(self.execution_ms, (int, float)):
                raise UIAContractError("execution_ms must be numeric or None")
            self.execution_ms = float(self.execution_ms)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "operation_id": self.operation_id,
            "status": self.status.value,
            "may_have_mutated": self.may_have_mutated,
            "requires_reinspection": self.requires_reinspection,
            "element_info": dict(self.element_info) if self.element_info is not None else None,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "last_known_state": self.last_known_state,
            "verified_state": dict(self.verified_state) if self.verified_state is not None else None,
            "execution_ms": self.execution_ms,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "UIAOperationResult":
        if not isinstance(data, dict):
            raise UIAContractError("UIAOperationResult payload must be a dict")
        required = {
            "request_id",
            "operation_id",
            "status",
            "may_have_mutated",
            "requires_reinspection",
        }
        allowed = required | {
            "element_info",
            "error_code",
            "error_message",
            "last_known_state",
            "verified_state",
            "execution_ms",
        }
        missing = required - set(data.keys())
        if missing:
            raise UIAContractError(f"Missing required UIAOperationResult fields: {sorted(missing)}")
        unknown = set(data.keys()) - allowed
        if unknown:
            raise UIAContractError(f"Unknown UIAOperationResult fields: {sorted(unknown)}")
        return cls(
            request_id=data["request_id"],
            operation_id=data["operation_id"],
            status=UIAOperationStatus(data["status"]),
            may_have_mutated=data["may_have_mutated"],
            requires_reinspection=data["requires_reinspection"],
            element_info=data.get("element_info"),
            error_code=data.get("error_code"),
            error_message=data.get("error_message"),
            last_known_state=data.get("last_known_state"),
            verified_state=data.get("verified_state"),
            execution_ms=data.get("execution_ms"),
        )


class UIAIndeterminateError(RuntimeError):
    """
    Raised when a UIA mutation operation fails/times out after dispatch
    such that side-effect state is indeterminate. Callers MUST NOT retry.
    """

    def __init__(self, result: UIAOperationResult) -> None:
        self.result = result
        super().__init__(
            f"UIA operation {result.operation_id} is INDETERMINATE "
            f"(may_have_mutated={result.may_have_mutated}, "
            f"last_known_state={result.last_known_state}): {result.error_message or 'unknown'}"
        )


__all__ = [
    "AuthContext",
    "MAX_ARGUMENT_BYTES",
    "MAX_ARGUMENT_KEYS",
    "MAX_DEADLINE_MS",
    "MAX_LOCATOR_DEPTH",
    "MAX_RUNTIME_ID_LEN",
    "MAX_STRING_FIELD_LEN",
    "MIN_DEADLINE_MS",
    "MutationDispatchState",
    "POST_MUTATION_ARMED_STATES",
    "PRE_MUTATION_STATES",
    "PROTOCOL_VERSION",
    "UIAContractError",
    "UIAIPCSerializationError",
    "UIAIndeterminateError",
    "UIALocator",
    "UIAOperationRequest",
    "UIAOperationResult",
    "UIAOperationStatus",
    "UIAPatternType",
    "select_unique_match",
]
