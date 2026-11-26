"""
tests/test_phase27b1_hung_app.py
==============================
NEMO Phase 27B.1 (M5) — Live Hung-App Failure Injection, INDETERMINATE Recovery,
and Worker Replacement Verification.

Simulates real unresponsive Win32 target windows (message-loop freeze before COM
walk, and synchronous COM hang inside WM_COMMAND/BN_CLICKED after MUTATION_DISPATCHED)
to prove:
  - Parent unblocks deterministically at deadline_ms (not blocked for 8s COM hang).
  - Pre-dispatch hang -> TIMEOUT with may_have_mutated=False.
  - Post-dispatch hang -> INDETERMINATE with may_have_mutated=True, requires_reinspection=True,
    last_known_state="MUTATION_DISPATCHED", and UIAIndeterminateError audited.
  - Hung worker PID is killed and cleaned up; next op spawns generation + 1 and succeeds.
  - AgentLoop treats live hung-app INDETERMINATE as terminal (zero retries, zero replans).
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

import psutil
import pytest

from core.agent_loop import AgentLoop, ExecutionContext, GoalStatus
from core.durable_confirmation_store import DurableConfirmationStore
from core.skills.base import SkillContext, SkillRequest
from core.skills.uia_skill import UIASkill
from core.uia_adapter import UIAElementInfo, UIALocator as LegacyUIALocator, compute_uia_operation_fingerprint
from core.uia_audit import UIAAuditLogger
from core.uia_contracts import UIALocator, UIAOperationStatus
from core.uia_engine import UIAInteractionEngine
from core.uia_worker_client import UIAWorkerClient


pytestmark = pytest.mark.skipif(
    sys.platform != "win32",
    reason="Phase 27B.1 hung-app COM tests require Windows",
)


_HUNG_TARGET_SCRIPT = r'''
import json, os, sys, time
import win32api, win32con, win32gui

WM_FREEZE = win32con.WM_USER + 10
HANG_SECONDS = float(sys.argv[1])
HANG_ON_CLICK = sys.argv[2] == "1"
state_file = sys.argv[3]

def log_ev(ev: str):
    with open(state_file, "a", encoding="utf-8") as f:
        f.write(ev + "\n")

def wndproc(hwnd, msg, wparam, lparam):
    if msg == WM_FREEZE:
        log_ev("FREEZE_START")
        time.sleep(float(wparam) if wparam else HANG_SECONDS)
        log_ev("FREEZE_END")
        return 0
    if msg == win32con.WM_COMMAND:
        cid = win32api.LOWORD(wparam)
        code = win32api.HIWORD(wparam)
        if cid == 301 and code == 0:
            log_ev("CLICK_START")
            if HANG_ON_CLICK:
                time.sleep(HANG_SECONDS)
            log_ev("CLICK_END")
        return 0
    if msg == win32con.WM_CLOSE:
        win32gui.DestroyWindow(hwnd)
        return 0
    if msg == win32con.WM_DESTROY:
        win32gui.PostQuitMessage(0)
        return 0
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

wc = win32gui.WNDCLASS()
wc.lpfnWndProc = wndproc
wc.lpszClassName = f"NemoHungTarget_{os.getpid()}"
wc.hInstance = win32api.GetModuleHandle(None)
atom = win32gui.RegisterClass(wc)

hwnd = win32gui.CreateWindowEx(
    0, atom, f"NEMO Hung Target {os.getpid()}",
    win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
    140, 140, 420, 220, 0, 0, wc.hInstance, None,
)
win32gui.CreateWindowEx(
    0, "BUTTON", "HangBtn",
    win32con.WS_CHILD | win32con.WS_VISIBLE,
    20, 20, 140, 32, hwnd, 301, wc.hInstance, None,
)
win32gui.CreateWindowEx(
    win32con.WS_EX_CLIENTEDGE, "EDIT", "initial",
    win32con.WS_CHILD | win32con.WS_VISIBLE | 0x0080,
    20, 70, 220, 26, hwnd, 302, wc.hInstance, None,
)
win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
win32gui.UpdateWindow(hwnd)
print(json.dumps({"hwnd": int(hwnd), "pid": os.getpid()}), flush=True)
win32gui.PumpMessages()
'''


@contextmanager
def _spawn_target(tmp_path: Path, *, name: str, hang_seconds: float = 8.0, hang_on_click: bool = False) -> Iterator[Tuple[int, int, Path]]:
    state_file = tmp_path / f"{name}_events.txt"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _HUNG_TARGET_SCRIPT,
            str(hang_seconds),
            "1" if hang_on_click else "0",
            str(state_file),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        if not line:
            err = proc.stderr.read() if proc.stderr else ""
            pytest.skip(f"Could not launch Win32 target: {err}")
        info = json.loads(line)
        time.sleep(0.15)
        yield int(info["hwnd"]), int(info["pid"]), state_file
    finally:
        if proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=3.0)
            except Exception:
                pass


def _wait_pid_dead(pid: int, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not psutil.pid_exists(pid):
            return True
        time.sleep(0.05)
    return not psutil.pid_exists(pid)


def test_m5_hung_target_pre_dispatch_timeout_and_worker_recovery(tmp_path: Path):
    """Pre-dispatch COM hang must unblock at deadline_ms, return TIMEOUT, kill worker, and recover."""
    import win32api
    import win32con

    client = UIAWorkerClient()
    try:
        with _spawn_target(tmp_path, name="hung_pre", hang_seconds=8.0, hang_on_click=False) as (hung_hwnd, _p1, _sf1), \
             _spawn_target(tmp_path, name="alive", hang_seconds=0.1, hang_on_click=False) as (live_hwnd, _p2, _sf2):
            engine = UIAInteractionEngine(worker_client=client)

            # Warm up worker on alive target
            res_ok = engine.execute_action("inspect_window", hwnd=live_hwnd, arguments={"max_depth": 3})
            assert res_ok.status == UIAOperationStatus.SUCCESS
            hung_worker_pid = client.worker_pid
            assert hung_worker_pid is not None
            assert client.worker_generation == 1

            # Freeze hung_hwnd's GUI message loop for 8 seconds
            win32api.PostMessage(hung_hwnd, win32con.WM_USER + 10, 8, 0)
            time.sleep(0.08)

            # Execute pre-dispatch inspect_window with 500ms deadline
            t0 = time.perf_counter()
            res_to = engine.execute_action(
                "inspect_window",
                hwnd=hung_hwnd,
                arguments={"max_depth": 3},
                deadline_ms=500,
            )
            unblock_ms = (time.perf_counter() - t0) * 1000.0
            print(f"\n[M5_TIMINGS] pre_dispatch_unblock_ms={unblock_ms:.2f}")

            assert res_to.status == UIAOperationStatus.TIMEOUT
            assert res_to.may_have_mutated is False
            assert unblock_ms < 2500.0
            assert _wait_pid_dead(hung_worker_pid), f"Hung worker pid={hung_worker_pid} was not terminated"

            # Next operation auto-spawns replacement worker and succeeds
            res_rec = engine.execute_action(
                "inspect_element",
                hwnd=live_hwnd,
                locator=UIALocator(hwnd=live_hwnd, automation_id="301"),
                deadline_ms=4000,
            )
            assert res_rec.status == UIAOperationStatus.SUCCESS, res_rec.error_message
            assert client.worker_generation == 2
            assert client.worker_pid is not None and client.worker_pid != hung_worker_pid
    finally:
        client.shutdown(graceful=False)


def test_m5_hung_target_post_dispatch_indeterminate_and_recovery(tmp_path: Path):
    """Post-dispatch COM hang on invoke_element must return INDETERMINATE and recycle cleanly."""
    audit_path = tmp_path / "m5_indet_audit.jsonl"
    audit = UIAAuditLogger(log_path=audit_path)
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")
    client = UIAWorkerClient(audit_logger=audit)

    try:
        with _spawn_target(tmp_path, name="hung_post", hang_seconds=8.0, hang_on_click=True) as (hung_hwnd, _p1, sf1), \
             _spawn_target(tmp_path, name="alive2", hang_seconds=0.1, hang_on_click=False) as (live_hwnd, _p2, _sf2):
            engine = UIAInteractionEngine(worker_client=client, audit_logger=audit)

            # Inspect button while window is responsive
            res_el = engine.execute_action(
                "inspect_element",
                hwnd=hung_hwnd,
                locator=UIALocator(hwnd=hung_hwnd, automation_id="301"),
            )
            assert res_el.status == UIAOperationStatus.SUCCESS
            hung_worker_pid = client.worker_pid
            assert hung_worker_pid is not None
            assert client.worker_generation == 1

            # Issue durable confirmation
            elem_d = res_el.element_info
            elem_obj = UIAElementInfo(
                control_type=str(elem_d.get("control_type") or ""),
                name=str(elem_d.get("name") or ""),
                automation_id=str(elem_d.get("automation_id") or ""),
                class_name=str(elem_d.get("class_name") or ""),
                is_enabled=bool(elem_d.get("is_enabled", True)),
                is_offscreen=bool(elem_d.get("is_offscreen", False)),
                is_password=bool(elem_d.get("is_password", False)),
                supported_patterns=list(elem_d.get("supported_patterns") or []),
                value=elem_d.get("value"),
                hwnd=hung_hwnd,
                process_id=int(elem_d.get("process_id") or 0),
                depth=int(elem_d.get("depth") or 0),
            )
            loc = LegacyUIALocator(hwnd=hung_hwnd, automation_id="301")
            fp = compute_uia_operation_fingerprint("invoke_element", elem_obj, loc)
            store.register("tok-m5-1", "plan-m5", "step-m5", fp, ttl_seconds=120.0)

            from core.uia_contracts import AuthContext
            auth_ctx = AuthContext(
                binding_id="tok-m5-1",
                operation_fingerprint=fp,
                confirmation_token="tok-m5-1",
                plan_id="plan-m5",
                step_id="step-m5",
            )

            # Clicking button 301 blocks wndproc inside WM_COMMAND for 8s -> hangs COM Invoke!
            t0 = time.perf_counter()
            res_inv = engine.execute_action(
                "invoke_element",
                hwnd=hung_hwnd,
                locator=UIALocator(hwnd=hung_hwnd, automation_id="301"),
                deadline_ms=600,
                auth_context=auth_ctx,
                confirmation_store=store,
                audit_logger=audit,
            )
            unblock_ms = (time.perf_counter() - t0) * 1000.0
            print(f"\n[M5_TIMINGS] post_dispatch_unblock_ms={unblock_ms:.2f}")

            assert res_inv.status == UIAOperationStatus.INDETERMINATE
            assert res_inv.may_have_mutated is True
            assert res_inv.requires_reinspection is True
            assert res_inv.last_known_state == "MUTATION_DISPATCHED"
            assert unblock_ms < 2500.0

            # Hung worker process must be terminated
            assert _wait_pid_dead(hung_worker_pid), f"Hung worker pid={hung_worker_pid} still alive"

            # UIAIndeterminateError recorded in audit log and chain intact
            assert "UIAIndeterminateError" in audit_path.read_text(encoding="utf-8")
            assert audit.verify_chain()[0] is True

            # Replacement worker spawns cleanly and serves responsive window
            res_rec = engine.execute_action(
                "inspect_element",
                hwnd=live_hwnd,
                locator=UIALocator(hwnd=live_hwnd, automation_id="302"),
                deadline_ms=4000,
            )
            assert res_rec.status == UIAOperationStatus.SUCCESS, res_rec.error_message
            assert res_rec.element_info["value"] == "initial"
            assert client.worker_generation == 2
            assert client.worker_pid is not None and client.worker_pid != hung_worker_pid
    finally:
        client.shutdown(graceful=False)


@dataclass
class _M5Step:
    description: str
    action: str = "invoke_element"
    parameters: Dict[str, Any] = field(default_factory=dict)
    optional: bool = True
    can_retry: bool = True


@dataclass
class _M5Plan:
    goal: str
    steps: List[_M5Step]
    summary: str = ""


def test_m5_agent_loop_aborts_on_live_hung_indeterminate(tmp_path: Path):
    """End-to-end UIASkill -> AgentLoop halts cleanly without retry on live hung INDETERMINATE."""
    audit_path = tmp_path / "m5_loop_audit.jsonl"
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs_loop")
    client = UIAWorkerClient()
    skill = UIASkill(worker_client=client, audit_log_path=audit_path)

    try:
        with _spawn_target(tmp_path, name="hung_loop", hang_seconds=8.0, hang_on_click=True) as (hung_hwnd, _p1, _sf):
            ctx_sk = SkillContext(runtime=None)
            insp = skill.execute(
                SkillRequest(
                    text="inspect button",
                    intent="uia.inspect",
                    confidence=1.0,
                    action="inspect_element",
                    action_args={"hwnd": hung_hwnd, "automation_id": "301"},
                ),
                ctx_sk,
            )
            assert insp.success is True
            elem_d = insp.data["element"]
            elem_obj = UIAElementInfo(
                control_type=str(elem_d.get("control_type") or ""),
                name=str(elem_d.get("name") or ""),
                automation_id=str(elem_d.get("automation_id") or ""),
                class_name=str(elem_d.get("class_name") or ""),
                is_enabled=bool(elem_d.get("is_enabled", True)),
                is_offscreen=bool(elem_d.get("is_offscreen", False)),
                is_password=bool(elem_d.get("is_password", False)),
                supported_patterns=list(elem_d.get("supported_patterns") or []),
                value=elem_d.get("value"),
                hwnd=hung_hwnd,
                process_id=int(elem_d.get("process_id") or 0),
                depth=int(elem_d.get("depth") or 0),
            )
            fp = compute_uia_operation_fingerprint(
                "invoke_element", elem_obj, LegacyUIALocator(hwnd=hung_hwnd, automation_id="301")
            )
            store.register("tok-loop-1", "plan-loop", "step-1", fp, ttl_seconds=120.0)

            step_calls: List[str] = []

            class _SkillRuntime:
                def run(self, step_desc: str, _ctx: Any = None) -> Dict[str, Any]:
                    step_calls.append(step_desc)
                    resp = skill.execute(
                        SkillRequest(
                            text=step_desc,
                            intent="uia.invoke",
                            confidence=1.0,
                            action="invoke_element",
                            action_args={
                                "hwnd": hung_hwnd,
                                "automation_id": "301",
                                "deadline_ms": 600,
                                "confirmation_token": "tok-loop-1",
                                "plan_id": "plan-loop",
                                "step_id": "step-1",
                                "operation_fingerprint": fp,
                                "confirmation_store": store,
                            },
                        ),
                        ctx_sk,
                    )
                    out = dict(resp.data or {})
                    out.setdefault("status", "success" if resp.success else out.get("status", "error"))
                    out.setdefault("message", resp.message)
                    return out

            loop = AgentLoop(planner=None, memory=None)
            plan = _M5Plan(
                goal="click hung submit button",
                steps=[
                    _M5Step("click HangBtn", can_retry=True, optional=True),
                    _M5Step("follow-up step that must not run", can_retry=True, optional=False),
                ],
            )
            exec_ctx = ExecutionContext(runtime=_SkillRuntime(), confirmation_fn=lambda _d: True)
            goal_res = loop.run_goal("click hung submit button", plan, exec_ctx)

            assert goal_res["status"] == "indeterminate"
            assert goal_res["may_have_mutated"] is True
            assert goal_res["requires_reinspection"] is True
            assert goal_res["replans"] == 0
            assert len(step_calls) == 1  # No retry and no step 2!
            assert loop.status == GoalStatus.FAILED
    finally:
        client.shutdown(graceful=False)
