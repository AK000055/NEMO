"""
core/skills/manager.py
=======================
SkillManager — lifecycle management for the ORBIT Skill System.

Responsibilities
----------------
* Create and own the SkillRegistry singleton.
* Load built-in skills at startup (lazy import).
* Call lifecycle hooks: initialize() on load, reload()+shutdown() on reload.
* Support hot-reload without restarting ORBIT.
* Run and report health checks on demand.
* Expose register_plugin() for third-party extensions.
"""

from __future__ import annotations

import importlib
import logging
import sys
import time
from typing import Any, Dict, List, Optional

from core.skills.registry import SkillRegistry

_log = logging.getLogger("orbit.skill_manager")

# Module path -> class name for every built-in skill
_BUILTIN_SKILLS = [
    ("core.skills.browser_skill",      "BrowserSkill"),
    ("core.skills.filesystem_skill",   "FileSystemSkill"),
    ("core.skills.system_skill",       "SystemSkill"),
    ("core.skills.vision_skill",       "VisionSkill"),
    ("core.skills.memory_skill",       "MemorySkill"),
    ("core.skills.application_skill",  "ApplicationAgentSkill"),  # Phase 18: Universal Desktop Agent
    ("core.skills.uia_skill",          "UIASkill"),               # Phase 27A: Native Windows UIA
]


