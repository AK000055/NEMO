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
]
