"""
core/application_discovery/synchronizer.py
============================================
NEMO Phase 19B -- Application Discovery: Synchronizer

Bridges the DynamicAppRegistry (raw OS-level discovery) with the
CapabilityRegistry (agent-level semantic registry).

Responsibilities:
  1. Run all discovery sources (failure-isolated).
  2. Merge results into DynamicAppRegistry (dedup + availability).
  3. Register newly discovered apps into CapabilityRegistry as generic providers.
  4. Mark/remove stale CapabilityRegistry entries.
  5. Expose refresh(), startup_sync(), and targeted_search() APIs.

Architecture:
  - ApplicationDiscovery (modules/app_discovery.py) continues to work unchanged.
  - DynamicAppRegistry is the new authoritative source of OS-level records.
  - CapabilityRegistry gets enriched with DynamicAppRegistry data.

Performance:
  - startup_sync() loads from cache — fast path (no scan).
  - refresh() runs all sources — called on demand or in background.
  - targeted_search(name) — find one app without full scan.

Security:
  - This module orchestrates data flow only. No execution.
  - All launch paths pass through the existing ActionDispatcher + permission gate.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, List, Optional

from core.application_discovery.models import AvailabilityState

log = logging.getLogger("orbit.application_discovery.synchronizer")


class AppDiscoverySynchronizer:
    """
    Orchestrates application discovery and keeps CapabilityRegistry up-to-date.

    Usage
    -----
        sync = AppDiscoverySynchronizer()
        sync.startup_sync()           # Fast — loads from cache
        sync.refresh()                # Full scan (may take a few seconds)
        info = sync.find_or_refresh("spotify")  # Targeted — fast
    """

    def __init__(
        self,
        dynamic_registry=None,
        capability_registry=None,
        config: Optional[Dict[str, Any]] = None,
    ) -> None:
        # Lazy-import to avoid circular dependencies
        self._dynamic_registry = dynamic_registry
        self._capability_registry = capability_registry
        self._config = config or _default_config()
        self._lock = threading.Lock()
        self._last_refresh: float = 0.0
        self._refresh_thread: Optional[threading.Thread] = None

    # -------------------------------------------------------------------------
    # Public API
    # -------------------------------------------------------------------------

    def startup_sync(self) -> dict:
        """
        Fast startup sync — loads from cache without running OS scans.

        Returns summary dict. Never blocks for more than ~100ms.
        """
        if not self._config.get("enabled", True):
            return {"status": "disabled"}

        t0 = time.perf_counter()
        dyn = self._get_dynamic_registry()

        # Load from cache (no scan)
        loaded = dyn.load_from_cache()

        # Sync loaded records into CapabilityRegistry
        synced = self._sync_to_capability_registry(dyn)

        elapsed = time.perf_counter() - t0
        log.info("[SYNC] Startup sync: %d cached records, %d synced (%.2fs)",
                 loaded, synced, elapsed)

        # Schedule background scan if cache is stale
        if not dyn._cache.is_fresh() and self._config.get("background_refresh", True):
            self._schedule_background_refresh()

        return {
            "status": "ok",
            "cached_records": loaded,
            "synced_to_capability_registry": synced,
            "elapsed_s": elapsed,
        }

    def refresh(self, silent: bool = False) -> dict:
        """
        Full discovery refresh — runs all OS sources, deduplicates, syncs.

        Should be called explicitly (nemo_apps refresh) or in background.
        Never blocks indefinitely — sources have timeouts.
        """
        if not self._config.get("enabled", True):
            return {"status": "disabled"}

        with self._lock:
            t0 = time.perf_counter()
            if not silent:
                log.info("[SYNC] Starting full discovery refresh...")

            dyn = self._get_dynamic_registry()
            cap = self._get_capability_registry()

            # Run all sources
            scan_results = self._run_all_sources()
            all_records = []
            source_stats: Dict[str, Any] = {}
            for result in scan_results:
                source_stats[result.source.value] = {
                    "success": result.success,
                    "apps_found": result.apps_found,
                    "error": result.error,
                    "duration_s": round(result.duration_s, 2),
                }
                all_records.extend(result.records)

            # Also pull from existing modules/app_discovery.py
            legacy_records = self._pull_legacy_discovery()
            all_records.extend(legacy_records)

            # Merge into DynamicAppRegistry
            merge_stats = dyn.merge_scan_results(all_records)

            # Detect removals (mark unavailable)
            removed = dyn.detect_removals(all_records)

            # Verify stale entries
            if self._config.get("verify_stale_entries", True):
                dyn.verify_all_stale()

            # Persist
            dyn.save()
            self._last_refresh = time.time()

            # Sync into CapabilityRegistry
            synced = self._sync_to_capability_registry(dyn)

            elapsed = time.perf_counter() - t0
            if not silent:
                log.info("[SYNC] Refresh complete: %d total, +%d new, ~%d updated, "
                         "%d marked unavailable, %d synced (%.2fs)",
                         len(dyn), merge_stats["added"], merge_stats["updated"],
                         len(removed), synced, elapsed)

            return {
                "status": "ok",
                "total_records": len(dyn),
                "added": merge_stats["added"],
                "updated": merge_stats["updated"],
                "unchanged": merge_stats["unchanged"],
                "removed_stale": len(removed),
                "synced_to_capability_registry": synced,
                "sources": source_stats,
                "elapsed_s": round(elapsed, 2),
            }

    def find_or_refresh(self, name: str) -> Optional[Any]:
        """
        Try to find an app by name. If not in cache, run targeted discovery.

        Returns ApplicationRecord or None.
        Flow:
          registry lookup → found? return
          not found → targeted refresh → found? register + return
          still not found → return None
        """
        dyn = self._get_dynamic_registry()

        # 1. Check DynamicAppRegistry first
        record = dyn.find_by_name(name)
        if record and record.is_available():
            return record

        # 2. Check legacy DISCOVERY singleton
        try:
            from modules.app_discovery import DISCOVERY
            entry = DISCOVERY.search_app(name)
            if entry:
                record = self._legacy_entry_to_record(name, entry)
                dyn.register(record)
                dyn.save()
                log.info("[SYNC] Found %r via legacy DISCOVERY, registered", name)
                return record
        except Exception as exc:
            log.debug("[SYNC] Legacy DISCOVERY lookup failed for %r: %s", name, exc)

        # 3. Targeted scan: Windows Registry only (fast)
        try:
            from core.application_discovery.sources import WindowsRegistrySource
            result = WindowsRegistrySource().scan()
            for rec in result.records:
                dyn.register(rec)
            from core.application_discovery.normalizer import normalize_name
            after = dyn.find_by_name(name)
            if after:
                dyn.save()
                return after
        except Exception as exc:
            log.debug("[SYNC] Targeted registry scan failed: %s", exc)

        return None

    def get_record(self, name: str) -> Optional[Any]:
        """Return the best ApplicationRecord for a name (cache only, no scan)."""
        return self._get_dynamic_registry().find_by_name(name)

    # -------------------------------------------------------------------------
    # Internal: source orchestration
    # -------------------------------------------------------------------------

    def _run_all_sources(self) -> list:
        """
        Run all discovery sources independently (failure-isolated).

        Each source exception is caught and converted to a failed ScanResult.
        """
        from core.application_discovery.sources import (
            WindowsRegistrySource,
            StartMenuSource,
            UWPStoreSource,
            PathExeSource,
        )
        from core.application_discovery.models import ScanResult, DiscoverySource

        sources = [
            ("WindowsRegistry", WindowsRegistrySource()),
            ("StartMenu",       StartMenuSource()),
            ("UWPStore",        UWPStoreSource()),
            ("PathExe",         PathExeSource()),
        ]

        results = []
        for source_name, source_obj in sources:
            try:
                result = source_obj.scan()
                results.append(result)
                log.debug("[SYNC] %s: %d apps, success=%s",
                          source_name, result.apps_found, result.success)
            except Exception as exc:
                log.warning("[SYNC] Source %s crashed (non-critical): %s", source_name, exc)
                # Return a failed result so the rest continue
                from core.application_discovery.models import DiscoverySource as DS
                mapping = {
                    "WindowsRegistry": DS.WIN_REGISTRY,
                    "StartMenu":       DS.START_MENU,
                    "UWPStore":        DS.UWP_STORE,
                    "PathExe":         DS.PATH_EXE,
                }
                results.append(ScanResult(
                    source=mapping.get(source_name, DS.PATH_EXE),
                    success=False,
                    error=str(exc),
                ))

        return results

    def _pull_legacy_discovery(self) -> list:
        """
        Import existing modules/app_discovery.DISCOVERY and convert its entries
        into ApplicationRecord objects.
        """
        from core.application_discovery.models import (
            ApplicationRecord, AvailabilityState, DiscoverySource, LaunchMechanism,
        )
        from core.application_discovery.normalizer import make_app_id, normalize_name
        import time

        records = []
        try:
            from modules.app_discovery import DISCOVERY
            for key, entry in DISCOVERY.registry.items():
                rec = self._legacy_entry_to_record(
                    entry.get("display", key), entry, key
                )
                if rec:
                    records.append(rec)
        except Exception as exc:
            log.debug("[SYNC] Legacy pull failed: %s", exc)
        return records

    def _legacy_entry_to_record(self, name: str, entry: dict, key: str = "") -> Optional[Any]:
        """Convert a legacy apps_registry.json entry to ApplicationRecord."""
        from core.application_discovery.models import (
            ApplicationRecord, AvailabilityState, DiscoverySource, LaunchMechanism,
        )
        from core.application_discovery.normalizer import make_app_id, normalize_name
        import time

        try:
            display = entry.get("display", name) or name
            etype = entry.get("type", "")
            path = entry.get("path", "")
            appid = entry.get("appid", "")

            norm = normalize_name(display)
            app_id = make_app_id(display)
            if not app_id:
                app_id = make_app_id(key or name)

            if etype == "uwp":
                return ApplicationRecord(
                    id=app_id,
                    name=display,
                    normalized_name=norm,
                    app_user_model_id=appid,
                    launch_command=f"shell:AppsFolder\\{appid}" if appid else "",
                    source=DiscoverySource.UWP_STORE,
                    launch_mechanism=LaunchMechanism.UWP_APPID,
                    availability=AvailabilityState.UNKNOWN,
                    aliases=[norm, app_id.replace("_", " "), key],
                    metadata={"legacy_key": key},
                )
            elif etype in ("exe", "fixed"):
                from pathlib import Path
                return ApplicationRecord(
                    id=app_id,
                    name=display,
                    normalized_name=norm,
                    executable=Path(path).name if path else "",
                    executable_path=path.replace("\\", "/"),
                    launch_command=path.replace("\\", "/"),
                    source=DiscoverySource.PATH_EXE,
                    launch_mechanism=LaunchMechanism.EXE_PATH,
                    availability=AvailabilityState.UNKNOWN,
                    aliases=[norm, app_id.replace("_", " "), key],
                    metadata={"legacy_key": key},
                )
            elif etype == "lnk":
                return ApplicationRecord(
                    id=app_id,
                    name=display,
                    normalized_name=norm,
                    launch_command=path.replace("\\", "/"),
                    source=DiscoverySource.START_MENU,
                    launch_mechanism=LaunchMechanism.LNK_SHORTCUT,
                    availability=AvailabilityState.UNKNOWN,
                    aliases=[norm, app_id.replace("_", " "), key],
                    metadata={"legacy_key": key, "lnk_path": path},
                )
        except Exception as exc:
            log.debug("[SYNC] Could not convert legacy entry %r: %s", name, exc)
        return None

    # -------------------------------------------------------------------------
    # Internal: CapabilityRegistry sync
    # -------------------------------------------------------------------------

    def _sync_to_capability_registry(self, dyn) -> int:
        """
        Register discovered apps into CapabilityRegistry as generic providers.

        Only registers apps that are AVAILABLE or UNKNOWN (not explicitly unavailable).
        Returns number of apps synced.
        """
        cap = self._get_capability_registry()
        synced = 0
        for record in dyn.all():
            if record.availability == AvailabilityState.UNAVAILABLE:
                continue  # Don't register stale apps
            try:
                self._register_in_capability_registry(cap, record)
                synced += 1
            except Exception as exc:
                log.debug("[SYNC] Failed to sync %s to CapabilityRegistry: %s",
                          record.id, exc)
        return synced

    def _register_in_capability_registry(self, cap, record) -> None:
        """Register a single ApplicationRecord as a generic provider."""
        from core.application_agent.application import ApplicationInfo, AutomationMethod
        from core.application_agent.application import ComputerCapability
        from core.application_discovery.models import LaunchMechanism

        # Build ApplicationInfo for CapabilityRegistry
        # Skip if already registered with non-generic (specialized) entry
        existing = cap.get(record.id)
        if existing and not existing.is_generic:
            # Enrich existing with resolved path
            if record.executable_path:
                new_meta = {**existing.metadata, "resolved_path": record.executable_path}
                import dataclasses
                cap.register(dataclasses.replace(existing, metadata=new_meta))
            return  # Don't overwrite specialized adapters

        # Determine automation methods from launch mechanism
        if record.launch_mechanism == LaunchMechanism.EXE_PATH:
            methods = [AutomationMethod.GUI, AutomationMethod.CLI, AutomationMethod.VISION]
        elif record.launch_mechanism == LaunchMechanism.UWP_APPID:
            methods = [AutomationMethod.GUI, AutomationMethod.VISION]
        else:
            methods = [AutomationMethod.GUI, AutomationMethod.VISION]

        from core.application_agent.registry import _GENERIC_APP_CAPABILITIES
        info = ApplicationInfo(
            application_id=record.id,
            display_name=record.name,
            aliases=list(set(record.aliases + [record.normalized_name])),
            capabilities=_GENERIC_APP_CAPABILITIES,
            automation_methods=methods,
            adapter_class_path="core.application_agent.adapters.generic.GenericAdapter",
            executable_hints=[record.executable] if record.executable else [record.id],
            trust_level="user",
            is_generic=True,
            metadata={
                "executable_path": record.executable_path,
                "app_user_model_id": record.app_user_model_id,
                "launch_command": record.launch_command,
                "source": record.source.value,
                "publisher": record.publisher,
                "version": record.version,
            },
        )
        cap.register(info, capability_score=25)

    # -------------------------------------------------------------------------
    # Background refresh
    # -------------------------------------------------------------------------

    def _schedule_background_refresh(self) -> None:
        """Launch a background thread to refresh the registry."""
        if self._refresh_thread and self._refresh_thread.is_alive():
            return  # Already running
        t = threading.Thread(
            target=self._background_refresh_worker,
            daemon=True,
            name="nemo-app-discovery-refresh",
        )
        self._refresh_thread = t
        t.start()
        log.debug("[SYNC] Background refresh scheduled")

    def _background_refresh_worker(self) -> None:
        try:
            self.refresh(silent=True)
        except Exception as exc:
            log.warning("[SYNC] Background refresh error: %s", exc)

    # -------------------------------------------------------------------------
    # Singletons
    # -------------------------------------------------------------------------

    def _get_dynamic_registry(self):
        if self._dynamic_registry is None:
            from core.application_discovery.registry import DynamicAppRegistry
            self._dynamic_registry = DynamicAppRegistry()
        return self._dynamic_registry

    def _get_capability_registry(self):
        if self._capability_registry is None:
            from core.application_agent.registry import CAPABILITY_REGISTRY
            self._capability_registry = CAPABILITY_REGISTRY
        return self._capability_registry


# =============================================================================
# Config helpers
# =============================================================================

def _default_config() -> dict:
    return {
        "enabled": True,
        "startup_scan": True,
        "background_refresh": True,
        "cache_ttl_seconds": 300,
        "verify_stale_entries": True,
        "filesystem_scan_enabled": False,  # No unrestricted C:\ scan
    }


def _load_config() -> dict:
    """Load discovery config from NEMO config file (with fallback to defaults)."""
    config = _default_config()
    try:
        import json
        from pathlib import Path
        cfg_path = Path(__file__).resolve().parent.parent.parent / "config" / "app_discovery.json"
        if cfg_path.exists():
            with open(cfg_path, encoding="utf-8") as fh:
                overrides = json.load(fh)
            config.update(overrides)
    except Exception:
        pass
    return config
