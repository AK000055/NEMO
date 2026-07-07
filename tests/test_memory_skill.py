"""
tests/test_memory_skill.py
============================
Unit tests for core.skills.memory_skill.MemorySkill.
"""
import pytest
from unittest.mock import MagicMock

from core.skills.memory_skill import MemorySkill
from core.skills.base import (
    SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)


def _req(intent="memory.query", text="recall my email"):
    return SkillRequest(text=text, intent=intent, confidence=0.88)

def _ctx(rt=None, mem=None):
    return SkillContext(runtime=rt, memory=mem)


def test_attributes():
    s = MemorySkill()
    assert s.name           == "memory"
    assert s.priority_group == SkillPriorityGroup.BUILTIN
    assert SkillCapability.MEMORY in s.capabilities


@pytest.mark.parametrize("intent", [
    "memory.query", "memory.recall", "memory.remember",
])
def test_can_handle_memory_intents(intent):
    assert MemorySkill().can_handle(_req(intent))


def test_cannot_handle_browser():
    assert not MemorySkill().can_handle(_req("browser.search"))


def test_execute_success():
    rt = MagicMock()
    rt.run.return_value = {"status": "success", "message": "Found memory."}
    resp = MemorySkill().execute(_req(), _ctx(rt))
    assert resp.success is True
    assert resp.skill_name == "memory"


def test_execute_no_runtime():
    assert MemorySkill().execute(_req(), _ctx(None)).success is False


def test_health_check_bool():
    assert isinstance(MemorySkill().health_check(), bool)


def test_metadata_keys():
    m = MemorySkill().metadata()
    assert "actions" in m
    assert m["name"] == "memory"


def test_lifecycle_noop():
    s = MemorySkill()
    s.initialize(); s.shutdown(); s.reload()
