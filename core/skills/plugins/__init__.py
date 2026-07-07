"""
core/skills/plugins/__init__.py
================================
Plugin drop-zone for third-party ORBIT skills.

Drop a new skill here to add a capability without touching core code:

    # core/skills/plugins/git_skill.py
    from core.skills import Skill, SkillRequest, SkillResponse, SkillContext
    from core.skills import SkillCapability, SkillPriorityGroup

    class GitSkill(Skill):
        name              = "git"
        description       = "Git version control operations"
        version           = "1.0.0"
        priority          = 60
        priority_group    = SkillPriorityGroup.PLUGIN
        supported_intents = ["coding", "filesystem"]
        capabilities      = frozenset({SkillCapability.FILESYSTEM, SkillCapability.CODING})

        def can_handle(self, request):
            return "git " in request.text.lower() or "git" in request.entities

        def execute(self, request, context):
            ...

Then register via:
    manager.register_plugin(GitSkill())

ORBIT does NOT auto-discover plugins in this directory in v1.
"""