class SkillManager:
    """
    Lifecycle manager for the ORBIT Skill System.

    Parameters
    ----------
    runtime : Any, optional
        ORBITRuntime instance for skills that need subsystems at init.
    verbose : bool
        Print ``[SKILL MANAGER]`` debug lines to stdout.
    """

    def __init__(
        self,
        runtime: Optional[Any] = None,
        verbose: bool          = False,
    ) -> None:
        self._registry  = SkillRegistry()
        self._runtime   = runtime
        self._verbose   = verbose
        self._loaded_at: Optional[float] = None

    # ── Public interface ──────────────────────────────────────────────────────

    @property
    def registry(self) -> SkillRegistry:
        """The underlying SkillRegistry instance."""
        return self._registry

    def load_builtin_skills(self) -> Dict[str, Any]:
        """
        Load all built-in skills into the registry.

        Calls initialize() on each skill after registration (Refinement 4).
        Idempotent: already-registered skill classes are skipped.
        Returns a summary dict with loaded/failed skill names.
        """
        t0 = time.perf_counter()
        loaded, failed = [], []

        for module_path, class_name in _BUILTIN_SKILLS:
            if self._class_already_registered(class_name):
                continue
            try:
                mod   = importlib.import_module(module_path)
                cls   = getattr(mod, class_name)
                skill = cls()
                self._registry.register(skill)
                # Lifecycle hook: initialize (Refinement 4)
                try:
                    skill.initialize()
                except Exception as exc:
                    _log.warning(
                        "[SKILL MANAGER] initialize() failed for %r: %s", skill.name, exc
                    )
                loaded.append(class_name)
                if self._verbose:
                    print(f"  [SKILL MANAGER] Loaded: {class_name}")
            except Exception as exc:
                failed.append(class_name)
                _log.warning(
                    "[SKILL MANAGER] Failed to load %s.%s: %s",
                    module_path, class_name, exc,
                )
                if self._verbose:
                    print(f"  [SKILL MANAGER] FAILED: {class_name} — {exc}")

        elapsed = time.perf_counter() - t0
        self._loaded_at = time.time()
        _log.info(
            "[SKILL MANAGER] load_builtin_skills: loaded=%d  failed=%d  %.1fms",
            len(loaded), len(failed), elapsed * 1000,
        )
        return {
            "loaded":     loaded,
            "failed":     failed,
            "elapsed_ms": round(elapsed * 1000, 1),
        }

    def reload(self) -> Dict[str, Any]:
        """
        Transactional hot-reload of all built-in skills (D2 fix).

        Algorithm:
          1. Build a *candidate* SkillRegistry with freshly imported modules.
          2. Call initialize() on each candidate skill.
          3. Run health checks on every candidate skill.
          4. **Swap** the active registry only when ALL candidates loaded.
             If any candidate fails, the active registry is preserved unchanged.
          5. After a successful swap, call reload()+shutdown() on the *old*
             skills and release them.

        Plugin skills (registered after the initial load) must be
        re-registered manually after a successful reload() call.

        Returns a summary dict::

            {
                "unloaded":    [...],   # old skill names (only on success)
                "loaded":      [...],   # new skill names
                "failed":      [...],   # names that failed (on failure: all fail)
                "swapped":     bool,    # True = registry was replaced
                "elapsed_ms":  float,
            }
        """
        t0 = time.perf_counter()

        # --- Step 1: build candidate registry (do not touch active registry) --
        candidate_reg  = SkillRegistry()
        candidate_sks  = []   # (class_name, skill_instance)
        candidate_fail = []

        # Reload Python modules from disk first
        for module_path, _ in _BUILTIN_SKILLS:
            if module_path in sys.modules:
                try:
                    importlib.reload(sys.modules[module_path])
                except Exception as exc:
                    _log.warning(
                        "[SKILL MANAGER] transactional_reload: module reload failed %s: %s",
                        module_path, exc,
                    )

        for module_path, class_name in _BUILTIN_SKILLS:
            try:
                mod   = importlib.import_module(module_path)
                cls   = getattr(mod, class_name)
                skill = cls()
                candidate_reg.register(skill)
                candidate_sks.append((class_name, skill))
            except Exception as exc:
                candidate_fail.append(class_name)
                _log.warning(
                    "[SKILL MANAGER] transactional_reload: candidate load failed %s.%s: %s",
                    module_path, class_name, exc,
                )

        if candidate_fail:
            # Step 4 abort: preserve active registry unchanged
            elapsed = time.perf_counter() - t0
            _log.error(
                "[SKILL MANAGER] transactional_reload ABORTED — %d skill(s) failed, "
                "active registry preserved: %s",
                len(candidate_fail), candidate_fail,
            )
            return {
                "unloaded":   [],
                "loaded":     [],
                "failed":     candidate_fail,
                "swapped":    False,
                "elapsed_ms": round(elapsed * 1000, 1),
            }

        # --- Step 2: initialize all candidates ----------------------------------
        for class_name, skill in candidate_sks:
            try:
                skill.initialize()
            except Exception as exc:
                candidate_fail.append(class_name)
                _log.warning(
                    "[SKILL MANAGER] transactional_reload: initialize() failed for %r: %s",
                    skill.name, exc,
                )

        if candidate_fail:
            elapsed = time.perf_counter() - t0
            _log.error(
                "[SKILL MANAGER] transactional_reload ABORTED (initialize() failures) — "
                "active registry preserved: %s", candidate_fail,
            )
            return {
                "unloaded":   [],
                "loaded":     [],
                "failed":     candidate_fail,
                "swapped":    False,
                "elapsed_ms": round(elapsed * 1000, 1),
            }

        # --- Step 3: health check all candidates --------------------------------
        unhealthy = []
        for class_name, skill in candidate_sks:
            try:
                if not skill.health_check():
                    unhealthy.append(class_name)
                    _log.warning(
                        "[SKILL MANAGER] transactional_reload: health_check failed for %r",
                        skill.name,
                    )
            except Exception as exc:
                unhealthy.append(class_name)
                _log.warning(
                    "[SKILL MANAGER] transactional_reload: health_check raised for %r: %s",
                    skill.name, exc,
                )
        # Warn about unhealthy but do not abort — health may be transient
        if unhealthy:
            _log.warning(
                "[SKILL MANAGER] transactional_reload: %d unhealthy skill(s): %s "
                "(proceeding with swap)",
                len(unhealthy), unhealthy,
            )

        # --- Step 4: atomic swap ------------------------------------------------
        old_skills = list(self._registry._skills.values())
        old_names  = list(self._registry._skills.keys())
        self._registry = candidate_reg
        self._loaded_at = time.time()

        # --- Step 5: shutdown old instances (after swap) ------------------------
        for old_skill in old_skills:
            try:
                old_skill.reload()
            except Exception as exc:
                _log.warning(
                    "[SKILL MANAGER] transactional_reload: old reload() hook failed for %r: %s",
                    old_skill.name, exc,
                )
            try:
                old_skill.shutdown()
            except Exception as exc:
                _log.warning(
                    "[SKILL MANAGER] transactional_reload: old shutdown() hook failed for %r: %s",
                    old_skill.name, exc,
                )

        loaded_names = [cn for cn, _ in candidate_sks]
        elapsed = time.perf_counter() - t0
        _log.info(
            "[SKILL MANAGER] transactional_reload SWAPPED: loaded=%d  elapsed=%.1fms",
            len(loaded_names), elapsed * 1000,
        )
        return {
            "unloaded":   old_names,
            "loaded":     loaded_names,
            "failed":     [],
            "swapped":    True,
            "elapsed_ms": round(elapsed * 1000, 1),
        }


    def health_report(self) -> Dict[str, Any]:
        """Run health checks on all registered skills and return a report."""
        validation = self._registry.validate()
        per_skill: Dict[str, Any] = {}
        for name in self._registry._skills:
            skill = self._registry.get(name)
            try:
                ok = skill.health_check() if skill else False
            except Exception as exc:
                ok = False
                _log.warning("[SKILL MANAGER] health_check(%r) raised: %s", name, exc)
            stats = self._registry.get_stats(name)
            uses  = stats.get("uses", 0)
            per_skill[name] = {
                "healthy":        ok,
                "uses":           uses,
                "failures":       stats.get("failures", 0),
                "avg_latency_ms": round(
                    stats.get("total_latency", 0.0) / uses * 1000 if uses else 0, 1
                ),
            }
        return {
            "overall_ok": validation["ok"],
            "healthy":    validation["healthy"],
            "unhealthy":  validation["unhealthy"],
            "skills":     per_skill,
            "loaded_at":  self._loaded_at,
        }

    def list_skills(self) -> List[Dict[str, Any]]:
        """Delegate to SkillRegistry.list_skills()."""
        return self._registry.list_skills()

    def get_skill(self, name: str) -> Any:
        """Return a skill by name, or None."""
        return self._registry.get(name)

    # ── Plugin support ────────────────────────────────────────────────────────

    def register_plugin(self, skill_instance: Any) -> None:
        """
        Register a third-party skill (Refinement 6).

        Plugin authors call this during their own init::

            from core.skills import SkillManager
            manager.register_plugin(MyCustomSkill())

        The skill must inherit from ``core.skills.Skill``.
        """
        self._registry.register(skill_instance)
        try:
            skill_instance.initialize()
        except Exception as exc:
            _log.warning(
                "[SKILL MANAGER] initialize() failed for plugin %r: %s",
                skill_instance.name, exc,
            )
        _log.info("[SKILL MANAGER] Plugin registered: %r", skill_instance.name)

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _class_already_registered(self, class_name: str) -> bool:
        """True if a skill whose class is *class_name* is already registered."""
        for skill in self._registry._skills.values():
            if type(skill).__name__ == class_name:
                return True
        return False

    def __repr__(self) -> str:
        names = list(self._registry._skills.keys())
        return f"SkillManager(skills={names})"
