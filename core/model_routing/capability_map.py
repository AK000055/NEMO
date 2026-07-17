"""
ORBIT — core/model_routing/capability_map.py
=============================================
Centralized task-type → RoutingProfile mapping.

This is the SINGLE AUTHORITATIVE mapping between ORBIT task categories
(from DecisionRouter / IntentRouter) and ModelRouting profiles.

No scattered capability logic should exist in AgentController, Planner,
Skills, or LLMEngine. All of those should call task_to_profile().
"""
from __future__ import annotations

from typing import Dict

from core.model_routing.profiles import RoutingProfile


TASK_CAPABILITY_MAP: Dict[str, RoutingProfile] = {
    # ── General / chat ────────────────────────────────────────────────────────
    "knowledge.question":    RoutingProfile.GENERAL,
    "general.chat":          RoutingProfile.GENERAL,
    "general":               RoutingProfile.GENERAL,

    # ── Coding ────────────────────────────────────────────────────────────────
    "coding":                RoutingProfile.CODING,
    "coding.generate":       RoutingProfile.CODING,
    "coding.debug":          RoutingProfile.CODING,
    "coding.refactor":       RoutingProfile.CODING,
    "coding.review":         RoutingProfile.CODING,
    "coding.explain":        RoutingProfile.CODING,

    # ── Reasoning ─────────────────────────────────────────────────────────────
    "reasoning":             RoutingProfile.REASONING,
    "analysis":              RoutingProfile.REASONING,
    "analysis.deep":         RoutingProfile.REASONING,

    # ── Planning ──────────────────────────────────────────────────────────────
    "planning":              RoutingProfile.PLANNING,
    "planner.initial_plan":  RoutingProfile.PLANNING,
    "planner.replan":        RoutingProfile.PLANNING,
    "automation.workflow":   RoutingProfile.PLANNING,
    "automation":            RoutingProfile.PLANNING,

    # ── Summarization ─────────────────────────────────────────────────────────
    "summarize.memory":      RoutingProfile.SUMMARIZATION,
    "summarization":         RoutingProfile.SUMMARIZATION,
    "summarize.document":    RoutingProfile.SUMMARIZATION,
    "context.summarize":     RoutingProfile.SUMMARIZATION,

    # ── Tool use ──────────────────────────────────────────────────────────────
    "tool_use":              RoutingProfile.TOOL_USE,
    "tool.call":             RoutingProfile.TOOL_USE,

    # ── Vision ────────────────────────────────────────────────────────────────
    "vision.describe":       RoutingProfile.VISION,
    "vision.find":           RoutingProfile.VISION,
    "vision.click":          RoutingProfile.VISION,
    "vision":                RoutingProfile.VISION,

    # ── Document understanding ────────────────────────────────────────────────
    "vision.ocr":            RoutingProfile.DOCUMENT_UNDERSTANDING,
    "vision.read":           RoutingProfile.DOCUMENT_UNDERSTANDING,
    "document.understanding":    RoutingProfile.DOCUMENT_UNDERSTANDING,
    "document.extraction":       RoutingProfile.DOCUMENT_UNDERSTANDING,

    # ── Long context ──────────────────────────────────────────────────────────
    "long_context":          RoutingProfile.LONG_CONTEXT,
    "document.long":         RoutingProfile.LONG_CONTEXT,

    # ── Offline / privacy ─────────────────────────────────────────────────────
    "offline":               RoutingProfile.OFFLINE,
    "privacy":               RoutingProfile.OFFLINE,

    # ── Unknown / ambiguous → safe general default ────────────────────────────
    "unknown":               RoutingProfile.GENERAL,
    "ambiguous":             RoutingProfile.GENERAL,
}

_DEFAULT_PROFILE = RoutingProfile.GENERAL


def task_to_profile(task_type: str) -> RoutingProfile:
    """
    Map a task type string to the best routing profile.

    Falls back to GENERAL for unknown task types.
    Supports prefix matching for unknown sub-tasks
    (e.g. "coding.something_new" → CODING).

    Args:
        task_type: A task category string (e.g. "coding", "vision.describe").

    Returns:
        The appropriate RoutingProfile.
    """
    if not task_type:
        return _DEFAULT_PROFILE

    normalized = task_type.lower().strip()

    # Exact match first
    profile = TASK_CAPABILITY_MAP.get(normalized)
    if profile is not None:
        return profile

    # Prefix match (e.g. "coding.something_new" → "coding" → CODING)
    for task_key, profile_value in TASK_CAPABILITY_MAP.items():
        if normalized.startswith(task_key + "."):
            return profile_value

    return _DEFAULT_PROFILE
