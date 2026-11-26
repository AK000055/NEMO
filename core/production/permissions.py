"""
NEMO — core/production/permissions.py
=======================================
Capability permission metadata model.

This is an ADDITIVE security layer. It does NOT replace:
  - AgentLoop confirmation gate
  - AgentController destructive-action protection
  - PermissionEngine intent-level enforcement

This module provides:
  - Structured CapabilityDescriptor metadata for every dangerous capability
  - CapabilityLevel taxonomy (READ_ONLY / SAFE_ACTION / CONFIRM_REQUIRED / RESTRICTED)
  - Query helpers for the nemo_doctor and plugin lifecycle

Third-party plugins must declare their required capabilities.
Undeclared capabilities are denied.
RESTRICTED capabilities are never granted to COMMUNITY/UNKNOWN plugins.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, FrozenSet, List, Optional


class CapabilityLevel(Enum):
    """
    Risk level assigned to each NEMO capability.

    READ_ONLY       — Observe-only; no side effects.
    SAFE_ACTION     — Reversible actions with low risk.
    CONFIRM_REQUIRED — Potentially destructive; requires user confirmation.
    RESTRICTED      — High-risk; only built-in TRUSTED skills may use.
    """
    READ_ONLY        = "read_only"
    SAFE_ACTION      = "safe_action"
    CONFIRM_REQUIRED = "confirm_required"
    RESTRICTED       = "restricted"


class PluginTrustLevel(Enum):
    """
    Trust classification for skill/plugin sources.

    BUILTIN   — Shipped with NEMO; full capability access.
    TRUSTED   — Verified third-party; can request CONFIRM_REQUIRED caps.
    COMMUNITY — Community plugins; capped at SAFE_ACTION.
    UNKNOWN   — Unverified; capped at READ_ONLY.
    """
    BUILTIN   = "builtin"
    TRUSTED   = "trusted"
    COMMUNITY = "community"
    UNKNOWN   = "unknown"


@dataclass(frozen=True)
class CapabilityDescriptor:
    """
    Metadata for a single NEMO capability.

    Attributes
    ----------
    name : str
        Canonical capability name (e.g. "filesystem.delete").
    level : CapabilityLevel
        Risk level classification.
    description : str
        Human-readable description for nemo_doctor output.
    requires_confirmation : bool
        True if every use must prompt the user for approval.
    dangerous_patterns : tuple of str
        Regex fragments that trigger confirmation. Used by AgentLoop.
    max_trust_level : PluginTrustLevel
        Minimum plugin trust level required to use this capability.
        BUILTIN caps are restricted to BUILTIN/TRUSTED plugins only.
    """
    name:                  str
    level:                 CapabilityLevel
    description:           str
    requires_confirmation: bool                 = False
    dangerous_patterns:    tuple                = field(default_factory=tuple)
    max_trust_level:       PluginTrustLevel     = PluginTrustLevel.COMMUNITY


# ── Capability Registry ────────────────────────────────────────────────────────

CAPABILITY_REGISTRY: Dict[str, CapabilityDescriptor] = {
    # Filesystem
    "filesystem.read": CapabilityDescriptor(
        name="filesystem.read",
        level=CapabilityLevel.READ_ONLY,
        description="Read files and directories.",
        max_trust_level=PluginTrustLevel.UNKNOWN,
    ),
    "filesystem.write": CapabilityDescriptor(
        name="filesystem.write",
        level=CapabilityLevel.SAFE_ACTION,
        description="Create or modify files.",
        max_trust_level=PluginTrustLevel.COMMUNITY,
    ),
    "filesystem.delete": CapabilityDescriptor(
        name="filesystem.delete",
        level=CapabilityLevel.CONFIRM_REQUIRED,
        description="Delete files or directories.",
        requires_confirmation=True,
        dangerous_patterns=("delete", "remove", "rmdir"),
        max_trust_level=PluginTrustLevel.TRUSTED,
    ),

    # Process control
    "process.launch": CapabilityDescriptor(
        name="process.launch",
        level=CapabilityLevel.SAFE_ACTION,
        description="Launch application processes.",
        max_trust_level=PluginTrustLevel.COMMUNITY,
    ),
    "process.kill": CapabilityDescriptor(
        name="process.kill",
        level=CapabilityLevel.CONFIRM_REQUIRED,
        description="Terminate running processes.",
        requires_confirmation=True,
        dangerous_patterns=("kill", "terminate", "end task"),
        max_trust_level=PluginTrustLevel.TRUSTED,
    ),

    # System
    "system.shutdown": CapabilityDescriptor(
        name="system.shutdown",
        level=CapabilityLevel.RESTRICTED,
        description="Shut down the operating system.",
        requires_confirmation=True,
        dangerous_patterns=("shutdown", "power off"),
        max_trust_level=PluginTrustLevel.BUILTIN,
    ),
    "system.restart": CapabilityDescriptor(
        name="system.restart",
        level=CapabilityLevel.RESTRICTED,
        description="Restart the operating system.",
        requires_confirmation=True,
        dangerous_patterns=("restart", "reboot"),
        max_trust_level=PluginTrustLevel.BUILTIN,
    ),
    "system.settings": CapabilityDescriptor(
        name="system.settings",
        level=CapabilityLevel.CONFIRM_REQUIRED,
        description="Modify system settings.",
        requires_confirmation=True,
        max_trust_level=PluginTrustLevel.TRUSTED,
    ),

    # Browser
    "browser.open": CapabilityDescriptor(
        name="browser.open",
        level=CapabilityLevel.SAFE_ACTION,
        description="Open URLs in the default browser.",
        max_trust_level=PluginTrustLevel.COMMUNITY,
    ),
    "browser.automate": CapabilityDescriptor(
        name="browser.automate",
        level=CapabilityLevel.CONFIRM_REQUIRED,
        description="Automate browser interactions.",
        requires_confirmation=True,
        max_trust_level=PluginTrustLevel.TRUSTED,
    ),

    # Network
    "network.request": CapabilityDescriptor(
        name="network.request",
        level=CapabilityLevel.SAFE_ACTION,
        description="Make outbound HTTP requests.",
        max_trust_level=PluginTrustLevel.COMMUNITY,
    ),

    # Media / Input
    "media.screenshot": CapabilityDescriptor(
        name="media.screenshot",
        level=CapabilityLevel.SAFE_ACTION,
        description="Capture screen contents.",
        max_trust_level=PluginTrustLevel.COMMUNITY,
    ),
    "media.microphone": CapabilityDescriptor(
        name="media.microphone",
        level=CapabilityLevel.CONFIRM_REQUIRED,
        description="Access microphone audio input.",
        requires_confirmation=True,
        max_trust_level=PluginTrustLevel.TRUSTED,
    ),

    # Plugin management
    "plugin.load": CapabilityDescriptor(
        name="plugin.load",
        level=CapabilityLevel.CONFIRM_REQUIRED,
        description="Load additional plugins at runtime.",
        requires_confirmation=True,
        max_trust_level=PluginTrustLevel.TRUSTED,
    ),

    # Communication (RESTRICTED — never granted to community plugins)
    "email.send": CapabilityDescriptor(
        name="email.send",
        level=CapabilityLevel.RESTRICTED,
        description="Send email messages.",
        requires_confirmation=True,
        max_trust_level=PluginTrustLevel.BUILTIN,
    ),
    "messaging.send": CapabilityDescriptor(
        name="messaging.send",
        level=CapabilityLevel.RESTRICTED,
        description="Send messages via messaging apps.",
        requires_confirmation=True,
        max_trust_level=PluginTrustLevel.BUILTIN,
    ),

    # ── Development capabilities (DEV-1) ───────────────────────────────────────
    # File read/write only; no execution or git operations in DEV-1.
    "coding.read": CapabilityDescriptor(
        name="coding.read",
        level=CapabilityLevel.READ_ONLY,
        description="Read source files for analysis. No execution.",
        max_trust_level=PluginTrustLevel.TRUSTED,
    ),
    "coding.write": CapabilityDescriptor(
        name="coding.write",
        level=CapabilityLevel.CONFIRM_REQUIRED,
        description="Write or modify source files within a project scope.",
        requires_confirmation=True,
        max_trust_level=PluginTrustLevel.BUILTIN,
    ),
    # DEV-2+ operations — defined here for capability registry completeness.
    # Not executable until DEV-2 is approved.
    "coding.run_command": CapabilityDescriptor(
        name="coding.run_command",
        level=CapabilityLevel.RESTRICTED,
        description="Execute shell commands within a bounded project scope (DEV-2+).",
        requires_confirmation=True,
        dangerous_patterns=(".*",),
        max_trust_level=PluginTrustLevel.BUILTIN,
    ),
    "coding.git_add": CapabilityDescriptor(
        name="coding.git_add",
        level=CapabilityLevel.CONFIRM_REQUIRED,
        description="Stage files for commit within project scope (DEV-3+).",
        requires_confirmation=True,
        max_trust_level=PluginTrustLevel.BUILTIN,
    ),
    "coding.git_commit": CapabilityDescriptor(
        name="coding.git_commit",
        level=CapabilityLevel.RESTRICTED,
        description="Commit staged changes (DEV-3+). Always requires confirmation.",
        requires_confirmation=True,
        max_trust_level=PluginTrustLevel.BUILTIN,
    ),
    "coding.git_branch": CapabilityDescriptor(
        name="coding.git_branch",
        level=CapabilityLevel.RESTRICTED,
        description="Create or switch git branches (DEV-3+). Always requires confirmation.",
        requires_confirmation=True,
        max_trust_level=PluginTrustLevel.BUILTIN,
    ),
}


# ── Query helpers ──────────────────────────────────────────────────────────────

def get_capability(name: str) -> Optional[CapabilityDescriptor]:
    """Return the CapabilityDescriptor for a capability name, or None."""
    return CAPABILITY_REGISTRY.get(name)


def is_capability_allowed(
    capability_name: str,
    plugin_trust:    PluginTrustLevel,
) -> bool:
    """
    Return True if a plugin with `plugin_trust` may use `capability_name`.

    Trust hierarchy (highest to lowest):
        BUILTIN > TRUSTED > COMMUNITY > UNKNOWN
    """
    desc = CAPABILITY_REGISTRY.get(capability_name)
    if desc is None:
        return False  # unknown capabilities are denied

    trust_order = [
        PluginTrustLevel.UNKNOWN,
        PluginTrustLevel.COMMUNITY,
        PluginTrustLevel.TRUSTED,
        PluginTrustLevel.BUILTIN,
    ]
    plugin_rank  = trust_order.index(plugin_trust)
    required_rank = trust_order.index(desc.max_trust_level)
    return plugin_rank >= required_rank


def get_capabilities_for_trust(trust: PluginTrustLevel) -> List[CapabilityDescriptor]:
    """Return all capabilities accessible to the given trust level."""
    return [
        desc for desc in CAPABILITY_REGISTRY.values()
        if is_capability_allowed(desc.name, trust)
    ]


def validate_plugin_capabilities(
    declared: List[str],
    trust:    PluginTrustLevel,
) -> tuple[bool, List[str]]:
    """
    Validate that all declared capability names are allowable.

    Returns
    -------
    (ok, denied_capabilities)
        ok is True if all declared capabilities are allowed.
        denied_capabilities lists the ones that were rejected.
    """
    denied = [
        cap for cap in declared
        if not is_capability_allowed(cap, trust)
    ]
    return len(denied) == 0, denied
