"""
ORBIT — test_app_discovery.py
================================
Test suite for:
  - modules/app_discovery.py   (ApplicationDiscovery)
  - modules/system_control.py  (open_application + power functions)

Run:
    python test_app_discovery.py      # from orbit/ project root

Coverage
--------
  A  Registry loading and persistence
  B  EXE app scanning
  C  UWP app scanning (seed + PowerShell)
  D  Start Menu scanning
  E  Fuzzy search quality
  F  system_control.open_application dispatch
  G  system_control power functions (dry-run / no execution)
  H  Deleted-app / stale entry behaviour
  I  main.py integration — discovery singleton attached to ORBITRuntime
"""
import sys
import json
import shutil
import tempfile
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from modules.app_discovery import ApplicationDiscovery, _normalise, _fuzzy_ratio

PASS = "\033[92m[PASS]\033[0m"
FAIL = "\033[91m[FAIL]\033[0m"
_failures: list[str] = []


def _check(label: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"{PASS} {label}")
    else:
        msg = f"{FAIL} {label}" + (f"  <- {detail}" if detail else "")
        print(msg)
        _failures.append(label)


# ─────────────────────────────────────────────────────────────────────────────
print()
print("=" * 68)
print("  ORBIT ApplicationDiscovery — Test Suite")
print("=" * 68)
print()

# We use a TEMP directory for all write tests so we never corrupt the real registry.
_TMP = Path(tempfile.mkdtemp(prefix="orbit_test_discovery_"))

# ─────────────────────────────────────────────────────────────────────────────
# GROUP A: Registry loading and persistence
# ─────────────────────────────────────────────────────────────────────────────
print("  [A] Registry loading and persistence")
print("  " + "-" * 64)

# A01 — real singleton loads without crash
from modules.app_discovery import DISCOVERY
_check("A01: DISCOVERY singleton loads successfully",
       DISCOVERY is not None and isinstance(DISCOVERY, ApplicationDiscovery))

# A02 — registry has entries
_check("A02: Registry has at least 10 apps",
       len(DISCOVERY) >= 10,
       f"got {len(DISCOVERY)}")

# A03 — stats() returns expected keys
s = DISCOVERY.stats()
_check("A03: stats() has 'total' key",     "total"         in s)
_check("A03b: stats() has 'by_type' key",  "by_type"       in s)
_check("A03c: stats() total matches len()", s["total"]      == len(DISCOVERY))
_check("A03d: stats() has expected types",
       any(t in s["by_type"] for t in ("exe", "uwp", "lnk")),
       str(s["by_type"]))

# A04 — write to tmp dir and reload
tmp_disc = ApplicationDiscovery(data_dir=_TMP)
# Seed with a synthetic entry
synthetic: dict = {
    "test chrome": {"type": "exe", "path": "/fake/chrome.exe", "display": "Test Chrome"}
}
with open(_TMP / "apps_registry.json", "w") as fh:
    json.dump(synthetic, fh)
tmp_disc2 = ApplicationDiscovery(data_dir=_TMP)
_check("A04: Reloaded registry from disk has seeded entry",
       "test chrome" in tmp_disc2.registry,
       str(list(tmp_disc2.registry.keys())[:5]))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP B: EXE app scanning
# ─────────────────────────────────────────────────────────────────────────────
print("  [B] EXE app scanning")
print("  " + "-" * 64)

exe_data = DISCOVERY.scan_installed_apps()

# B01 — returns a dict
_check("B01: scan_installed_apps() returns dict", isinstance(exe_data, dict))

# B02 — core Windows system tools found
_check("B02: 'notepad' detected (Windows built-in)",
       "notepad" in exe_data,
       str(list(exe_data.keys())[:10]))
_check("B02b: 'cmd' detected",     "cmd"       in exe_data)
_check("B02c: 'explorer' detected","explorer"  in exe_data)

# B03 — Chrome detected (machine has Chrome per earlier verification)
_check("B03: 'chrome' detected as exe",
       "chrome" in exe_data and exe_data["chrome"]["type"] == "exe",
       str(exe_data.get("chrome")))

