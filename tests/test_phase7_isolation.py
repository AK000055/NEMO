"""
tests/test_phase7_isolation.py
================================
Section 7: Validate Skill Isolation.

Invariant: No skill imports or calls another skill directly.
"""
import ast
import pathlib
import pytest

SKILLS_DIR = pathlib.Path(r"c:\Users\LENOVO\orbit\core\skills")
SKILL_FILES = [
    "browser_skill.py",
    "filesystem_skill.py",
    "system_skill.py",
    "vision_skill.py",
    "memory_skill.py",
]
# Allowed imports within the skills package
_ALLOWED_IMPORTS = {"core.skills.base", "core.skills"}


def _get_imports(filepath: pathlib.Path):
    """Return all from-import module names in the file."""
    tree = ast.parse(filepath.read_text(encoding="utf-8"))
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imports.append(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imports.append(alias.name)
    return imports


class TestSkillIsolation:

    @pytest.mark.parametrize("skill_file", SKILL_FILES)
    def test_skill_does_not_import_other_skills(self, skill_file):
        """No skill module may import another skill implementation."""
        path = SKILLS_DIR / skill_file
        imports = _get_imports(path)
        for imp in imports:
            # Reject imports of other core.skills.* files (except base)
            if imp.startswith("core.skills.") and imp not in _ALLOWED_IMPORTS:
                # Allow 'core.skills.base' only
                assert imp == "core.skills.base", (
                    f"{skill_file} imports {imp!r} — skills must not import other skills. "
                    "Route cross-domain calls through context.runtime."
                )

    @pytest.mark.parametrize("skill_file", SKILL_FILES)
    def test_skill_does_not_import_skill_registry_or_manager(self, skill_file):
        """Skills must not access SkillRegistry or SkillManager directly."""
        path = SKILLS_DIR / skill_file
        src  = path.read_text(encoding="utf-8")
        for forbidden in ("SkillRegistry", "SkillManager", "skill_registry", "skill_manager"):
            assert forbidden not in src, (
                f"{skill_file} references {forbidden!r} — "
                "skills must not access registry/manager directly."
            )

    @pytest.mark.parametrize("skill_file", SKILL_FILES)
    def test_skill_has_no_shared_mutable_globals(self, skill_file):
        """Skills should not use module-level mutable lists or dicts for state."""
        path = SKILLS_DIR / skill_file
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id.startswith("_SHARED"):
                        pytest.fail(
                            f"{skill_file} has shared mutable global {t.id!r}"
                        )
