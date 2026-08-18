"""
NEMO — core/production/plugin_lifecycle.py
============================================
Formal plugin lifecycle state machine.

Works alongside the existing SkillManager — this module provides the
formal state tracking and metadata validation layer.

Lifecycle states:
    DISCOVERED   — plugin path found, no code executed
    VALIDATED    — metadata parsed and validated (still no code)
    LOADED       — Python module imported
    INITIALIZED  — plugin.initialize() called successfully
    ENABLED      — plugin actively serving requests
    DISABLED     — plugin loaded but not serving requests
    SHUTDOWN     — plugin.shutdown() called
    UNINSTALLED  — plugin removed from registry
    ERROR        — plugin in failure state

Security rules:
    - Discovery NEVER executes plugin code
    - Validation reads only the metadata section
    - COMMUNITY/UNKNOWN plugins cannot use RESTRICTED capabilities
    - No Skill may directly invoke another Skill
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum, auto
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.production.permissions import PluginTrustLevel, validate_plugin_capabilities

_log = logging.getLogger("orbit.production.plugin_lifecycle")


class PluginLifecycleState(Enum):
    DISCOVERED   = auto()
    VALIDATED    = auto()
    LOADED       = auto()
    INITIALIZED  = auto()
    ENABLED      = auto()
    DISABLED     = auto()
    SHUTDOWN     = auto()
    UNINSTALLED  = auto()
    ERROR        = auto()

    @property
    def is_active(self) -> bool:
        return self == PluginLifecycleState.ENABLED

    @property
    def is_loadable(self) -> bool:
        return self in (PluginLifecycleState.VALIDATED,)

    @property
    def is_terminal(self) -> bool:
        return self in (PluginLifecycleState.SHUTDOWN, PluginLifecycleState.UNINSTALLED, PluginLifecycleState.ERROR)


@dataclass
class PluginMetadata:
    """
    Structured metadata for a NEMO plugin.

    All fields come from the plugin's metadata dict (not from executing code).
    """
    name:                  str
    version:               str
    author:                str
    source:                str                  # file path (relative)
    trust_level:           PluginTrustLevel     = PluginTrustLevel.UNKNOWN
    declared_capabilities: List[str]            = field(default_factory=list)
    declared_permissions:  List[str]            = field(default_factory=list)
    lifecycle_state:       PluginLifecycleState = PluginLifecycleState.DISCOVERED
    health_status:         str                  = "unknown"
    error:                 Optional[str]        = None
    last_state_change:     datetime             = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata_raw:          Dict[str, Any]       = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "name":                  self.name,
            "version":               self.version,
            "author":                self.author,
            "source":                self.source,
            "trust_level":           self.trust_level.value,
            "declared_capabilities": self.declared_capabilities,
            "declared_permissions":  self.declared_permissions,
            "lifecycle_state":       self.lifecycle_state.name,
            "health_status":         self.health_status,
            "error":                 self.error,
            "last_state_change":     self.last_state_change.isoformat(),
        }


def validate_plugin_metadata(
    skill_class: Any,
    source_path: Optional[str] = None,
) -> tuple:
    """
    Validate plugin metadata from a Skill class.

    This function ONLY reads metadata attributes from the class.
    It does NOT instantiate the class or call any methods.

    Parameters
    ----------
    skill_class:
        The Skill subclass (not an instance).
    source_path:
        Optional source file path for reporting.

    Returns
    -------
    (ok: bool, error_message: str, metadata: Optional[PluginMetadata])
    """
    try:
        name    = getattr(skill_class, "name",    None)
        version = getattr(skill_class, "version", None)
        author  = getattr(skill_class, "author",  "unknown")

        if not name or not isinstance(name, str):
            return False, "Plugin must define a non-empty 'name' class attribute.", None
        if not version or not isinstance(version, str):
            return False, f"Plugin '{name}' must define a 'version' class attribute.", None

        # Read trust level
        trust_raw = getattr(skill_class, "trust_level", "unknown")
        try:
            trust = PluginTrustLevel(trust_raw) if isinstance(trust_raw, str) else PluginTrustLevel.UNKNOWN
        except ValueError:
            trust = PluginTrustLevel.UNKNOWN

        # Read declared capabilities
        caps_raw = getattr(skill_class, "declared_capabilities", [])
        declared_caps = list(caps_raw) if isinstance(caps_raw, (list, tuple, set)) else []

        # Validate capability permissions
        caps_ok, denied = validate_plugin_capabilities(declared_caps, trust)
        if not caps_ok:
            return (
                False,
                f"Plugin '{name}' declares capabilities not allowed for trust level "
                f"'{trust.value}': {denied}",
                None,
            )

        meta = PluginMetadata(
            name=name,
            version=str(version),
            author=str(author),
            source=str(source_path or "unknown"),
            trust_level=trust,
            declared_capabilities=declared_caps,
            lifecycle_state=PluginLifecycleState.VALIDATED,
        )
        return True, "", meta

    except Exception as exc:
        return False, f"Metadata validation error: {exc}", None


class PluginLifecycleManager:
    """
    Manages lifecycle state transitions for all registered plugins.

    Plugin failures are isolated: one failing plugin does not affect others.
    """

    def __init__(self) -> None:
        self._plugins: Dict[str, PluginMetadata] = {}

    def register(self, meta: PluginMetadata) -> None:
        """Register a validated plugin metadata record."""
        self._plugins[meta.name] = meta
        _log.debug("Plugin registered: %s v%s (%s)", meta.name, meta.version, meta.trust_level.value)

    def transition(self, name: str, new_state: PluginLifecycleState, error: Optional[str] = None) -> bool:
        """
        Attempt a lifecycle state transition for a plugin.

        Returns True if transition was applied, False otherwise.
        """
        meta = self._plugins.get(name)
        if meta is None:
            _log.warning("Lifecycle transition: unknown plugin '%s'.", name)
            return False

        meta.lifecycle_state   = new_state
        meta.last_state_change = datetime.now(timezone.utc)
        if error:
            meta.error          = error
            meta.lifecycle_state = PluginLifecycleState.ERROR
        _log.debug("Plugin '%s' -> %s", name, new_state.name)
        return True

    def get(self, name: str) -> Optional[PluginMetadata]:
        return self._plugins.get(name)

    def list_all(self) -> List[PluginMetadata]:
        return list(self._plugins.values())

    def list_active(self) -> List[PluginMetadata]:
        return [m for m in self._plugins.values() if m.lifecycle_state.is_active]

    def get_summary(self) -> dict:
        total = len(self._plugins)
        active = sum(1 for m in self._plugins.values() if m.lifecycle_state.is_active)
        errors = sum(1 for m in self._plugins.values() if m.lifecycle_state == PluginLifecycleState.ERROR)
        return {"total": total, "active": active, "errors": errors}
