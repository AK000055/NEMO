"""
tests/test_phase26b_native_skills.py
======================================
NEMO Phase 26B — Native Skill Execution and Action Contracts.

Test categories:
  A. Native execution (for each migrated skill)
  B. No runtime re-entry (CRITICAL)
  C. Security preservation (authorization, confirmation, audit)
  D. Backward compatibility (selection, legacy fallback, AgentController)
  E. Cancellation propagation (Phase 26A CancellationToken)
"""
from __future__ import annotations

import time
from typing import Any, Dict
from unittest.mock import MagicMock, patch
import pytest

from core.skills.base import (
    SkillCapability,
    SkillContext,
    SkillPriorityGroup,
    SkillRequest,
    SkillResponse,
)
from core.skills.filesystem_skill import FileSystemSkill
from core.skills.browser_skill import BrowserSkill
from core.skills.system_skill import SystemSkill
from core.skills.memory_skill import MemorySkill
from core.skills.application_skill import ApplicationAgentSkill
from core.skills.vision_skill import VisionSkill
from core.skills.manager import SkillManager
from core.skills.registry import SkillRegistry
from core.cancellation import CancellationToken, CancelledError
from core.agent_controller import (
    AgentController,
    AgentRequest,
    AgentResponse,
    AgentState,
)


# ══════════════════════════════════════════════════════════════════════════════
# Helper fixtures / spies
# ══════════════════════════════════════════════════════════════════════════════

def _poisoned_runtime():
    """Returns a runtime mock that raises AssertionError if run() is ever called."""
    rt = MagicMock()
    rt.run.side_effect = AssertionError("CRITICAL DEFECT: context.runtime.run() was called on a native skill path!")
    return rt


def _mock_controller(**kwargs) -> AgentController:
    """Build a minimal AgentController for dispatch / security testing."""
    intent_router = MagicMock()
    decision_router = MagicMock()
    provider_manager = MagicMock()
    autonomous_planner = MagicMock()
    execution_monitor = MagicMock()
    memory = MagicMock()
    context_engine = MagicMock()

    intent_router.classify.return_value = MagicMock(
        intent="filesystem",
        confidence=0.95,
        method="rule",
        source="regex",
        entities=[],
        reason="matched filesystem",
    )
    decision_router.decide.return_value = MagicMock(
        engine="filesystem",
        provider="none",
        planner_required=False,
        confidence=0.90,
    )
    provider_manager.select_provider.return_value = ("gemini", "best")
    provider_manager.record_request.return_value = None
    autonomous_planner.plan.return_value = MagicMock(
        estimated_steps=1,
        confidence=0.85,
        requires_confirmation=False,
    )
    memory.resolve_alias.return_value = ("test", None)
    memory.get_preferences.return_value = {}
    context_engine._context = None

    ctrl = AgentController(
        intent_router=intent_router,
        decision_router=decision_router,
        provider_manager=provider_manager,
        autonomous_planner=autonomous_planner,
        execution_monitor=execution_monitor,
        memory=memory,
        context_engine=context_engine,
        verbose=False,
        **kwargs,
    )
    return ctrl


# ══════════════════════════════════════════════════════════════════════════════
# Category A: Native Execution
# ══════════════════════════════════════════════════════════════════════════════

