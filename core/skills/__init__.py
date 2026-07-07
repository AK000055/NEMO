"""
core/skills/__init__.py
=======================
Public surface of the ORBIT Skill System (Phase 7).

    from core.skills import Skill, SkillRequest, SkillResponse, SkillContext
    from core.skills import SkillCapability, SkillPriorityGroup
    from core.skills import SkillRegistry, SkillManager
"""
from core.skills.base     import (
    Skill, SkillRequest, SkillResponse, SkillContext,
    SkillCapability, SkillPriorityGroup,
)
from core.skills.registry import SkillRegistry
from core.skills.manager  import SkillManager

__all__ = [
    "Skill", "SkillRequest", "SkillResponse", "SkillContext",
    "SkillCapability", "SkillPriorityGroup",
    "SkillRegistry", "SkillManager",
]
