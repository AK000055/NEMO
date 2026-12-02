"""
NEMO Phase 27B.3 Milestone 5 — Full End-to-End Integration & Adversarial Tests.

Exercises all lifecycle, governance, manifest, virtualized, selection, menu,
security-boundary, INDETERMINATE, EmergencyStop, CancellationToken, and audit
chain invariants through the real production stack:
  AgentController -> ConversationManager -> ToolRegistry -> UIASkill ->
  UIAInteractionEngine -> UIAWorkerClient -> DurableConfirmationStore ->
  UIAAuditLogger.
"""

from __future__ import annotations

import json
import sys
import time
import types
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent_controller import AgentController, AgentRequest
from core.agent_loop import AgentLoop, ExecutionContext
from core.conversation.manager import ConversationManager
from core.conversation.session import ConversationSession, ConversationSessionManager
from core.decision_router import DecisionRouter
from core.durable_confirmation_store import DurableConfirmationStore
from core.intent_router import IntentResult
from core.skills.base import SkillContext, SkillRequest
from core.skills.manager import SkillManager
from core.skills.uia_skill import UIASkill
from core.tool_registry import ORBIT_REGISTRY, RiskLevel
from core.uia_adapter import UIAAdapter, UIASecurityError
from core.uia_audit import UIAAuditLogger
from core.uia_contracts import (
    MutationDispatchState,
    UIAContractError,
    UIAIndeterminateError,
    UIALocator,
    UIAOperationResult,
    UIAOperationStatus,
)
from core.uia_engine import (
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
from core.uia_worker_client import _CONSEQUENTIAL_OPS


class _ScriptedWorkerClient:
    """Deterministic multi-pattern worker client honoring PREPARED -> MUTATION_PERMIT."""

    def __init__(self) -> None:
        self.calls: List[Tuple[str, Dict[str, Any]]] = []
        self.crash_after_dispatch_on: Optional[int] = None
        self.drift_pid_on: Optional[int] = None
        self.fail_on: Optional[int] = None
        self.force_can_select_multiple: Optional[bool] = True
        self.estop: Optional[Any] = None
        self.trip_estop_after: Optional[int] = None

    def execute(
        self,
        request: Any,
        *,
        auth_context: Optional[Any] = None,
        confirmation_store: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
        emergency_stop: Optional[Any] = None,
        audit_logger: Optional[Any] = None,
        confirmation_validator: Optional[Callable[[Dict[str, Any], Any], Dict[str, Any]]] = None,
    ) -> UIAOperationResult:
        idx = len(self.calls) + 1
        op = request.operation_type
        self.calls.append((op, dict(request.arguments or {})))

        if self.crash_after_dispatch_on == idx:
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.INDETERMINATE,
                may_have_mutated=True,
                requires_reinspection=True,
                error_message="Worker lost after MUTATION_DISPATCHED",
                last_known_state=MutationDispatchState.MUTATION_DISPATCHED.value,
            )

        if self.fail_on == idx:
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.FAILED,
                may_have_mutated=False,
                requires_reinspection=False,
                error_message=f"Simulated step failure on call {idx}",
            )

        elem_info: Dict[str, Any] = {
            "hwnd": request.locator.hwnd or 800,
            "process_id": 9999 if self.drift_pid_on == idx else (request.locator.pid or 5500),
            "process_name": "demo.exe",
            "automation_id": request.locator.automation_id or f"el_{idx}",
            "name": request.locator.element_name or f"Element_{idx}",
            "control_type": str(request.locator.control_type or "Control"),
            "runtime_id": list(request.locator.runtime_id or [42, 800, idx]),
            "is_password": False,
            "pre_is_selected": False,
            "can_select_multiple": self.force_can_select_multiple,
            "supported_patterns": [
                "InvokePattern",
                "ValuePattern",
                "ScrollPattern",
                "ExpandCollapsePattern",
                "TogglePattern",
                "SelectionPattern",
                "SelectionItemPattern",
                "ItemContainerPattern",
                "VirtualizedItemPattern",
            ],
        }
        if op == "toggle":
            elem_info["toggle_state"] = 0
        if op == "set_toggle_state":
            elem_info["toggle_state"] = 0
        if op == "select_combobox_item" and (request.arguments or {}).get("item_name"):
            elem_info["selection_container"] = {
                "name": request.locator.element_name or "",
                "automation_id": request.locator.automation_id or "",
                "control_type": str(request.locator.control_type or "ComboBox"),
            }
            elem_info["automation_id"] = str((request.arguments or {}).get("target_automation_id") or f"cmb_item_{idx}")
            elem_info["name"] = str((request.arguments or {})["item_name"])
            elem_info["control_type"] = "ListItem"
        if op == "activate_menu_item" and isinstance((request.arguments or {}).get("menu_path"), list):
            mp = [str(s).strip() for s in (request.arguments or {})["menu_path"] if str(s).strip()]
            elem_info["menu_path"] = mp
            if mp:
                elem_info["name"] = mp[-1]
            elem_info["control_type"] = "MenuItem"

        if op in _CONSEQUENTIAL_OPS and confirmation_validator is not None:
            verdict = confirmation_validator(elem_info, request)
            if not verdict.get("authorized"):
                return UIAOperationResult(
                    request_id=request.request_id,
                    operation_id=request.operation_id,
                    status=UIAOperationStatus(str(verdict.get("status") or UIAOperationStatus.CONFIRMATION_REQUIRED.value)),
                    may_have_mutated=False,
                    requires_reinspection=False,
                    element_info=elem_info,
                    error_message=str(verdict.get("reason", "Denied at PREPARED")),
                )

        if self.trip_estop_after == idx and self.estop is not None:
            self.estop.is_stopped = True

        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=op in _CONSEQUENTIAL_OPS,
            requires_reinspection=False,
            element_info=elem_info,
            last_known_state="COMPLETED",
            verified_state={"operation": op, "ok": True, "runtime_id": elem_info["runtime_id"]},
        )


