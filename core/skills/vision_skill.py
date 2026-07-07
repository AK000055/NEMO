"""
core/skills/vision_skill.py
============================
VisionSkill — handles vision.* intents.
Wraps modules.vision.VisionSystem (lazy instantiation).
"""
from __future__ import annotations
import time
from typing import Any, Dict, FrozenSet
from core.skills.base import (
    Skill, SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)

class VisionSkill(Skill):
    """Handles screen capture, OCR, element finding, and visual interaction."""
    name               = "vision"
    description        = "Describe screen, find UI elements, OCR, click by text"
    version            = "1.0.0"
    priority           = 75   # High — specific domain, few false positives
    priority_group     = SkillPriorityGroup.BUILTIN
    supported_intents  = [
        "vision.describe", "vision.find", "vision.click",
        "vision.ocr", "vision.*",
    ]
    capabilities: FrozenSet[SkillCapability] = frozenset({SkillCapability.VISION})

    def can_handle(self, request: SkillRequest) -> bool:
        return self._intent_matches(request)

    def execute(self, request: SkillRequest, context: SkillContext) -> SkillResponse:
        return self._execute_via_runtime(request, context, time.perf_counter())

    def health_check(self) -> bool:
        try:
            import mss    # noqa: F401
            import PIL    # noqa: F401
            return True
        except ImportError:
            return False

    def metadata(self) -> Dict[str, Any]:
        m = super().metadata()
        m["module"] = "modules.vision"
        m["actions"] = [
            "capture_screen", "extract_text", "list_windows",
            "find_text_on_screen", "click_text", "summarize_screen",
        ]
        return m
