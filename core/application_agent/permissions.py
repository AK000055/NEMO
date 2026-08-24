"""
core/application_agent/permissions.py
========================================
NEMO Phase 18 -- Application Agent: Permission Gate

Wraps the existing AgentController confirmation semantics for application-level
actions. Checks whether a proposed action requires user confirmation before
executing.

Architecture:
  - NEVER bypasses AgentController._DESTRUCTIVE_INTENTS
  - Extends the confirmation system with application-specific dangerous actions
  - Returns requires_confirmation=True for any dangerous app action
  - The actual confirmation dialog is raised by AgentController, not here

This module is ADDITIVE -- it integrates with existing security infrastructure.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import FrozenSet, Optional

from core.application_agent.application import AppCapability


# =============================================================================
# Actions that always require confirmation
# =============================================================================

# Application-level actions that are dangerous and require user confirmation.
# These extend (not replace) the existing AgentController._DESTRUCTIVE_INTENTS.
_DANGEROUS_APP_ACTIONS: FrozenSet[str] = frozenset({
    # Destructive document operations
    "word.delete_document",
    "word.overwrite_existing",
    "powerpoint.delete_presentation",
    "powerpoint.overwrite_existing",
    "excel.delete_workbook",
    "excel.overwrite_existing",
    # Destructive data operations
    "excel.clear_all_data",
    "excel.delete_sheet",
    # System-level from application context
    "launcher.force_close",           # kill application process
    "launcher.kill_all_instances",
    # Generic destructive
    "generic.delete_file",
    "generic.overwrite_file",
    "generic.clear_content",
    # Phase 19: filesystem, system control, browser sensitive ops
    "filesystem.delete",
    "filesystem.overwrite",
    "filesystem.format",
    "filesystem.wipe",
    "system.control",
    "system.shutdown",
    "system.restart",
    "system.kill_process",
    "system.format_disk",
    "browser.upload",
    "browser.download",
    "browser.submit_form",
    "browser.send_message",
})


# Actions that are sensitive but not always destructive
_SENSITIVE_APP_ACTIONS: FrozenSet[str] = frozenset({
    "word.save_as",          # may overwrite existing file
    "powerpoint.save_as",
    "excel.save_as",
    "launcher.close",        # could lose unsaved work
})


# =============================================================================
# Permission result
# =============================================================================

@dataclass
class PermissionResult:
    """
    Result of a permission check.

    Attributes
    ----------
    allowed : bool
        True if the action is permitted to proceed (after any required
        confirmation is obtained).
    requires_confirmation : bool
        True if the action must pause for user confirmation.
    reason : str
        Human-readable explanation.
    action : str
        The action that was checked.
    """
    allowed:               bool
    requires_confirmation: bool
    reason:                str
    action:                str

    @property
    def can_proceed_immediately(self) -> bool:
        """True if the action is allowed AND needs no confirmation."""
        return self.allowed and not self.requires_confirmation


# =============================================================================
# AppPermissionGate
# =============================================================================

class AppPermissionGate:
    """
    Pre-action permission checker for the Application Agent.

    Determines whether an action:
      1. Is outright blocked (currently nothing is blocked -- it's confirmation-only)
      2. Requires user confirmation before proceeding
      3. Can proceed immediately

    This class never executes actions -- it only evaluates them.

    Usage
    -----
        gate = AppPermissionGate()
        result = gate.check("word.overwrite_existing", parameters={...})
        if result.requires_confirmation:
            # Surface confirmation dialog through AgentController
            ...
        elif result.allowed:
            # Proceed
            ...
    """

    def __init__(
        self,
        extra_dangerous: Optional[FrozenSet[str]] = None,
        extra_sensitive: Optional[FrozenSet[str]] = None,
    ) -> None:
        self._dangerous = _DANGEROUS_APP_ACTIONS | (extra_dangerous or frozenset())
        self._sensitive = _SENSITIVE_APP_ACTIONS | (extra_sensitive or frozenset())

    def check(
        self,
        action: str,
        parameters: Optional[dict] = None,
        overwrite_existing: bool = False,
    ) -> PermissionResult:
        """
        Check whether an action is permitted and whether it requires confirmation.

        Parameters
        ----------
        action : str
            The dotted action string (e.g. "word.insert_heading").
        parameters : dict, optional
            Action parameters -- used for contextual checks (e.g. overwrite detection).
        overwrite_existing : bool
            Caller hint: True if the action would overwrite an existing file.

        Returns
        -------
        PermissionResult
        """
        params = parameters or {}

        # Dangerous actions always require confirmation
        if action in self._dangerous:
            return PermissionResult(
                allowed=True,
                requires_confirmation=True,
                reason=f"Action {action!r} is classified as dangerous and requires user confirmation.",
                action=action,
            )

        # Overwrite detection (save_as to existing path)
        if overwrite_existing and action in self._sensitive:
            return PermissionResult(
                allowed=True,
                requires_confirmation=True,
                reason=f"Action {action!r} would overwrite an existing file. Confirmation required.",
                action=action,
            )

        # Sensitive actions -- log but allow
        if action in self._sensitive:
            return PermissionResult(
                allowed=True,
                requires_confirmation=False,
                reason=f"Action {action!r} is sensitive but permitted without confirmation.",
                action=action,
            )

        # Default: allowed, no confirmation needed
        return PermissionResult(
            allowed=True,
            requires_confirmation=False,
            reason="",
            action=action,
        )

    def is_dangerous(self, action: str) -> bool:
        """Return True if action is in the dangerous set."""
        return action in self._dangerous

    def is_sensitive(self, action: str) -> bool:
        """Return True if action is in the sensitive set."""
        return action in self._sensitive

    @property
    def dangerous_actions(self) -> FrozenSet[str]:
        """Read-only set of dangerous action strings."""
        return self._dangerous

    @property
    def sensitive_actions(self) -> FrozenSet[str]:
        """Read-only set of sensitive action strings."""
        return self._sensitive