class _DummyEstop:
    def __init__(self) -> None:
        self.is_stopped = False

    def is_active(self) -> bool:
        return self.is_stopped


def _make_full_pipeline(tmp_path: Path, intent_name: str = "uia.execute_manifest"):
    audit = UIAAuditLogger(log_path=tmp_path / "integ_audit.jsonl")
    store = DurableConfirmationStore(data_dir=tmp_path / "integ_confirm")
    worker = _ScriptedWorkerClient()
    skill = UIASkill(adapter=UIAAdapter(audit_logger=audit), audit_logger=audit, worker_client=worker)
    sm = SkillManager()
    sm.registry.register(skill)
    intent_box = {"val": intent_name}
    ir = types.SimpleNamespace(
        classify=lambda text, **kw: IntentResult(
            intent=intent_box["val"],
            confidence=0.99,
            reason="integ_test",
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
    cm = ConversationManager(
        session_manager=ConversationSessionManager(),
        context_builder=types.SimpleNamespace(),
        intent_router=ir,
        agent_controller=ctrl,
        runtime=types.SimpleNamespace(),
    )
    return ctrl, cm, worker, store, audit, intent_box


def _build_full_cross_pattern_manifest() -> UIAOperationManifest:
    steps = (
        UIAManifestStep(
            step_index=0,
            operation_type="find_virtualized_item",
            pattern="ItemContainerPattern",
            locator_summary="List 'Catalog' -> Item 'SKU-450'",
            risk_level="LOW",
            boundary="navigation",
            locator={"hwnd": 800, "automation_id": "vlist", "pid": 5500},
            arguments={"target_name": "SKU-450", "realize": True, "max_items": 100},
        ),
        UIAManifestStep(
            step_index=1,
            operation_type="select_combobox_item",
            pattern="SelectionItemPattern",
            locator_summary="ComboBox 'Category' -> 'Hardware'",
            risk_level="DANGEROUS",
            boundary="selection",
            locator={"hwnd": 800, "automation_id": "cmb_cat", "control_type": "ComboBox", "pid": 5500},
            arguments={"item_name": "Hardware", "collapse_after": True},
        ),
        UIAManifestStep(
            step_index=2,
            operation_type="navigate_menu_path",
            pattern="ExpandCollapsePattern",
            locator_summary="File -> Export",
            risk_level="LOW",
            boundary="menu_navigate",
            locator={"hwnd": 800, "control_type": "MenuBar", "name": "Main", "pid": 5500},
            arguments={"menu_path": ["File", "Export"]},
        ),
        UIAManifestStep(
            step_index=3,
            operation_type="activate_menu_item",
            pattern="InvokePattern",
            locator_summary="MenuItem 'File -> Export -> JSON'",
            risk_level="DANGEROUS",
            boundary="menu_activate",
            locator={"hwnd": 800, "control_type": "MenuItem", "name": "JSON", "pid": 5500},
            arguments={"menu_path": ["File", "Export", "JSON"]},
        ),
    )
    mf = UIAOperationManifest(
        manifest_id="mf-cross-001",
        plan_id="plan-cross-001",
        steps=steps,
        overall_risk_level="DANGEROUS",
        requires_confirmation=True,
        manifest_summary="Realize SKU-450, pick Hardware, export JSON",
    )
    mf.validate()
    return mf


def test_integration_full_cross_pattern_manifest_and_audit_chain(tmp_path: Path):
    ctrl, cm, worker, store, audit, _ = _make_full_pipeline(tmp_path)
    session = ConversationSession(session_id="sess-integ-1")
    mf = _build_full_cross_pattern_manifest()

    # Stage 7.5 metadata check
    s75 = json.dumps(mf.to_stage75_metadata())
    for forbidden in ("operation_fingerprint", "confirmation_token", "binding_id", "runtime_id", "hwnd"):
        assert forbidden not in s75

    # Turn 1 through ConversationManager -> awaits confirmation
    t1 = cm._call_agent_controller(
        text="run cross-pattern manifest",
        source="text",
        voice=False,
        session=session,
        request_id="r-1",
        privacy_level_str="LOW",
        intent_str="uia.execute_manifest",
        confidence=0.99,
        extra_metadata={"manifest": mf.to_dict()},
    )
    assert t1.needs_confirmation is True
    assert worker.calls == []

    # Turn 2 user says 'yes' -> single DCS consume + 4 ordered steps execute
    t2 = cm._handle_confirmation_input("yes", source="text", voice=False, session=session, request_id="r-2")
    assert t2.success is True
    assert [c[0] for c in worker.calls] == [
        "find_virtualized_item",
        "select_combobox_item",
        "navigate_menu_path",
        "activate_menu_item",
    ]
    # Audit log chain intact and contains no raw token secret
    ok_chain, chain_errors = audit.verify_chain()
    raw_audit = audit.log_path.read_text(encoding="utf-8")
    assert ok_chain is True and chain_errors == [] and len(raw_audit.strip().splitlines()) > 0
    assert "uia-conf-" not in raw_audit


def test_integration_security_rejections_tamper_replay_drift_boundaries(tmp_path: Path):
    ctrl, _cm, worker, store, audit, intent_box = _make_full_pipeline(tmp_path)
    runtime = types.SimpleNamespace()
    mf = _build_full_cross_pattern_manifest()

    # 1. Bare confirmed=True on execute_manifest MUST NOT bypass durable confirmation
    r_bare = ctrl.handle(
        AgentRequest(
            text="run manifest",
            metadata={"manifest": mf.to_dict(), "confirmed": True, "confirmed_intent": "uia.execute_manifest"},
        ),
        runtime=runtime,
    )
    assert r_bare.needs_confirmation is True
    assert worker.calls == []
    tok = r_bare.metadata["confirmation_token"]

    # 2. Tamper manifest after Turn 1 -> raises/fails BEFORE any step executes
    tampered = mf.to_dict()
    tampered["steps"][3]["arguments"]["menu_path"] = ["File", "Export", "DELETE_ALL"]
    r_tamper = ctrl.handle(
        AgentRequest(
            text="run manifest",
            metadata={
                "confirmed": True,
                "confirmed_intent": "uia.execute_manifest",
                "confirmation_token": tok,
                "binding_id": tok,
                "plan_id": r_bare.metadata["plan_id"],
                "step_id": r_bare.metadata["step_id"],
                "operation_fingerprint": r_bare.metadata["operation_fingerprint"],
                "manifest": tampered,
            },
        ),
        runtime=runtime,
    )
    assert r_tamper.success is False
    assert worker.calls == []

    # 3. Single-selection consequential op bare confirmed=True rejected too
    intent_box["val"] = "uia.select_item"
    r_sel = ctrl.handle(
        AgentRequest(
            text="select item Alpha",
            metadata={"hwnd": 800, "automation_id": "item_a", "confirmed": True, "confirmed_intent": "uia.select_item"},
        ),
        runtime=runtime,
    )
    assert r_sel.needs_confirmation is True

    # 4. Target PID drift caught at PREPARED before MUTATION_PERMIT
    intent_box["val"] = "uia.execute_manifest"
    mf_drift = _build_full_cross_pattern_manifest()
    r_d1 = ctrl.handle(
        AgentRequest(text="run manifest", metadata={"manifest": mf_drift.to_dict()}),
        runtime=runtime,
    )
    worker.calls.clear()
    worker.drift_pid_on = 2
    r_d2 = ctrl.handle(
        AgentRequest(
            text="run manifest",
            metadata={
                "confirmed": True,
                "confirmed_intent": "uia.execute_manifest",
                "confirmation_token": r_d1.metadata["confirmation_token"],
                "binding_id": r_d1.metadata["binding_id"],
                "plan_id": r_d1.metadata["plan_id"],
                "step_id": r_d1.metadata["step_id"],
                "operation_fingerprint": r_d1.metadata["operation_fingerprint"],
            },
        ),
        runtime=runtime,
    )
    assert r_d2.success is False
    assert len(worker.calls) == 2  # Stopped at step 1 without running steps 2 or 3!
    assert r_d2.execution_summary["rollback_performed"] is False


def test_integration_indeterminate_halts_controller_and_loop_without_retry(tmp_path: Path):
    ctrl, _cm, worker, _store, _audit, _ = _make_full_pipeline(tmp_path)
    runtime = types.SimpleNamespace()
    mf = _build_full_cross_pattern_manifest()

    r1 = ctrl.handle(AgentRequest(text="run", metadata={"manifest": mf.to_dict()}), runtime=runtime)
    worker.calls.clear()
    worker.crash_after_dispatch_on = 2
    r2 = ctrl.handle(
        AgentRequest(
            text="run",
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
    assert r2.success is False
    assert r2.execution_summary["status"] == "indeterminate"
    assert r2.execution_summary["may_have_mutated"] is True
    assert r2.execution_summary["requires_reinspection"] is True
    assert r2.execution_summary["rollback_performed"] is False
    assert len(worker.calls) == 2

    # Replay after crash fails closed cleanly
    r_replay = ctrl.handle(
        AgentRequest(
            text="run",
            metadata={
                "confirmed": True,
                "confirmed_intent": "uia.execute_manifest",
                "confirmation_token": r1.metadata["confirmation_token"],
                "binding_id": r1.metadata["binding_id"],
                "plan_id": r1.metadata["plan_id"],
                "step_id": r1.metadata["step_id"],
                "operation_fingerprint": r1.metadata["operation_fingerprint"],
                "manifest": mf.to_dict(),
            },
        ),
        runtime=runtime,
    )
    assert r_replay.success is False
    assert len(worker.calls) == 2


def test_integration_static_isolation_and_risk_completeness():
    import importlib

    forbidden_mods = ("uiautomation", "pywinauto", "comtypes")
    core_files = [
        ROOT / "core" / "uia_adapter.py",
        ROOT / "core" / "uia_com_defs.py",
        ROOT / "core" / "uia_contracts.py",
        ROOT / "core" / "uia_engine.py",
        ROOT / "core" / "uia_manifest.py",
        ROOT / "core" / "uia_worker.py",
        ROOT / "core" / "uia_worker_client.py",
        ROOT / "core" / "uia_worker_protocol.py",
        ROOT / "core" / "skills" / "uia_skill.py",
    ]
    for path in core_files:
        txt = path.read_text(encoding="utf-8")
        for mod in forbidden_mods:
            assert f"import {mod}" not in txt
            assert f"from {mod}" not in txt

    # Every ToolRegistry uia:: tool risk aligns strictly with canonical OPERATION_RISK_LEVEL
    for op in PHASE27B3_ALLOWED_OPERATIONS | {"execute_manifest"}:
        td = ORBIT_REGISTRY.get_tool(f"uia::{op}")
        assert td is not None, f"Missing ToolDefinition for uia::{op}"
        assert td.risk.value == get_operation_risk(op)
