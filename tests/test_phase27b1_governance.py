"""
tests/test_phase27b1_governance.py
==================================
M3 Governance, Two-Phase Mutation Handshake, Cross-Process Cancellation /
EmergencyStop, DurableConfirmationStore consumption, and INDETERMINATE
recovery tests across UIAWorkerClient, UIASkill, AgentLoop, and AgentController.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

from core.agent_loop import AgentLoop, ExecutionContext, GoalStatus
from core.cancellation import CancellationToken, EmergencyStop
from core.durable_confirmation_store import DurableConfirmationStore
from core.skills.base import SkillContext, SkillRequest
from core.skills.uia_skill import UIASkill
from core.uia_adapter import (
    UIAAdapter,
    UIAElementInfo,
    UIALocator as LegacyUIALocator,
    compute_uia_operation_fingerprint,
)
from core.uia_audit import UIAAuditLogger
from core.uia_contracts import (
    AuthContext,
    UIAContractError,
    UIAIPCSerializationError,
    UIAIndeterminateError,
    UIALocator,
    UIAOperationRequest,
    UIAOperationResult,
    UIAOperationStatus,
    UIAPatternType,
)
from core.uia_worker_client import UIAWorkerClient


# ---------------------------------------------------------------------------
# Live tkinter target helper (real HWND + real InvokePattern + ValuePattern)
# ---------------------------------------------------------------------------

def _launch_tk_target(tmp_dir: Path):
    """Launch a real Win32 GUI window with native BUTTON (InvokePattern) and EDIT (ValuePattern)."""
    state_file = tmp_dir / "win32_state.json"
    script_file = tmp_dir / "win32_app.py"
    script_file.write_text(
        textwrap.dedent(
            f"""
            import json
            import win32api
            import win32con
            import win32gui

            state_path = {repr(str(state_file))}
            clicks = {{"count": 0}}
            BTN_ID = 1001
            EDIT_ID = 1002

            def wnd_proc(hwnd, msg, wparam, lparam):
                if msg == win32con.WM_COMMAND:
                    ctrl_id = win32api.LOWORD(wparam)
                    notif = win32api.HIWORD(wparam)
                    if ctrl_id == BTN_ID and notif == win32con.BN_CLICKED:
                        clicks["count"] += 1
                        with open(state_path, "w", encoding="utf-8") as f:
                            json.dump(clicks, f)
                        return 0
                elif msg == win32con.WM_DESTROY:
                    win32gui.PostQuitMessage(0)
                    return 0
                return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

            hinst = win32api.GetModuleHandle(None)
            cls_name = "Nemo27b1GovTarget"
            wc = win32gui.WNDCLASS()
            wc.lpfnWndProc = wnd_proc
            wc.lpszClassName = cls_name
            wc.hInstance = hinst
            wc.hbrBackground = win32con.COLOR_WINDOW + 1
            win32gui.RegisterClass(wc)

            hwnd = win32gui.CreateWindowEx(
                0,
                cls_name,
                "NEMO 27B1 Governance Target",
                win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
                120,
                120,
                340,
                180,
                0,
                0,
                hinst,
                None,
            )
            win32gui.CreateWindowEx(
                0,
                "BUTTON",
                "GovInvokeBtn",
                win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.BS_PUSHBUTTON,
                20,
                20,
                140,
                32,
                hwnd,
                BTN_ID,
                hinst,
                None,
            )
            win32gui.CreateWindowEx(
                win32con.WS_EX_CLIENTEDGE,
                "EDIT",
                "",
                win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.ES_LEFT | win32con.ES_AUTOHSCROLL,
                20,
                70,
                220,
                28,
                hwnd,
                EDIT_ID,
                hinst,
                None,
            )
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            win32gui.UpdateWindow(hwnd)
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump({{"hwnd": int(hwnd), "count": 0}}, f)
            print(f"READY:{{int(hwnd)}}", flush=True)
            win32gui.PumpMessages()
            """
        ),
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        [sys.executable, str(script_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    hwnd = None
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        line = proc.stdout.readline().strip()
        if line.startswith("READY:"):
            hwnd = int(line.split(":", 1)[1])
            break
    if hwnd is None:
        err = proc.stderr.read() if proc.stderr else ""
        proc.kill()
        raise RuntimeError(f"Failed to start Win32 governance target: {err}")
    return proc, hwnd, state_file


# ---------------------------------------------------------------------------
# Tests: Worker Two-Phase Gate + DurableConfirmationStore + UIASkill
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only live UIA worker tests")
def test_m3_two_phase_gate_requires_durable_token_before_mutation_permit(tmp_path):
    proc, hwnd, state_file = _launch_tk_target(tmp_path)
    store = DurableConfirmationStore(data_dir=tmp_path / "conf")
    audit = UIAAuditLogger(log_path=tmp_path / "audit.jsonl")
    estop = EmergencyStop()
    client = UIAWorkerClient(emergency_stop=estop, audit_logger=audit)
    skill = UIASkill(audit_logger=audit, worker_client=client)

    try:
        ctx = SkillContext(
            runtime=None,
            emergency_stop=estop,
            confirmation_store=store,
        )
        # Step 1: Unconfirmed consequential invoke_element must return needs_confirmation
        # after resolving element in worker at PREPARED, with ZERO COM mutation.
        req1 = SkillRequest(
            intent="uia.invoke",
            text="click button",
            confidence=0.95,
            action="invoke_element",
            action_args={"hwnd": hwnd, "name": "GovInvokeBtn"},
        )
        resp1 = skill.execute(req1, ctx)
        assert resp1.success is False
        assert resp1.data.get("needs_confirmation") is True
        fp = resp1.data["operation_fingerprint"]
        assert len(fp) == 64

        state_before = json.loads(state_file.read_text(encoding="utf-8"))
        assert state_before["count"] == 0

        # Step 2: Register durable confirmation bound to exact fingerprint
        binding_id = "bind-m3-001"
        plan_id = "plan-m3-001"
        step_id = "step-1"
        store.register(
            binding_id=binding_id,
            plan_id=plan_id,
            step_id=step_id,
            operation_fingerprint=fp,
            ttl_seconds=120.0,
        )

        # Boolean confirmed=True alone must STILL fail closed
        req_bool = SkillRequest(
            intent="uia.invoke",
            text="click button",
            confidence=0.95,
            action="invoke_element",
            action_args={"hwnd": hwnd, "name": "GovInvokeBtn", "confirmed": True},
        )
        resp_bool = skill.execute(req_bool, ctx)
        assert resp_bool.success is False
        assert resp_bool.data.get("needs_confirmation") is True
        assert json.loads(state_file.read_text(encoding="utf-8"))["count"] == 0

        # Step 3: Valid durable token authorizes MUTATION_PERMIT and invokes real button
        req2 = SkillRequest(
            intent="uia.invoke",
            text="click button",
            confidence=0.95,
            action="invoke_element",
            action_args={
                "hwnd": hwnd,
                "name": "GovInvokeBtn",
                "confirmation_token": binding_id,
                "plan_id": plan_id,
                "step_id": step_id,
            },
        )
        resp2 = skill.execute(req2, ctx)
        assert resp2.success is True, resp2.message
        assert resp2.data["is_untrusted"] is True
        assert resp2.data["verified_state"]["invoked"] is True

        # Wait briefly for tk mainloop callback to flush state_file
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if json.loads(state_file.read_text(encoding="utf-8"))["count"] >= 1:
                break
            time.sleep(0.05)
        assert json.loads(state_file.read_text(encoding="utf-8"))["count"] == 1

        # Step 4: Token replay MUST be rejected (single-use)
        resp_replay = skill.execute(req2, ctx)
        assert resp_replay.success is False
        assert resp_replay.data.get("needs_confirmation") is True
        assert json.loads(state_file.read_text(encoding="utf-8"))["count"] == 1
    finally:
        client.shutdown(graceful=True)
        proc.kill()
        proc.wait(timeout=3.0)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only live UIA worker tests")
def test_m3_auth_context_validation_at_prepared_and_ipc_isolation(tmp_path):
    proc, hwnd, state_file = _launch_tk_target(tmp_path)
    store = DurableConfirmationStore(data_dir=tmp_path / "conf2")
    audit = UIAAuditLogger(log_path=tmp_path / "audit2.jsonl")
    client = UIAWorkerClient(audit_logger=audit)

    try:
        # First discover/inspect element info so we can compute matching fingerprint
        inspect_req = UIAOperationRequest.create(
            operation_type="inspect_element",
            control_pattern=UIAPatternType.NONE,
            locator=UIALocator(hwnd=hwnd, element_name="GovInvokeBtn"),
        )
        inspect_res = client.execute(inspect_req)
        assert inspect_res.status == UIAOperationStatus.SUCCESS
        elem_d = inspect_res.element_info
        assert elem_d is not None and elem_d.get("is_untrusted") is True

        elem_info_obj = UIAElementInfo(
            control_type=str(elem_d.get("control_type") or ""),
            name=str(elem_d.get("name") or ""),
            automation_id=str(elem_d.get("automation_id") or ""),
            class_name=str(elem_d.get("class_name") or ""),
            is_enabled=bool(elem_d.get("is_enabled", True)),
            is_offscreen=bool(elem_d.get("is_offscreen", False)),
            is_password=bool(elem_d.get("is_password", False)),
            supported_patterns=list(elem_d.get("supported_patterns") or []),
            value=elem_d.get("value"),
            hwnd=hwnd,
            process_id=int(elem_d.get("process_id") or 0),
            depth=int(elem_d.get("depth") or 0),
        )
        fp = compute_uia_operation_fingerprint(
            "invoke_element",
            elem_info_obj,
            LegacyUIALocator(hwnd=hwnd, name="GovInvokeBtn"),
        )

        store.register(
            binding_id="authctx-bind-1",
            plan_id="plan-ac",
            step_id="step-ac",
            operation_fingerprint=fp,
        )
        auth_ctx = AuthContext(
            binding_id="authctx-bind-1",
            operation_fingerprint=fp,
            confirmation_token="authctx-bind-1",
            plan_id="plan-ac",
            step_id="step-ac",
        )
        with pytest.raises(UIAIPCSerializationError):
            auth_ctx.to_dict()

        # Wrong fingerprint in AuthContext must fail at PREPARED with zero mutation
        bad_auth = AuthContext(
            binding_id="authctx-bind-1",
            operation_fingerprint="0" * 64,
            confirmation_token="authctx-bind-1",
            plan_id="plan-ac",
            step_id="step-ac",
        )
        req_bad = UIAOperationRequest.create(
            operation_type="invoke_element",
            control_pattern=UIAPatternType.INVOKE,
            locator=UIALocator(hwnd=hwnd, element_name="GovInvokeBtn"),
        )
        res_bad = client.execute(req_bad, auth_context=bad_auth, confirmation_store=store)
        assert res_bad.status == UIAOperationStatus.CONFIRMATION_REQUIRED
        assert res_bad.may_have_mutated is False

        # Valid AuthContext succeeds
        req_ok = UIAOperationRequest.create(
            operation_type="invoke_element",
            control_pattern=UIAPatternType.INVOKE,
            locator=UIALocator(hwnd=hwnd, element_name="GovInvokeBtn"),
        )
        res_ok = client.execute(req_ok, auth_context=auth_ctx, confirmation_store=store)
        assert res_ok.status == UIAOperationStatus.SUCCESS, res_ok.error_message
        assert res_ok.verified_state["invoked"] is True
    finally:
        client.shutdown(graceful=True)
        proc.kill()
        proc.wait(timeout=3.0)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only live UIA worker tests")
def test_m3_cancellation_and_worker_crash_pre_vs_post_dispatch_indeterminate(tmp_path):
    proc, hwnd, state_file = _launch_tk_target(tmp_path)
    audit = UIAAuditLogger(log_path=tmp_path / "audit_indet.jsonl")
    estop = EmergencyStop()
    client = UIAWorkerClient(emergency_stop=estop, audit_logger=audit)

    try:
        always_allow = lambda _elem, _req: {"authorized": True, "fingerprint": "f" * 64}

        # 1) Cancel at PREPARED (before MUTATION_DISPATCHED) -> CANCELLED, may_have_mutated=False
        tok_pre = CancellationToken()

        def _cancel_at_prepared(stage: str, _c: UIAWorkerClient) -> None:
            if stage == "PREPARED":
                tok_pre.cancel("cancelled at prepared gate")

        req1 = UIAOperationRequest.create(
            operation_type="invoke_element",
            control_pattern=UIAPatternType.INVOKE,
            locator=UIALocator(hwnd=hwnd, element_name="GovInvokeBtn"),
            deadline_ms=3000,
        )
        res_pre = client.execute(
            req1,
            cancellation_token=tok_pre,
            confirmation_validator=always_allow,
            _fault_injector=_cancel_at_prepared,
        )
        assert res_pre.status == UIAOperationStatus.CANCELLED
        assert res_pre.may_have_mutated is False
        assert json.loads(state_file.read_text(encoding="utf-8"))["count"] == 0

        # 2) Worker crash AFTER MUTATION_DISPATCHED -> INDETERMINATE, may_have_mutated=True, requires_reinspection=True
        def _kill_post_dispatch(stage: str, c: UIAWorkerClient) -> None:
            if stage == "MUTATION_DISPATCHED":
                c.kill_worker()

        req2 = UIAOperationRequest.create(
            operation_type="invoke_element",
            control_pattern=UIAPatternType.INVOKE,
            locator=UIALocator(hwnd=hwnd, element_name="GovInvokeBtn"),
            deadline_ms=3000,
        )
        res_indet = client.execute(
            req2,
            confirmation_validator=always_allow,
            _fault_injector=_kill_post_dispatch,
        )
        assert res_indet.status == UIAOperationStatus.INDETERMINATE
        assert res_indet.may_have_mutated is True
        assert res_indet.requires_reinspection is True

        # Verify audit log recorded UIAIndeterminateError failure
        audit_text = (tmp_path / "audit_indet.jsonl").read_text(encoding="utf-8")
        assert "UIAIndeterminateError" in audit_text

        # 3) EmergencyStop AFTER MUTATION_DISPATCHED -> INDETERMINATE
        def _estop_post_dispatch(stage: str, _c: UIAWorkerClient) -> None:
            if stage == "MUTATION_DISPATCHED":
                estop.activate(reason="mid-mutation estop")

        req3 = UIAOperationRequest.create(
            operation_type="invoke_element",
            control_pattern=UIAPatternType.INVOKE,
            locator=UIALocator(hwnd=hwnd, element_name="GovInvokeBtn"),
            deadline_ms=3000,
        )
        res_estop_post = client.execute(
            req3,
            emergency_stop=estop,
            confirmation_validator=always_allow,
            _fault_injector=_estop_post_dispatch,
        )
        assert res_estop_post.status == UIAOperationStatus.INDETERMINATE
        assert res_estop_post.may_have_mutated is True
        assert res_estop_post.requires_reinspection is True
    finally:
        client.shutdown(graceful=False)
        proc.kill()
        proc.wait(timeout=3.0)


# ---------------------------------------------------------------------------
# Tests: AgentLoop & AgentController INDETERMINATE Recovery
# ---------------------------------------------------------------------------


@dataclass
class _FakeStep:
    description: str
    action: str = "invoke_element"
    parameters: Dict[str, Any] = field(default_factory=dict)
    optional: bool = True
    can_retry: bool = True


@dataclass
class _FakePlan:
    goal: str
    steps: List[_FakeStep]
    summary: str = ""


def test_m3_agent_loop_indeterminate_never_retries_or_replans():
    mock_planner = MagicMock()
    loop = AgentLoop(planner=mock_planner, memory=None)

    plan = _FakePlan(
        goal="click submit",
        steps=[
            _FakeStep("invoke submit button", can_retry=True, optional=True),
            _FakeStep("next step must never run", can_retry=False, optional=False),
        ],
    )
    runtime = MagicMock()
    runtime.run.side_effect = [
        {
            "status": "indeterminate",
            "message": "worker crashed post-dispatch",
            "may_have_mutated": True,
            "requires_reinspection": True,
        },
        {"status": "success", "message": "should not run"},
    ]
    ctx = ExecutionContext(runtime=runtime, confirmation_fn=lambda _desc: True)

    res = loop.run_goal("click submit", plan, ctx)
    assert res["status"] == "indeterminate"
    assert res["may_have_mutated"] is True
    assert res["requires_reinspection"] is True
    assert res["replans"] == 0
    assert runtime.run.call_count == 1
    assert mock_planner.plan.call_count == 0
    assert loop.status == GoalStatus.FAILED


def test_m3_agent_loop_indeterminate_exception_never_retries():
    mock_planner = MagicMock()
    loop = AgentLoop(planner=mock_planner, memory=None)
    indet_result = UIAOperationResult(
        request_id="req-1",
        operation_id="op-1",
        status=UIAOperationStatus.INDETERMINATE,
        may_have_mutated=True,
        requires_reinspection=True,
        error_message="pipe disconnected",
        last_known_state="MUTATION_DISPATCHED",
    )

    plan = _FakePlan(
        goal="set value",
        steps=[_FakeStep("set text value", can_retry=True, optional=True)],
    )
    runtime = MagicMock()
    runtime.run.side_effect = UIAIndeterminateError(indet_result)
    ctx = ExecutionContext(runtime=runtime, confirmation_fn=lambda _desc: True)

    res = loop.run_goal("set value", plan, ctx)
    assert res["status"] == "indeterminate"
    assert res["may_have_mutated"] is True
    assert res["requires_reinspection"] is True
    assert mock_planner.plan.call_count == 0


def test_m3_uia_skill_surfaces_indeterminate_from_worker_client():
    fake_client = MagicMock()
    fake_client.execute.return_value = UIAOperationResult(
        request_id="req-indet",
        operation_id="op-indet",
        status=UIAOperationStatus.INDETERMINATE,
        may_have_mutated=True,
        requires_reinspection=True,
        error_message="Timeout after mutation dispatch",
        last_known_state="MUTATION_DISPATCHED",
    )
    skill = UIASkill(worker_client=fake_client)
    req = SkillRequest(
        intent="uia.invoke",
        text="click",
        confidence=0.95,
        action="invoke_element",
        action_args={"hwnd": 12345, "name": "Submit"},
    )
    resp = skill.execute(req, SkillContext(runtime=None))
    assert resp.success is False
    assert resp.data["status"] == "indeterminate"
    assert resp.data["may_have_mutated"] is True
    assert resp.data["requires_reinspection"] is True
    engine_res = resp.to_engine_result()
    assert engine_res["status"] == "error"
