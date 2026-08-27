"""
core/application_discovery/health.py
=======================================
NEMO Phase 19B -- Application Discovery: Health / Availability Checker

Verifies that recorded launch mechanisms actually exist on the current system.
Marks ApplicationRecord as AVAILABLE, UNAVAILABLE, or UNKNOWN.

Design:
  - Verification is READ-ONLY. Nothing is executed.
  - EXE paths: os.path.isfile() check.
  - LNK shortcuts: os.path.isfile() check on the shortcut itself.
  - UWP AppIDs: PowerShell Get-StartApps spot-check (cached for session).
  - UNKNOWN launch mechanism → UNKNOWN state.
  - Verification results are written back to records (caller persists).

Security note:
  - os.path.isfile() does not execute anything.
  - UWP check uses a pre-cached set from scan, not live PowerShell per-lookup.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Dict, Optional, Set

from core.application_discovery.models import (
    ApplicationRecord,
    AvailabilityState,
    LaunchMechanism,
)

log = logging.getLogger("orbit.application_discovery.health")

# How long a verification result is considered valid (seconds)
_VERIFY_TTL_S = 60.0


class HealthChecker:
    """
    Verifies whether ApplicationRecord launch mechanisms are still valid.

    Uses only read-only filesystem checks — never executes applications.
    """

    def __init__(self) -> None:
        # Cache of known-valid UWP AppIDs (populated lazily)
        self._uwp_valid_ids: Optional[Set[str]] = None
        self._uwp_cache_time: float = 0.0

    # -------------------------------------------------------------------------
    # Single-record verification
    # -------------------------------------------------------------------------

    def verify(self, record: ApplicationRecord) -> AvailabilityState:
        """
        Verify the launch mechanism of a single record.

        Returns the new AvailabilityState without modifying the record.
        """
        mech = record.launch_mechanism

        if mech == LaunchMechanism.EXE_PATH:
            return self._check_exe(record.executable_path)

        if mech == LaunchMechanism.LNK_SHORTCUT:
            # Check if the shortcut file still exists
            lnk = record.metadata.get("lnk_path") or record.launch_command
            return self._check_file(lnk)

        if mech == LaunchMechanism.UWP_APPID:
            return self._check_uwp(record.app_user_model_id)

        if mech == LaunchMechanism.COMMAND:
            # For generic commands, try the executable_path if available
            if record.executable_path:
                return self._check_exe(record.executable_path)
            # Otherwise leave as UNKNOWN
            return AvailabilityState.UNKNOWN

        return AvailabilityState.UNKNOWN

    def verify_and_update(self, record: ApplicationRecord) -> ApplicationRecord:
        """
        Verify the record and return an updated copy with new availability state.
        """
        import dataclasses
        state = self.verify(record)
        return dataclasses.replace(
            record,
            availability=state,
            last_verified=time.time(),
        )

    def should_reverify(self, record: ApplicationRecord) -> bool:
        """Return True if the record should be re-verified (TTL expired or unknown)."""
        if record.availability == AvailabilityState.UNKNOWN:
            return True
        if record.last_verified == 0.0:
            return True
        return (time.time() - record.last_verified) > _VERIFY_TTL_S

    # -------------------------------------------------------------------------
    # Batch verification
    # -------------------------------------------------------------------------

    def verify_all(
        self,
        records: list,
        only_stale: bool = True,
    ) -> Dict[str, AvailabilityState]:
        """
        Verify a list of ApplicationRecord objects.

        Parameters
        ----------
        records : list[ApplicationRecord]
        only_stale : bool
            If True, only re-verify records where should_reverify() is True.

        Returns
        -------
        dict[str, AvailabilityState]
            Mapping of record.id → new state (only for records that were checked).
        """
        results: Dict[str, AvailabilityState] = {}
        for record in records:
            if only_stale and not self.should_reverify(record):
                continue
            try:
                state = self.verify(record)
                results[record.id] = state
            except Exception as exc:
                log.debug("[HEALTH] Error verifying %s: %s", record.id, exc)
                results[record.id] = AvailabilityState.UNKNOWN
        log.debug("[HEALTH] Verified %d records", len(results))
        return results

    # -------------------------------------------------------------------------
    # Internal checks — READ-ONLY
    # -------------------------------------------------------------------------

    def _check_exe(self, path: str) -> AvailabilityState:
        if not path:
            return AvailabilityState.UNKNOWN
        try:
            return (
                AvailabilityState.AVAILABLE
                if Path(path).is_file()
                else AvailabilityState.UNAVAILABLE
            )
        except (OSError, ValueError):
            return AvailabilityState.UNKNOWN

    def _check_file(self, path: str) -> AvailabilityState:
        if not path:
            return AvailabilityState.UNKNOWN
        try:
            return (
                AvailabilityState.AVAILABLE
                if Path(path).is_file()
                else AvailabilityState.UNAVAILABLE
            )
        except (OSError, ValueError):
            return AvailabilityState.UNKNOWN

    def _check_uwp(self, app_user_model_id: str) -> AvailabilityState:
        """
        Check if a UWP AppID is still registered.
        Uses a lazily-populated cache from Get-StartApps.
        Falls back to UNKNOWN if PowerShell is unavailable.
        """
        if not app_user_model_id:
            return AvailabilityState.UNKNOWN

        # Refresh UWP cache if needed (every 5 minutes)
        if (
            self._uwp_valid_ids is None
            or (time.time() - self._uwp_cache_time) > 300
        ):
            self._refresh_uwp_cache()

        if self._uwp_valid_ids is None:
            return AvailabilityState.UNKNOWN

        appid_lower = app_user_model_id.lower()
        for known_id in self._uwp_valid_ids:
            if known_id == appid_lower or appid_lower in known_id or known_id in appid_lower:
                return AvailabilityState.AVAILABLE

        return AvailabilityState.UNAVAILABLE

    def _refresh_uwp_cache(self) -> None:
        """Populate _uwp_valid_ids from Get-StartApps. Never raises."""
        import json
        import subprocess
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive",
                 "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
                capture_output=True, text=True, timeout=15,
            )
            if result.returncode == 0 and result.stdout.strip():
                raw = json.loads(result.stdout.strip())
                if isinstance(raw, dict):
                    raw = [raw]
                self._uwp_valid_ids = {
                    str(item.get("AppID", "")).strip().lower()
                    for item in raw
                    if item.get("AppID")
                }
                self._uwp_cache_time = time.time()
                log.debug("[HEALTH] UWP cache refreshed: %d IDs", len(self._uwp_valid_ids))
        except Exception as exc:
            log.debug("[HEALTH] UWP cache refresh failed: %s", exc)
            self._uwp_valid_ids = set()  # empty but not None → don't re-try constantly
            self._uwp_cache_time = time.time()
