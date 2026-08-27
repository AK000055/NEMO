#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/nemo_apps.py
======================
NEMO Phase 19B -- Application Discovery Diagnostics

Usage:
  python scripts/nemo_apps.py              # list discovered apps
  python scripts/nemo_apps.py refresh     # run full discovery scan
  python scripts/nemo_apps.py doctor      # verify stale entries
  python scripts/nemo_apps.py find <name> # look up a specific app
  python scripts/nemo_apps.py stats       # show registry statistics

Exit codes:
  0 = success
  1 = error

Output is ASCII-safe (no Unicode arrows/emoji) for Windows cp1252 compatibility.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

# Ensure UTF-8 output on Windows
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _import_discovery():
    """Import with helpful error on failure."""
    try:
        from core.application_discovery import APP_REGISTRY, APP_DISCOVERY, find_app, refresh
        from core.application_discovery.models import AvailabilityState
        return APP_REGISTRY, APP_DISCOVERY, find_app, refresh, AvailabilityState
    except ImportError as exc:
        print(f"[ERROR] Could not import NEMO application discovery: {exc}")
        sys.exit(1)


def cmd_list(args: list) -> int:
    """List all discovered applications."""
    APP_REGISTRY, APP_DISCOVERY, find_app, _refresh, AvailabilityState = _import_discovery()

    # Load cache on first run
    APP_REGISTRY.load_from_cache()

    # Filter flags
    available_only = "--available" in args
    source_filter = None
    for arg in args:
        if arg.startswith("--source="):
            source_filter = arg.split("=", 1)[1]

    records = APP_REGISTRY.all()
    if available_only:
        records = [r for r in records if r.is_available()]
    if source_filter:
        records = [r for r in records if r.source.value == source_filter]

    if not records:
        print("No applications registered. Run: python scripts/nemo_apps.py refresh")
        return 0

    print()
    print(f"  {'Name':<40} {'Avail':<12} {'Source':<15} {'Launch':<15} {'Version'}")
    print(f"  {'-'*40} {'-'*12} {'-'*15} {'-'*15} {'-'*10}")
    for rec in records:
        avail = rec.availability.value
        launch = rec.launch_mechanism.value.replace("_", " ")
        version = rec.version[:10] if rec.version else "-"
        name = rec.name[:39]
        print(f"  {name:<40} {avail:<12} {rec.source.value:<15} {launch:<15} {version}")

    print()
    stats = APP_REGISTRY.stats()
    print(f"  Total: {stats['total']} | Available: {stats['available']} | "
          f"Unavailable: {stats['unavailable']} | Unknown: {stats['unknown']}")
    print()
    return 0


def cmd_refresh(args: list) -> int:
    """Run full discovery refresh."""
    APP_REGISTRY, APP_DISCOVERY, find_app, _refresh, AvailabilityState = _import_discovery()

    print()
    print("[NEMO] Running application discovery refresh...")
    print("[NEMO] This may take 10-30 seconds...")
    print()

    t0 = time.perf_counter()
    result = APP_DISCOVERY.refresh()
    elapsed = time.perf_counter() - t0

    print(f"[NEMO] Refresh complete ({elapsed:.1f}s):")
    print(f"  Total records   : {result.get('total_records', 0)}")
    print(f"  Newly found     : {result.get('added', 0)}")
    print(f"  Updated         : {result.get('updated', 0)}")
    print(f"  Marked stale    : {result.get('removed_stale', 0)}")
    print()

    sources = result.get("sources", {})
    if sources:
        print("  Source results:")
        for src_name, src_stats in sources.items():
            status = "[OK]  " if src_stats["success"] else "[FAIL]"
            apps = src_stats.get("apps_found", 0)
            dur = src_stats.get("duration_s", 0)
            err = f" -- {src_stats['error'][:60]}" if not src_stats["success"] else ""
            print(f"    {status} {src_name:<20} {apps:4d} apps  ({dur:.2f}s){err}")
    print()
    return 0


