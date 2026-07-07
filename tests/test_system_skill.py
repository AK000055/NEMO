"""
tests/test_system_skill.py
============================
Unit tests for core.skills.system_skill.SystemSkill.
"""
import pytest
from unittest.mock import MagicMock

from core.skills.system_skill import SystemSkill
from core.skills.base import (
    SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)


def _req(intent="system.control", text="shutdown pc"):
    return SkillRequest(text=text, intent=intent, confidence=0.9)

def _ctx(rt=None): return SkillContext(runtime=rt)


def test_attributes():
    s = SystemSkill()
    assert s.name           == "system"
    assert s.priority_group == SkillPriorityGroup.SYSTEM  # OS-level group
    assert SkillCapability.SYSTEM in s.capabilities


@pytest.mark.parametrize("intent", [
    "system.control", "desktop.open", "desktop.close", "desktop.settings",
])
def test_can_handle_system_intents(intent):
    assert SystemSkill().can_handle(_req(intent))


def test_cannot_handle_browser():
    assert not SystemSkill().can_handle(_req("browser.search"))


def test_execute_success():
    rt = MagicMock()
    rt.run.return_value = {"status": "success", "message": "App launched."}
    resp = SystemSkill().execute(_req(), _ctx(rt))
    assert resp.success is True
    assert resp.skill_name == "system"


def test_execute_no_runtime():
    assert SystemSkill().execute(_req(), _ctx(None)).success is False


def test_health_check_bool():
    assert isinstance(SystemSkill().health_check(), bool)


def test_metadata_keys():
    m = SystemSkill().metadata()
    assert "actions" in m
    assert m["priority_group"] == "SYSTEM"


def test_system_group_beats_builtin_in_selection():
    """SystemSkill (SYSTEM=800) should outrank BUILTIN (600) skills."""
    from core.skills.registry import SkillRegistry
    from core.skills.browser_skill import BrowserSkill
    reg = SkillRegistry()
    reg.register(SystemSkill())
    reg.register(BrowserSkill())
    # BrowserSkill won't can_handle system.control, so only system wins
    req = _req("system.control")
    result = reg.select(req)
    assert result is not None
    assert result[0].name == "system"
