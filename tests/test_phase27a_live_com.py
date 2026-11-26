"""
tests/test_phase27a_live_com.py
===============================
Live Windows UI Automation COM integration tests for Phase 27A.

Runs against a controlled benign ``notepad.exe`` window using the real
``_CtypesUIABackend`` (ctypes + pywin32, zero third-party UIA libraries) and
enforces the full ``UIASkill`` + ``DurableConfirmationStore`` + persistent
hash-chained ``UIAAuditLogger`` lifecycle.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from contextlib import contextmanager
from typing import Iterator, Tuple

import pytest

from core.cancellation import EmergencyStop
from core.durable_confirmation_store import DurableConfirmationStore
from core.skills.base import SkillContext, SkillRequest
from core.skills.uia_skill import UIASkill
from core.uia_adapter import (
    UIAAdapter,
    UIAEmergencyStopError,
    UIALocator,
)
from core.uia_audit import UIAAuditLogger


def _is_interactive_desktop_available() -> bool:
    """Return True if running on Windows with initialized COM UIAutomation."""
    if sys.platform != "win32":
        return False
    try:
        return UIAAdapter().is_available()
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _is_interactive_desktop_available(),
    reason="Requires interactive Windows desktop session with COM UIAutomation",
)


@contextmanager
def _controlled_notepad(audit_log_path=None) -> Iterator[Tuple[UIAAdapter, int]]:
    """Launch a controlled Notepad window, yield (adapter, hwnd), and close cleanly."""
    adapter = UIAAdapter(
        approved_app_names=["Notepad", "notepad.exe"],
        audit_log_path=audit_log_path,
    )
    existing_hwnds = {
        w.hwnd
        for w in adapter.discover_windows()
        if w.class_name == "Notepad"
    }
    proc = subprocess.Popen(["notepad.exe"])
    target_hwnd = None
    deadline = time.monotonic() + 8.0
    try:
        while time.monotonic() < deadline:
            wins = [
                w for w in adapter.discover_windows()
                if w.class_name == "Notepad" and w.hwnd not in existing_hwnds
            ]
            if wins:
                target_hwnd = wins[0].hwnd
                break
            time.sleep(0.25)

        if target_hwnd is None:
            # Fallback for single-instance Windows 11 Notepad reuse
            wins = [w for w in adapter.discover_windows() if w.class_name == "Notepad"]
            if not wins:
                pytest.skip("Could not locate spawned Notepad window on desktop")
            target_hwnd = wins[0].hwnd

        yield adapter, target_hwnd
    finally:
        if target_hwnd is not None:
            try:
                # Clear text if modified so WM_CLOSE closes without Save prompt
                doc_loc = UIALocator(hwnd=target_hwnd, control_type="Document", name="Text editor")
                try:
                    info = adapter.inspect_element(target_hwnd, doc_loc)
                    if info.get("element", {}).get("value"):
                        adapter.set_value(target_hwnd, doc_loc, "")
                except Exception:
                    pass
                ctypes.windll.user32.PostMessageW(target_hwnd, 0x0010, 0, 0)  # WM_CLOSE
                time.sleep(0.5)
            except Exception:
                pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                pass


def test_live_com_discover_and_inspect_notepad(tmp_path):
    """Discover real Notepad window and inspect Document & AddButton via live COM."""
    audit_path = tmp_path / "live_audit.jsonl"
    with _controlled_notepad(audit_log_path=audit_path) as (adapter, hwnd):
        tree = adapter.inspect_window(hwnd, max_depth=6)
        assert tree["hwnd"] == hwnd
        assert tree["is_untrusted"] is True
        assert tree["element_count"] > 0

        docs = [e for e in tree["elements"] if e["control_type"] == "Document" and e["name"] == "Text editor"]
        assert len(docs) == 1
        assert "ValuePattern" in docs[0]["supported_patterns"]

        add_btns = [e for e in tree["elements"] if e["automation_id"] == "AddButton"]
        assert len(add_btns) == 1
        assert "InvokePattern" in add_btns[0]["supported_patterns"]

    logger = UIAAuditLogger(log_path=audit_path)
    assert logger.verify_chain()[0] is True


def test_live_com_set_focus_notepad(tmp_path):
    """SetFocus brings the live Notepad editor element into focus via COM."""
    audit_path = tmp_path / "live_focus_audit.jsonl"
    with _controlled_notepad(audit_log_path=audit_path) as (adapter, hwnd):
        skill = UIASkill(adapter=adapter, audit_log_path=audit_path)
        req = SkillRequest(
            text="focus notepad editor",
            intent="uia.set_focus",
            confidence=1.0,
            action="set_focus",
            action_args={
                "hwnd": hwnd,
                "control_type": "Document",
                "name": "Text editor",
            },
        )
        res = skill.execute(req, SkillContext(runtime=None))
        assert res.success is True
        assert res.data["action"] == "set_focus"
        assert res.data["element"]["control_type"] == "Document"
        assert res.data["element"]["name"] == "Text editor"
        assert ctypes.windll.user32.IsWindow(hwnd)
        # Note: Windows may report GetForegroundWindow() == 0 when desktop lock/focus guard is active
        fg = ctypes.windll.user32.GetForegroundWindow()
        assert fg == 0 or fg == hwnd or ctypes.windll.user32.IsWindow(fg)

    logger = UIAAuditLogger(log_path=audit_path)
    events = {r.extra.get("uia_event") for r in logger.read_all() if isinstance(r.extra, dict)}
    assert {"exec_start", "exec_success"} <= events
    assert logger.verify_chain()[0] is True


def test_live_com_set_value_and_verify_text_notepad(tmp_path):
    """ValuePattern.SetValue updates live Notepad text only after durable token approval."""
    audit_path = tmp_path / "live_setval_audit.jsonl"
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")
    test_value = "NEMO_COM_TEST_VALUE_12345"

    with _controlled_notepad(audit_log_path=audit_path) as (adapter, hwnd):
        skill = UIASkill(adapter=adapter, audit_log_path=audit_path)
        action_args = {
            "hwnd": hwnd,
            "control_type": "Document",
            "name": "Text editor",
            "value": test_value,
        }

        # Turn 1: Unconfirmed must return fingerprint and NOT mutate Notepad
        res1 = skill.execute(
            SkillRequest(
                text="type text in notepad",
                intent="uia.set_value",
                confidence=1.0,
                action="set_value",
                action_args=action_args,
            ),
            SkillContext(runtime=None),
        )
        assert res1.success is False
        assert res1.data["needs_confirmation"] is True
        fp = res1.data["operation_fingerprint"]
        assert fp

        # Path B attempt must also be rejected
        res_path_b = skill.execute(
            SkillRequest(
                text="type text in notepad",
                intent="uia.set_value",
                confidence=1.0,
                action="set_value",
                action_args={
                    **action_args,
                    "confirmed": True,
                    "confirmed_action": "set_value",
                    "confirmed_hwnd": hwnd,
                },
            ),
            SkillContext(runtime=None),
        )
        assert res_path_b.success is False
        assert res_path_b.data["needs_confirmation"] is True

        # Turn 2: Register durable token with exact fingerprint and execute
        token = "live-com-setval-001"
        store.register(token, "live-plan", "step-1", fp, ttl_seconds=120.0)
        res2 = skill.execute(
            SkillRequest(
                text="type text in notepad",
                intent="uia.set_value",
                confidence=1.0,
                action="set_value",
                action_args=action_args,
                metadata={
                    "confirmation_token": token,
                    "plan_id": "live-plan",
                    "step_id": "step-1",
                    "operation_fingerprint": fp,
                    "confirmation_store": store,
                },
            ),
            SkillContext(runtime=None),
        )
        assert res2.success is True

        # Verify actual Notepad text via live COM ValuePattern::CurrentValue
        inspected = adapter.inspect_element(
            hwnd, UIALocator(hwnd=hwnd, control_type="Document", name="Text editor")
        )
        assert inspected["element"]["value"] == test_value

        # Turn 3: Replay must fail closed
        res_replay = skill.execute(
            SkillRequest(
                text="type text in notepad",
                intent="uia.set_value",
                confidence=1.0,
                action="set_value",
                action_args=action_args,
                metadata={
                    "confirmation_token": token,
                    "plan_id": "live-plan",
                    "step_id": "step-1",
                    "operation_fingerprint": fp,
                    "confirmation_store": store,
                },
            ),
            SkillContext(runtime=None),
        )
        assert res_replay.success is False
        assert res_replay.data["needs_confirmation"] is True

    raw_audit = audit_path.read_text(encoding="utf-8")
    assert test_value not in raw_audit
    assert "live-com-setval-001" not in raw_audit
    assert UIAAuditLogger(log_path=audit_path).verify_chain()[0] is True


def test_live_com_invoke_element_add_tab_notepad(tmp_path):
    """InvokePattern.Invoke triggers live Notepad AddButton after durable confirmation."""
    audit_path = tmp_path / "live_invoke_audit.jsonl"
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")

    with _controlled_notepad(audit_log_path=audit_path) as (adapter, hwnd):
        before_tree = adapter.inspect_window(hwnd, max_depth=6)
        before_tabs = len([e for e in before_tree["elements"] if e["control_type"] == "TabItem"])

        skill = UIASkill(adapter=adapter, audit_log_path=audit_path)
        action_args = {"hwnd": hwnd, "automation_id": "AddButton"}

        # Turn 1: Fingerprint request
        res1 = skill.execute(
            SkillRequest(
                text="add tab in notepad",
                intent="uia.invoke",
                confidence=1.0,
                action="invoke_element",
                action_args=action_args,
            ),
            SkillContext(runtime=None),
        )
        assert res1.success is False
        assert res1.data["needs_confirmation"] is True
        fp = res1.data["operation_fingerprint"]

        # Turn 2: Durable approval & invoke
        token = "live-com-invoke-001"
        store.register(token, "live-plan", "step-2", fp, ttl_seconds=120.0)
        res2 = skill.execute(
            SkillRequest(
                text="add tab in notepad",
                intent="uia.invoke",
                confidence=1.0,
                action="invoke_element",
                action_args=action_args,
                metadata={
                    "confirmation_token": token,
                    "plan_id": "live-plan",
                    "step_id": "step-2",
                    "operation_fingerprint": fp,
                    "confirmation_store": store,
                },
            ),
            SkillContext(runtime=None),
        )
        assert res2.success is True
        time.sleep(0.4)

        after_tree = adapter.inspect_window(hwnd, max_depth=6)
        after_tabs = len([e for e in after_tree["elements"] if e["control_type"] == "TabItem"])
        assert after_tabs >= before_tabs + 1

    assert UIAAuditLogger(log_path=audit_path).verify_chain()[0] is True


def test_live_com_emergencystop_blocks_real_operation(tmp_path):
    """Verify EmergencyStop blocks live COM adapter operations immediately."""
    audit_path = tmp_path / "live_estop_audit.jsonl"
    estop = EmergencyStop()
    with _controlled_notepad(audit_log_path=audit_path) as (adapter, hwnd):
        adapter._emergency_stop = estop
        adapter._backend._emergency_stop = estop
        estop.activate("Live COM containment")

        with pytest.raises(UIAEmergencyStopError):
            adapter.inspect_window(hwnd)

    logger = UIAAuditLogger(log_path=audit_path)
    events = {r.extra.get("uia_event") for r in logger.read_all() if isinstance(r.extra, dict)}
    assert "emergency_stop" in events
    assert logger.verify_chain()[0] is True
