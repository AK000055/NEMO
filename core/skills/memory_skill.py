"""
core/skills/memory_skill.py
============================
MemorySkill — handles memory.* intents.
Wraps core.memory_engine.MemoryEngine via context.memory.
"""
from __future__ import annotations
import time
from typing import Any, Dict, FrozenSet
from core.skills.base import (
    Skill, SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)

class MemorySkill(Skill):
    """Handles memory recall and storage requests."""
    name               = "memory"
    description        = "Search, store, and recall from ORBIT long-term memory"
    version            = "1.0.0"
    priority           = 60
    priority_group     = SkillPriorityGroup.BUILTIN
    supported_intents  = ["memory.query", "memory.recall", "memory.remember"]
    capabilities: FrozenSet[SkillCapability] = frozenset({SkillCapability.MEMORY})

    def can_handle(self, request: SkillRequest) -> bool:
        return self._intent_matches(request)

    def execute(self, request: SkillRequest, context: SkillContext) -> SkillResponse:
        return self._execute_via_runtime(request, context, time.perf_counter())

    def health_check(self) -> bool:
        try:
            from core.memory_engine import MemoryEngine  # noqa: F401
            return True
        except ImportError:
            return False

    def metadata(self) -> Dict[str, Any]:
        m = super().metadata()
        m["module"] = "core.memory_engine"
        m["actions"] = [
            "remember", "recall", "search_memory",
            "get_preferences", "resolve_alias",
        ]
        return m
