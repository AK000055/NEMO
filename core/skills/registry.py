"""
core/skills/registry.py
========================
SkillRegistry — register, discover, and select ORBIT skills.

Selection algorithm (two-level sort)
-------------------------------------
1. Filter: skill.can_handle(request) must return True.
2. Score each candidate:
     group_weight  = skill.priority_group.value   (CORE=1000 … EXP=200)
     intra_score   = skill.priority * confidence * health_bonus
3. Sort: group_weight DESC, then intra_score DESC.
4. Return highest entry.

This guarantees that BUILTIN skills always outscore PLUGIN skills, even
if the plugin declares a higher ``priority`` integer.

Selection performance target: < 5 ms for any realistic skill count.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from core.skills.base import Skill, SkillCapability, SkillRequest

_log = logging.getLogger("orbit.skill_registry")


class SkillRegistry:
    """
    Central registry for all ORBIT skills.

    Thread-safety: not thread-safe in v1. Wrap with a lock for concurrent use.
    """

    def __init__(self) -> None:
        self._skills: Dict[str, Skill]           = {}
        self._stats:  Dict[str, Dict[str, Any]]  = {}

    # ── Registration ──────────────────────────────────────────────────────────

    def register(self, skill: Skill) -> None:
        """
        Register a skill.

        Raises
        ------
        TypeError  — if *skill* does not subclass Skill.
        ValueError — if name is empty or already taken.
        """
        if not isinstance(skill, Skill):
            raise TypeError(
                f"Expected a Skill instance, got {type(skill).__name__!r}. "
                "Ensure your class inherits from core.skills.base.Skill."
            )
        if not skill.name:
            raise ValueError("Skill.name must be a non-empty string.")
        if skill.name in self._skills:
            raise ValueError(
                f"A skill named {skill.name!r} is already registered. "
                "Call unregister() first or use a unique name."
            )
        if not skill.supported_intents and not skill.capabilities:
            _log.warning(
                "[SKILL REGISTRY] %r has no supported_intents or capabilities — "
                "it can only be selected if can_handle() returns True unconditionally.",
                skill.name,
            )
        self._skills[skill.name] = skill
        self._stats[skill.name]  = {
            "uses":          0,
            "failures":      0,
            "total_latency": 0.0,
            "registered_at": time.time(),
        }
        _log.info(
            "[SKILL REGISTRY] Registered: %r  v=%s  group=%s  priority=%d  intents=%s",
            skill.name, skill.version,
            skill.priority_group.name, skill.priority,
            skill.supported_intents,
        )

    def unregister(self, name: str) -> bool:
        """Remove a skill by name.  Returns True if found and removed."""
        if name not in self._skills:
            _log.warning("[SKILL REGISTRY] unregister(%r): not found.", name)
            return False
        del self._skills[name]
        self._stats.pop(name, None)
        _log.info("[SKILL REGISTRY] Unregistered: %r", name)
        return True

    # ── Lookup ────────────────────────────────────────────────────────────────

    def get(self, name: str) -> Optional[Skill]:
        """Return the skill with *name*, or None."""
        return self._skills.get(name)

    def find_by_capability(
        self,
        capability: SkillCapability,
    ) -> List[Skill]:
        """Return all skills that declare *capability*."""
        return [
            s for s in self._skills.values()
            if capability in s.capabilities
        ]

    def __contains__(self, name: str) -> bool:
        return name in self._skills

    def __len__(self) -> int:
        return len(self._skills)

    # ── Selection (Refinement 3: two-level priority sort) ─────────────────────

    def select(self, request: SkillRequest) -> Optional[Tuple[Skill, float]]:
        """
        Select the best skill for *request*.

        Returns ``(skill, intra_group_score)`` or ``None`` if no match.

        The ``priority_group`` guarantees BUILTIN always outranks PLUGIN
        regardless of raw ``priority`` integer values.
        """
        candidates: List[Tuple[Skill, int, float]] = []

        for skill in self._skills.values():
            try:
                if not skill.can_handle(request):
                    continue
            except Exception as exc:
                _log.warning(
                    "[SKILL REGISTRY] can_handle() raised for %r: %s", skill.name, exc
                )
                continue

            try:
                healthy = skill.health_check()
            except Exception:
                healthy = False
            health_bonus  = 1.1 if healthy else 1.0
            intra_score   = skill.priority * request.confidence * health_bonus
            group_weight  = skill.priority_group.value   # int (CORE=1000 …)
            candidates.append((skill, group_weight, intra_score))

        if not candidates:
            return None

        # Primary sort: group_weight DESC (CORE > SYSTEM > BUILTIN > PLUGIN > EXP)
        # Secondary sort: intra_score DESC (within the same group)
        candidates.sort(key=lambda x: (x[1], x[2]), reverse=True)
        best, _gw, score = candidates[0]

        _log.debug(
            "[SKILL REGISTRY] Selected: %r  group=%s  score=%.2f  intent=%r",
            best.name, best.priority_group.name, score, request.intent,
        )
        return best, score

    # ── Listing ───────────────────────────────────────────────────────────────

    def list_skills(self) -> List[Dict[str, Any]]:
        """Return a list of skill metadata dicts (one per registered skill)."""
        result = []
        for name, skill in self._skills.items():
            try:
                healthy = skill.health_check()
            except Exception:
                healthy = False
            stats   = self._stats.get(name, {})
            uses    = stats.get("uses", 0)
            avg_lat = (
                stats.get("total_latency", 0.0) / uses * 1000 if uses > 0 else 0.0
            )
            entry = skill.metadata()
            entry.update({
                "healthy":        healthy,
                "uses":           uses,
                "failures":       stats.get("failures", 0),
                "avg_latency_ms": round(avg_lat, 1),
            })
            result.append(entry)
        return result

    # ── Statistics ────────────────────────────────────────────────────────────

    def record_use(
        self,
        skill_name: str,
        success:    bool,
        latency_s:  float,
    ) -> None:
        """Update per-skill runtime statistics after an execution."""
        if skill_name not in self._stats:
            return
        s = self._stats[skill_name]
        s["uses"]          += 1
        s["total_latency"] += latency_s
        if not success:
            s["failures"] += 1

    def get_stats(self, skill_name: str) -> Dict[str, Any]:
        """Return raw stats dict for *skill_name*, or empty dict if unknown."""
        return dict(self._stats.get(skill_name, {}))

    # ── Validation ────────────────────────────────────────────────────────────

    def validate(self) -> Dict[str, Any]:
        """
        Check all registered skills for interface compliance and health.

        Returns dict with keys: ok, healthy, unhealthy, errors.
        """
        healthy, unhealthy, errors = [], [], []
        required_attrs = ("name", "description", "version", "priority",
                          "priority_group", "supported_intents", "capabilities")
        for name, skill in self._skills.items():
            for attr in required_attrs:
                val = getattr(skill, attr, None)
                if attr not in ("supported_intents", "capabilities") and not val:
                    errors.append(f"{name}: missing required attribute {attr!r}")
            try:
                if skill.health_check():
                    healthy.append(name)
                else:
                    unhealthy.append(name)
            except Exception as exc:
                unhealthy.append(name)
                errors.append(f"{name}: health_check() raised {exc!r}")
        return {
            "ok":        len(errors) == 0,
            "healthy":   healthy,
            "unhealthy": unhealthy,
            "errors":    errors,
        }

    def __repr__(self) -> str:
        names = list(self._skills.keys())
        return f"SkillRegistry(n={len(self)}, skills={names})"
