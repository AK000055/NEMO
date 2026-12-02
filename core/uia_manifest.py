"""
core/uia_manifest.py
====================
NEMO Phase 27B.2 / 27B.3 — Multi-step UIA Operation Manifest foundation and
runtime execution models.

Provides immutable `UIAManifestStep` and `UIAOperationManifest` dataclasses for
binding single or multi-step UIA sequences (e.g. menu navigation, virtualized
realization + selection, or form-field population) to an ordered SHA-256
fingerprint, enforcing separate approval boundaries (form fill vs form submit,
navigation vs consequential activation, strict password/PIN ban), and producing
sanitized Stage 7.5 confirmation metadata without leaking secrets, fingerprints,
tokens, or raw locators.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Dict, Iterable, Optional, Tuple

from core.uia_adapter import get_uia_operation_risk
from core.uia_contracts import (
    MAX_ARGUMENT_BYTES,
    UIAContractError,
    UIALocator,
    UIAOperationStatus,
    _validate_json_value,
)

_RISK_ORDER: Dict[str, int] = {
    "READ_ONLY": 0,
    "SAFE": 0,
    "LOW": 1,
    "MEDIUM": 2,
    "DANGEROUS": 3,
    "CRITICAL": 4,
}

_VALID_RISKS = frozenset(_RISK_ORDER.keys())
_CONSEQUENTIAL_RISKS = frozenset({"DANGEROUS", "CRITICAL"})
_VALID_BOUNDARIES = frozenset(
    {
        "",
        "read_only",
        "navigation",
        "selection",
        "menu_navigate",
        "menu_activate",
        "form_fill",
        "form_submit",
        "manifest",
    }
)
_PASSWORD_TERMS = ("password", "passwd", "passcode", "pin_code", "pincode")


def _normalize_risk(risk_level: str) -> str:
    norm = str(risk_level or "").strip().upper()
    if norm not in _VALID_RISKS:
        raise UIAContractError(
            f"Invalid risk_level {risk_level!r}; expected one of {sorted(_VALID_RISKS)}"
        )
    return norm


def _adapter_risk_to_tier(adapter_risk: str) -> str:
    return {
        "read_only": "READ_ONLY",
        "low_risk": "LOW",
        "medium_risk": "DANGEROUS",
        "consequential": "DANGEROUS",
    }.get(adapter_risk, "DANGEROUS")


def canonical_step_risk(operation_type: str) -> str:
    """Return authoritative minimum risk tier for *operation_type* (fail-closed DANGEROUS)."""
    return _adapter_risk_to_tier(get_uia_operation_risk(operation_type))


def _unfreeze_value(value: Any) -> Any:
    """Convert frozen MappingProxyType / tuple structures back to JSON-safe dicts/lists."""
    if isinstance(value, Mapping):
        return {str(k): _unfreeze_value(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_unfreeze_value(v) for v in value]
    if isinstance(value, list):
        return [_unfreeze_value(v) for v in value]
    return value


def _freeze_value(value: Any) -> Any:
    """Recursively freeze dict/list structures so post-approval mutation raises TypeError."""
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _freeze_value(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_value(v) for v in value)
    return value


def _contains_password_target(locator_dict: Optional[Dict[str, Any]], locator_summary: str) -> bool:
    parts = [locator_summary or ""]
    if isinstance(locator_dict, dict):
        ctype = str(locator_dict.get("control_type") or "").strip().lower()
        if ctype in ("passwordedit", "password"):
            return True
        for key in ("automation_id", "element_name", "name", "class_name", "expected_window_title"):
            val = locator_dict.get(key)
            if isinstance(val, str):
                parts.append(val)
    text = " ".join(parts).lower()
    if any(term in text for term in _PASSWORD_TERMS):
        return True
    tokens = set(text.replace("_", " ").replace("-", " ").split())
    return "pin" in tokens


@dataclass(frozen=True)
class UIAManifestStep:
    """Immutable single step within a multi-step UIAOperationManifest."""

    step_index: int
    operation_type: str
    pattern: str
    locator_summary: str
    arguments_summary: str = ""
    expected_pre_state: Optional[Mapping[str, Any]] = None
    expected_post_state: Optional[Mapping[str, Any]] = None
    risk_level: str = "LOW"
    locator: Optional[Mapping[str, Any]] = None
    arguments: Optional[Mapping[str, Any]] = None
    step_id: str = ""
    boundary: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.step_index, bool) or not isinstance(self.step_index, int) or self.step_index < 0:
            raise UIAContractError(f"step_index must be a non-negative int, got {self.step_index!r}")
        if not isinstance(self.operation_type, str) or not self.operation_type.strip():
            raise UIAContractError("UIAManifestStep.operation_type must be a non-empty string")
        if not isinstance(self.pattern, str) or not self.pattern.strip():
            raise UIAContractError("UIAManifestStep.pattern must be a non-empty string")
        if not isinstance(self.locator_summary, str) or not self.locator_summary.strip():
            raise UIAContractError("UIAManifestStep.locator_summary must be a non-empty string")

        norm_op = self.operation_type.strip().lower()
        norm_pat = self.pattern.strip().lower()
        norm_risk = _normalize_risk(self.risk_level)
        norm_boundary = str(self.boundary or "").strip().lower()
        if norm_boundary not in _VALID_BOUNDARIES:
            raise UIAContractError(f"Invalid manifest step boundary: {self.boundary!r}")

        sid = str(self.step_id or f"step-{self.step_index}").strip()
        if not sid:
            raise UIAContractError("UIAManifestStep.step_id cannot be blank")

        frozen_loc = None
        plain_loc: Optional[Dict[str, Any]] = None
        if self.locator is not None:
            if isinstance(self.locator, UIALocator):
                plain_loc = self.locator.to_dict()
            elif isinstance(self.locator, Mapping):
                plain_loc = UIALocator.from_dict(_unfreeze_value(self.locator)).to_dict()
            else:
                raise UIAContractError("UIAManifestStep.locator must be UIALocator, dict, or None")
            frozen_loc = _freeze_value(plain_loc)

        frozen_args = None
        if self.arguments is not None:
            if not isinstance(self.arguments, Mapping):
                raise UIAContractError("UIAManifestStep.arguments must be a dict or None")
            plain_args = _validate_json_value(_unfreeze_value(self.arguments), path="manifest.step.arguments")
            raw_args = json.dumps(plain_args, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
            if len(raw_args) > MAX_ARGUMENT_BYTES:
                raise UIAContractError("UIAManifestStep.arguments exceeds MAX_ARGUMENT_BYTES")
            frozen_args = _freeze_value(plain_args)

        frozen_pre = (
            _freeze_value(_validate_json_value(_unfreeze_value(self.expected_pre_state), path="expected_pre_state"))
            if self.expected_pre_state is not None
            else None
        )
        frozen_post = (
            _freeze_value(_validate_json_value(_unfreeze_value(self.expected_post_state), path="expected_post_state"))
            if self.expected_post_state is not None
            else None
        )

        # Strict password/PIN ban for interactive UIA steps
        if _contains_password_target(plain_loc, self.locator_summary):
            raise UIAContractError("Password/PIN control automation is strictly prohibited in UIA manifests")

        # Prevent silent risk downgrade against authoritative operation table
        min_risk = canonical_step_risk(norm_op)
        if _RISK_ORDER[norm_risk] < _RISK_ORDER[min_risk]:
            raise UIAContractError(
                f"Step {self.step_index} ({norm_op!r}) cannot have risk {norm_risk!r} < required {min_risk!r}"
            )

        object.__setattr__(self, "operation_type", norm_op)
        object.__setattr__(self, "pattern", norm_pat)
        object.__setattr__(self, "risk_level", norm_risk)
        object.__setattr__(self, "step_id", sid)
        object.__setattr__(self, "boundary", norm_boundary)
        object.__setattr__(self, "locator", frozen_loc)
        object.__setattr__(self, "arguments", frozen_args)
        object.__setattr__(self, "expected_pre_state", frozen_pre)
        object.__setattr__(self, "expected_post_state", frozen_post)

    def get_locator(self) -> Optional[UIALocator]:
        """Return a fresh UIALocator built from the frozen step locator."""
        if self.locator is None:
            return None
        return UIALocator.from_dict(_unfreeze_value(self.locator))

    def get_arguments(self) -> Dict[str, Any]:
        """Return a shallow mutable copy of frozen step arguments for IPC dispatch."""
        if self.arguments is None:
            return {}
        return dict(_unfreeze_value(self.arguments))

    def to_canonical_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "step_index": int(self.step_index),
            "operation_type": self.operation_type,
            "pattern": self.pattern,
            "locator_summary": self.locator_summary,
            "arguments_summary": self.arguments_summary,
            "expected_pre_state": _unfreeze_value(self.expected_pre_state),
            "expected_post_state": _unfreeze_value(self.expected_post_state),
            "risk_level": self.risk_level,
        }
        if self.step_id and self.step_id != f"step-{self.step_index}":
            out["step_id"] = self.step_id
        if self.boundary:
            out["boundary"] = self.boundary
        if self.locator is not None:
            out["locator"] = _unfreeze_value(self.locator)
        if self.arguments is not None:
            out["arguments"] = _unfreeze_value(self.arguments)
        return out

    def to_dict(self) -> Dict[str, Any]:
        return self.to_canonical_dict()

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "UIAManifestStep":
        if not isinstance(data, Mapping):
            raise UIAContractError("UIAManifestStep payload must be a mapping")
        return cls(
            step_index=data["step_index"],
            operation_type=data["operation_type"],
            pattern=data["pattern"],
            locator_summary=data["locator_summary"],
            arguments_summary=data.get("arguments_summary", ""),
            expected_pre_state=data.get("expected_pre_state"),
            expected_post_state=data.get("expected_post_state"),
            risk_level=data.get("risk_level", canonical_step_risk(str(data["operation_type"]))),
            locator=data.get("locator"),
            arguments=data.get("arguments"),
            step_id=data.get("step_id", ""),
            boundary=data.get("boundary", ""),
        )


@dataclass(frozen=True)
class UIAOperationManifest:
    """
    Immutable, fingerprintable manifest for single or multi-step UIA operations.

    Security invariants:
      - If ANY step has risk_level >= DANGEROUS, the entire manifest carries
        `overall_risk_level >= DANGEROUS` and `requires_confirmation=True`.
      - Modifying, reordering, inserting, or deleting any step invalidates
        `compute_fingerprint()`.
      - Form-field population (`form_fill`) and final submission (`form_submit`)
        MUST use separate manifests.
      - Navigation-only manifests (`execution_constraints.navigation_only=True`)
        cannot contain consequential steps.
    """

    manifest_id: str
    plan_id: str
    steps: Tuple[UIAManifestStep, ...]
    overall_risk_level: str
    requires_confirmation: bool
    created_at: float = field(default_factory=time.time)
    ttl_seconds: float = 120.0
    manifest_summary: str = ""
    execution_constraints: Optional[Mapping[str, Any]] = None

    def __post_init__(self) -> None:
        if isinstance(self.steps, list):
            object.__setattr__(self, "steps", tuple(self.steps))
        object.__setattr__(self, "overall_risk_level", _normalize_risk(self.overall_risk_level))
        if self.execution_constraints is not None:
            if not isinstance(self.execution_constraints, Mapping):
                raise UIAContractError("execution_constraints must be a mapping or None")
            plain = _validate_json_value(
                _unfreeze_value(self.execution_constraints),
                path="execution_constraints",
            )
            object.__setattr__(self, "execution_constraints", _freeze_value(plain))

    @classmethod
    def create(
        cls,
        *,
        manifest_id: str,
        plan_id: str,
        steps: Iterable[UIAManifestStep],
        ttl_seconds: float = 120.0,
        created_at: Optional[float] = None,
        manifest_summary: str = "",
        execution_constraints: Optional[Dict[str, Any]] = None,
    ) -> "UIAOperationManifest":
        step_tuple = tuple(steps)
        if not step_tuple:
            raise UIAContractError("UIAOperationManifest requires at least one step")
        max_risk = max(
            (s.risk_level for s in step_tuple),
            key=lambda r: _RISK_ORDER[r],
        )
        requires_conf = max_risk in _CONSEQUENTIAL_RISKS
        manifest = cls(
            manifest_id=manifest_id,
            plan_id=plan_id,
            steps=step_tuple,
            overall_risk_level=max_risk,
            requires_confirmation=requires_conf,
            created_at=float(time.time() if created_at is None else created_at),
            ttl_seconds=float(ttl_seconds),
            manifest_summary=str(manifest_summary or ""),
            execution_constraints=execution_constraints,
        )
        manifest.validate()
        return manifest

    def validate(self) -> bool:
        """Validate manifest invariants fail-closed. Raises UIAContractError on invalid state."""
        if not isinstance(self.manifest_id, str) or not self.manifest_id.strip():
            raise UIAContractError("manifest_id must be a non-empty string")
        if not isinstance(self.plan_id, str) or not self.plan_id.strip():
            raise UIAContractError("plan_id must be a non-empty string")
        if not isinstance(self.steps, tuple) or len(self.steps) == 0:
            raise UIAContractError("UIAOperationManifest.steps must be a non-empty sequence")
        if isinstance(self.ttl_seconds, bool) or self.ttl_seconds <= 0:
            raise UIAContractError("ttl_seconds must be positive")

        constraints = _unfreeze_value(self.execution_constraints) or {}
        if "max_steps" in constraints:
            max_s = constraints["max_steps"]
            if isinstance(max_s, bool) or not isinstance(max_s, int) or max_s < 1:
                raise UIAContractError("execution_constraints.max_steps must be positive int")
            if len(self.steps) > max_s:
                raise UIAContractError(
                    f"Manifest step count {len(self.steps)} exceeds max_steps={max_s}"
                )

        highest_step_risk = "READ_ONLY"
        boundaries_seen = set()
        has_fill_step = False
        has_submit_step = False

        for expected_idx, step in enumerate(self.steps):
            if not isinstance(step, UIAManifestStep):
                raise UIAContractError(f"Step {expected_idx} is not a UIAManifestStep")
            if step.step_index != expected_idx:
                raise UIAContractError(
                    f"Manifest steps must have contiguous ordered step_index (expected {expected_idx}, got {step.step_index})"
                )
            min_risk = canonical_step_risk(step.operation_type)
            if _RISK_ORDER[step.risk_level] < _RISK_ORDER[min_risk]:
                raise UIAContractError(
                    f"Step {expected_idx} risk {step.risk_level!r} cannot be below canonical {min_risk!r}"
                )
            if _RISK_ORDER[step.risk_level] > _RISK_ORDER[highest_step_risk]:
                highest_step_risk = step.risk_level
            if step.boundary:
                boundaries_seen.add(step.boundary)
                if step.boundary == "form_fill":
                    has_fill_step = True
                elif step.boundary == "form_submit":
                    has_submit_step = True
                elif step.boundary == "menu_navigate" and step.risk_level in _CONSEQUENTIAL_RISKS:
                    raise UIAContractError(
                        "Separate approval boundary violation: menu_navigate step cannot have consequential risk"
                    )

        if has_fill_step and has_submit_step:
            raise UIAContractError(
                "Separate approval boundary violation: form_fill and form_submit must use distinct manifests"
            )

        if constraints.get("navigation_only") is True and highest_step_risk in _CONSEQUENTIAL_RISKS:
            raise UIAContractError(
                "Separate approval boundary violation: navigation_only manifest cannot include consequential actions"
            )

        if _RISK_ORDER[self.overall_risk_level] < _RISK_ORDER[highest_step_risk]:
            raise UIAContractError(
                f"overall_risk_level '{self.overall_risk_level}' cannot be lower than step max risk '{highest_step_risk}'"
            )

        if highest_step_risk in _CONSEQUENTIAL_RISKS and not self.requires_confirmation:
            raise UIAContractError(
                "Manifest containing DANGEROUS or CRITICAL step MUST have requires_confirmation=True"
            )
        if self.overall_risk_level in _CONSEQUENTIAL_RISKS and not self.requires_confirmation:
            raise UIAContractError(
                "Manifest with consequential overall_risk_level MUST have requires_confirmation=True"
            )
        return True

    def is_expired(self, now: Optional[float] = None) -> bool:
        """Return True when the manifest TTL has elapsed."""
        ref_now = time.time() if now is None else float(now)
        return (ref_now - float(self.created_at)) > float(self.ttl_seconds)

    def compute_fingerprint(self) -> str:
        """
        Compute ordered SHA-256 fingerprint across manifest header, constraints,
        and ordered steps. Any step addition, removal, modification, or
        reordering invalidates the digest.
        """
        self.validate()
        payload: Dict[str, Any] = {
            "manifest_id": self.manifest_id,
            "plan_id": self.plan_id,
            "overall_risk_level": self.overall_risk_level,
            "requires_confirmation": bool(self.requires_confirmation),
            "steps": [s.to_canonical_dict() for s in self.steps],
        }
        if self.execution_constraints is not None:
            payload["execution_constraints"] = _unfreeze_value(self.execution_constraints)
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def to_dict(self) -> Dict[str, Any]:
        """Serialize complete manifest cleanly for parent-side persistence/handoff."""
        self.validate()
        return {
            "manifest_id": self.manifest_id,
            "plan_id": self.plan_id,
            "steps": [s.to_dict() for s in self.steps],
            "overall_risk_level": self.overall_risk_level,
            "requires_confirmation": bool(self.requires_confirmation),
            "created_at": float(self.created_at),
            "ttl_seconds": float(self.ttl_seconds),
            "manifest_summary": self.manifest_summary,
            "execution_constraints": _unfreeze_value(self.execution_constraints),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "UIAOperationManifest":
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            raise UIAContractError("UIAOperationManifest payload must be a dict")
        raw_steps = data.get("steps")
        if not isinstance(raw_steps, (list, tuple)) or not raw_steps:
            raise UIAContractError("UIAOperationManifest payload requires non-empty steps list")
        steps = tuple(
            s if isinstance(s, UIAManifestStep) else UIAManifestStep.from_dict(s)
            for s in raw_steps
        )
        manifest = cls(
            manifest_id=str(data["manifest_id"]),
            plan_id=str(data["plan_id"]),
            steps=steps,
            overall_risk_level=str(
                data.get("overall_risk_level")
                or max((s.risk_level for s in steps), key=lambda r: _RISK_ORDER[r])
            ),
            requires_confirmation=bool(data.get("requires_confirmation", True)),
            created_at=float(data.get("created_at", time.time())),
            ttl_seconds=float(data.get("ttl_seconds", 120.0)),
            manifest_summary=str(data.get("manifest_summary", "")),
            execution_constraints=data.get("execution_constraints"),
        )
        manifest.validate()
        return manifest

    def to_stage75_metadata(self) -> Dict[str, Any]:
        """
        Return sanitized confirmation UI metadata for Stage 7.5 prompts.

        SECURITY INVARIANT: Never exposes operation_fingerprint, confirmation
        tokens, binding_id, secrets, or raw locators.
        """
        self.validate()
        summary = self.manifest_summary or (
            f"Execute {len(self.steps)}-step UIA manifest: "
            + " -> ".join(f"{s.operation_type}({s.locator_summary})" for s in self.steps[:4])
            + (" ..." if len(self.steps) > 4 else "")
        )
        return {
            "manifest_id": self.manifest_id,
            "plan_id": self.plan_id,
            "step_count": len(self.steps),
            "manifest_summary": summary,
            "overall_risk_level": self.overall_risk_level,
            "requires_confirmation": bool(self.requires_confirmation),
            "ttl_seconds": float(self.ttl_seconds),
            "steps": [
                {
                    "step_index": int(s.step_index),
                    "step_id": s.step_id,
                    "operation_type": s.operation_type,
                    "pattern": s.pattern,
                    "locator_summary": s.locator_summary,
                    "arguments_summary": s.arguments_summary,
                    "risk_level": s.risk_level,
                    **({"boundary": s.boundary} if s.boundary else {}),
                }
                for s in self.steps
            ],
        }


@dataclass(frozen=True)
class UIAManifestStepResult:
    """Recorded execution outcome for one step within a manifest."""

    step_index: int
    step_id: str
    operation_type: str
    status: UIAOperationStatus
    may_have_mutated: bool
    requires_reinspection: bool
    verified_state: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None
    execution_ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_index": int(self.step_index),
            "step_id": self.step_id,
            "operation_type": self.operation_type,
            "status": self.status.value,
            "may_have_mutated": bool(self.may_have_mutated),
            "requires_reinspection": bool(self.requires_reinspection),
            "verified_state": dict(self.verified_state) if self.verified_state is not None else None,
            "error_message": self.error_message,
            "execution_ms": round(float(self.execution_ms), 3),
        }


@dataclass(frozen=True)
class UIAManifestExecutionResult:
    """
    Truthful execution outcome for an immutable multi-step UIAOperationManifest.
    Never claims rollback unless explicitly guaranteed (always False for COM desktop ops).
    """

    manifest_id: str
    plan_id: str
    manifest_fingerprint: str
    overall_status: UIAOperationStatus
    may_have_mutated: bool
    requires_reinspection: bool
    total_steps: int
    approved_sequence: Tuple[str, ...]
    completed_steps: Tuple[UIAManifestStepResult, ...] = ()
    failed_step_index: Optional[int] = None
    partial_completion: bool = False
    rollback_performed: bool = False
    error_message: Optional[str] = None
    execution_ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "manifest_id": self.manifest_id,
            "plan_id": self.plan_id,
            "manifest_fingerprint": self.manifest_fingerprint,
            "status": self.overall_status.value,
            "success": self.overall_status == UIAOperationStatus.SUCCESS,
            "may_have_mutated": bool(self.may_have_mutated),
            "requires_reinspection": bool(self.requires_reinspection),
            "total_steps": int(self.total_steps),
            "completed_count": len(self.completed_steps),
            "approved_sequence": list(self.approved_sequence),
            "completed_steps": [s.to_dict() for s in self.completed_steps],
            "failed_step_index": self.failed_step_index,
            "partial_completion": bool(self.partial_completion),
            "rollback_performed": bool(self.rollback_performed),
            "error_message": self.error_message,
            "execution_ms": round(float(self.execution_ms), 3),
            "is_untrusted": True,
        }


def build_menu_manifest(
    *,
    hwnd: int,
    menu_path: Iterable[str],
    manifest_id: str = "",
    plan_id: str = "",
    root_locator: Optional[Mapping[str, Any]] = None,
    activate_leaf: bool = True,
    ttl_seconds: float = 120.0,
    collapse_after: bool = False,
) -> UIAOperationManifest:
    """
    Build an immutable UIAOperationManifest separating LOW-risk menu path
    navigation (`menu_navigate`) from the optional DANGEROUS consequential leaf
    activation (`menu_activate`).
    """
    import uuid

    segs = [str(s).strip() for s in menu_path if str(s).strip()]
    if not segs:
        raise UIAContractError("menu_path must contain at least one non-empty menu item label")
    if len(segs) > 6:
        raise UIAContractError("menu_path depth exceeds bounded limit of 6 levels")
    for seg in segs:
        if any(term in seg.lower() for term in _PASSWORD_TERMS):
            raise UIAContractError(f"Menu item {seg!r} is prohibited by password/PIN security policy")

    mid = manifest_id or f"mf-menu-{uuid.uuid4().hex[:12]}"
    pid = plan_id or f"plan-menu-{uuid.uuid4().hex[:12]}"
    if root_locator is not None:
        if not isinstance(root_locator, Mapping):
            raise UIAContractError("root_locator must be a mapping")
        base_loc = dict(root_locator)
        if base_loc.get("hwnd") is not None:
            rl_hwnd = base_loc["hwnd"]
            if isinstance(rl_hwnd, bool) or not isinstance(rl_hwnd, int) or int(rl_hwnd) != int(hwnd):
                raise UIAContractError("root_locator hwnd mismatch against manifest hwnd")
        base_loc["hwnd"] = int(hwnd)
        UIALocator.from_dict(base_loc)
    else:
        base_loc = {"hwnd": int(hwnd)}
    if not any(base_loc.get(k) for k in ("automation_id", "element_name", "name", "control_type", "runtime_id")):
        base_loc["control_type"] = "MenuBar"
        base_loc.setdefault("element_name", segs[0] if len(segs) == 1 else "Application")

    steps_list = []
    if not activate_leaf:
        steps_list.append(
            UIAManifestStep(
                step_index=0,
                step_id="step-menu-navigate",
                operation_type="navigate_menu_path",
                pattern="ExpandCollapsePattern",
                locator_summary=" -> ".join(segs),
                arguments_summary=f"path={' > '.join(segs)}",
                risk_level="LOW",
                boundary="menu_navigate",
                locator=base_loc,
                arguments={"menu_path": list(segs), "collapse_after": bool(collapse_after)},
            )
        )
        manifest = UIAOperationManifest(
            manifest_id=mid,
            plan_id=pid,
            steps=tuple(steps_list),
            overall_risk_level="LOW",
            requires_confirmation=False,
            ttl_seconds=float(ttl_seconds),
            manifest_summary=f"Navigate menu path {' -> '.join(segs)}",
            execution_constraints={"navigation_only": True},
        )
        manifest.validate()
        return manifest

    idx = 0
    if len(segs) > 1:
        nav_segs = segs[:-1]
        steps_list.append(
            UIAManifestStep(
                step_index=idx,
                step_id="step-menu-navigate",
                operation_type="navigate_menu_path",
                pattern="ExpandCollapsePattern",
                locator_summary=" -> ".join(nav_segs),
                arguments_summary=f"path={' > '.join(nav_segs)}",
                risk_level="LOW",
                boundary="menu_navigate",
                locator=base_loc,
                arguments={"menu_path": list(nav_segs), "collapse_after": False},
            )
        )
        idx += 1

    leaf = segs[-1]
    leaf_loc: Dict[str, Any] = {
        "hwnd": int(hwnd),
        "element_name": leaf,
        "control_type": "MenuItem",
    }
    eff_pid = base_loc.get("pid") if base_loc.get("pid") is not None else base_loc.get("process_id")
    if eff_pid is not None:
        leaf_loc["pid"] = int(eff_pid)
    if base_loc.get("process_name"):
        leaf_loc["process_name"] = str(base_loc["process_name"])
    if base_loc.get("expected_window_title"):
        leaf_loc["expected_window_title"] = str(base_loc["expected_window_title"])

    act_args: Dict[str, Any] = {"menu_path": list(segs)}
    if root_locator is not None:
        act_args["root_locator"] = dict(base_loc)

    steps_list.append(
        UIAManifestStep(
            step_index=idx,
            step_id="step-menu-activate",
            operation_type="activate_menu_item",
            pattern="InvokePattern",
            locator_summary=f"MenuItem '{' -> '.join(segs)}'",
            arguments_summary=f"leaf={leaf!r}",
            risk_level="DANGEROUS",
            boundary="menu_activate",
            locator=leaf_loc,
            arguments=act_args,
        )
    )
    manifest = UIAOperationManifest(
        manifest_id=mid,
        plan_id=pid,
        steps=tuple(steps_list),
        overall_risk_level="DANGEROUS",
        requires_confirmation=True,
        ttl_seconds=float(ttl_seconds),
        manifest_summary=f"Activate menu item '{' -> '.join(segs)}'",
    )
    manifest.validate()
    return manifest


__all__ = [
    "UIAManifestExecutionResult",
    "UIAManifestStep",
    "UIAManifestStepResult",
    "UIAOperationManifest",
    "build_menu_manifest",
    "canonical_step_risk",
]