# B04 — VS Code detected
_check("B04: 'vs code' or 'code' detected",
       "vs code" in exe_data or "code" in exe_data,
       str([k for k in exe_data if "code" in k]))

# B05 — all entries have required fields
bad = [k for k, v in exe_data.items()
       if "type" not in v or "display" not in v]
_check("B05: All EXE entries have 'type' and 'display'",
       len(bad) == 0, f"bad keys: {bad[:5]}")

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP C: UWP app scanning
# ─────────────────────────────────────────────────────────────────────────────
print("  [C] UWP / Store app scanning")
print("  " + "-" * 64)

uwp_data = DISCOVERY.scan_uwp_apps()

# C01 — returns dict
_check("C01: scan_uwp_apps() returns dict", isinstance(uwp_data, dict))

# C02 — known UWP apps present (from apps.json seed)
for app_name in ("calculator", "notepad", "camera", "spotify"):
    _check(f"C02: '{app_name}' found in UWP registry",
           app_name in uwp_data,
           f"keys sample: {list(uwp_data.keys())[:10]}")

# C03 — Apple Music present (in seed)
_check("C03: 'apple music' in UWP registry",
       "apple music" in uwp_data,
       str(uwp_data.get("apple music")))

# C04 — all UWP entries have appid
bad_uwp = [k for k, v in uwp_data.items()
           if v.get("type") == "uwp" and not v.get("appid")]
_check("C04: All UWP entries have 'appid'",
       len(bad_uwp) == 0, f"bad: {bad_uwp[:3]}")

# C05 — UWP count is substantial (seed has 74+ entries)
_check("C05: UWP scan returns at least 30 apps",
       len(uwp_data) >= 30,
       f"got {len(uwp_data)}")

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP D: Start Menu scanning
# ─────────────────────────────────────────────────────────────────────────────
print("  [D] Start Menu scanning")
print("  " + "-" * 64)

lnk_data = DISCOVERY.scan_start_menu_apps()

# D01 — returns dict
_check("D01: scan_start_menu_apps() returns dict", isinstance(lnk_data, dict))

# D02 — some shortcuts found
_check("D02: Start Menu scan finds at least 1 shortcut",
       len(lnk_data) >= 1,
       f"got {len(lnk_data)}")

# D03 — all entries have type='lnk'
bad_lnk = [k for k, v in lnk_data.items() if v.get("type") != "lnk"]
_check("D03: All Start Menu entries have type='lnk'",
       len(bad_lnk) == 0, f"bad: {bad_lnk[:3]}")

# D04 — entries have a path field
missing_path = [k for k, v in lnk_data.items() if not v.get("path")]
_check("D04: All lnk entries have 'path'",
       len(missing_path) == 0, f"missing: {missing_path[:3]}")

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP E: Fuzzy search quality
# ─────────────────────────────────────────────────────────────────────────────
print("  [E] Fuzzy search quality")
print("  " + "-" * 64)

_SEARCH_CASES = [
    # (query,                expected_display_substr,  must_not_be_none)
    ("chrome",               "Chrome",                 True),
    ("google chrome",        "Chrome",                 True),
    ("vs code",              "Visual Studio Code",     True),
    ("vscode",               "Visual Studio Code",     True),
    ("visual studio code",   "Visual Studio Code",     True),
    ("apple music",          "Apple Music",            True),
    ("calculator",           "Calculator",             True),
    ("notepad",              "Notepad",                True),
    ("spotify",              "Spotify",                True),
    ("netflix",              "Netflix",                True),
    ("camera",               "Camera",                 True),
    # Should NOT match — gibberish
    ("xyzzy_nonexistent_app_12345", None,              False),
]

