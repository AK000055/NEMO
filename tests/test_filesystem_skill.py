"""
tests/test_filesystem_skill.py
================================
Unit tests for core.skills.filesystem_skill.FileSystemSkill.
"""
import pytest
from unittest.mock import MagicMock

from core.skills.filesystem_skill import FileSystemSkill
from core.skills.base import (
    SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)


def _req(intent="filesystem", text="create a folder called test"):
    return SkillRequest(text=text, intent=intent, confidence=0.9)

def _ctx(rt=None): return SkillContext(runtime=rt)


def test_attributes():
    s = FileSystemSkill()
    assert s.name           == "filesystem"
    assert s.priority_group == SkillPriorityGroup.BUILTIN
    assert SkillCapability.FILESYSTEM in s.capabilities


def test_can_handle_filesystem():
    assert FileSystemSkill().can_handle(_req("filesystem"))


def test_cannot_handle_browser():
    assert not FileSystemSkill().can_handle(_req("browser.search"))


def test_execute_success():
    rt = MagicMock()
    rt.run.return_value = {"status": "success", "message": "Folder created."}
    resp = FileSystemSkill().execute(_req(), _ctx(rt))
    assert resp.success is True


def test_execute_no_runtime():
    resp = FileSystemSkill().execute(_req(), _ctx(None))
    assert resp.success is False


def test_to_engine_result():
    rt = MagicMock()
    rt.run.return_value = {"status": "success", "message": "ok"}
    r = FileSystemSkill().execute(_req(), _ctx(rt)).to_engine_result()
    assert r["status"] == "success"
    assert r["skill"]  == "filesystem"


def test_health_check_bool():
    assert isinstance(FileSystemSkill().health_check(), bool)


def test_metadata_keys():
    m = FileSystemSkill().metadata()
    assert "actions" in m
    assert m["name"] == "filesystem"


def test_lifecycle_hooks_noop():
    s = FileSystemSkill()
    s.initialize(); s.shutdown(); s.reload()
