"""
NEMO Phase 27B.3 Milestone 5 — Real Live Windows 11 GUI Acceptance Tests.

Launches an isolated, controlled WPF desktop application (`powershell.exe -STA`)
containing:
- Virtualized `ListBox` (500 virtualized items with `VirtualizingStackPanel`)
- Single-select `ListBox` (`SelectionMode="Single"`)
- Multi-select `ListBox` (`SelectionMode="Extended"`)
- `ComboBox` (`ExpandCollapsePattern` + child `SelectionItemPattern`)
- Hierarchical & dynamic `Menu` (`File -> Export -> CSV`, plus `SubmenuOpened`
  dynamic submenu generation and checkable `TogglePattern` menu item)
- Plain `Button` (lacks Selection / ItemContainer / VirtualizedItem patterns)
- Status `TextBlock` updated by control event handlers for independent
  application-state verification.

Exercises the REAL multi-process MTA COM worker pipeline over Win32 Named Pipes
(`AgentController -> UIASkill -> UIAInteractionEngine -> UIAWorkerClient -> python -m core.uia_worker`)
with real Windows UIA patterns, durable confirmation binding, and clean teardown.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import types
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

if sys.platform != "win32":
    pytest.skip("Windows-only live UIA acceptance suite", allow_module_level=True)

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent_controller import AgentController, AgentRequest
from core.decision_router import DecisionRouter
from core.durable_confirmation_store import DurableConfirmationStore
from core.intent_router import IntentResult
from core.skills.base import SkillContext, SkillRequest
from core.skills.manager import SkillManager
from core.skills.uia_skill import UIASkill
from core.uia_adapter import (
    UIAAdapter,
    UIAElementNotFoundError,
    UIAPatternNotSupportedError,
)
from core.uia_audit import UIAAuditLogger
from core.uia_contracts import UIALocator, UIAOperationStatus
from core.uia_engine import UIAInteractionEngine
from core.uia_manifest import (
    UIAManifestStep,
    UIAOperationManifest,
    build_menu_manifest,
)
from core.uia_worker_client import UIAWorkerClient


_WPF_HARNESS_PS1 = textwrap.dedent(
    r"""
    param([string]$ReadyFile)
    Add-Type -AssemblyName PresentationFramework
    Add-Type -AssemblyName PresentationCore
    Add-Type -AssemblyName WindowsBase

    [xml]$xaml = @'
    <Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
            xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
            Title="NEMO_27B3_LIVE_TEST_HARNESS"
            Width="720" Height="560"
            WindowStartupLocation="Manual" Left="40" Top="40">
        <DockPanel Margin="8">
            <Menu DockPanel.Dock="Top" AutomationProperties.AutomationId="main_menu" Name="MainMenu">
                <MenuItem Header="File" AutomationProperties.AutomationId="mnu_file">
                    <MenuItem Header="Export" AutomationProperties.AutomationId="mnu_export">
                        <MenuItem Header="CSV" Name="MnuCsv" AutomationProperties.AutomationId="mnu_csv"/>
                        <MenuItem Header="PDF" Name="MnuPdf" AutomationProperties.AutomationId="mnu_pdf"/>
                    </MenuItem>
                    <MenuItem Header="DynamicSub" Name="MnuDynamic" AutomationProperties.AutomationId="mnu_dynamic"/>
                    <MenuItem Header="AutoSave" Name="MnuAutoSave" IsCheckable="True" AutomationProperties.AutomationId="mnu_autosave"/>
                </MenuItem>
                <MenuItem Header="Help" AutomationProperties.AutomationId="mnu_help">
                    <MenuItem Header="About" Name="MnuAbout" AutomationProperties.AutomationId="mnu_about"/>
                </MenuItem>
                <MenuItem Header="QuickCsv" Name="MnuQuickCsv" AutomationProperties.AutomationId="mnu_quick_csv"/>
            </Menu>

            <StackPanel DockPanel.Dock="Bottom" Orientation="Horizontal" Margin="0,6,0,0">
                <TextBlock Text="Status: " FontWeight="Bold"/>
                <TextBlock Name="LblStatus" Text="idle" AutomationProperties.AutomationId="lbl_status"/>
            </StackPanel>

            <Grid Margin="0,6,0,0">
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="*"/>
                </Grid.ColumnDefinitions>
                <Grid.RowDefinitions>
                    <RowDefinition Height="180"/>
                    <RowDefinition Height="180"/>
                    <RowDefinition Height="Auto"/>
                </Grid.RowDefinitions>

                <StackPanel Grid.Row="0" Grid.Column="0" Margin="4">
                    <TextBlock Text="Virtualized ListBox (500 items)"/>
                    <ListBox Name="LstVirtual" AutomationProperties.AutomationId="lst_virtual"
                             Height="145"
                             VirtualizingStackPanel.IsVirtualizing="True"
                             VirtualizingStackPanel.VirtualizationMode="Recycling"
                             ScrollViewer.CanContentScroll="True"/>
                </StackPanel>

                <StackPanel Grid.Row="0" Grid.Column="1" Margin="4">
                    <TextBlock Text="Single-Select ListBox"/>
                    <ListBox Name="LstSingle" AutomationProperties.AutomationId="lst_single"
                             SelectionMode="Single" Height="145">
                        <ListBoxItem Content="Single A" AutomationProperties.AutomationId="single_a"/>
                        <ListBoxItem Content="Single B" AutomationProperties.AutomationId="single_b"/>
                        <ListBoxItem Content="Single C" AutomationProperties.AutomationId="single_c"/>
                    </ListBox>
                </StackPanel>

                <StackPanel Grid.Row="1" Grid.Column="0" Margin="4">
                    <TextBlock Text="Multi-Select ListBox"/>
                    <ListBox Name="LstMulti" AutomationProperties.AutomationId="lst_multi"
                             SelectionMode="Extended" Height="145">
                        <ListBoxItem Content="Multi 1" AutomationProperties.AutomationId="multi_1"/>
                        <ListBoxItem Content="Multi 2" AutomationProperties.AutomationId="multi_2"/>
                        <ListBoxItem Content="Multi 3" AutomationProperties.AutomationId="multi_3"/>
                    </ListBox>
                </StackPanel>

                <StackPanel Grid.Row="1" Grid.Column="1" Margin="4">
                    <TextBlock Text="ComboBox"/>
                    <ComboBox Name="CmbLive" AutomationProperties.AutomationId="cmb_live" Width="220" HorizontalAlignment="Left" Margin="0,4,0,12">
                        <ComboBoxItem Content="Alpha" AutomationProperties.AutomationId="cmb_alpha"/>
                        <ComboBoxItem Content="Beta" AutomationProperties.AutomationId="cmb_beta"/>
                        <ComboBoxItem Content="Gamma" AutomationProperties.AutomationId="cmb_gamma"/>
                    </ComboBox>
                    <Button Name="BtnPlain" Content="PlainButton" AutomationProperties.AutomationId="btn_plain" Width="120" HorizontalAlignment="Left"/>
                </StackPanel>
            </Grid>
        </DockPanel>
    </Window>
    '@

    $reader = New-Object System.Xml.XmlNodeReader $xaml
    $win = [Windows.Markup.XamlReader]::Load($reader)

    $lstVirtual = $win.FindName("LstVirtual")
    for ($i = 0; $i -lt 500; $i++) {
        [void]$lstVirtual.Items.Add(("VItem {0:D3}" -f $i))
    }

    $lblStatus = $win.FindName("LblStatus")
    $lstSingle = $win.FindName("LstSingle")
    $lstMulti  = $win.FindName("LstMulti")
    $cmbLive   = $win.FindName("CmbLive")
    $mnuCsv    = $win.FindName("MnuCsv")
    $mnuQuick  = $win.FindName("MnuQuickCsv")
    $mnuDyn    = $win.FindName("MnuDynamic")
    $mnuAuto   = $win.FindName("MnuAutoSave")

    $lstSingle.Add_SelectionChanged({
        $sel = $lstSingle.SelectedItem
        if ($sel -ne $null) { $lblStatus.Text = "single:" + $sel.Content }
    })
    $lstMulti.Add_SelectionChanged({
        $names = @()
        foreach ($it in $lstMulti.SelectedItems) { $names += $it.Content }
        $lblStatus.Text = "multi:" + ($names -join ",")
    })
    $cmbLive.Add_SelectionChanged({
        $sel = $cmbLive.SelectedItem
        if ($sel -ne $null) { $lblStatus.Text = "combo:" + $sel.Content }
    })
    $mnuCsv.Add_Click({
        $lblStatus.Text = "menu:CSV"
    })
    $mnuQuick.Add_Click({
        $lblStatus.Text = "menu:QuickCsv"
    })
    $mnuAuto.Add_Click({
        $lblStatus.Text = "menu:AutoSave:" + $mnuAuto.IsChecked
    })
    $mnuDyn.Add_SubmenuOpened({
        if ($mnuDyn.Items.Count -eq 0) {
            $d1 = New-Object System.Windows.Controls.MenuItem
            $d1.Header = "DynActionA"
            [void]$d1.Add_Click({ $lblStatus.Text = "menu:DynActionA" })
            $d2 = New-Object System.Windows.Controls.MenuItem
            $d2.Header = "DynActionB"
            [void]$mnuDyn.Items.Add($d1)
            [void]$mnuDyn.Items.Add($d2)
        }
    })
    # Seed initial placeholder so UIA sees DynamicSub as expandable parent before SubmenuOpened clears/populates
    $seed = New-Object System.Windows.Controls.MenuItem
    $seed.Header = "LoadingDyn"
    [void]$mnuDyn.Items.Add($seed)
    $mnuDyn.Add_SubmenuOpened({
        $mnuDyn.Items.Clear()
        $d1 = New-Object System.Windows.Controls.MenuItem
        $d1.Header = "DynActionA"
        $d1.Add_Click({ $lblStatus.Text = "menu:DynActionA" })
        $d2 = New-Object System.Windows.Controls.MenuItem
        $d2.Header = "DynActionB"
        [void]$mnuDyn.Items.Add($d1)
        [void]$mnuDyn.Items.Add($d2)
    })

    $win.Add_ContentRendered({
        $hwnd = (New-Object System.Windows.Interop.WindowInteropHelper $win).Handle
        Set-Content -Path $ReadyFile -Value "$($hwnd.ToInt64())|$PID" -Encoding Ascii
    })

    [void]$win.ShowDialog()
    """
)


@pytest.fixture(scope="module")
def live_wpf_app(tmp_path_factory: Path):
    """Launch isolated WPF test window + real MTA COM worker subprocess."""
    work_dir = tmp_path_factory.mktemp("nemo_27b3_live")
    ps1_path = work_dir / "harness.ps1"
    ready_file = work_dir / "ready.txt"
    ps1_path.write_text(_WPF_HARNESS_PS1, encoding="utf-8")

    proc = subprocess.Popen(
        [
            "powershell",
            "-NoProfile",
            "-STA",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ps1_path),
            "-ReadyFile",
            str(ready_file),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    hwnd = 0
    pid = 0
    deadline = time.perf_counter() + 20.0
    while time.perf_counter() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=2)
            raise RuntimeError(f"WPF harness exited prematurely: rc={proc.returncode} err={err}")
        if ready_file.exists():
            txt = ready_file.read_text(encoding="ascii").strip()
            if "|" in txt:
                h_s, p_s = txt.split("|", 1)
                hwnd, pid = int(h_s), int(p_s)
                break
        time.sleep(0.1)

    if hwnd <= 0:
        proc.kill()
        raise TimeoutError("Timed out waiting for WPF harness HWND")

    time.sleep(0.35)  # Allow WPF UIA tree to settle cleanly

    audit = UIAAuditLogger(log_path=work_dir / "live_audit.jsonl")
    store = DurableConfirmationStore(data_dir=work_dir / "live_confirm")
    worker = UIAWorkerClient(audit_logger=audit)
    worker.ensure_started()
    adapter = UIAAdapter(audit_logger=audit)
    engine = UIAInteractionEngine(adapter=adapter, worker_client=worker, audit_logger=audit)
    skill = UIASkill(adapter=adapter, audit_logger=audit, worker_client=worker)

    try:
        yield {
            "hwnd": hwnd,
            "pid": pid,
            "proc": proc,
            "audit": audit,
            "store": store,
            "worker": worker,
            "engine": engine,
            "skill": skill,
        }
    finally:
        try:
            worker.shutdown(graceful=True)
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _two_turn_skill(
    skill: UIASkill,
    store: DurableConfirmationStore,
    *,
    action: str,
    action_args: Dict[str, Any],
) -> Dict[str, Any]:
    """Run Turn 1 (get durable binding from PREPARED) + Turn 2 (execute confirmed)."""
    ctx = SkillContext(runtime=None, confirmation_store=store)
    req1 = SkillRequest(
        text=f"live {action}",
        intent=f"uia.{action}",
        confidence=0.99,
        action=action,
        action_args=dict(action_args),
    )
    r1 = skill.execute(req1, ctx)
    assert r1.success is False
    assert r1.data and r1.data.get("needs_confirmation") is True
    fp = r1.data["operation_fingerprint"]
    bind_id = "live-bind-" + str(time.time_ns())
    plan_id = "live-plan-" + str(time.time_ns())
    step_id = "step-1"
    store.register(
        binding_id=bind_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
        ttl_seconds=60.0,
    )
    confirmed_args = dict(action_args)
    confirmed_args.update(
        {
            "confirmation_token": bind_id,
            "binding_id": bind_id,
            "plan_id": plan_id,
            "step_id": step_id,
        }
    )
    r2 = skill.execute(
        SkillRequest(
            text=f"live {action}",
            intent=f"uia.{action}",
            confidence=0.99,
            action=action,
            action_args=confirmed_args,
        ),
        ctx,
    )
    assert r2.success is True, f"Turn 2 failed for {action}: {r2.message} {r2.data}"
    return r2.data


def _read_status(engine: UIAInteractionEngine, hwnd: int) -> str:
    res = engine.execute_action(
        "inspect_element",
        hwnd=hwnd,
        locator={"automation_id": "lbl_status"},
    )
    assert res.status == UIAOperationStatus.SUCCESS
    return str((res.element_info or {}).get("name") or "")


def test_live_01_virtualized_listbox_find_and_realize(live_wpf_app):
    engine: UIAInteractionEngine = live_wpf_app["engine"]
    hwnd: int = live_wpf_app["hwnd"]

    # Bounded enumeration truncates 500 items cleanly at 30
    res_list = engine.execute_action(
        "find_virtualized_item",
        hwnd=hwnd,
        locator={"automation_id": "lst_virtual"},
        arguments={"max_items": 30},
    )
    assert res_list.status == UIAOperationStatus.SUCCESS
    assert res_list.verified_state["count"] == 30
    assert res_list.verified_state["truncated"] is True

    # Find & realize off-screen virtualized item #450 via ItemContainerPattern + VirtualizedItemPattern
    res_450 = engine.execute_action(
        "find_virtualized_item",
        hwnd=hwnd,
        locator={"automation_id": "lst_virtual"},
        arguments={"target_name": "VItem 450", "realize": True, "max_items": 100},
    )
    assert res_450.status == UIAOperationStatus.SUCCESS
    assert res_450.element_info is not None
    assert res_450.element_info["name"] == "VItem 450"
    assert res_450.verified_state["realized"] is True
    assert res_450.verified_state["reread_fresh"] is True
    assert res_450.verified_state["is_offscreen"] is False


def test_live_02_single_select_listbox_and_capability_enforcement(live_wpf_app):
    engine: UIAInteractionEngine = live_wpf_app["engine"]
    skill: UIASkill = live_wpf_app["skill"]
    store: DurableConfirmationStore = live_wpf_app["store"]
    hwnd: int = live_wpf_app["hwnd"]

    caps = engine.execute_action(
        "get_selection_capabilities",
        hwnd=hwnd,
        locator={"automation_id": "lst_single"},
    )
    assert caps.status == UIAOperationStatus.SUCCESS
    assert caps.verified_state["can_select_multiple"] is False

    # Select Single B cleanly through two-turn durable flow
    out = _two_turn_skill(
        skill,
        store,
        action="select_item",
        action_args={"hwnd": hwnd, "automation_id": "single_b"},
    )
    assert out["verified_state"]["is_selected"] is True
    assert _read_status(engine, hwnd) == "single:Single B"

    # Attempt add_to_selection on single-select container MUST fail BEFORE MUTATION_PERMIT
    r_bad = skill.execute(
        SkillRequest(
            text="add_to_selection on single list",
            intent="uia.add_to_selection",
            confidence=0.99,
            action="add_to_selection",
            action_args={"hwnd": hwnd, "automation_id": "single_c"},
        ),
        SkillContext(runtime=None, confirmation_store=store),
    )
    assert r_bad.success is False
    assert not r_bad.data.get("needs_confirmation")
    assert "CanSelectMultiple=False" in r_bad.message
    eng_bad = engine.execute_action(
        "add_to_selection",
        hwnd=hwnd,
        locator={"hwnd": hwnd, "automation_id": "single_c"},
    )
    assert eng_bad.status == UIAOperationStatus.UNSUPPORTED_PATTERN


def test_live_03_multi_select_add_and_remove_selection(live_wpf_app):
    engine: UIAInteractionEngine = live_wpf_app["engine"]
    skill: UIASkill = live_wpf_app["skill"]
    store: DurableConfirmationStore = live_wpf_app["store"]
    hwnd: int = live_wpf_app["hwnd"]

    caps = engine.execute_action(
        "get_selection_capabilities",
        hwnd=hwnd,
        locator={"automation_id": "lst_multi"},
    )
    assert caps.status == UIAOperationStatus.SUCCESS
    assert caps.verified_state["can_select_multiple"] is True

    _two_turn_skill(skill, store, action="select_item", action_args={"hwnd": hwnd, "automation_id": "multi_1"})
    _two_turn_skill(skill, store, action="add_to_selection", action_args={"hwnd": hwnd, "automation_id": "multi_3"})

    sel = engine.execute_action("get_selection", hwnd=hwnd, locator={"automation_id": "lst_multi"})
    assert sel.status == UIAOperationStatus.SUCCESS
    assert sel.verified_state["count"] == 2
    assert _read_status(engine, hwnd) == "multi:Multi 1,Multi 3"

    _two_turn_skill(skill, store, action="remove_from_selection", action_args={"hwnd": hwnd, "automation_id": "multi_1"})
    sel2 = engine.execute_action("get_selection", hwnd=hwnd, locator={"automation_id": "lst_multi"})
    assert sel2.status == UIAOperationStatus.SUCCESS
    assert sel2.verified_state["count"] == 1
    assert sel2.verified_state["selected_items"][0]["name"] == "Multi 3"


def test_live_04_combobox_open_select_verify_collapse(live_wpf_app):
    engine: UIAInteractionEngine = live_wpf_app["engine"]
    skill: UIASkill = live_wpf_app["skill"]
    store: DurableConfirmationStore = live_wpf_app["store"]
    hwnd: int = live_wpf_app["hwnd"]

    out = _two_turn_skill(
        skill,
        store,
        action="select_combobox_item",
        action_args={
            "hwnd": hwnd,
            "automation_id": "cmb_live",
            "item_name": "Gamma",
            "collapse_after": True,
        },
    )
    assert out["verified_state"]["is_selected"] is True
    assert out["verified_state"]["collapsed_after"] is True
    assert _read_status(engine, hwnd) == "combo:Gamma"


def test_live_05_menu_discovery_activation_and_manifest(live_wpf_app):
    engine: UIAInteractionEngine = live_wpf_app["engine"]
    skill: UIASkill = live_wpf_app["skill"]
    store: DurableConfirmationStore = live_wpf_app["store"]
    hwnd: int = live_wpf_app["hwnd"]
    status_before = _read_status(engine, hwnd)

    # 1. Pure menu discovery NEVER triggers consequential actions
    res_find = engine.execute_action(
        "find_menu_items",
        hwnd=hwnd,
        locator={"hwnd": hwnd, "automation_id": "main_menu"},
        arguments={"max_items": 50},
    )
    assert res_find.status == UIAOperationStatus.SUCCESS
    assert res_find.verified_state["count"] >= 3
    names = [item["name"] for item in res_find.verified_state["items"]]
    assert "File" in names and "QuickCsv" in names
    assert _read_status(engine, hwnd) == status_before

    # 2. Multi-step immutable UIAOperationManifest end-to-end through AgentController -> real worker
    sm = SkillManager()
    sm.registry.register(skill)
    ir = types.SimpleNamespace(
        classify=lambda text, **kw: IntentResult(
            intent="uia.execute_manifest",
            confidence=0.99,
            reason="live_multi_step_manifest",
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
    runtime = types.SimpleNamespace()

    mf = UIAOperationManifest.create(
        manifest_id="live-mf-27b3-01",
        plan_id="live-plan-27b3-01",
        manifest_summary="Inspect menu, choose Alpha in ComboBox, then activate QuickCsv",
        steps=[
            UIAManifestStep(
                step_index=0,
                operation_type="find_menu_items",
                pattern="menu",
                locator_summary="main_menu",
                risk_level="SAFE",
                locator={"hwnd": hwnd, "automation_id": "main_menu"},
                arguments={"max_items": 20},
            ),
            UIAManifestStep(
                step_index=1,
                operation_type="select_combobox_item",
                pattern="selection",
                locator_summary="cmb_live -> Alpha",
                risk_level="DANGEROUS",
                locator={"hwnd": hwnd, "automation_id": "cmb_live", "require_unique": True},
                arguments={"target_name": "Alpha", "collapse_after": True},
            ),
            UIAManifestStep(
                step_index=2,
                operation_type="activate_menu_item",
                pattern="menu",
                locator_summary="mnu_quick_csv",
                risk_level="DANGEROUS",
                locator={"hwnd": hwnd, "automation_id": "mnu_quick_csv", "require_unique": True},
                arguments={},
            ),
        ],
    )
    resp1 = ctrl.handle(
        AgentRequest(text="run live cross-pattern UIA manifest", metadata={"manifest": mf.to_dict()}),
        runtime=runtime,
    )
    assert resp1.needs_confirmation is True
    assert _read_status(engine, hwnd) == status_before

    resp2 = ctrl.handle(
        AgentRequest(
            text="run live cross-pattern UIA manifest",
            metadata={
                "confirmed": True,
                "confirmed_intent": "uia.execute_manifest",
                "confirmation_token": resp1.metadata["confirmation_token"],
                "binding_id": resp1.metadata["binding_id"],
                "plan_id": resp1.metadata["plan_id"],
                "step_id": resp1.metadata["step_id"],
                "operation_fingerprint": resp1.metadata["operation_fingerprint"],
            },
        ),
        runtime=runtime,
    )
    assert resp2.success is True
    assert resp2.execution_summary["completed_count"] == 3
    assert _read_status(engine, hwnd) == "menu:QuickCsv"

    sel = engine.execute_action(
        "get_selection",
        hwnd=hwnd,
        locator={"hwnd": hwnd, "automation_id": "cmb_live", "require_unique": True},
    )
    assert sel.status == UIAOperationStatus.SUCCESS
    assert [it["name"] for it in sel.verified_state["selected_items"]] == ["Alpha"]


def test_live_06_unsupported_patterns_fail_cleanly(live_wpf_app):
    engine: UIAInteractionEngine = live_wpf_app["engine"]
    hwnd: int = live_wpf_app["hwnd"]

    for op in ("get_selection", "find_virtualized_item", "realize_virtualized_item"):
        res = engine.execute_action(op, hwnd=hwnd, locator={"automation_id": "btn_plain"})
        assert res.status == UIAOperationStatus.UNSUPPORTED_PATTERN


def test_live_07_interactive_submenu_popup_navigation(live_wpf_app):
    engine: UIAInteractionEngine = live_wpf_app["engine"]
    skill: UIASkill = live_wpf_app["skill"]
    store: DurableConfirmationStore = live_wpf_app["store"]
    hwnd: int = live_wpf_app["hwnd"]
    status_before = _read_status(engine, hwnd)

    # Attempt real WPF dynamic SubmenuOpened navigation via UIA Expand()
    res_dyn = engine.execute_action(
        "navigate_menu_path",
        hwnd=hwnd,
        locator={"hwnd": hwnd, "automation_id": "main_menu"},
        arguments={"menu_path": ["File", "DynamicSub"], "expand_last": True, "collapse_after": True},
    )
    fg_hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
    if fg_hwnd == 0:
        # On a non-input / background Windows desktop, OS menu-popup capture immediately
        # collapses back to ExpandCollapseState=0; verify NEMO detects this cleanly as FAILED.
        assert res_dyn.status == UIAOperationStatus.FAILED
        assert _read_status(engine, hwnd) == status_before
        pytest.skip(
            "Transient OS menu-popup expansion requires active foreground desktop "
            "(GetForegroundWindow() != 0); fail-closed detection verified live"
        )

    assert res_dyn.status == UIAOperationStatus.SUCCESS
    dyn_names = [x["name"] for x in res_dyn.verified_state["submenu_items"]]
    assert "DynActionA" in dyn_names
    assert _read_status(engine, hwnd) == status_before

    sm = SkillManager()
    sm.registry.register(skill)
    ir = types.SimpleNamespace(
        classify=lambda text, **kw: IntentResult(
            intent="uia.execute_manifest",
            confidence=0.99,
            reason="live_menu_manifest",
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
    runtime = types.SimpleNamespace()

    mf = build_menu_manifest(
        hwnd=hwnd,
        menu_path=["File", "Export", "CSV"],
        root_locator={"hwnd": hwnd, "automation_id": "main_menu", "process_id": live_wpf_app["pid"]},
        activate_leaf=True,
    )
    resp1 = ctrl.handle(
        AgentRequest(text="export CSV via File Export menu", metadata={"manifest": mf.to_dict()}),
        runtime=runtime,
    )
    assert resp1.needs_confirmation is True
    assert _read_status(engine, hwnd) == status_before

    resp2 = ctrl.handle(
        AgentRequest(
            text="export CSV via File Export menu",
            metadata={
                "confirmed": True,
                "confirmed_intent": "uia.execute_manifest",
                "confirmation_token": resp1.metadata["confirmation_token"],
                "binding_id": resp1.metadata["binding_id"],
                "plan_id": resp1.metadata["plan_id"],
                "step_id": resp1.metadata["step_id"],
                "operation_fingerprint": resp1.metadata["operation_fingerprint"],
            },
        ),
        runtime=runtime,
    )
    assert resp2.success is True
    assert resp2.execution_summary["completed_count"] == 2
    assert _read_status(engine, hwnd) == "menu:CSV"
