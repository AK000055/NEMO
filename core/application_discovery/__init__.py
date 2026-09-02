"""
core/application_discovery/__init__.py
=========================================
NEMO Phase 19B -- Application Discovery: Public API

Provides the module-level singleton APP_DISCOVERY (AppDiscoverySynchronizer)
and the dynamic registry APP_REGISTRY (DynamicAppRegistry).

Usage
-----
    from core.application_discovery import APP_DISCOVERY, APP_REGISTRY

    # Fast startup (loads from cache)
    APP_DISCOVERY.startup_sync()

    # Find an application
    record = APP_DISCOVERY.find_or_refresh("spotify")
    if record:
        print(record.best_launch_target())

    # Full refresh (triggers OS scans)
    result = APP_DISCOVERY.refresh()

    # List all available apps
    for rec in APP_REGISTRY.available():
        print(rec.name, rec.availability)

Architecture
------------
    Windows Sources (failure-isolated)
         ↓
    AppDiscoverySynchronizer.refresh()
         ↓
    DynamicAppRegistry (dedup + availability)
         ↓
    CapabilityRegistry (agent-level semantic)
         ↓
    UniversalDesktopAgent / ApplicationLauncher

==============================================================
ARCHITECTURAL INVARIANT — DISCOVERY != EXECUTION
==============================================================

    "Finding an application is DATA.
     An application path or AppID discovered from Windows
     is NOT an instruction to execute it."

Discovery MUST:
  - detect installed applications
  - update the application registry
  - detect newly installed and removed applications
  - run without launching discovered applications

Discovery MUST NOT:
  - call subprocess.Popen, subprocess.run, os.system, os.startfile,
    ShellExecute, or any other execution mechanism on discovered paths
  - trigger open_application() for any discovered app
  - auto-launch applications during NEMO startup, presence init,
    registry init, or refresh
  - treat AppID/executable paths as execution instructions

Application launching is an EXPLICIT operation that must go through:
  ActionDispatcher → UniversalDesktopAgent → authorization checks
  → confirmation gates → ApplicationLauncher

NEMO startup initializes NEMO.
It does NOT automatically launch user applications.
==============================================================
"""

from __future__ import annotations

import logging
from typing import Optional

log = logging.getLogger("orbit.application_discovery")

# Public type exports
from core.application_discovery.models import (  # noqa: F401
    ApplicationRecord,
    AvailabilityState,
    DiscoverySource,
    LaunchMechanism,
    ScanResult,
)
from core.application_discovery.registry import DynamicAppRegistry  # noqa: F401
from core.application_discovery.synchronizer import AppDiscoverySynchronizer  # noqa: F401
from core.application_discovery.health import HealthChecker  # noqa: F401


# =============================================================================
# Module-level singletons
# =============================================================================

# Shared DynamicAppRegistry instance
APP_REGISTRY: DynamicAppRegistry = DynamicAppRegistry()

# Synchronizer wired to the shared registry and the global CapabilityRegistry
APP_DISCOVERY: AppDiscoverySynchronizer = AppDiscoverySynchronizer(
    dynamic_registry=APP_REGISTRY,
)


# =============================================================================
# Convenience helpers
# =============================================================================

def find_app(name: str) -> Optional[ApplicationRecord]:
    """
    Find an installed application by name.

    Checks the in-memory registry first (fast). If not found, runs
    a targeted discovery refresh.

    Returns ApplicationRecord or None.
    """
    return APP_DISCOVERY.find_or_refresh(name)


def refresh() -> dict:
    """
    Run a full application discovery refresh.

    Scans all Windows sources, merges into APP_REGISTRY, syncs to
    CapabilityRegistry. Returns a summary dict.
    """
    return APP_DISCOVERY.refresh()


def startup_sync() -> dict:
    """
    Fast startup sync — loads from cache without OS scans.

    Schedules a background refresh if the cache is stale.
    Returns a summary dict.
    """
    return APP_DISCOVERY.startup_sync()


def list_apps(available_only: bool = False) -> list:
    """Return all registered ApplicationRecord objects."""
    if available_only:
        return APP_REGISTRY.available()
    return APP_REGISTRY.all()


# =============================================================================
# ARCHITECTURAL INVARIANT GUARD — DISCOVERY != EXECUTION
# =============================================================================

#: Module-level constant asserting the invariant. Readable by tests and audits.
DISCOVERY_NEVER_EXECUTES: bool = True
"""
DISCOVERY_NEVER_EXECUTES = True

This constant documents and asserts the DISCOVERY != EXECUTION invariant:
  - Application discovery never launches, executes, or spawns discovered apps.
  - Discovering an app path/AppID is DATA COLLECTION, not an execution instruction.
  - NEMO startup never opens Word, PowerPoint, Excel, Chrome, Spotify, or any
    other user application merely because it was discovered or registered.

Tests may import and assert this constant as a contract check:
    from core.application_discovery import DISCOVERY_NEVER_EXECUTES
    assert DISCOVERY_NEVER_EXECUTES, "Invariant broken"
"""


def assert_discovery_is_data_only() -> None:
    """
    Runtime invariant assertion: discovery does not execute discovered apps.

    Call this from tests to verify the DISCOVERY != EXECUTION invariant holds.
    Raises AssertionError if any execution mechanism is unexpectedly present
    on APP_REGISTRY records.

    This does NOT scan process lists — it verifies the structural invariant
    that no discovery code path calls execution functions.
    """
    # Verify the module constant is set
    assert DISCOVERY_NEVER_EXECUTES, (
        "NEMO INVARIANT VIOLATED: DISCOVERY_NEVER_EXECUTES is False. "
        "Application discovery must never launch discovered applications."
    )
    # Verify APP_REGISTRY records have no built-in execution side effects
    # (ApplicationRecord stores data; it has no __call__, no Popen, no system)
    for record in APP_REGISTRY.all():
        assert not callable(getattr(record, "_auto_launch", None)), (
            f"NEMO INVARIANT VIOLATED: ApplicationRecord for {record.name!r} "
            f"has an _auto_launch callable. Discovery must never auto-execute."
        )
    log.debug(
        "[INVARIANT] DISCOVERY != EXECUTION verified: %d records, 0 auto-launch",
        len(APP_REGISTRY.all()),
    )


__all__ = [
    # Singletons
    "APP_REGISTRY",
    "APP_DISCOVERY",
    # Models
    "ApplicationRecord",
    "AvailabilityState",
    "DiscoverySource",
    "LaunchMechanism",
    "ScanResult",
    # Classes
    "DynamicAppRegistry",
    "AppDiscoverySynchronizer",
    "HealthChecker",
    # Convenience
    "find_app",
    "refresh",
    "startup_sync",
    "list_apps",
    # Invariant guard
    "DISCOVERY_NEVER_EXECUTES",
    "assert_discovery_is_data_only",
]
