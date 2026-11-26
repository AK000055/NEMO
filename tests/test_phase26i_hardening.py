"""
NEMO Phase 26I — Execution Pipeline Hardening Tests
===================================================

Covers all Phase 26I hardening deliverables:
  1. Removal of shell=True from modules/system_control.py + _validate_safe_executable_path
  2. Windows atomic_replace retry logic for WinError 5 / PermissionError
  3. AgentController Stage 7.5 action & action_args derivation (native path, no _execute_via_runtime)
  4. AgentController Stage 10 elimination of runtime.run() re-entry, pipeline recursion guard,
     and CLI/REPL/VoiceEngine bypass route unification through AgentController
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


# ══════════════════════════════════════════════════════════════════════════════
# Item 1: modules/system_control.py — No shell=True & Safe Executable Validation
# ══════════════════════════════════════════════════════════════════════════════

class TestItem1SystemControlHardening:
    def test_no_shell_true_in_system_control_source(self):
        """Grep-based assertion: shell=True must not exist in modules/system_control.py."""
        src = (_ROOT / "modules" / "system_control.py").read_text(encoding="utf-8")
        assert "shell=True" not in src
        assert "shell = True" not in src

    def test_validate_safe_executable_path_accepts_existing_absolute_file(self, tmp_path):
        from modules.system_control import _validate_safe_executable_path

        exe = tmp_path / "safe_app.exe"
        exe.write_text("stub", encoding="utf-8")
        assert _validate_safe_executable_path(str(exe)) is True

    @pytest.mark.parametrize(
        "bad_path",
        [
            "",
            None,
            "relative\\app.exe",
            "app.exe",
            r"C:\nonexistent\definitely_missing_xyz_26i.exe",
            r"C:\Windows\System32\cmd.exe;whoami",
            r"C:\Windows\System32\cmd.exe&calc",
            r"C:\Windows\System32\cmd.exe|dir",
            r"C:\Windows\System32\cmd.exe`id`",
            r"C:\Windows\System32\cmd.exe$(whoami)",
            r"C:\Windows\System32\cmd.exe()",
        ],
    )
    def test_validate_safe_executable_path_rejects_unsafe_or_missing(self, bad_path):
        from modules.system_control import _validate_safe_executable_path

        assert _validate_safe_executable_path(bad_path) is False  # type: ignore[arg-type]

    def test_launch_by_name_rejects_shell_metacharacters(self):
        from modules.system_control import _launch_by_name

        res = _launch_by_name("notepad.exe; calc.exe", "Evil")
        assert res["status"] == "error"
        assert "unsafe" in res["message"].lower()

    def test_launch_by_name_never_passes_shell_true_to_popen(self):
        from modules.system_control import _launch_by_name

        with patch("modules.system_control.subprocess.Popen") as mock_popen:
            mock_popen.return_value = MagicMock()
            res = _launch_by_name("notepad", "Notepad")
            assert res["status"] == "success"
            assert mock_popen.call_count == 1
            _, kwargs = mock_popen.call_args
            assert kwargs.get("shell") is False


# ══════════════════════════════════════════════════════════════════════════════
# Item 2: Windows Atomic Replace Retry (WinError 5 / PermissionError)
# ══════════════════════════════════════════════════════════════════════════════

class TestItem2AtomicReplaceHardening:
    def test_atomic_replace_retries_on_permission_error_and_succeeds(self, tmp_path):
        from core.atomic_io import atomic_replace

        src = tmp_path / "src.tmp"
        dst = tmp_path / "dst.json"
        src.write_text('{"ok": true}', encoding="utf-8")

        attempts = [0]
        real_replace = os.replace

        def flaky_replace(s, d):
            attempts[0] += 1
            if attempts[0] < 3:
                raise PermissionError(5, "Access is denied", d)
            return real_replace(s, d)

        with patch("core.atomic_io.os.replace", side_effect=flaky_replace), patch(
            "core.atomic_io.time.sleep"
        ) as mock_sleep:
            atomic_replace(str(src), str(dst), max_retries=5, base_delay=0.01)

        assert attempts[0] == 3
        assert mock_sleep.call_count == 2
        assert dst.read_text(encoding="utf-8") == '{"ok": true}'

    def test_atomic_replace_raises_after_max_retries_exhausted(self, tmp_path):
        from core.atomic_io import atomic_replace

        src = tmp_path / "src.tmp"
        dst = tmp_path / "dst.json"
        src.write_text("data", encoding="utf-8")

        with patch(
            "core.atomic_io.os.replace",
            side_effect=PermissionError(5, "Access is denied"),
        ), patch("core.atomic_io.time.sleep") as mock_sleep:
            with pytest.raises(PermissionError):
                atomic_replace(str(src), str(dst), max_retries=4, base_delay=0.005)

        assert mock_sleep.call_count == 3
        assert not src.exists(), "Orphaned src temp file should be cleaned up on final failure"

    def test_atomic_replace_does_not_retry_file_not_found(self, tmp_path):
        from core.atomic_io import atomic_replace

        src = tmp_path / "missing.tmp"
        dst = tmp_path / "dst.json"
        dst.write_text("keep", encoding="utf-8")

        with patch("core.atomic_io.time.sleep") as mock_sleep:
            with pytest.raises(FileNotFoundError):
                atomic_replace(str(src), str(dst), max_retries=5, base_delay=0.01)

        assert mock_sleep.call_count == 0
        assert dst.read_text(encoding="utf-8") == "keep"

    def test_atomic_replace_retries_sharing_violation_and_cleans_orphan_preserving_dst(self, tmp_path):
        import errno
        from core.atomic_io import atomic_replace

        src = tmp_path / "src_orphan.tmp"
        dst = tmp_path / "dst.json"
        src.write_text("new", encoding="utf-8")
        dst.write_text("existing", encoding="utf-8")

        sharing_err = OSError(errno.EBUSY, "Sharing violation")
        with patch("core.atomic_io.os.replace", side_effect=sharing_err), patch(
            "core.atomic_io.time.sleep"
        ) as mock_sleep:
            with pytest.raises(OSError):
                atomic_replace(str(src), str(dst), max_retries=3, base_delay=0.005)

        assert mock_sleep.call_count == 2
        assert not src.exists()
        assert dst.read_text(encoding="utf-8") == "existing"

    def test_stores_use_atomic_replace_helper(self):
        import ast

        for rel in (
            "core/dispatch_intent_engine.py",
            "core/durable_confirmation_store.py",
            "core/approval_state_store.py",
            "core/plan_execution_store.py",
        ):
            src = (_ROOT / rel).read_text(encoding="utf-8")
            assert "_atomic_replace(" in src, f"{rel} should call _atomic_replace"
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "os"
                        and node.func.attr == "replace"
                    ):
                        pytest.fail(f"{rel} still calls raw os.replace()")


# ══════════════════════════════════════════════════════════════════════════════
# Item 3: Stage 7.5 Action Derivation & Native Skill Dispatch
# ══════════════════════════════════════════════════════════════════════════════

def _make_minimal_controller(intent_name: str = "knowledge.question", confidence: float = 0.92):
    from core.agent_controller import AgentController

    router = MagicMock()
    router.classify.return_value = MagicMock(
        intent=intent_name,
        confidence=confidence,
        method="keyword",
        source="cli",
        entities={},
        classification_time_ms=1.0,
    )
    decision = MagicMock()
    decision.decide.return_value = MagicMock(
        engine="skill",
        provider=None,
        planner_required=False,
        confidence=0.95,
        decision_time_ms=0.5,
    )
    pm = MagicMock()
    pm.select_provider.return_value = None

    memory = MagicMock()
    memory.resolve_alias.side_effect = lambda t: (t, None)

    context_engine = MagicMock()
    context_engine.resolve_references.side_effect = lambda t: t
    execution_monitor = MagicMock()

    planner = MagicMock()
    planner.plan.return_value = MagicMock(
        steps=[],
        estimated_steps=0,
        estimated_duration=0.0,
        confidence=0.9,
        requires_confirmation=False,
        metadata={"mode": "direct"},
        summary="no steps",
    )

    ctrl = AgentController(
        intent_router=router,
        decision_router=decision,
        autonomous_planner=planner,
        execution_monitor=execution_monitor,
        provider_manager=pm,
        memory=memory,
        context_engine=context_engine,
        verbose=False,
    )
    return ctrl, router


class TestItem3Stage75ActionDerivation:
    @pytest.mark.parametrize(
        "intent,expected_action",
        [
            ("filesystem.read", "read"),
            ("filesystem.write", "write"),
            ("filesystem.list", "list_directory"),
            ("browser.navigate", "navigate"),
            ("browser.search", "google_search"),
            ("memory.store", "store"),
            ("memory.recall", "recall"),
            ("system.processes", "get_running_processes"),
        ],
    )
    def test_derive_skill_action_maps_known_intents(self, intent, expected_action):
        from core.skills.base import SkillRequest

        ctrl, _ = _make_minimal_controller()
        req = SkillRequest(text="run test", intent=intent, confidence=0.95)
        derived = ctrl._derive_skill_action(req)
        assert derived == expected_action
        assert req.action == expected_action
        assert isinstance(req.action_args, dict)

    def test_derive_skill_action_logs_warning_on_unknown_intent(self, caplog):
        from core.skills.base import SkillRequest

        ctrl, _ = _make_minimal_controller()
        req = SkillRequest(text="mystery command", intent="totally.unknown.intent", confidence=0.9)
        with caplog.at_level(logging.WARNING, logger="orbit.agent_controller"):
            derived = ctrl._derive_skill_action(req)
        assert derived is None
        assert req.action is None
        assert "Unable to derive native action" in caplog.text

    def test_filesystem_read_intent_sets_action_read_and_avoids_execute_via_runtime(self):
        from core.agent_controller import AgentRequest
        from core.skills.filesystem_skill import FileSystemSkill
        from core.skills.manager import SkillManager

        ctrl, _ = _make_minimal_controller(intent_name="filesystem.read", confidence=0.95)
        sm = SkillManager(runtime=MagicMock())
        mock_svc = MagicMock()
        mock_svc.read_file.return_value = "hello world"
        fs_skill = FileSystemSkill(service=mock_svc)
        sm.registry.register(fs_skill)
        ctrl.attach_skill_manager(sm)

        rt = MagicMock()
        rt.run.side_effect = AssertionError("runtime.run() must not be called")

        with patch.object(
            fs_skill, "_execute_via_runtime", wraps=fs_skill._execute_via_runtime
        ) as fallback_spy, patch.object(
            fs_skill, "_execute_native", wraps=fs_skill._execute_native
        ) as native_spy:
            resp = ctrl.handle(
                AgentRequest(text="read notes.txt", metadata={"path": "notes.txt"}),
                runtime=rt,
            )

        assert resp.success is True
        assert resp.skill_used is True
        assert native_spy.call_count == 1
        assert native_spy.call_args.kwargs.get("action") == "read"
        assert fallback_spy.call_count == 0
        mock_svc.read_file.assert_called_once_with("notes.txt")

    def test_native_skills_do_not_call_execute_via_runtime_on_structured_intents(self):
        from core.agent_controller import AgentRequest
        from core.skills.browser_skill import BrowserSkill
        from core.skills.filesystem_skill import FileSystemSkill
        from core.skills.memory_skill import MemorySkill
        from core.skills.system_skill import SystemSkill
        from core.skills.manager import SkillManager

        # 1. Browser
        ctrl_b, _ = _make_minimal_controller(intent_name="browser.search", confidence=0.95)
        sm_b = SkillManager(runtime=MagicMock())
        mock_browser = MagicMock()
        mock_browser.google_search.return_value = {"status": "success", "message": "searched"}
        b_skill = BrowserSkill(browser_service=mock_browser)
        sm_b.registry.register(b_skill)
        ctrl_b.attach_skill_manager(sm_b)
        with patch.object(b_skill, "_execute_via_runtime") as fb_b:
            resp_b = ctrl_b.handle(AgentRequest(text="python asyncio"), runtime=MagicMock())
        assert resp_b.success is True
        assert fb_b.call_count == 0

        # 2. Memory
        ctrl_m, _ = _make_minimal_controller(intent_name="memory.recall", confidence=0.95)
        sm_m = SkillManager(runtime=MagicMock())
        mock_mem = MagicMock()
        mock_mem.recall.return_value = "vscode"
        m_skill = MemorySkill(memory_service=mock_mem)
        sm_m.registry.register(m_skill)
        ctrl_m.attach_skill_manager(sm_m)
        with patch.object(m_skill, "_execute_via_runtime") as fb_m:
            resp_m = ctrl_m.handle(
                AgentRequest(text="recall editor", metadata={"key": "editor"}),
                runtime=MagicMock(),
            )
        assert resp_m.success is True
        assert fb_m.call_count == 0

        # 3. System
        ctrl_s, _ = _make_minimal_controller(intent_name="desktop.open", confidence=0.95)
        sm_s = SkillManager(runtime=MagicMock())
        mock_sys_svc = MagicMock()
        mock_sys_svc.open_application.return_value = {"status": "success", "message": "opened"}
        s_skill = SystemSkill(system_service=mock_sys_svc)
        sm_s.registry.register(s_skill)
        ctrl_s.attach_skill_manager(sm_s)
        with patch.object(s_skill, "_execute_via_runtime") as fb_s:
            resp_s = ctrl_s.handle(
                AgentRequest(text="open notepad", metadata={"app_name": "notepad"}),
                runtime=MagicMock(),
            )
        assert resp_s.success is True
        assert fb_s.call_count == 0

        # 4. Filesystem
        ctrl_f, _ = _make_minimal_controller(intent_name="filesystem.list", confidence=0.95)
        sm_f = SkillManager(runtime=MagicMock())
        mock_fs_svc = MagicMock()
        mock_fs_svc.list_directory.return_value = {"status": "success", "items": []}
        f_skill = FileSystemSkill(service=mock_fs_svc)
        sm_f.registry.register(f_skill)
        ctrl_f.attach_skill_manager(sm_f)
        with patch.object(f_skill, "_execute_via_runtime") as fb_f:
            resp_f = ctrl_f.handle(
                AgentRequest(text="list files", metadata={"path": "."}),
                runtime=MagicMock(),
            )
        assert resp_f.success is True
        assert fb_f.call_count == 0


# ══════════════════════════════════════════════════════════════════════════════
# Item 4: Stage 10 No runtime.run() Re-entry, Recursion Guard, & Bypass Fixes
# ══════════════════════════════════════════════════════════════════════════════

class TestItem4Stage10AndBypassHardening:
    def test_recursion_guard_raises_when_pipeline_depth_exceeds_one(self, caplog):
        from core.agent_controller import AgentRequest

        ctrl, _ = _make_minimal_controller()
        req = AgentRequest(text="hello")
        req._pipeline_depth = 1  # entering handle() increments to 2 (> 1)

        with caplog.at_level(logging.ERROR, logger="orbit.agent_controller"):
            with pytest.raises(RuntimeError, match="pipeline_depth"):
                ctrl.handle(req, runtime=None)
        assert "Pipeline recursion guard triggered" in caplog.text

    def test_recursion_guard_blocks_nested_reentrant_handle_call(self):
        from core.agent_controller import AgentRequest

        ctrl, _ = _make_minimal_controller()
        nested_error = []

        class _ReentrantRuntime:
            def execute_direct(self, command, **kwargs):
                try:
                    ctrl.handle(AgentRequest(text="reentrant inner"), runtime=None)
                except RuntimeError as exc:
                    nested_error.append(str(exc))
                    raise
                return {"status": "success"}

        resp = ctrl.handle(AgentRequest(text="outer command"), runtime=_ReentrantRuntime())
        assert len(nested_error) == 1
        assert "pipeline_depth" in nested_error[0]
        assert resp.success is False

    def test_recursion_guard_allows_concurrent_threads(self):
        from core.agent_controller import AgentRequest

        ctrl, _ = _make_minimal_controller()
        results = []
        errors = []

        def worker(idx: int):
            try:
                r = ctrl.handle(AgentRequest(text=f"concurrent {idx}"), runtime=None)
                results.append(r)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        assert not errors
        assert len(results) == 4

    def test_stage10_does_not_call_runtime_run_and_prefers_execute_direct(self):
        from core.agent_controller import AgentRequest

        ctrl, _ = _make_minimal_controller(intent_name="knowledge.question", confidence=0.95)

        class _DirectRuntime:
            def __init__(self):
                self.run_called = 0
                self.direct_called = 0

            def run(self, command):
                self.run_called += 1
                raise AssertionError("Stage 10 must never call runtime.run()")

            def execute_direct(self, command, **kwargs):
                self.direct_called += 1
                return {"status": "success", "steps_passed": 1, "steps_failed": 0, "steps_skipped": 0}

        rt = _DirectRuntime()
        resp = ctrl.handle(AgentRequest(text="explain python"), runtime=rt)
        assert rt.run_called == 0
        assert rt.direct_called == 1
        assert resp.success is True

    def test_main_listen_and_demo_no_longer_call_runtime_run(self):
        main_src = (_ROOT / "main.py").read_text(encoding="utf-8")
        assert "_dispatch_via_agent_controller(" in main_src
        # Locate the interactive 'listen' and 'demo' handlers and confirm they do not call runtime.run(
        listen_idx = main_src.index('if lower == "listen":')
        listen_block = main_src[listen_idx:listen_idx + 600]
        assert "runtime.run(" not in listen_block
        assert "_dispatch_via_agent_controller(" in listen_block

        demo_idx = main_src.index('if lower == "demo":')
        demo_block = main_src[demo_idx:demo_idx + 600]
        assert "runtime.run(" not in demo_block
        assert "_dispatch_via_agent_controller(" in demo_block

    def test_dispatch_via_agent_controller_helper_routes_through_handle(self):
        import main as _main

        mock_rt = MagicMock()
        mock_rt.agent_controller.handle.return_value = SimpleNamespace(
            success=True,
            response="ok",
            execution_summary={"steps_passed": 1, "steps_failed": 0, "steps_skipped": 0, "elapsed_s": 0.1},
            _full_engine_result={},
        )
        res = _main._dispatch_via_agent_controller(mock_rt, "open chrome", source="demo")
        mock_rt.agent_controller.handle.assert_called_once()
        mock_rt.run.assert_not_called()
        assert res["status"] == "success"

    def test_voice_engine_routes_raw_runtime_through_agent_controller(self, tmp_path):
        from core.voice_engine import VoiceEngine

        class _StubRuntime:
            def __init__(self):
                self.agent_controller = MagicMock()
                self.agent_controller.handle.return_value = SimpleNamespace(
                    success=True,
                    response="Voice handled",
                    _full_engine_result=None,
                )
                self.run_called = 0

            def run(self, command):
                self.run_called += 1
                raise AssertionError("VoiceEngine should route via agent_controller, not raw runtime.run()")

        rt = _StubRuntime()
        ve = VoiceEngine(runtime=rt, settings_path=tmp_path / "_test_phase26i_voice.json")
        res = ve._dispatch_command_to_runtime("open settings")
        assert rt.run_called == 0
        rt.agent_controller.handle.assert_called_once()
        assert res["status"] == "success"


# ══════════════════════════════════════════════════════════════════════════════
# Item 5: Execution Governance Closure (M1.1 - M1.6)
# ══════════════════════════════════════════════════════════════════════════════

class TestItem5ExecutionGovernanceClosure:
    def test_destructive_intents_and_uia_risk_levels(self):
        from core.agent_controller import _DESTRUCTIVE_INTENTS
        from core.tool_registry import ORBIT_REGISTRY, RiskLevel

        for intent in (
            "system.shutdown",
            "system.restart",
            "system.sleep",
            "uia.invoke_element",
            "uia.set_value",
        ):
            assert intent in _DESTRUCTIVE_INTENTS

        assert ORBIT_REGISTRY.get_tool("uia::invoke_element").risk in (RiskLevel.DANGEROUS, RiskLevel.CRITICAL)
        assert ORBIT_REGISTRY.get_tool("uia::set_value").risk in (RiskLevel.DANGEROUS, RiskLevel.CRITICAL)
        # Unmapped action must fail closed to DANGEROUS, never SAFE
        assert ORBIT_REGISTRY.get_action_risk("totally_unmapped_action_xyz") == RiskLevel.DANGEROUS

    def test_agent_loop_fails_closed_without_confirmation_fn_and_checks_emergency_stop(self):
        from core.agent_loop import AgentLoop, ExecutionContext
        from core.autonomous_planner import ExecutionPlan, PlanStep
        from core.cancellation import CancellationToken, CancelledError, EmergencyStop, StoppedError

        loop = AgentLoop()
        ctx = ExecutionContext(runtime=MagicMock(), confirmation_fn=None)
        step = PlanStep(id=1, engine="system", action="shutdown", description="shutdown pc")
        assert loop._request_confirmation(step, ctx) is False

        # EmergencyStop triggers StoppedError
        estop = EmergencyStop()
        estop.activate("halt loop")
        loop2 = AgentLoop(emergency_stop=estop)
        plan = ExecutionPlan(
            goal="noop",
            summary="noop",
            estimated_steps=1,
            estimated_duration=1.0,
            confidence=1.0,
            requires_confirmation=False,
            reasoning="test",
            steps=[PlanStep(id=1, engine="system", action="open_folder", description="open folder")],
        )
        with pytest.raises(StoppedError):
            loop2.run_goal("noop", plan, ExecutionContext(runtime=MagicMock(), emergency_stop=estop))

        # CancellationToken triggers CancelledError
        tok = CancellationToken()
        tok.cancel("user cancelled")
        loop3 = AgentLoop()
        with pytest.raises(CancelledError):
            loop3.run_goal(
                "noop",
                plan,
                ExecutionContext(runtime=MagicMock(), cancellation_token=tok),
            )

    def test_task_automation_orbit_skip_confirm_removed_and_guard_enforced(self, monkeypatch):
        from modules.task_automation import TaskAutomationEngine
        from core.cancellation import EmergencyStop, StoppedError

        src = (_ROOT / "modules" / "task_automation.py").read_text(encoding="utf-8")
        assert "ORBIT_SKIP_CONFIRM" not in src

        monkeypatch.setenv("ORBIT_SKIP_CONFIRM", "1")
        engine = TaskAutomationEngine(verbose=False)
        with pytest.raises(PermissionError):
            engine._call_system("shutdown", {})

        # Bare {"confirmed": True} without bound action/intent/store must fail closed
        with pytest.raises(PermissionError):
            engine._classify_and_guard_step(
                "shutdown",
                module="system",
                confirmation_context={"confirmed": True},
            )

        # EmergencyStop stops planned steps
        estop = EmergencyStop()
        estop.activate("unit test")
        engine_es = TaskAutomationEngine(verbose=False, emergency_stop=estop)
        with pytest.raises(StoppedError):
            engine_es._classify_and_guard_step("open_folder", module="system")

    def test_production_skills_never_call_execute_via_runtime(self):
        skill_files = [
            "browser_skill.py",
            "filesystem_skill.py",
            "memory_skill.py",
            "system_skill.py",
            "vision_skill.py",
        ]
        for fname in skill_files:
            src = (_ROOT / "core" / "skills" / fname).read_text(encoding="utf-8")
            assert "_execute_via_runtime" not in src, f"{fname} still references _execute_via_runtime"

    def test_application_skill_and_executor_no_dummy_confirmation(self):
        from core.application_agent.executor import TaskExecutor
        from core.skills.application_skill import ApplicationAgentSkill
        from core.skills.base import SkillContext, SkillRequest

        app_src = (_ROOT / "core" / "skills" / "application_skill.py").read_text(encoding="utf-8")
        assert "def _confirm" not in app_src

        exec_obj = TaskExecutor(dispatcher=MagicMock())
        assert exec_obj._request_confirmation(SimpleNamespace(label="danger_step", parameters={}), on_confirm=None) is False

        skill = ApplicationAgentSkill()
        mock_agent = MagicMock()
        mock_agent.run.return_value = SimpleNamespace(
            clarification_needed=None,
            success=True,
            message="ok",
            to_dict=lambda: {"status": "completed"},
        )
        skill._agent = mock_agent
        req = SkillRequest(
            text="run test",
            intent="application.task",
            confidence=1.0,
            action="run_goal",
            action_args={"goal": "test"},
        )
        skill.execute(req, SkillContext(runtime=None))
        assert mock_agent.run.call_args.kwargs.get("on_confirm") is None
