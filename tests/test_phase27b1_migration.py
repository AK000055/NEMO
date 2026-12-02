"""
tests/test_phase27b1_migration.py
=================================
NEMO Phase 27B.1 (M4) — Phase 27A Parity Migration & Performance Benchmark Tests.

Verifies:
  - All 6 Phase 27A parity operations (`discover_windows`, `inspect_window`,
    `inspect_element`, `set_focus`, `invoke_element`, `set_value`) route through
    UIAInteractionEngine -> UIAWorkerClient (1 persistent worker, lazy start).
  - Both UIASkill() and ORBIT_REGISTRY tools (`uia::*`) share the persistent worker.
  - Password control ban (Q5), ambiguous locator rejection, app allowlist,
    durable confirmation, and Phase 27B.2+ out-of-scope rejection work identically.
  - MockUIABackend unit test parity works without spawning a worker.
  - Prints measured cold startup, warm IPC, and live COM operation timings.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, Tuple

import pytest

from core.durable_confirmation_store import DurableConfirmationStore
from core.skills.base import SkillContext, SkillRequest
from core.skills.uia_skill import UIASkill
from core.tool_registry import ORBIT_REGISTRY
from core.uia_adapter import (
    UIAAdapter,
    UIAAmbiguousLocatorError,
    UIAElementInfo,
    UIALocator,
    UIAPatternNotSupportedError,
    UIASecurityError,
    UIAWindowInfo,
    compute_uia_operation_fingerprint,
)
from core.uia_audit import UIAAuditLogger
from core.uia_contracts import UIAOperationStatus
from core.uia_engine import (
    UIAInteractionEngine,
    get_shared_worker_client,
    shutdown_shared_worker_client,
)
from core.uia_worker_client import UIAWorkerClient


pytestmark = pytest.mark.skipif(
    sys.platform != "win32",
    reason="Phase 27B.1 live COM migration tests require Windows",
)


_TARGET_SCRIPT = r'''
import json, os, sys
import ctypes
import win32api, win32con, win32gui

hwnd_holder = {}
state_file = sys.argv[1]
ES_PASSWORD = 0x0020

def write_state(ev):
    with open(state_file, "a", encoding="utf-8") as f:
        f.write(ev + "\n")

def wndproc(hwnd, msg, wparam, lparam):
    if msg == win32con.WM_COMMAND:
        cid = win32api.LOWORD(wparam)
        code = win32api.HIWORD(wparam)
        if cid == 101 and code == 0:  # BN_CLICKED
            write_state("BTN_INVOKED")
            win32gui.SetWindowText(hwnd_holder["status"], "Status: Invoked")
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
wc.lpszClassName = f"NemoM4Target_{os.getpid()}"
wc.hInstance = win32api.GetModuleHandle(None)
atom = win32gui.RegisterClass(wc)

hwnd = win32gui.CreateWindowEx(
    0, atom, "NEMO M4 Target Window",
    win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
    120, 120, 480, 320, 0, 0, wc.hInstance, None,
)
btn_invoke = win32gui.CreateWindowEx(
    0, "BUTTON", "Invoke Target",
    win32con.WS_CHILD | win32con.WS_VISIBLE | 0x00000000,
    20, 20, 140, 32, hwnd, 101, wc.hInstance, None,
)
edit_plain = win32gui.CreateWindowEx(
    win32con.WS_EX_CLIENTEDGE, "EDIT", "",
    win32con.WS_CHILD | win32con.WS_VISIBLE | 0x0080,
    20, 64, 240, 26, hwnd, 102, wc.hInstance, None,
)
edit_pwd = win32gui.CreateWindowEx(
    win32con.WS_EX_CLIENTEDGE, "EDIT", "",
    win32con.WS_CHILD | win32con.WS_VISIBLE | ES_PASSWORD | 0x0080,
    20, 100, 240, 26, hwnd, 103, wc.hInstance, None,
)
btn_dup1 = win32gui.CreateWindowEx(
    0, "BUTTON", "DupBtn",
    win32con.WS_CHILD | win32con.WS_VISIBLE,
    20, 140, 100, 28, hwnd, 201, wc.hInstance, None,
)
btn_dup2 = win32gui.CreateWindowEx(
    0, "BUTTON", "DupBtn",
    win32con.WS_CHILD | win32con.WS_VISIBLE,
    130, 140, 100, 28, hwnd, 202, wc.hInstance, None,
)
status_lbl = win32gui.CreateWindowEx(
    0, "STATIC", "Status: Idle",
    win32con.WS_CHILD | win32con.WS_VISIBLE,
    20, 180, 240, 24, hwnd, 104, wc.hInstance, None,
)
hwnd_holder["status"] = status_lbl
win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
win32gui.UpdateWindow(hwnd)
print(json.dumps({"hwnd": int(hwnd), "pid": os.getpid()}), flush=True)
win32gui.PumpMessages()
'''


@contextmanager
def _live_win32_target(tmp_path) -> Iterator[Tuple[int, int, Any]]:
    import json

    state_file = tmp_path / "target_events.txt"
    proc = subprocess.Popen(
        [sys.executable, "-c", _TARGET_SCRIPT, str(state_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        if not line:
            err = proc.stderr.read() if proc.stderr else ""
            pytest.skip(f"Could not launch Win32 migration target: {err}")
        info = json.loads(line)
        time.sleep(0.15)
        yield int(info["hwnd"]), int(info["pid"]), state_file
    finally:
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                proc.kill()


def _issue_durable_token(
    store: DurableConfirmationStore,
    *,
    action: str,
    elem: Dict[str, Any],
    hwnd: int,
    locator: UIALocator,
    value: str | None = None,
    plan_id: str = "plan-m4",
    step_id: str = "step-m4",
    token: str = "tok-m4",
) -> Tuple[str, str]:
    elem_obj = UIAElementInfo(
        control_type=str(elem.get("control_type") or ""),
        name=str(elem.get("name") or ""),
        automation_id=str(elem.get("automation_id") or ""),
        class_name=str(elem.get("class_name") or ""),
        is_enabled=bool(elem.get("is_enabled", True)),
        is_offscreen=bool(elem.get("is_offscreen", False)),
        is_password=bool(elem.get("is_password", False)),
        supported_patterns=list(elem.get("supported_patterns") or []),
        value=elem.get("value"),
        hwnd=int(elem.get("hwnd") or hwnd),
        process_id=int(elem.get("process_id") or 0),
        depth=int(elem.get("depth") or 0),
    )
    fp = compute_uia_operation_fingerprint(
        action=action,
        resolved_element=elem_obj,
        locator=locator,
        value=value,
    )
    store.register(token, plan_id, step_id, fp, ttl_seconds=120.0)
    return token, fp


class _MockBackend:
    def __init__(self, windows=None, elements=None) -> None:
        self.windows = windows or []
        self.elements = elements or {}
        self.invoked = []
        self.set_values = []
        self.focused = []

    def is_available(self) -> bool:
        return True

    def discover_windows(self, max_count: int = 50):
        return list(self.windows[:max_count])

    def inspect_window_elements(self, hwnd: int, max_depth: int = 8, max_elements: int = 200):
        return list(self.elements.get(hwnd, []))

    def get_process_name(self, hwnd: int) -> str:
        return "notepad.exe"

    def invoke(self, hwnd: int, locator: UIALocator) -> bool:
        self.invoked.append((hwnd, locator))
        return True

    def set_value(self, hwnd: int, locator: UIALocator, value: str) -> bool:
        self.set_values.append((hwnd, locator, value))
        return True

    def set_focus(self, hwnd: int, locator: UIALocator) -> bool:
        self.focused.append((hwnd, locator))
        return True


def test_m4_live_all_six_ops_via_engine_and_timings(tmp_path):
    """Benchmark and verify all 6 Phase 27A ops through UIAInteractionEngine -> Worker."""
    client = UIAWorkerClient()
    try:
        with _live_win32_target(tmp_path) as (hwnd, _pid, state_file):
            engine = UIAInteractionEngine(worker_client=client)

            # Cold worker startup + first op
            t0 = time.perf_counter()
            r_disc = engine.execute_action("discover_windows")
            cold_disc_ms = (time.perf_counter() - t0) * 1000.0
            assert r_disc.status == UIAOperationStatus.SUCCESS
            assert any(w["hwnd"] == hwnd for w in r_disc.verified_state["windows"])

            # Warm inspect_window
            t0 = time.perf_counter()
            r_tree = engine.execute_action("inspect_window", hwnd=hwnd, arguments={"max_depth": 4})
            warm_inspect_win_ms = (time.perf_counter() - t0) * 1000.0
            assert r_tree.status == UIAOperationStatus.SUCCESS
            assert r_tree.verified_state["tree"]["element_count"] >= 6

            # Warm inspect_element
            t0 = time.perf_counter()
            r_elem = engine.execute_action(
                "inspect_element",
                hwnd=hwnd,
                locator=UIALocator(hwnd=hwnd, automation_id="101"),
            )
            warm_inspect_elem_ms = (time.perf_counter() - t0) * 1000.0
            assert r_elem.status == UIAOperationStatus.SUCCESS
            assert r_elem.element_info["name"] == "Invoke Target"
            assert r_elem.element_info["is_untrusted"] is True

            # Warm set_focus
            t0 = time.perf_counter()
            r_focus = engine.execute_action(
                "set_focus",
                hwnd=hwnd,
                locator=UIALocator(hwnd=hwnd, automation_id="102"),
            )
            warm_focus_ms = (time.perf_counter() - t0) * 1000.0
            assert r_focus.status == UIAOperationStatus.SUCCESS
            assert r_focus.verified_state["operation"] == "set_focus"

            # Warm set_value (with validator)
            t0 = time.perf_counter()
            r_val = engine.execute_action(
                "set_value",
                hwnd=hwnd,
                locator=UIALocator(hwnd=hwnd, automation_id="102"),
                arguments={"value": "NEMO_M4_ENGINE"},
                confirmation_validator=lambda _el, _req: {"authorized": True},
            )
            warm_setval_ms = (time.perf_counter() - t0) * 1000.0
            assert r_val.status == UIAOperationStatus.SUCCESS
            assert r_val.verified_state["value_matched"] is True

            # Verify readback
            r_check = engine.execute_action(
                "inspect_element",
                hwnd=hwnd,
                locator=UIALocator(hwnd=hwnd, automation_id="102"),
            )
            assert r_check.element_info["value"] == "NEMO_M4_ENGINE"

            # Warm invoke_element
            t0 = time.perf_counter()
            r_inv = engine.execute_action(
                "invoke_element",
                hwnd=hwnd,
                locator=UIALocator(hwnd=hwnd, automation_id="101"),
                confirmation_validator=lambda _el, _req: {"authorized": True},
            )
            warm_invoke_ms = (time.perf_counter() - t0) * 1000.0
            assert r_inv.status == UIAOperationStatus.SUCCESS
            time.sleep(0.1)
            assert "BTN_INVOKED" in state_file.read_text(encoding="utf-8")

            print(
                f"\n[M4_TIMINGS] cold_discover_ms={cold_disc_ms:.2f} "
                f"warm_inspect_window_ms={warm_inspect_win_ms:.2f} "
                f"warm_inspect_element_ms={warm_inspect_elem_ms:.2f} "
                f"warm_set_focus_ms={warm_focus_ms:.2f} "
                f"warm_set_value_ms={warm_setval_ms:.2f} "
                f"warm_invoke_ms={warm_invoke_ms:.2f}"
            )
    finally:
        client.shutdown(graceful=True)


def test_m4_live_uia_skill_and_tool_registry_share_persistent_worker(tmp_path):
    """Both UIASkill() and ORBIT_REGISTRY tools route through the single shared worker."""
    shutdown_shared_worker_client()
    try:
        audit_path = tmp_path / "m4_skill_audit.jsonl"
        store = DurableConfirmationStore(data_dir=tmp_path / "dcs")

        with _live_win32_target(tmp_path) as (hwnd, _pid, state_file):
            skill = UIASkill(audit_log_path=audit_path)
            ctx = SkillContext(runtime=None)

            # 1. discover_windows via UIASkill
            res_disc = skill.execute(
                SkillRequest(text="discover", intent="uia.discover", confidence=1.0, action="discover_windows"),
                ctx,
            )
            assert res_disc.success is True
            assert any(w["hwnd"] == hwnd for w in res_disc.data["windows"])

            shared = get_shared_worker_client()
            worker_pid = shared.worker_pid
            assert worker_pid is not None and worker_pid > 0

            # 2. inspect_window + inspect_element + set_focus via UIASkill
            res_tree = skill.execute(
                SkillRequest(
                    text="inspect window",
                    intent="uia.inspect_window",
                    confidence=1.0,
                    action="inspect_window",
                    action_args={"hwnd": hwnd, "max_depth": 4},
                ),
                ctx,
            )
            assert res_tree.success is True
            assert res_tree.data["hwnd"] == hwnd

            res_el = skill.execute(
                SkillRequest(
                    text="inspect elem",
                    intent="uia.inspect_element",
                    confidence=1.0,
                    action="inspect_element",
                    action_args={"hwnd": hwnd, "automation_id": "102"},
                ),
                ctx,
            )
            assert res_el.success is True
            assert res_el.data["element"]["automation_id"] == "102"

            res_focus = skill.execute(
                SkillRequest(
                    text="focus",
                    intent="uia.set_focus",
                    confidence=1.0,
                    action="set_focus",
                    action_args={"hwnd": hwnd, "automation_id": "102"},
                ),
                ctx,
            )
            assert res_focus.success is True

            # 3. set_value via UIASkill (Turn 1 -> durable token -> Turn 2)
            r_unconf = skill.execute(
                SkillRequest(
                    text="set value",
                    intent="uia.set_value",
                    confidence=1.0,
                    action="set_value",
                    action_args={"hwnd": hwnd, "automation_id": "102", "value": "SKILL_M4_VAL"},
                ),
                ctx,
            )
            assert r_unconf.success is False
            assert r_unconf.data["needs_confirmation"] is True
            fp_skill = r_unconf.data["operation_fingerprint"]
            store.register("tok-skill-1", "plan-sk", "step-1", fp_skill, ttl_seconds=120.0)

            r_conf = skill.execute(
                SkillRequest(
                    text="set value",
                    intent="uia.set_value",
                    confidence=1.0,
                    action="set_value",
                    action_args={"hwnd": hwnd, "automation_id": "102", "value": "SKILL_M4_VAL"},
                    metadata={
                        "confirmation_token": "tok-skill-1",
                        "plan_id": "plan-sk",
                        "step_id": "step-1",
                        "operation_fingerprint": fp_skill,
                        "confirmation_store": store,
                    },
                ),
                ctx,
            )
            assert r_conf.success is True
            assert r_conf.data["verified_state"]["value_matched"] is True

            # 4. Now invoke ALL 6 ORBIT_REGISTRY tools on the SAME shared worker
            wins_reg = ORBIT_REGISTRY.get_tool("uia::discover_windows").handler()
            assert any(w["hwnd"] == hwnd for w in wins_reg)
            assert shared.worker_pid == worker_pid  # Still 1 persistent worker!

            tree_reg = ORBIT_REGISTRY.get_tool("uia::inspect_window").handler(hwnd=hwnd, max_depth=4)
            assert tree_reg["hwnd"] == hwnd
            assert shared.worker_pid == worker_pid

            el_reg = ORBIT_REGISTRY.get_tool("uia::inspect_element").handler(hwnd=hwnd, automation_id="101")
            assert el_reg["element"]["automation_id"] == "101"

            focus_reg = ORBIT_REGISTRY.get_tool("uia::set_focus").handler(hwnd=hwnd, automation_id="101")
            assert focus_reg["success"] is True

            # set_value via ToolRegistry requires durable confirmation
            with pytest.raises(PermissionError):
                ORBIT_REGISTRY.get_tool("uia::set_value").handler(
                    hwnd=hwnd, automation_id="102", value="UNCONFIRMED"
                )

            tok_val, fp_val = _issue_durable_token(
                store,
                action="set_value",
                elem=res_el.data["element"],
                hwnd=hwnd,
                locator=UIALocator(hwnd=hwnd, automation_id="102"),
                value="REGISTRY_M4_VAL",
                token="tok-reg-1",
            )
            sv_reg = ORBIT_REGISTRY.get_tool("uia::set_value").handler(
                hwnd=hwnd,
                automation_id="102",
                value="REGISTRY_M4_VAL",
                confirmation_token=tok_val,
                plan_id="plan-m4",
                step_id="step-m4",
                operation_fingerprint=fp_val,
                confirmation_store=store,
            )
            assert sv_reg["success"] is True
            assert sv_reg["verified_state"]["value_matched"] is True

            # invoke_element via ToolRegistry
            tok_inv, fp_inv = _issue_durable_token(
                store,
                action="invoke_element",
                elem=el_reg["element"],
                hwnd=hwnd,
                locator=UIALocator(hwnd=hwnd, automation_id="101"),
                token="tok-reg-2",
            )
            inv_reg = ORBIT_REGISTRY.get_tool("uia::invoke_element").handler(
                hwnd=hwnd,
                automation_id="101",
                confirmation_token=tok_inv,
                plan_id="plan-m4",
                step_id="step-m4",
                operation_fingerprint=fp_inv,
                confirmation_store=store,
            )
            assert inv_reg["success"] is True
            assert shared.worker_pid == worker_pid
            assert shared.worker_generation == 1
            time.sleep(0.1)
            assert "BTN_INVOKED" in state_file.read_text(encoding="utf-8")

        raw_audit = audit_path.read_text(encoding="utf-8")
        assert "SKILL_M4_VAL" not in raw_audit
        assert "tok-skill-1" not in raw_audit
        assert UIAAuditLogger(log_path=audit_path).verify_chain()[0] is True
    finally:
        shutdown_shared_worker_client()


def test_m4_security_parity_password_ban_ambiguity_and_out_of_scope(tmp_path):
    """Verify Q5 password ban, ambiguity rejection, allowlist, and Phase 27B.2+ rejection."""
    client = UIAWorkerClient()
    try:
        with _live_win32_target(tmp_path) as (hwnd, _pid, _sf):
            engine = UIAInteractionEngine(worker_client=client)

            # 1. Password ban (ES_PASSWORD Edit id=103) via UIASkill and ToolRegistry
            skill = UIASkill(worker_client=client, audit_log_path=tmp_path / "pwd_audit.jsonl")
            res_pwd = skill.execute(
                SkillRequest(
                    text="type password",
                    intent="uia.set_value",
                    confidence=1.0,
                    action="set_value",
                    action_args={"hwnd": hwnd, "automation_id": "103", "value": "secret"},
                ),
                SkillContext(runtime=None),
            )
            assert res_pwd.success is False
            assert res_pwd.data.get("status") == "security_error"

            with pytest.raises(UIASecurityError):
                ORBIT_REGISTRY.get_tool("uia::set_value").handler(
                    hwnd=hwnd,
                    automation_id="103",
                    value="secret",
                    confirmation_token="dummy",
                    plan_id="p",
                    step_id="s",
                    worker_client=client,
                )

            # 2. Ambiguous locator rejection (DupBtn appears twice)
            r_amb = engine.execute_action(
                "inspect_element",
                hwnd=hwnd,
                locator=UIALocator(hwnd=hwnd, name="DupBtn"),
            )
            assert r_amb.status == UIAOperationStatus.AMBIGUOUS_ELEMENT

            with pytest.raises(UIAAmbiguousLocatorError):
                ORBIT_REGISTRY.get_tool("uia::inspect_element").handler(
                    hwnd=hwnd, name="DupBtn", worker_client=client
                )

            # 3. Application allowlist blocks python.exe target when only notepad.exe allowed
            restricted_engine = UIAInteractionEngine(
                worker_client=client,
                approved_app_names=["notepad.exe"],
            )
            r_denied = restricted_engine.execute_action("inspect_window", hwnd=hwnd)
            assert r_denied.status == UIAOperationStatus.ACCESS_DENIED

            # 4. Out-of-scope Phase 27B.4+ ops rejected cleanly; implemented 27B.2/27B.3 ops reject unsupported control
            for future_op in ("scroll", "get_grid_item", "expand_collapse", "set_grid_value"):
                with pytest.raises(UIAPatternNotSupportedError):
                    engine.execute_action(future_op, hwnd=hwnd, locator=UIALocator(hwnd=hwnd, automation_id="101"))
            for unsup_op in ("toggle", "select_item"):
                r_unsup = engine.execute_action(
                    unsup_op, hwnd=hwnd, locator=UIALocator(hwnd=hwnd, automation_id="101")
                )
                assert r_unsup.status == UIAOperationStatus.UNSUPPORTED_PATTERN
    finally:
        client.shutdown(graceful=True)


def test_m4_mock_adapter_parity_without_worker(tmp_path):
    """Verify UIAInteractionEngine, UIASkill, and ToolRegistry work cleanly on MockUIABackend."""
    win = UIAWindowInfo(
        hwnd=777,
        process_id=9001,
        process_name="notepad.exe",
        window_title="Mock Win",
        class_name="Notepad",
        is_visible=True,
        is_enabled=True,
        automation_id="Win777",
        provenance={"is_untrusted": True},
    )
    btn = UIAElementInfo(
        control_type="Button",
        name="Run",
        automation_id="btn_run",
        class_name="Button",
        is_enabled=True,
        is_offscreen=False,
        is_password=False,
        supported_patterns=["InvokePattern", "ValuePattern"],
        value="old",
        hwnd=777,
        process_id=9001,
        depth=1,
    )
    backend = _MockBackend(windows=[win], elements={777: [btn]})
    adapter = UIAAdapter(backend=backend)
    engine = UIAInteractionEngine(adapter=adapter)
    assert engine.uses_worker() is False

    skill = UIASkill(adapter=adapter, audit_log_path=tmp_path / "mock_audit.jsonl")
    ctx = SkillContext(runtime=None)
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")

    assert skill.execute(SkillRequest(text="d", intent="uia.discover", confidence=1.0, action="discover_windows"), ctx).success is True
    assert skill.execute(SkillRequest(text="w", intent="uia.inspect", confidence=1.0, action="inspect_window", action_args={"hwnd": 777}), ctx).success is True
    assert skill.execute(SkillRequest(text="e", intent="uia.inspect", confidence=1.0, action="inspect_element", action_args={"hwnd": 777, "automation_id": "btn_run"}), ctx).success is True
    assert skill.execute(SkillRequest(text="f", intent="uia.focus", confidence=1.0, action="set_focus", action_args={"hwnd": 777, "automation_id": "btn_run"}), ctx).success is True
    assert len(backend.focused) == 1

    r1 = skill.execute(
        SkillRequest(text="inv", intent="uia.invoke", confidence=1.0, action="invoke_element", action_args={"hwnd": 777, "automation_id": "btn_run"}),
        ctx,
    )
    assert r1.data["needs_confirmation"] is True
    fp = r1.data["operation_fingerprint"]
    store.register("tok-mock", "p-m", "s-1", fp, ttl_seconds=60.0)
    r2 = skill.execute(
        SkillRequest(
            text="inv",
            intent="uia.invoke",
            confidence=1.0,
            action="invoke_element",
            action_args={"hwnd": 777, "automation_id": "btn_run"},
            metadata={"confirmation_token": "tok-mock", "plan_id": "p-m", "step_id": "s-1", "confirmation_store": store},
        ),
        ctx,
    )
    assert r2.success is True
    assert len(backend.invoked) == 1
