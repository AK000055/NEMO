"""
core/skills/browser_skill.py
============================
BrowserSkill — handles browser.* intents.
Wraps modules.browser_automation. Delegates execution to runtime.run().
"""
from __future__ import annotations
import time
from typing import Any, Dict, FrozenSet
from core.skills.base import (
    Skill, SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)

class BrowserSkill(Skill):
    """Handles all browser-related user requests."""
    name               = "browser"
    description        = "Open browser, search the web, open URLs, search YouTube"
    version            = "1.0.0"
    priority           = 70
    priority_group     = SkillPriorityGroup.BUILTIN
    supported_intents  = ["browser.search", "browser.open", "browser.*"]
    capabilities: FrozenSet[SkillCapability] = frozenset({SkillCapability.BROWSER, SkillCapability.NETWORK})

    def can_handle(self, request: SkillRequest) -> bool:
        return self._intent_matches(request)

    def execute(self, request: SkillRequest, context: SkillContext) -> SkillResponse:
        return self._execute_via_runtime(request, context, time.perf_counter())

    def health_check(self) -> bool:
        try:
            import modules.browser_automation  # noqa: F401
            return True
        except ImportError:
            return False

    def metadata(self) -> Dict[str, Any]:
        m = super().metadata()
        m["module"] = "modules.browser_automation"
        m["actions"] = [
            "google_search", "youtube_search", "open_website",
            "open_chatgpt", "open_gmail", "new_tab", "close_tab", "close_browser",
        ]
        return m