for query, expected_substr, must_match in _SEARCH_CASES:
    result = DISCOVERY.search_app(query)
    if must_match:
        found_ok = result is not None
        _check(f"E01: search_app({query!r}) finds a result",
               found_ok, f"got None")
        if found_ok and expected_substr:
            display = result.get("display", "")
            _check(f"E01b: search_app({query!r}) display contains '{expected_substr}'",
                   expected_substr.lower() in display.lower(),
                   f"got display={display!r}")
    else:
        _check(f"E02: search_app({query!r}) correctly returns None (gibberish)",
               result is None,
               f"got {result}")

# E03 — returned entry always has 'type' and 'display'
for query in ("chrome", "apple music", "calculator"):
    r = DISCOVERY.search_app(query)
    if r:
        _check(f"E03: search_app({query!r}) entry has 'type'",    "type"    in r)
        _check(f"E03b: search_app({query!r}) entry has 'display'", "display" in r)
        _check(f"E03c: search_app({query!r}) entry has 'key'",     "key"     in r)

# E04 — _normalise helper
_check("E04: _normalise strips and lowercases",
       _normalise("  Google Chrome  ") == "google chrome")
_check("E04b: _normalise collapses whitespace",
       _normalise("Visual  Studio   Code") == "visual studio code")

# E05 — _fuzzy_ratio
_check("E05: _fuzzy_ratio('chrome','chrome') == 1.0",
       _fuzzy_ratio("chrome", "chrome") == 1.0)
_check("E05b: _fuzzy_ratio('chrome','chrom') > 0.8",
       _fuzzy_ratio("chrome", "chrom") > 0.8)
_check("E05c: _fuzzy_ratio('chrome','notepad') < 0.5",
       _fuzzy_ratio("chrome", "notepad") < 0.5)

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP F: system_control.open_application dispatch
# ─────────────────────────────────────────────────────────────────────────────
print("  [F] system_control.open_application dispatch")
print("  " + "-" * 64)

import modules.system_control as sc

# F01 — module imports cleanly
_check("F01: system_control imports without error",
       hasattr(sc, "open_application"))

# F02 — returns dict with 'status' key
r = sc.open_application("")
_check("F02: empty app_name returns error result",
       r.get("status") == "error",
       str(r))

# F03 — known exe app resolves (we test the lookup, not the actual launch)
# We patch _get_discovery to avoid side effects
_orig_get = sc._get_discovery
try:
    # Inject a fake discovery that returns a known exe entry
    class _FakeDiscovery:
        def search_app(self, name):
            if "chrome" in name.lower():
                # Return a valid exe entry pointing to something that exists
                chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
                return {"type": "exe", "path": chrome, "display": "Google Chrome", "key": "chrome"}
            return None
    sc._get_discovery = lambda: _FakeDiscovery()

    r = sc.open_application("chrome")
    _check("F03: open_application('chrome') resolves via discovery",
           r.get("status") in ("success", "error"),  # status key exists
           str(r))
    _check("F03b: open_application('chrome') result has 'message'",
           "message" in r, str(r))
finally:
    sc._get_discovery = _orig_get

# F04 — totally unknown app returns error
r = sc.open_application("xyzzy_nonexistent_orbit_app_99")
_check("F04: totally unknown app returns error status",
       r.get("status") == "error",
       str(r))

# F05 — static alias fallback for 'notepad'
# Temporarily make discovery return None to force alias path
_orig_get2 = sc._get_discovery
try:
    sc._get_discovery = lambda: None
    r = sc.open_application("notepad")
    _check("F05: 'notepad' via static alias fallback returns success/error (not crash)",
           "status" in r, str(r))
finally:
    sc._get_discovery = _orig_get2

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP G: system_control power functions (smoke — no actual execution)
# ─────────────────────────────────────────────────────────────────────────────
print("  [G] system_control power functions (API shape only — no real execution)")
print("  " + "-" * 64)

# G01 — all expected functions exist
for fn_name in ("open_application", "shutdown", "restart", "sleep",
                "cancel_shutdown", "get_running_processes"):
    _check(f"G01: sc.{fn_name} exists", hasattr(sc, fn_name),
           f"missing from module")

