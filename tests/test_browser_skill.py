"""
tests/test_browser_skill.py
============================
Unit tests for core.skills.browser_skill.BrowserSkill.
"""
import pytest
from unittest.mock import MagicMock

from core.skills.browser_skill import BrowserSkill
from core.skills.base import (
    SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)


def _req(intent="browser.search", conf=0.95, text="search python"):
    return SkillRequest(text=text, intent=intent, confidence=conf)


def _ctx(runtime=None):
    return SkillContext(runtime=runtime)


# ── Construction ──────────────────────────────────────────────────────────────

def test_browser_skill_attributes():
    s = BrowserSkill()
    assert s.name             == "browser"
    assert s.version          == "1.0.0"
    assert s.priority_group   == SkillPriorityGroup.BUILTIN
    assert s.priority         > 50
    assert SkillCapability.BROWSER in s.capabilities


# ── can_handle ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("intent", [
    "browser.search", "browser.open", "browser.anything_new",
])
def test_can_handle_browser_intents(intent):
    assert BrowserSkill().can_handle(_req(intent=intent))


@pytest.mark.parametrize("intent", [
    "filesystem", "system.control", "memory.query", "vision.describe",
])
def test_cannot_handle_non_browser(intent):
    assert not BrowserSkill().can_handle(_req(intent=intent))


# ── execute ───────────────────────────────────────────────────────────────────

def test_execute_success_via_runtime():
    mock_rt = MagicMock()
    mock_rt.run.return_value = {"status": "success", "message": "Opened browser."}
    resp = BrowserSkill().execute(_req(), _ctx(mock_rt))
    assert isinstance(resp, SkillResponse)
    assert resp.success   is True
    assert resp.skill_name == "browser"
    mock_rt.run.assert_called_once_with("search python")


def test_execute_failure_via_runtime():
    mock_rt = MagicMock()
    mock_rt.run.return_value = {"status": "error", "message": "Browser not found."}
    resp = BrowserSkill().execute(_req(), _ctx(mock_rt))
    assert resp.success is False


def test_execute_no_runtime_returns_failure():
    resp = BrowserSkill().execute(_req(), _ctx(None))
    assert resp.success is False
    assert "No runtime" in resp.message


def test_execute_runtime_exception_handled():
    mock_rt = MagicMock()
    mock_rt.run.side_effect = RuntimeError("Playwright crashed")
    resp = BrowserSkill().execute(_req(), _ctx(mock_rt))
    assert resp.success is False
    assert "Runtime error" in resp.message


# ── to_engine_result ──────────────────────────────────────────────────────────

def test_to_engine_result_shape():
    mock_rt = MagicMock()
    mock_rt.run.return_value = {"status": "success", "message": "Done."}
    resp   = BrowserSkill().execute(_req(), _ctx(mock_rt))
    result = resp.to_engine_result()
    assert result["status"]       == "success"
    assert result["steps_passed"] == 1
    assert result["steps_failed"] == 0
    assert result["skill"]        == "browser"


# ── health_check ──────────────────────────────────────────────────────────────

def test_health_check_returns_bool():
    assert isinstance(BrowserSkill().health_check(), bool)


# ── metadata ──────────────────────────────────────────────────────────────────

def test_metadata_has_required_keys():
    m = BrowserSkill().metadata()
    for key in ("name", "description", "version", "priority",
                "priority_group", "supported_intents", "capabilities"):
        assert key in m, f"Missing key: {key}"
    assert "actions" in m


# ── lifecycle hooks ───────────────────────────────────────────────────────────

def test_initialize_does_not_raise():
    BrowserSkill().initialize()


def test_shutdown_does_not_raise():
    BrowserSkill().shutdown()


def test_reload_does_not_raise():
    BrowserSkill().reload()