def cmd_doctor(args: list) -> int:
    """Verify stale entries by checking launch mechanisms."""
    APP_REGISTRY, APP_DISCOVERY, find_app, _refresh, AvailabilityState = _import_discovery()

    print()
    print("[NEMO] Running availability verification (doctor mode)...")
    APP_REGISTRY.load_from_cache()

    t0 = time.perf_counter()
    results = APP_REGISTRY.verify_all_stale()
    elapsed = time.perf_counter() - t0

    now_available = sum(1 for s in results.values() if s == AvailabilityState.AVAILABLE)
    now_unavailable = sum(1 for s in results.values() if s == AvailabilityState.UNAVAILABLE)
    now_unknown = sum(1 for s in results.values() if s == AvailabilityState.UNKNOWN)

    print(f"[NEMO] Doctor complete ({elapsed:.1f}s): {len(results)} records verified")
    print(f"  Available   : {now_available}")
    print(f"  Unavailable : {now_unavailable}")
    print(f"  Unknown     : {now_unknown}")

    unavailable = [r for r in APP_REGISTRY.unavailable()]
    if unavailable:
        print()
        print("  Unavailable apps (stale/uninstalled):")
        for rec in unavailable[:20]:
            reason = rec.metadata.get("unavailable_reason", "")
            print(f"    [STALE] {rec.name:<40} ({rec.source.value})"
                  + (f" -- {reason}" if reason else ""))

    print()
    return 0


def cmd_find(args: list) -> int:
    """Find a specific application."""
    if not args:
        print("[ERROR] Usage: nemo_apps.py find <application name>")
        return 1

    APP_REGISTRY, APP_DISCOVERY, find_app, _refresh, AvailabilityState = _import_discovery()
    APP_REGISTRY.load_from_cache()

    name = " ".join(args)
    print()
    print(f"[NEMO] Searching for: {name!r}")

    record = APP_DISCOVERY.find_or_refresh(name)
    if record is None:
        print(f"[NOT FOUND] No application matching {name!r}")
        print("[TIP] Run 'python scripts/nemo_apps.py refresh' to update the registry")
        return 1

    print()
    print(f"  Name             : {record.name}")
    print(f"  ID               : {record.id}")
    print(f"  Availability     : {record.availability.value}")
    print(f"  Source           : {record.source.value}")
    print(f"  Launch mechanism : {record.launch_mechanism.value}")
    print(f"  Launch target    : {record.best_launch_target()}")
    print(f"  Publisher        : {record.publisher or '-'}")
    print(f"  Version          : {record.version or '-'}")
    print(f"  Install location : {record.install_location or '-'}")
    print(f"  Aliases          : {', '.join(record.aliases[:5]) or '-'}")
    print()
    return 0


def cmd_stats(args: list) -> int:
    """Show registry statistics."""
    APP_REGISTRY, APP_DISCOVERY, find_app, _refresh, AvailabilityState = _import_discovery()
    APP_REGISTRY.load_from_cache()

    stats = APP_REGISTRY.stats()
    cache_stats = APP_REGISTRY._cache.stats()

    print()
    print("[NEMO] Application Discovery Statistics")
    print(f"  Total records   : {stats['total']}")
    print(f"  Available       : {stats['available']}")
    print(f"  Unavailable     : {stats['unavailable']}")
    print(f"  Unknown         : {stats['unknown']}")
    print(f"  Alias entries   : {stats['aliases']}")
    print()
    print("  Cache:")
    print(f"    Path     : {cache_stats['path']}")
    print(f"    Exists   : {cache_stats['exists']}")
    age = cache_stats['age_seconds']
    if age == float('inf'):
        age_str = "N/A"
    elif age < 60:
        age_str = f"{age:.0f}s"
    elif age < 3600:
        age_str = f"{age/60:.1f}m"
    else:
        age_str = f"{age/3600:.1f}h"
    print(f"    Age      : {age_str}")
    print(f"    Fresh    : {cache_stats['is_fresh']}")
    print(f"    TTL      : {cache_stats['ttl_seconds']}s")
    print()
    return 0


def main() -> int:
    args = sys.argv[1:]
    command = args[0].lower() if args else "list"
    rest = args[1:]

    commands = {
        "list":    cmd_list,
        "refresh": cmd_refresh,
        "doctor":  cmd_doctor,
        "find":    cmd_find,
        "stats":   cmd_stats,
    }

    if command in ("-h", "--help", "help"):
        print(__doc__)
        return 0

    handler = commands.get(command)
    if handler is None:
        print(f"[ERROR] Unknown command: {command!r}")
        print("Commands: list, refresh, doctor, find <name>, stats")
        return 1

    return handler(rest)


if __name__ == "__main__":
    sys.exit(main())