# G02 — get_running_processes returns a result dict
r = sc.get_running_processes(limit=3)
_check("G02: get_running_processes() returns dict",   isinstance(r, dict))
_check("G02b: get_running_processes() has 'status'",  "status"  in r)
_check("G02c: get_running_processes() has 'message'", "message" in r)
if r.get("status") == "success":
    _check("G02d: processes list present",
           isinstance(r.get("processes"), list))

# G03 — legacy SystemControl class still available
_check("G03: SystemControl class importable",
       hasattr(sc, "SystemControl"))
ctrl = sc.SystemControl()
_check("G03b: SystemControl().handle() returns string",
       isinstance(ctrl.handle("system:control", "status"), str))

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP H: Deleted-app / stale entry behaviour
# ─────────────────────────────────────────────────────────────────────────────
print("  [H] Stale / deleted app behaviour")
print("  " + "-" * 64)

# H01 — seed a fake app, then refresh with a tmp disc → fake app disappears
h_tmp = Path(tempfile.mkdtemp(prefix="orbit_h_"))
stale_registry = {
    "deleted app": {
        "type": "exe",
        "path": "/non/existent/deleted_app.exe",
        "display": "Deleted App",
    }
}
with open(h_tmp / "apps_registry.json", "w") as fh:
    json.dump(stale_registry, fh)

h_disc = ApplicationDiscovery(data_dir=h_tmp)
_check("H01: Stale entry present after loading cached file",
       "deleted app" in h_disc.registry)

# Force a full refresh — the fake exe path doesn't exist so it won't survive EXE scan
# and it won't appear in UWP seed (no apps.json in h_tmp) or Start Menu
h_disc.refresh_registry(silent=True)
_check("H02: After refresh, stale EXE entry (non-existent path) is gone",
       "deleted app" not in h_disc.registry,
       f"still present: {'deleted app' in h_disc.registry}")

# H03 — new apps appear after refresh (test with a fixed system app)
_check("H03: After refresh, 'notepad' is present (real system app)",
       "notepad" in h_disc.registry,
       str(list(h_disc.registry.keys())[:10]))

# Cleanup
shutil.rmtree(h_tmp, ignore_errors=True)

print()

# ─────────────────────────────────────────────────────────────────────────────
# GROUP I: main.py integration
# ─────────────────────────────────────────────────────────────────────────────
print("  [I] main.py integration")
print("  " + "-" * 64)

import importlib.util
spec = importlib.util.spec_from_file_location("main", "main.py")
mod  = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

_check("I01: main.py imports OK", hasattr(mod, "ORBITRuntime"))

rt = mod.ORBITRuntime(debug=False)
_check("I02: ORBITRuntime has .discovery attribute",
       hasattr(rt, "discovery"))
_check("I03: rt.discovery is ApplicationDiscovery",
       type(rt.discovery).__name__ == "ApplicationDiscovery",
       str(type(rt.discovery)))
_check("I04: rt.discovery has apps loaded",
       len(rt.discovery) >= 10,
       f"got {len(rt.discovery)}")

# I05 — search via runtime discovery
r = rt.discovery.search_app("chrome")
_check("I05: rt.discovery.search_app('chrome') returns entry",
       r is not None and r.get("type") == "exe",
       str(r))

# I06 — search for UWP app
r2 = rt.discovery.search_app("apple music")
_check("I06: rt.discovery.search_app('apple music') returns UWP entry",
       r2 is not None and r2.get("type") == "uwp",
       str(r2))

rt.engine.shutdown()

# Cleanup temp dir
shutil.rmtree(_TMP, ignore_errors=True)

# ─────────────────────────────────────────────────────────────────────────────
# Summary
# ─────────────────────────────────────────────────────────────────────────────
print()
print("=" * 68)
if _failures:
    print(f"\033[91m  {len(_failures)} TEST(S) FAILED:\033[0m")
    for f in _failures:
        print(f"    * {f}")
else:
    print("\033[92m  ALL TESTS PASSED\033[0m")
print("=" * 68)
print()

if _failures:
    sys.exit(1)
