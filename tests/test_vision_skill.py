"""
tests/test_vision_skill.py
============================
Unit tests for core.skills.vision_skill.VisionSkill.
"""
import pytest
from unittest.mock import MagicMock

from core.skills.vision_skill import VisionSkill
from core.skills.base import (
    SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)


def _req(intent="vision.describe", text="describe the screen"):
    return SkillRequest(text=text, intent=intent, confidence=0.92)

def _ctx(rt=None): return SkillContext(runtime=rt)


def test_attributes():
    s = VisionSkill()
    assert s.name           == "vision"
    assert s.priority_group == SkillPriorityGroup.BUILTIN
    assert s.priority       >= 70   # High priority for specific domain
    assert SkillCapability.VISION in s.capabilities


@pytest.mark.parametrize("intent", [
    "vision.describe", "vision.find", "vision.click",
    "vision.ocr", "vision.new_future_intent",
])
def test_can_handle_vision_intents(intent):
    assert VisionSkill().can_handle(_req(intent))


def test_cannot_handle_browser():
    assert not VisionSkill().can_handle(_req("browser.search"))


def test_execute_success():
    rt = MagicMock()
    rt.run.return_value = {"status": "success", "message": "Screen described."}
    resp = VisionSkill().execute(_req(), _ctx(rt))
    assert resp.success   is True
    assert resp.skill_name == "vision"


def test_execute_partial_is_success():
    rt = MagicMock()
    rt.run.return_value = {"status": "partial", "message": "Partial results."}
    resp = VisionSkill().execute(_req(), _ctx(rt))
    assert resp.success is True


def test_execute_no_runtime():
    assert VisionSkill().execute(_req(), _ctx(None)).success is False


def test_health_check_bool():
    assert isinstance(VisionSkill().health_check(), bool)


def test_metadata_keys():
    m = VisionSkill().metadata()
    assert m["name"] == "vision"
    assert "actions" in m
    assert "capabilities" in m


def test_vision_higher_priority_than_filesystem():
    """VisionSkill (priority=75) beats FileSystemSkill (priority=65)."""
    from core.skills.filesystem_skill import FileSystemSkill
    assert VisionSkill().priority > FileSystemSkill().priority


def test_lifecycle_noop():
    s = VisionSkill()
    s.initialize(); s.shutdown(); s.reload()
