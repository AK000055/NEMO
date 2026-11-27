"""
tests/test_phase27b2_live.py
============================
NEMO Phase 27B.2 — Live Windows UIA Control Pattern Verification.

Spawns a real Win32 desktop target window hosting standard Windows controls:
  - ListBox (60 items, vertically scrollable, offscreen items for ScrollItemPattern)
  - Multiline Edit (long lines + horizontal/vertical scrollbars)
  - ComboBox (CBS_DROPDOWNLIST for ExpandCollapsePattern)
  - SysTreeView32 (Parent node + Leaf node for ExpandCollapsePattern & LeafNode guard)
  - CheckBox (BS_AUTOCHECKBOX), 3-State CheckBox (BS_AUTO3STATE), RadioButton (BS_AUTORADIOBUTTON)

Tests every Phase 27B.2 capability end-to-end through real Win32 COM MTA worker,
UIAWorkerClient, UIAInteractionEngine, UIASkill, ORBIT_REGISTRY,
DurableConfirmationStore, and AgentLoop.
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
from core.tool_registry import ORBIT_REGISTRY
from core.uia_audit import UIAAuditLogger
from core.uia_contracts import AuthContext, UIALocator, UIAOperationStatus
from core.uia_engine import TogglePatternHandler, UIAInteractionEngine
from core.uia_worker_client import UIAWorkerClient


pytestmark = pytest.mark.skipif(
    sys.platform != "win32",
    reason="Phase 27B.2 live Windows control tests require win32",
)


_LIVE_27B2_APP_SCRIPT = r'''
import ctypes
from ctypes import wintypes
import json
import os
import struct
import sys
import win32api
import win32con
import win32gui

# Ensure common controls v6 / TreeView registered
class INITCOMMONCONTROLSEX(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("dwICC", wintypes.DWORD)]

comctl32 = ctypes.windll.comctl32
icc = INITCOMMONCONTROLSEX(ctypes.sizeof(INITCOMMONCONTROLSEX), 0x00000002)  # ICC_TREEVIEW_CLASSES
comctl32.InitCommonControlsEx(ctypes.byref(icc))

user32 = ctypes.windll.user32
WM_USER_FLIP_CHECK = win32con.WM_USER + 40

def wndproc(hwnd, msg, wparam, lparam):
    if msg == WM_USER_FLIP_CHECK:
        ctrl = win32gui.GetDlgItem(hwnd, int(wparam))
        win32api.SendMessage(ctrl, win32con.BM_CLICK, 0, 0)
        return 1
    if msg == win32con.WM_CLOSE:
        win32gui.DestroyWindow(hwnd)
        return 0
    if msg == win32con.WM_DESTROY:
        win32gui.PostQuitMessage(0)
        return 0
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

wc = win32gui.WNDCLASS()
wc.lpfnWndProc = wndproc
wc.lpszClassName = f"NemoPhase27B2Live_{os.getpid()}"
wc.hInstance = win32api.GetModuleHandle(None)
atom = win32gui.RegisterClass(wc)

hwnd = win32gui.CreateWindowEx(
    0, atom, f"NEMO 27B.2 Live Controls {os.getpid()}",
    win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
    100, 100, 680, 520, 0, 0, wc.hInstance, None,
)

# 101: ListBox with 60 items (vertically scrollable, not horizontally scrollable)
lb = win32gui.CreateWindowEx(
    win32con.WS_EX_CLIENTEDGE, "LISTBOX", "",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_VSCROLL | win32con.LBS_STANDARD,
    16, 16, 200, 140, hwnd, 101, wc.hInstance, None,
)
for i in range(60):
    win32gui.SendMessage(lb, win32con.LB_ADDSTRING, 0, f"Item {i:03d}")

# 102: Multiline Edit with both horizontal & vertical scrollbars
ES_MULTILINE = 0x0004
ES_AUTOVSCROLL = 0x0040
ES_AUTOHSCROLL = 0x0080
ed = win32gui.CreateWindowEx(
    win32con.WS_EX_CLIENTEDGE, "EDIT", "",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_VSCROLL | win32con.WS_HSCROLL | ES_MULTILINE | ES_AUTOVSCROLL | ES_AUTOHSCROLL,
    236, 16, 260, 140, hwnd, 102, wc.hInstance, None,
)
long_text = "\r\n".join(
    f"Line {i:02d} - " + ("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" * 4)
    for i in range(35)
)
win32gui.SendMessage(ed, win32con.WM_SETTEXT, 0, long_text)

# 103: ComboBox (CBS_DROPDOWNLIST)
CBS_DROPDOWNLIST = 0x0003
cb = win32gui.CreateWindowEx(
    0, "COMBOBOX", "",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_VSCROLL | CBS_DROPDOWNLIST,
    16, 176, 200, 160, hwnd, 103, wc.hInstance, None,
)
for opt in ("Alpha", "Beta", "Gamma"):
    win32gui.SendMessage(cb, win32con.CB_ADDSTRING, 0, opt)
win32gui.SendMessage(cb, win32con.CB_SETCURSEL, 0, 0)

# 104: SysTreeView32 with ParentNode -> LeafNode
TVS_HASBUTTONS = 0x0001
TVS_HASLINES = 0x0002
TVS_LINESATROOT = 0x0004
TVM_INSERTITEMW = 0x1132
tv = win32gui.CreateWindowEx(
    win32con.WS_EX_CLIENTEDGE, "SysTreeView32", "",
    win32con.WS_CHILD | win32con.WS_VISIBLE | TVS_HASBUTTONS | TVS_HASLINES | TVS_LINESATROOT,
    236, 176, 260, 160, hwnd, 104, wc.hInstance, None,
)

class TVITEMEXW(ctypes.Structure):
    _fields_ = [
        ("mask", wintypes.UINT),
        ("hItem", ctypes.c_void_p),
        ("state", wintypes.UINT),
        ("stateMask", wintypes.UINT),
        ("pszText", wintypes.LPWSTR),
        ("cchTextMax", ctypes.c_int),
        ("iImage", ctypes.c_int),
        ("iSelectedImage", ctypes.c_int),
        ("cChildren", ctypes.c_int),
        ("lParam", ctypes.c_ssize_t),
    ]

class TVINSERTSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hParent", ctypes.c_void_p),
        ("hInsertAfter", ctypes.c_void_p),
        ("item", TVITEMEXW),
    ]

TVIF_TEXT = 0x0001
TVI_ROOT = ctypes.c_void_p(-0x10000)
TVI_LAST = ctypes.c_void_p(-0x0FFFE)
user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p]
user32.SendMessageW.restype = ctypes.c_void_p

ins_parent = TVINSERTSTRUCTW()
ins_parent.hParent = TVI_ROOT
ins_parent.hInsertAfter = TVI_LAST
ins_parent.item.mask = TVIF_TEXT
ins_parent.item.pszText = "ParentNode"
h_parent = user32.SendMessageW(int(tv), TVM_INSERTITEMW, 0, ctypes.byref(ins_parent))

ins_leaf = TVINSERTSTRUCTW()
ins_leaf.hParent = h_parent
ins_leaf.hInsertAfter = TVI_LAST
ins_leaf.item.mask = TVIF_TEXT
ins_leaf.item.pszText = "LeafNode"
user32.SendMessageW(int(tv), TVM_INSERTITEMW, 0, ctypes.byref(ins_leaf))

# 105: Standard AutoCheckBox
BS_AUTOCHECKBOX = 0x0003
BS_AUTO3STATE = 0x0006
BS_AUTORADIOBUTTON = 0x0009
win32gui.CreateWindowEx(
    0, "BUTTON", "LiveCheck",
    win32con.WS_CHILD | win32con.WS_VISIBLE | BS_AUTOCHECKBOX,
    16, 360, 140, 28, hwnd, 105, wc.hInstance, None,
)
# 106: 3-state CheckBox
win32gui.CreateWindowEx(
    0, "BUTTON", "TriCheck",
    win32con.WS_CHILD | win32con.WS_VISIBLE | BS_AUTO3STATE,
    176, 360, 140, 28, hwnd, 106, wc.hInstance, None,
)
# 107: RadioButton
win32gui.CreateWindowEx(
    0, "BUTTON", "LiveRadio",
    win32con.WS_CHILD | win32con.WS_VISIBLE | BS_AUTORADIOBUTTON,
    336, 360, 140, 28, hwnd, 107, wc.hInstance, None,
)

win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
win32gui.UpdateWindow(hwnd)
print(json.dumps({"hwnd": int(hwnd), "pid": os.getpid()}), flush=True)
win32gui.PumpMessages()
'''


@contextmanager
def _spawn_live_app() -> Iterator[Tuple[int, int]]:
    proc = subprocess.Popen(
        [sys.executable, "-c", _LIVE_27B2_APP_SCRIPT],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        if not line:
            err = proc.stderr.read() if proc.stderr else ""
            pytest.skip(f"Could not launch Win32 27B.2 live app: {err}")
        info = json.loads(line)
        time.sleep(0.25)
        yield int(info["hwnd"]), int(info["pid"])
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


def test_phase27b2_live_scroll_patterns(tmp_path: Path):
    """Live ListBox + Multiline Edit verification for ScrollPattern & ScrollItemPattern."""
    audit = UIAAuditLogger(log_path=tmp_path / "scroll_audit.jsonl")
    client = UIAWorkerClient(audit_logger=audit)
    timings: Dict[str, float] = {}

    try:
        with _spawn_live_app() as (hwnd, _pid):
            engine = UIAInteractionEngine(worker_client=client, audit_logger=audit)
            lb_loc = UIALocator(hwnd=hwnd, automation_id="101")
            ed_loc = UIALocator(hwnd=hwnd, automation_id="102")

            # 1. Inspect ListBox scroll state (vertical only)
            t0 = time.perf_counter()
            res_gs = engine.execute_action("get_scroll_state", hwnd=hwnd, locator=lb_loc)
            timings["get_scroll_state_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            assert res_gs.status == UIAOperationStatus.SUCCESS, res_gs.error_message
            assert res_gs.element_info["is_untrusted"] is True
            assert res_gs.verified_state["vertically_scrollable"] is True
            assert res_gs.verified_state["horizontally_scrollable"] is False

            # 2. Horizontal scroll on vertical-only ListBox -> UNSUPPORTED_PATTERN
            res_bad_h = engine.execute_action(
                "scroll_horizontal",
                hwnd=hwnd,
                locator=lb_loc,
                arguments={"amount": "small_increment"},
            )
            assert res_bad_h.status == UIAOperationStatus.UNSUPPORTED_PATTERN
            assert res_bad_h.may_have_mutated is False

            # 3. Scroll ListBox vertically
            t0 = time.perf_counter()
            res_sv = engine.execute_action(
                "scroll_vertical",
                hwnd=hwnd,
                locator=lb_loc,
                arguments={"amount": "large_increment", "steps": 1},
            )
            timings["scroll_vertical_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            assert res_sv.status == UIAOperationStatus.SUCCESS, res_sv.error_message
            assert res_sv.verified_state["vertical_scroll_percent"] > 0.0

            # 4. SetScrollPercent vertical=50% within +/-2%
            t0 = time.perf_counter()
            res_pct = engine.execute_action(
                "set_scroll_percent",
                hwnd=hwnd,
                locator=lb_loc,
                arguments={"vertical_percent": 50.0},
            )
            timings["set_scroll_percent_vertical_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            assert res_pct.status == UIAOperationStatus.SUCCESS, res_pct.error_message
            assert res_pct.verified_state["within_tolerance"] is True
            assert abs(res_pct.verified_state["vertical_scroll_percent"] - 50.0) <= 2.0

            # 5. ScrollItemPattern scroll_into_view on offscreen ListItem "Item 055"
            item_loc = UIALocator(hwnd=hwnd, control_type="ListItem", element_name="Item 055")
            t0 = time.perf_counter()
            res_siv = engine.execute_action("scroll_into_view", hwnd=hwnd, locator=item_loc)
            timings["scroll_into_view_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            assert res_siv.status == UIAOperationStatus.SUCCESS, res_siv.error_message
            assert res_siv.verified_state["scrolled_into_view"] is True
            assert res_siv.verified_state["in_viewport"] is True

            # 6. Horizontal scroll + SetScrollPercent on Multiline Edit
            res_ed_state = engine.execute_action("get_scroll_state", hwnd=hwnd, locator=ed_loc)
            assert res_ed_state.status == UIAOperationStatus.SUCCESS, res_ed_state.error_message
            assert res_ed_state.verified_state["horizontally_scrollable"] is True

            t0 = time.perf_counter()
            res_sh = engine.execute_action(
                "scroll_horizontal",
                hwnd=hwnd,
                locator=ed_loc,
                arguments={"amount": "large_increment"},
            )
            timings["scroll_horizontal_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            assert res_sh.status == UIAOperationStatus.SUCCESS, res_sh.error_message
            assert res_sh.verified_state["horizontal_scroll_percent"] > 0.0

            res_h_pct = engine.execute_action(
                "set_scroll_percent",
                hwnd=hwnd,
                locator=ed_loc,
                arguments={"horizontal_percent": 50.0, "vertical_percent": 50.0},
            )
            assert res_h_pct.status == UIAOperationStatus.SUCCESS, res_h_pct.error_message
            assert res_h_pct.verified_state["within_tolerance"] is True
            print(f"\n[27B2_LIVE_SCROLL_TIMINGS] {json.dumps(timings)}")
    finally:
        client.shutdown(graceful=False)


def test_phase27b2_live_expand_collapse_patterns(tmp_path: Path):
    """Live ComboBox & SysTreeView32 verification including idempotency & LeafNode rejection."""
    audit = UIAAuditLogger(log_path=tmp_path / "ec_audit.jsonl")
    client = UIAWorkerClient(audit_logger=audit)
    timings: Dict[str, float] = {}

    try:
        with _spawn_live_app() as (hwnd, _pid):
            engine = UIAInteractionEngine(worker_client=client, audit_logger=audit)
            cb_loc = UIALocator(hwnd=hwnd, control_type="ComboBox", automation_id="103")

            # ComboBox initially Collapsed (0)
            res0 = engine.execute_action("get_expand_state", hwnd=hwnd, locator=cb_loc)
            assert res0.status == UIAOperationStatus.SUCCESS, res0.error_message
            assert res0.verified_state["expand_collapse_state"] == 0

            # Expand -> Expanded (1)
            t0 = time.perf_counter()
            res_exp = engine.execute_action("expand", hwnd=hwnd, locator=cb_loc)
            timings["expand_combobox_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            assert res_exp.status == UIAOperationStatus.SUCCESS, res_exp.error_message
            assert res_exp.verified_state["expand_collapse_state"] == 1
            assert res_exp.verified_state["noop"] is False
            assert res_exp.may_have_mutated is True

            # Idempotent Expand -> noop=True
            res_exp_noop = engine.execute_action("expand", hwnd=hwnd, locator=cb_loc)
            assert res_exp_noop.status == UIAOperationStatus.SUCCESS
            assert res_exp_noop.verified_state["noop"] is True
            assert res_exp_noop.may_have_mutated is False

            # Collapse -> Collapsed (0)
            t0 = time.perf_counter()
            res_col = engine.execute_action("collapse", hwnd=hwnd, locator=cb_loc)
            timings["collapse_combobox_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            assert res_col.status == UIAOperationStatus.SUCCESS, res_col.error_message
            assert res_col.verified_state["expand_collapse_state"] == 0
            assert res_col.verified_state["noop"] is False

            # Idempotent Collapse -> noop=True
            res_col_noop = engine.execute_action("collapse", hwnd=hwnd, locator=cb_loc)
            assert res_col_noop.status == UIAOperationStatus.SUCCESS
            assert res_col_noop.verified_state["noop"] is True

            # toggle_expand -> 1 -> 0
            res_te1 = engine.execute_action("toggle_expand", hwnd=hwnd, locator=cb_loc)
            assert res_te1.status == UIAOperationStatus.SUCCESS
            assert res_te1.verified_state["expand_collapse_state"] == 1
            res_te2 = engine.execute_action("toggle_expand", hwnd=hwnd, locator=cb_loc)
            assert res_te2.status == UIAOperationStatus.SUCCESS
            assert res_te2.verified_state["expand_collapse_state"] == 0

            # TreeView ParentNode expand + LeafNode rejection
            parent_loc = UIALocator(hwnd=hwnd, control_type="TreeItem", element_name="ParentNode")
            t0 = time.perf_counter()
            res_tv_exp = engine.execute_action("expand", hwnd=hwnd, locator=parent_loc)
            timings["expand_treeview_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            assert res_tv_exp.status == UIAOperationStatus.SUCCESS, res_tv_exp.error_message
            assert res_tv_exp.verified_state["expand_collapse_state"] in (1, 2)

            leaf_loc = UIALocator(hwnd=hwnd, control_type="TreeItem", element_name="LeafNode")
            res_leaf = engine.execute_action("expand", hwnd=hwnd, locator=leaf_loc)
            assert res_leaf.status == UIAOperationStatus.UNSUPPORTED_PATTERN
            assert res_leaf.may_have_mutated is False

            print(f"\n[27B2_LIVE_EXPAND_TIMINGS] {json.dumps(timings)}")
    finally:
        client.shutdown(graceful=False)


@dataclass
class _LiveStep:
    description: str
    action: str = "toggle"
    parameters: Dict[str, Any] = field(default_factory=dict)
    optional: bool = True
    can_retry: bool = True


@dataclass
class _LivePlan:
    goal: str
    steps: List[_LiveStep]
    summary: str = ""


def test_phase27b2_live_toggle_governance_tristate_and_indeterminate(tmp_path: Path):
    """
    Live verification of TogglePattern on CheckBox, Tri-state CheckBox, RadioButton,
    full UIASkill/ORBIT_REGISTRY/DurableConfirmationStore two-turn TOCTOU governance,
    and post-dispatch INDETERMINATE abort via AgentLoop.
    """
    import win32api
    import win32con

    audit_path = tmp_path / "toggle_audit.jsonl"
    audit = UIAAuditLogger(log_path=audit_path)
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")
    client = UIAWorkerClient(audit_logger=audit)
    skill = UIASkill(worker_client=client, audit_log_path=audit_path)
    ctx_sk = SkillContext(runtime=None)
    timings: Dict[str, float] = {}

    try:
        with _spawn_live_app() as (hwnd, _pid):
            engine = UIAInteractionEngine(worker_client=client, audit_logger=audit)

            # 1. Verify ORBIT_REGISTRY tools route through worker -> live control
            tool_res = ORBIT_REGISTRY.execute_tool(
                "uia::get_toggle_state",
                {"hwnd": hwnd, "automation_id": "105", "worker_client": client},
            )
            assert tool_res["success"] is True, tool_res
            assert tool_res["verified_state"]["toggle_state"] == 0

            # 2. RadioButton -> UNSUPPORTED_PATTERN
            rb_eng = engine.execute_action(
                "toggle",
                hwnd=hwnd,
                locator=UIALocator(hwnd=hwnd, automation_id="107"),
            )
            assert rb_eng.status == UIAOperationStatus.UNSUPPORTED_PATTERN
            rb_resp = skill.execute(
                SkillRequest(
                    text="get radio toggle",
                    intent="uia.get_toggle_state",
                    confidence=1.0,
                    action="get_toggle_state",
                    action_args={"hwnd": hwnd, "automation_id": "107"},
                ),
                ctx_sk,
            )
            assert rb_resp.success is False
            assert "TogglePattern" in rb_resp.message

            # 3. Turn 1: boolean confirmed=True rejected; durable fingerprint emitted
            t1_resp = skill.execute(
                SkillRequest(
                    text="toggle LiveCheck",
                    intent="uia.toggle",
                    confidence=1.0,
                    action="toggle",
                    action_args={"hwnd": hwnd, "automation_id": "105", "confirmed": True},
                ),
                ctx_sk,
            )
            assert t1_resp.success is False
            assert t1_resp.data["needs_confirmation"] is True
            assert t1_resp.data["current_state"] == 0
            assert t1_resp.data["desired_state"] == 1
            fp_0_to_1 = t1_resp.data["operation_fingerprint"]
            assert len(fp_0_to_1) == 64

            # Register durable token for (0 -> 1)
            store.register("tok-live-1", "plan-live", "step-1", fp_0_to_1, ttl_seconds=120.0)

            # 4. Simulate TOCTOU state drift externally before Turn 2 -> MUST deny without consuming
            win32api.SendMessage(hwnd, win32con.WM_USER + 40, 105, 0)
            time.sleep(0.08)

            toctou_resp = skill.execute(
                SkillRequest(
                    text="toggle LiveCheck TOCTOU",
                    intent="uia.toggle",
                    confidence=1.0,
                    action="toggle",
                    action_args={
                        "hwnd": hwnd,
                        "automation_id": "105",
                        "confirmation_token": "tok-live-1",
                        "plan_id": "plan-live",
                        "step_id": "step-1",
                        "operation_fingerprint": fp_0_to_1,
                        "confirmation_store": store,
                    },
                ),
                ctx_sk,
            )
            assert toctou_resp.success is False
            assert toctou_resp.data["status"] == "security_error"
            assert "fingerprint mismatch" in toctou_resp.data["error"].lower()

            # Restore checkbox back to Off (0), then valid Turn 2 succeeds
            win32api.SendMessage(hwnd, win32con.WM_USER + 40, 105, 0)
            time.sleep(0.08)

            t0 = time.perf_counter()
            t2_resp = skill.execute(
                SkillRequest(
                    text="toggle LiveCheck valid",
                    intent="uia.toggle",
                    confidence=1.0,
                    action="toggle",
                    action_args={
                        "hwnd": hwnd,
                        "automation_id": "105",
                        "confirmation_token": "tok-live-1",
                        "plan_id": "plan-live",
                        "step_id": "step-1",
                        "operation_fingerprint": fp_0_to_1,
                        "confirmation_store": store,
                    },
                ),
                ctx_sk,
            )
            timings["toggle_turn2_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            assert t2_resp.success is True, t2_resp.message
            assert t2_resp.data["verified_state"]["toggle_state"] == 1

            # Replay same token -> rejected (status="access_denied" or security_error)
            replay_resp = skill.execute(
                SkillRequest(
                    text="toggle LiveCheck replay",
                    intent="uia.toggle",
                    confidence=1.0,
                    action="toggle",
                    action_args={
                        "hwnd": hwnd,
                        "automation_id": "105",
                        "confirmation_token": "tok-live-1",
                        "plan_id": "plan-live",
                        "step_id": "step-1",
                        "operation_fingerprint": fp_0_to_1,
                        "confirmation_store": store,
                    },
                ),
                ctx_sk,
            )
            assert replay_resp.success is False

            # 5. Idempotent set_toggle_state(desired_state=1) when already On (1) -> no-op, no token!
            noop_resp = skill.execute(
                SkillRequest(
                    text="set_toggle_state noop",
                    intent="uia.set_toggle_state",
                    confidence=1.0,
                    action="set_toggle_state",
                    action_args={"hwnd": hwnd, "automation_id": "105", "desired_state": "on"},
                ),
                ctx_sk,
            )
            assert noop_resp.success is True, noop_resp.message
            assert noop_resp.data["verified_state"]["noop"] is True
            assert noop_resp.data["verified_state"]["toggles_executed"] == 0

            # 6. Tri-state CheckBox (106): 0 -> 2 requires 2 COM Toggle() calls
            tri_t1 = skill.execute(
                SkillRequest(
                    text="set TriCheck indeterminate",
                    intent="uia.set_toggle_state",
                    confidence=1.0,
                    action="set_toggle_state",
                    action_args={"hwnd": hwnd, "automation_id": "106", "desired_state": 2},
                ),
                ctx_sk,
            )
            assert tri_t1.success is False
            assert tri_t1.data["needs_confirmation"] is True
            assert tri_t1.data["current_state"] == 0
            assert tri_t1.data["desired_state"] == 2
            fp_tri = tri_t1.data["operation_fingerprint"]
            store.register("tok-tri-1", "plan-tri", "step-tri", fp_tri, ttl_seconds=120.0)

            t0 = time.perf_counter()
            tri_t2 = skill.execute(
                SkillRequest(
                    text="set TriCheck indeterminate confirm",
                    intent="uia.set_toggle_state",
                    confidence=1.0,
                    action="set_toggle_state",
                    action_args={
                        "hwnd": hwnd,
                        "automation_id": "106",
                        "desired_state": 2,
                        "confirmation_token": "tok-tri-1",
                        "plan_id": "plan-tri",
                        "step_id": "step-tri",
                        "operation_fingerprint": fp_tri,
                        "confirmation_store": store,
                    },
                ),
                ctx_sk,
            )
            timings["set_toggle_state_tristate_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            assert tri_t2.success is True, tri_t2.message
            assert tri_t2.data["verified_state"]["toggle_state"] == 2
            assert tri_t2.data["verified_state"]["toggles_executed"] == 2

            # 7. Post-dispatch INDETERMINATE fault injection on live toggle + AgentLoop zero retries
            cur_chk = engine.execute_action(
                "inspect_element",
                hwnd=hwnd,
                locator=UIALocator(hwnd=hwnd, automation_id="105"),
            )
            assert cur_chk.status == UIAOperationStatus.SUCCESS
            chk_info = cur_chk.element_info
            assert chk_info["toggle_state"] == 1

            from core.uia_contracts import UIAOperationRequest, UIAPatternType

            req_indet = UIAOperationRequest.create(
                operation_type="toggle",
                control_pattern=UIAPatternType.TOGGLE,
                locator=UIALocator(hwnd=hwnd, automation_id="105"),
            )
            fp_indet = TogglePatternHandler.build_confirmation_fingerprint(
                req_indet,
                1,
                0,
                element_info=chk_info,
            )
            store.register("tok-indet-1", "plan-indet", "step-indet", fp_indet, ttl_seconds=120.0)
            old_pid = client.worker_pid
            assert old_pid is not None

            def _kill_after_dispatch(stage: str, cli: UIAWorkerClient) -> None:
                if stage == "MUTATION_DISPATCHED":
                    cli.kill_worker()

            calls: List[str] = []

            class _IndetRuntime:
                def run(self, step_desc: str, _ctx: Any = None) -> Dict[str, Any]:
                    calls.append(step_desc)
                    res_indet = client.execute(
                        req_indet,
                        auth_context=AuthContext(
                            binding_id="tok-indet-1",
                            operation_fingerprint=fp_indet,
                            confirmation_token="tok-indet-1",
                            plan_id="plan-indet",
                            step_id="step-indet",
                        ),
                        confirmation_store=store,
                        audit_logger=audit,
                        _fault_injector=_kill_after_dispatch,
                    )
                    return {
                        "status": res_indet.status.value,
                        "may_have_mutated": res_indet.may_have_mutated,
                        "requires_reinspection": res_indet.requires_reinspection,
                        "last_known_state": res_indet.last_known_state,
                        "message": res_indet.error_message or "INDETERMINATE",
                    }

            loop = AgentLoop(planner=None, memory=None)
            plan = _LivePlan(
                goal="toggle live checkbox with post-dispatch worker loss",
                steps=[
                    _LiveStep("toggle LiveCheck"),
                    _LiveStep("must not execute"),
                ],
            )
            goal_res = loop.run_goal(
                plan.goal,
                plan,
                ExecutionContext(runtime=_IndetRuntime(), confirmation_fn=lambda _d: True),
            )
            assert goal_res["status"] == "indeterminate"
            assert goal_res["may_have_mutated"] is True
            assert goal_res["requires_reinspection"] is True
            assert goal_res["replans"] == 0
            assert len(calls) == 1
            assert loop.status == GoalStatus.FAILED
            assert _wait_pid_dead(old_pid)

            # Verify worker auto-respawns on next live query
            res_after = engine.execute_action(
                "get_toggle_state",
                hwnd=hwnd,
                locator=UIALocator(hwnd=hwnd, automation_id="105"),
            )
            assert res_after.status == UIAOperationStatus.SUCCESS
            assert client.worker_pid is not None and client.worker_pid != old_pid
            assert audit.verify_chain()[0] is True

            print(f"\n[27B2_LIVE_TOGGLE_TIMINGS] {json.dumps(timings)}")
    finally:
        client.shutdown(graceful=False)
