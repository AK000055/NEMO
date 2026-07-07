"""
core/skills/filesystem_skill.py
================================
FileSystemSkill — handles filesystem intents.
Wraps modules.file_manager.
"""
from __future__ import annotations
import time
from typing import Any, Dict, FrozenSet
from core.skills.base import (
    Skill, SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)

class FileSystemSkill(Skill):
    """Handles file and directory operations."""
    name               = "filesystem"
    description        = "Create folders, move/copy/delete files, list directories"
    version            = "1.0.0"
    priority           = 65
    priority_group     = SkillPriorityGroup.BUILTIN
    supported_intents  = ["filesystem"]
    capabilities: FrozenSet[SkillCapability] = frozenset({SkillCapability.FILESYSTEM})

    def can_handle(self, request: SkillRequest) -> bool:
        return self._intent_matches(request)

    def execute(self, request: SkillRequest, context: SkillContext) -> SkillResponse:
        return self._execute_via_runtime(request, context, time.perf_counter())

    def health_check(self) -> bool:
        try:
            import modules.file_manager  # noqa: F401
            return True
        except ImportError:
            return False

    def metadata(self) -> Dict[str, Any]:
        m = super().metadata()
        m["module"] = "modules.file_manager"
        m["actions"] = [
            "create_folder", "delete_file", "move_file",
            "copy_file", "list_directory", "read_file", "write_file",
        ]
        return m