class TestCategoryANativeExecution:
    """Verify each migrated skill executes directly against its underlying service."""

    def test_filesystem_calls_service_create_folder(self):
        mock_svc = MagicMock()
        mock_svc.create_folder.return_value = {
            "status": "success",
            "path": "C:/tmp/test_dir",
            "message": "Folder created: C:/tmp/test_dir",
        }
        skill = FileSystemSkill(service=mock_svc)
        req = SkillRequest(
            text="create folder",
            intent="filesystem",
            confidence=0.95,
            action="create_folder",
            action_args={"folder_path": "C:/tmp/test_dir"},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        mock_svc.create_folder.assert_called_once_with("C:/tmp/test_dir")
        assert resp.success is True
        assert resp.skill_name == "filesystem"
        assert resp.data["path"] == "C:/tmp/test_dir"

    def test_filesystem_calls_service_read_file(self):
        mock_svc = MagicMock()
        mock_svc.read_file.return_value = "hello world file content"
        skill = FileSystemSkill(service=mock_svc)
        req = SkillRequest(
            text="",
            intent="filesystem",
            confidence=0.95,
            action="read_file",
            action_args={"path": "notes.txt"},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        mock_svc.read_file.assert_called_once_with("notes.txt")
        assert resp.success is True
        assert resp.data["content"] == "hello world file content"

    def test_filesystem_calls_service_delete_file(self):
        mock_svc = MagicMock()
        mock_svc.delete_file.return_value = {"status": "success", "message": "Deleted 'notes.txt'"}
        skill = FileSystemSkill(service=mock_svc)
        req = SkillRequest(
            text="",
            intent="filesystem",
            confidence=0.95,
            action="delete_file",
            action_args={"file_path": "notes.txt"},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        mock_svc.delete_file.assert_called_once_with("notes.txt")
        assert resp.success is True

    def test_filesystem_service_exception_handled(self):
        mock_svc = MagicMock()
        mock_svc.delete_file.side_effect = FileNotFoundError("File not found: notes.txt")
        skill = FileSystemSkill(service=mock_svc)
        req = SkillRequest(
            text="",
            intent="filesystem",
            confidence=0.95,
            action="delete_file",
            action_args={"file_path": "notes.txt"},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        assert resp.success is False
        assert "File not found" in resp.message
        assert resp.data["status"] == "error"

    def test_browser_calls_service_google_search(self):
        mock_browser = MagicMock()
        mock_browser.google_search.return_value = {"status": "success", "message": "Searched Google for 'python'"}
        skill = BrowserSkill(browser_service=mock_browser)
        req = SkillRequest(
            text="search python",
            intent="browser.search",
            confidence=0.95,
            action="google_search",
            action_args={"query": "python"},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        mock_browser.google_search.assert_called_once_with("python")
        assert resp.success is True
        assert resp.skill_name == "browser"

    def test_browser_calls_service_open_website(self):
        mock_browser = MagicMock()
        mock_browser.open_website.return_value = {"status": "success", "message": "Navigated to https://example.com"}
        skill = BrowserSkill(browser_service=mock_browser)
        req = SkillRequest(
            text="open example.com",
            intent="browser.open",
            confidence=0.95,
            action="open_website",
            action_args={"url": "https://example.com"},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        mock_browser.open_website.assert_called_once_with("https://example.com")
        assert resp.success is True

    def test_browser_service_exception_handled(self):
        mock_browser = MagicMock()
        mock_browser.open_website.side_effect = RuntimeError("Playwright connection refused")
        skill = BrowserSkill(browser_service=mock_browser)
        req = SkillRequest(
            text="",
            intent="browser.open",
            confidence=0.95,
            action="open_website",
            action_args={"url": "https://example.com"},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        assert resp.success is False
        assert "Playwright connection refused" in resp.message
        assert resp.data["status"] == "error"

    def test_system_calls_service_open_application(self):
        mock_sys = MagicMock()
        mock_sys.open_application.return_value = {"status": "success", "message": "Launched notepad"}
        skill = SystemSkill(system_service=mock_sys)
        req = SkillRequest(
            text="open notepad",
            intent="desktop.open",
            confidence=0.95,
            action="open_application",
            action_args={"app_name": "notepad"},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        mock_sys.open_application.assert_called_once_with("notepad")
        assert resp.success is True
        assert resp.skill_name == "system"

    def test_system_calls_service_shutdown(self):
        mock_sys = MagicMock()
        mock_sys.shutdown.return_value = {"status": "success", "message": "Shutdown scheduled"}
        skill = SystemSkill(system_service=mock_sys)
        req = SkillRequest(
            text="shutdown",
            intent="system.control",
            confidence=0.95,
            action="shutdown",
            action_args={"delay_s": 30},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        mock_sys.shutdown.assert_called_once_with(delay_s=30)
        assert resp.success is True

    def test_system_service_exception_handled(self):
        mock_sys = MagicMock()
        mock_sys.open_application.side_effect = OSError("Process spawn failed")
        skill = SystemSkill(system_service=mock_sys)
        req = SkillRequest(
            text="open calc",
            intent="desktop.open",
            confidence=0.95,
            action="open_application",
            action_args={"app_name": "calc"},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        assert resp.success is False
        assert "Process spawn failed" in resp.message

    def test_memory_calls_service_remember(self):
        mock_mem = MagicMock()
        mock_mem.remember.return_value = (True, "Stored favorite_browser=chrome")
        skill = MemorySkill(memory_service=mock_mem)
        req = SkillRequest(
            text="remember favorite browser is chrome",
            intent="memory.remember",
            confidence=0.95,
            action="remember",
            action_args={"key": "favorite_browser", "value": "chrome", "category": "preferences"},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        mock_mem.remember.assert_called_once_with(
            key="favorite_browser",
            value="chrome",
            category="preferences",
            semantic_type=None,
        )
        assert resp.success is True
        assert resp.skill_name == "memory"

    def test_memory_calls_service_recall(self):
        mock_mem = MagicMock()
        mock_mem.recall.return_value = "chrome"
        skill = MemorySkill(memory_service=mock_mem)
        req = SkillRequest(
            text="what is my favorite browser",
            intent="memory.recall",
            confidence=0.95,
            action="recall",
            action_args={"key": "favorite_browser"},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        mock_mem.recall.assert_called_once_with("favorite_browser")
        assert resp.success is True
        assert resp.data["value"] == "chrome"

    def test_memory_service_exception_handled(self):
        mock_mem = MagicMock()
        mock_mem.recall.side_effect = ValueError("Corrupt memory database")
        skill = MemorySkill(memory_service=mock_mem)
        req = SkillRequest(
            text="",
            intent="memory.recall",
            confidence=0.95,
            action="recall",
            action_args={"key": "test_key"},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        assert resp.success is False
        assert "Corrupt memory database" in resp.message


# ══════════════════════════════════════════════════════════════════════════════
# Category B: No Runtime Re-entry (CRITICAL)
# ══════════════════════════════════════════════════════════════════════════════

class TestCategoryBNoRuntimeReentry:
    """Verify context.runtime.run() is NEVER called on migrated paths."""

    def test_filesystem_does_not_call_runtime_run(self):
        mock_svc = MagicMock()
        mock_svc.create_folder.return_value = {"status": "success", "message": "Folder created."}
        skill = FileSystemSkill(service=mock_svc)

        rt_spy = MagicMock()
        rt_spy.run.side_effect = AssertionError("runtime.run was called unexpectedly!")
        ctx = SkillContext(runtime=rt_spy)

        req = SkillRequest(
            text="create folder test",
            intent="filesystem",
            confidence=0.9,
            action="create_folder",
            action_args={"folder_path": "C:/tmp/test"},
        )
        resp = skill.execute(req, ctx)

        assert resp.success is True
        assert rt_spy.run.call_count == 0
        mock_svc.create_folder.assert_called_once_with("C:/tmp/test")

    def test_browser_does_not_call_runtime_run(self):
        mock_browser = MagicMock()
        mock_browser.google_search.return_value = {"status": "success", "message": "Search done."}
        skill = BrowserSkill(browser_service=mock_browser)

        rt_spy = MagicMock()
        rt_spy.run.side_effect = AssertionError("runtime.run was called unexpectedly!")
        ctx = SkillContext(runtime=rt_spy)

        req = SkillRequest(
            text="search python",
            intent="browser.search",
            confidence=0.9,
            action="google_search",
            action_args={"query": "python"},
        )
        resp = skill.execute(req, ctx)

        assert resp.success is True
        assert rt_spy.run.call_count == 0
        mock_browser.google_search.assert_called_once_with("python")

    def test_system_does_not_call_runtime_run(self):
        mock_sys = MagicMock()
        mock_sys.open_application.return_value = {"status": "success", "message": "Launched."}
        skill = SystemSkill(system_service=mock_sys)

        rt_spy = MagicMock()
        rt_spy.run.side_effect = AssertionError("runtime.run was called unexpectedly!")
        ctx = SkillContext(runtime=rt_spy)

        req = SkillRequest(
            text="open notepad",
            intent="desktop.open",
            confidence=0.9,
            action="open_application",
            action_args={"app_name": "notepad"},
        )
        resp = skill.execute(req, ctx)

        assert resp.success is True
        assert rt_spy.run.call_count == 0
        mock_sys.open_application.assert_called_once_with("notepad")

    def test_memory_does_not_call_runtime_run(self):
        mock_mem = MagicMock()
        mock_mem.recall.return_value = "saved_val"
        skill = MemorySkill(memory_service=mock_mem)

        rt_spy = MagicMock()
        rt_spy.run.side_effect = AssertionError("runtime.run was called unexpectedly!")
        ctx = SkillContext(runtime=rt_spy)

        req = SkillRequest(
            text="recall key",
            intent="memory.recall",
            confidence=0.9,
            action="recall",
            action_args={"key": "my_key"},
        )
        resp = skill.execute(req, ctx)

        assert resp.success is True
        assert rt_spy.run.call_count == 0
        mock_mem.recall.assert_called_once_with("my_key")


# ══════════════════════════════════════════════════════════════════════════════
# Category C: Security Preservation
# ══════════════════════════════════════════════════════════════════════════════

class TestCategoryCSecurityPreservation:
    """Verify authorization, confirmation gates, and audit preservation."""

    def test_unauthorized_action_does_not_invoke_handler(self):
        """Dev request with invalid or missing dev token must be rejected BEFORE skill execution."""
        ctrl = _mock_controller()
        manager = SkillManager(runtime=MagicMock())
        mock_fs = MagicMock(spec=FileSystemSkill)
        mock_fs.name = "filesystem"
        mock_fs.priority = 65
        mock_fs.priority_group = SkillPriorityGroup.BUILTIN
        mock_fs.can_handle.return_value = True
        mock_fs.requires_dev_authorization = True  # requires dev auth!
        manager.registry.register(mock_fs)
        ctrl.attach_skill_manager(manager)

        # Dev store not configured -> fail-closed denial
        req = AgentRequest(
            text="read file",
            metadata={"dev_task_token": ""},
        )
        resp = ctrl.handle(req, runtime=MagicMock())

        assert resp.success is False
        assert "Development authorization" in resp.response
        # Handler must NEVER have been called
        assert mock_fs.execute.call_count == 0

    def test_destructive_action_requires_confirmation(self):
        """Destructive action must hit Stage 6 confirmation gate and NOT reach skill."""
        ctrl = _mock_controller()
        # IntentRouter returns destructive intent
        ctrl._router.classify.return_value = MagicMock(
            intent="system.control",
            confidence=0.98,
            method="rule",
            source="regex",
            entities=[],
            reason="matched system.control",
        )
        ctrl._decision.decide.return_value = MagicMock(
            engine="system",
            provider="none",
            planner_required=False,
            confidence=0.95,
        )

        manager = SkillManager(runtime=MagicMock())
        mock_sys = MagicMock(spec=SystemSkill)
        mock_sys.name = "system"
        mock_sys.priority = 65
        mock_sys.priority_group = SkillPriorityGroup.SYSTEM
        mock_sys.can_handle.return_value = True
        manager.registry.register(mock_sys)
        ctrl.attach_skill_manager(manager)

        req = AgentRequest(
            text="shutdown the computer now",
            metadata={},  # no confirmation provided
        )
        resp = ctrl.handle(req, runtime=MagicMock())

        assert resp.state == AgentState.WAITING_CONFIRMATION
        assert resp.needs_confirmation is True
        # Skill must NOT have been called
        assert mock_sys.execute.call_count == 0

    def test_invalid_confirmation_cannot_authorize(self):
        """Mismatched confirmed_intent cannot bypass confirmation gate."""
        ctrl = _mock_controller()
        ctrl._router.classify.return_value = MagicMock(
            intent="system.control",
            confidence=0.98,
            method="rule",
            source="regex",
            entities=[],
            reason="matched system.control",
        )
        ctrl._decision.decide.return_value = MagicMock(
            engine="system",
            provider="none",
            planner_required=False,
            confidence=0.95,
        )

        manager = SkillManager(runtime=MagicMock())
        mock_sys = MagicMock(spec=SystemSkill)
        mock_sys.name = "system"
        mock_sys.priority = 65
        mock_sys.priority_group = SkillPriorityGroup.SYSTEM
        mock_sys.can_handle.return_value = True
        manager.registry.register(mock_sys)
        ctrl.attach_skill_manager(manager)

        # confirmed=True but confirmed_intent does NOT match classified intent
        req = AgentRequest(
            text="shutdown the computer now",
            metadata={"confirmed": True, "confirmed_intent": "browser.search"},
        )
        resp = ctrl.handle(req, runtime=MagicMock())

        # Must be rejected / re-gated
        assert resp.state == AgentState.WAITING_CONFIRMATION
        assert resp.needs_confirmation is True
        assert mock_sys.execute.call_count == 0

    def test_audit_record_preserved_after_native_execution(self):
        """Executing a skill records usage metrics in controller metrics and registry."""
        ctrl = _mock_controller()
        manager = SkillManager(runtime=MagicMock())
        fs_skill = FileSystemSkill(service=MagicMock())
        fs_skill.service.create_folder.return_value = {"status": "success", "message": "created"}
        manager.registry.register(fs_skill)
        ctrl.attach_skill_manager(manager)

        req = AgentRequest(
            text="create folder notes",
            metadata={"action": "create_folder", "action_args": {"folder_path": "notes"}},
        )
        resp = ctrl.handle(req, runtime=MagicMock())

        assert resp.success is True
        # Verify metrics updated
        stats = manager.registry.get_stats("filesystem")
        assert stats["uses"] == 1
        assert stats["failures"] == 0


# ══════════════════════════════════════════════════════════════════════════════
# Category D: Compatibility
# ══════════════════════════════════════════════════════════════════════════════

class TestCategoryDCompatibility:
    """Verify routing, unmigrated skills, and AgentController Stage 7.5 integration."""

    def test_skill_selection_unchanged(self):
        reg = SkillRegistry()
        fs = FileSystemSkill()
        br = BrowserSkill()
        sys_sk = SystemSkill()
        mem = MemorySkill()

        reg.register(fs)
        reg.register(br)
        reg.register(sys_sk)
        reg.register(mem)

        # FileSystem
        r_fs = SkillRequest(text="make dir", intent="filesystem", confidence=0.9)
        sel_fs = reg.select(r_fs)
        assert sel_fs is not None
        assert sel_fs[0].name == "filesystem"

        # Browser
        r_br = SkillRequest(text="search", intent="browser.search", confidence=0.9)
        sel_br = reg.select(r_br)
        assert sel_br is not None
        assert sel_br[0].name == "browser"

        # System
        r_sys = SkillRequest(text="open app", intent="desktop.open", confidence=0.9)
        sel_sys = reg.select(r_sys)
        assert sel_sys is not None
        assert sel_sys[0].name == "system"

        # Memory
        r_mem = SkillRequest(text="recall email", intent="memory.query", confidence=0.9)
        sel_mem = reg.select(r_mem)
        assert sel_mem is not None
        assert sel_mem[0].name == "memory"

    def test_unmigrated_skill_continues_to_work(self):
        """VisionSkill fails closed with NOT_IMPLEMENTED instead of entering runtime.run()."""
        vis = VisionSkill()
        rt = MagicMock()
        rt.run.return_value = {"status": "success", "message": "Screen described."}
        ctx = SkillContext(runtime=rt)
        req = SkillRequest(text="describe screen", intent="vision.describe", confidence=0.9)

        resp = vis.execute(req, ctx)
        assert resp.success is False
        assert resp.skill_name == "vision"
        assert resp.data.get("error_code") == "NOT_IMPLEMENTED"
        rt.run.assert_not_called()

    def test_unmigrated_request_without_action_args_uses_fallback(self):
        """Callers without structured action/action_args fail closed instead of calling runtime.run."""
        fs = FileSystemSkill()
        rt = MagicMock()
        rt.run.return_value = {"status": "success", "message": "Legacy folder created."}
        ctx = SkillContext(runtime=rt)
        # No action, no action_args
        req = SkillRequest(text="create a folder called test", intent="filesystem", confidence=0.9)

        resp = fs.execute(req, ctx)
        assert resp.success is False
        assert resp.data.get("error_code") == "UNSUPPORTED_ACTION"
        rt.run.assert_not_called()

    def test_agent_controller_dispatch_compatible(self):
        """AgentController Stage 7.5 executes native skill and marks skill_used=True."""
        ctrl = _mock_controller()
        manager = SkillManager(runtime=MagicMock())
        mock_svc = MagicMock()
        mock_svc.create_folder.return_value = {"status": "success", "message": "Native folder created"}
        skill = FileSystemSkill(service=mock_svc)
        manager.registry.register(skill)
        ctrl.attach_skill_manager(manager)

        req = AgentRequest(
            text="create directory demo",
            metadata={"action": "create_folder", "action_args": {"folder_path": "demo"}},
        )
        rt = MagicMock()
        rt.run.side_effect = AssertionError("runtime.run should not be called!")
        resp = ctrl.handle(req, runtime=rt)

        assert resp.success is True
        assert resp.skill_used is True
        assert resp.skill_name == "filesystem"
        mock_svc.create_folder.assert_called_once_with("demo")


# ══════════════════════════════════════════════════════════════════════════════
# Category E: Cancellation Propagation
# ══════════════════════════════════════════════════════════════════════════════

class TestCategoryECancellationPropagation:
    """Verify cooperative cancellation reaches native skill handlers."""

    def test_cancellation_token_reaches_native_handler_filesystem(self):
        mock_svc = MagicMock()
        skill = FileSystemSkill(service=mock_svc)
        token = CancellationToken()
        token.cancel("User cancelled task")

        req = SkillRequest(
            text="create folder",
            intent="filesystem",
            confidence=0.9,
            action="create_folder",
            action_args={"folder_path": "C:/tmp/test"},
            cancellation_token=token,
        )
        ctx = SkillContext(runtime=_poisoned_runtime(), cancellation_token=token)
        resp = skill.execute(req, ctx)

        assert resp.success is False
        assert resp.data["status"] == "cancelled"
        assert "cancelled" in resp.message.lower()
        # Underlying service must NOT be called
        mock_svc.create_folder.assert_not_called()

    def test_cancellation_token_reaches_native_handler_browser(self):
        mock_browser = MagicMock()
        skill = BrowserSkill(browser_service=mock_browser)
        token = CancellationToken()
        token.cancel("Abort browser")

        req = SkillRequest(
            text="search",
            intent="browser.search",
            confidence=0.9,
            action="google_search",
            action_args={"query": "python"},
            cancellation_token=token,
        )
        ctx = SkillContext(runtime=_poisoned_runtime(), cancellation_token=token)
        resp = skill.execute(req, ctx)

        assert resp.success is False
        assert resp.data["status"] == "cancelled"
        mock_browser.google_search.assert_not_called()

    def test_cancellation_token_reaches_native_handler_system(self):
        mock_sys = MagicMock()
        skill = SystemSkill(system_service=mock_sys)
        token = CancellationToken()
        token.cancel("Abort system")

        req = SkillRequest(
            text="open app",
            intent="desktop.open",
            confidence=0.9,
            action="open_application",
            action_args={"app_name": "notepad"},
            cancellation_token=token,
        )
        ctx = SkillContext(runtime=_poisoned_runtime(), cancellation_token=token)
        resp = skill.execute(req, ctx)

        assert resp.success is False
        assert resp.data["status"] == "cancelled"
        mock_sys.open_application.assert_not_called()

    def test_cancellation_token_reaches_native_handler_memory(self):
        mock_mem = MagicMock()
        skill = MemorySkill(memory_service=mock_mem)
        token = CancellationToken()
        token.cancel("Abort memory")

        req = SkillRequest(
            text="remember",
            intent="memory.remember",
            confidence=0.9,
            action="remember",
            action_args={"key": "k", "value": "v"},
            cancellation_token=token,
        )
        ctx = SkillContext(runtime=_poisoned_runtime(), cancellation_token=token)
        resp = skill.execute(req, ctx)

        assert resp.success is False
        assert resp.data["status"] == "cancelled"
        mock_mem.remember.assert_not_called()

    def test_cancellation_exception_in_service_handled_gracefully(self):
        """If service raises CancelledError, skill catches it and reports cancelled."""
        mock_svc = MagicMock()
        mock_svc.create_folder.side_effect = CancelledError("Operation cancelled during write")
        skill = FileSystemSkill(service=mock_svc)

        req = SkillRequest(
            text="create folder",
            intent="filesystem",
            confidence=0.9,
            action="create_folder",
            action_args={"folder_path": "C:/tmp/test"},
        )
        ctx = SkillContext(runtime=_poisoned_runtime())
        resp = skill.execute(req, ctx)

        assert resp.success is False
        assert resp.data["status"] == "cancelled"
        assert "Operation cancelled" in resp.message
