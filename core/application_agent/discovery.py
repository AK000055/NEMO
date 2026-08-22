"""
core/application_agent/discovery.py
======================================
NEMO Phase 18 -- Application Agent: Discovery Bridge

Bridges modules.app_discovery.DISCOVERY (the dynamic OS-level scanner) with
ApplicationRegistry (the agent-level semantic registry).

Responsibilities:
  - Enrich ApplicationRegistry entries with discovered executable paths
  - Confirm whether a registered application is actually installed
  - Add discovered apps not in the registry as GenericAdapter entries
  - Provide refresh capability
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

log = logging.getLogger("orbit.application_agent.discovery")


def enrich_registry_from_discovery(
    registry: "ApplicationRegistry",  # type: ignore[name-defined]
    discovery: Optional[Any] = None,
) -> int:
    """
    Enrich the ApplicationRegistry with paths from ApplicationDiscovery.

    Calls DISCOVERY.search_app() for each registered application and stores
    the resolved executable path in metadata["resolved_path"].

    Parameters
    ----------
    registry : ApplicationRegistry
        The agent's semantic registry to enrich.
    discovery : ApplicationDiscovery, optional
        The OS-level discovery singleton.  If None, imports DISCOVERY.

    Returns
    -------
    int
        Number of applications successfully resolved.
    """
    if discovery is None:
        try:
            from modules.app_discovery import DISCOVERY as _disc
            discovery = _disc
        except ImportError:
            log.warning("[DISCOVERY] modules.app_discovery not available -- skipping enrichment")
            return 0

    resolved = 0
    for info in registry.list_all():
        # Try each executable hint
        path_found = None
        for hint in (info.executable_hints or []):
            entry = discovery.search_app(hint)
            if entry:
                path_found = entry.get("path") or entry.get("appid")
                break

        # Fall back to application_id and display_name
        if not path_found:
            entry = discovery.search_app(info.application_id)
            if not entry:
                entry = discovery.search_app(info.display_name)
            if entry:
                path_found = entry.get("path") or entry.get("appid")

        if path_found:
            # Store resolved path in metadata (read-only copy pattern via re-register)
            new_meta = {**info.metadata, "resolved_path": path_found}
            from dataclasses import replace
            from core.application_agent.application import ApplicationInfo
            enriched = ApplicationInfo(
                application_id=info.application_id,
                display_name=info.display_name,
                aliases=info.aliases,
                capabilities=info.capabilities,
                automation_methods=info.automation_methods,
                adapter_class_path=info.adapter_class_path,
                executable_hints=info.executable_hints,
                requires_office=info.requires_office,
                trust_level=info.trust_level,
                metadata=new_meta,
            )
            registry.register(enriched)
            resolved += 1
            log.debug("[DISCOVERY] Resolved %s -> %s", info.application_id, path_found)

    log.info("[DISCOVERY] Enriched %d/%d applications", resolved, len(registry))
    return resolved


def is_application_installed(
    application_id: str,
    registry: "ApplicationRegistry",  # type: ignore[name-defined]
    discovery: Optional[Any] = None,
) -> bool:
    """
    Return True if the application appears to be installed on this system.

    Uses:
      1. metadata["resolved_path"] if enrichment has already run
      2. DISCOVERY.search_app() as fallback
    """
    info = registry.get(application_id)
    if info is None:
        return False

    # Already enriched?
    if info.metadata.get("resolved_path"):
        return True

    # Try live discovery
    if discovery is None:
        try:
            from modules.app_discovery import DISCOVERY as _disc
            discovery = _disc
        except ImportError:
            return False

    for hint in (info.executable_hints or [application_id, info.display_name]):
        entry = discovery.search_app(hint)
        if entry:
            return True

    return False
