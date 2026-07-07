"""
core/skills/system_skill.py
============================
SystemSkill — handles system.control and desktop.* intents.
Wraps modules.system_control.
"""
from __future__ import annotations
import time
from typing import Any, Dict, FrozenSet
from core.skills.base import (
    Skill, SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)

class SystemSkill(Skill):
    """Handles OS power controls and desktop application management."""
    name               = "system"
    description        = "Shutdown, restart, brightness, volume, open/close apps"
    version            = "1.0.0"
    priority           = 65
    priority_group     = SkillPriorityGroup.SYSTEM   # OS-level -> SYSTEM group
    supported_intents  = [
        "system.control", "desktop.open", "desktop.close", "desktop.settings",
    ]
    capabilities: FrozenSet[SkillCapability] = frozenset({SkillCapability.SYSTEM})

    def can_handle(self, request: SkillRequest) -> bool:
        return self._intent_matches(request)

    def execute(self, request: SkillRequest, context: SkillContext) -> SkillResponse:
        return self._execute_via_runtime(request, context, time.perf_counter())

    def health_check(self) -> bool:
        try:
            import modules.system_control  # noqa: F401
            return True
        except ImportError:
            return False

    def metadata(self) -> Dict[str, Any]:
        m = super().metadata()
        m["module"] = "modules.system_control"
        m["actions"] = [
            "open_application", "shutdown", "restart",
            "sleep", "cancel_shutdown", "get_running_processes",
        ]
        return m
