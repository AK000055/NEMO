"""
ORBIT — modules/app_discovery.py
==================================
Dynamic Application Discovery System.

Automatically detects installed applications (EXE, UWP / Microsoft Store,
Start Menu shortcuts) and maintains a persistent registry at:

    orbit/data/apps_registry.json

Architecture
------------
  ApplicationDiscovery    — main class (use the module-level singleton below)
    .scan_installed_apps()  — scan PATH + Program Files for EXE apps
    .scan_uwp_apps()        — query Get-StartApps via PowerShell
    .scan_start_menu_apps() — walk Start Menu .lnk shortcuts
    .refresh_registry()     — run all three scans, merge, persist
    .search_app(name)       — fuzzy-match a user query → best entry or None

Registry format (apps_registry.json)
--------------------------------------
{
  "chrome": {
    "type":    "exe",
    "path":    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "display": "Google Chrome"
  },
  "apple music": {
    "type":    "uwp",
    "appid":   "AppleInc.AppleMusicWin_nzyj5cx40ttqa!App",
    "display": "Apple Music"
  },
  "git bash": {
    "type":    "lnk",
    "path":    "C:/ProgramData/Microsoft/Windows/Start Menu/Programs/Git/Git Bash.lnk",
    "display": "Git Bash"
  }
}

Usage
-----
    from modules.app_discovery import DISCOVERY
    result = DISCOVERY.search_app("vs code")
    # → {"type": "exe", "path": "...", "display": "Visual Studio Code"}

    DISCOVERY.refresh_registry()   # force rescan
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ── Type alias ────────────────────────────────────────────────────────────────
AppEntry = Dict[str, Any]
Registry = Dict[str, AppEntry]

# ── Constants ─────────────────────────────────────────────────────────────────
_REGISTRY_FILENAME  = "apps_registry.json"
_REFRESH_INTERVAL_S = 3 * 60 * 60   # auto-refresh every 3 hours

# EXE names worth scanning from PATH
_PATH_APPS: List[Tuple[str, str]] = [
    # (lookup_key, exe_name)
    ("chrome",           "chrome"),
    ("firefox",          "firefox"),
    ("msedge",           "msedge"),
    ("opera",            "opera"),
    ("code",             "code"),
    ("git",              "git"),
    ("python",           "python"),
    ("node",             "node"),
    ("npm",              "npm"),
    ("notepad++",        "notepad++"),
    ("vlc",              "vlc"),
    ("7zip",             "7z"),
    ("winrar",           "winrar"),
    ("slack",            "slack"),
    ("zoom",             "zoom"),
    ("discord",          "discord"),
    ("spotify",          "spotify"),
    ("steam",            "steam"),
    ("obs",              "obs64"),
    ("postman",          "Postman"),
    ("docker",           "docker"),
    ("pycharm",          "pycharm64"),
    ("intellij",         "idea64"),
    ("android studio",   "studio64"),
    ("unity",            "Unity"),
    ("blender",          "blender"),
    ("gimp",             "gimp-2.10"),
    ("inkscape",         "inkscape"),
    ("figma",            "figma"),
    ("github desktop",   "GitHubDesktop"),
    ("sourcetree",       "SourceTree"),
    ("winscp",           "WinSCP"),
    ("putty",            "putty"),
    ("filezilla",        "filezilla"),
    ("winpcap",          "winpcap"),
    ("virtualbox",       "VirtualBox"),
    ("vmware",           "vmware"),
]

# Fixed EXE apps by direct path
_FIXED_EXE_APPS: List[Tuple[str, str, str]] = [
    # (key,         display,              path)
    ("notepad",      "Notepad",            r"C:\Windows\System32\notepad.exe"),
    ("calc",         "Calculator (legacy)", r"C:\Windows\System32\calc.exe"),
    ("mspaint",      "Paint (legacy)",     r"C:\Windows\System32\mspaint.exe"),
    ("cmd",          "Command Prompt",     r"C:\Windows\System32\cmd.exe"),
    ("powershell",   "PowerShell",         r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"),
    ("taskmgr",      "Task Manager",       r"C:\Windows\System32\Taskmgr.exe"),
    ("explorer",     "File Explorer",      r"C:\Windows\explorer.exe"),
    ("regedit",      "Registry Editor",    r"C:\Windows\regedit.exe"),
    ("msconfig",     "System Config",      r"C:\Windows\System32\msconfig.exe"),
    ("snippingtool", "Snipping Tool",      r"C:\Windows\System32\SnippingTool.exe"),
    ("control",      "Control Panel",      r"C:\Windows\System32\control.exe"),
    ("mstsc",        "Remote Desktop",     r"C:\Windows\System32\mstsc.exe"),
    ("osk",          "On-Screen Keyboard", r"C:\Windows\System32\osk.exe"),
    ("magnify",      "Magnifier",          r"C:\Windows\System32\magnify.exe"),
]

# Additional Program Files locations to scan
_PROGRAM_DIRS: List[str] = [
    r"C:\Program Files",
    r"C:\Program Files (x86)",
    str(Path.home() / "AppData" / "Local" / "Programs"),
    str(Path.home() / "AppData" / "Roaming"),
]

# Start Menu directories
_START_MENU_DIRS: List[str] = [
    r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs",
    str(Path.home() / r"AppData\Roaming\Microsoft\Windows\Start Menu\Programs"),
]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _normalise(name: str) -> str:
    """Lowercase, strip, collapse whitespace."""
    return re.sub(r"\s+", " ", name.strip().lower())


def _fuzzy_ratio(a: str, b: str) -> float:
    """SequenceMatcher similarity ratio (0.0–1.0)."""
    return SequenceMatcher(None, a, b).ratio()


def _find_exe_in_program_dirs(stem: str) -> Optional[str]:
    """Walk Program Files looking for a directory matching *stem*."""
    needle = stem.lower()
    for base in _PROGRAM_DIRS:
        bp = Path(base)
        if not bp.exists():
            continue
        try:
            for child in bp.iterdir():
                if not child.is_dir():
                    continue
                if needle in child.name.lower():
                    # Search immediate children for .exe
                    for f in child.iterdir():
                        if f.suffix.lower() == ".exe" and needle in f.stem.lower():
                            return str(f)
                    # Fallback: any exe in the dir
                    exes = list(child.glob("*.exe"))
                    if exes:
                        return str(exes[0])
        except (PermissionError, OSError):
            continue
    return None


# ══════════════════════════════════════════════════════════════════════════════
class ApplicationDiscovery:
    """
    Discovers and caches all installed applications on Windows.

    Provides fuzzy-match search over the merged registry so ORBIT can
    resolve user commands like "open vscode" or "open apple music" without
    a manually maintained alias list.
    """

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        """
        Args:
            data_dir: Directory where ``apps_registry.json`` is persisted.
                      Defaults to ``<project_root>/data/``.
        """
        # Resolve data directory relative to this file's project root
        if data_dir is None:
            data_dir = Path(__file__).resolve().parent.parent / "data"
        data_dir.mkdir(parents=True, exist_ok=True)

        self._registry_path  = data_dir / _REGISTRY_FILENAME
        self._registry:       Registry = {}
        self._last_refresh:   float    = 0.0

        # Load cached registry immediately (no scan on import)
        self._load_from_disk()

    # ── Scan methods ──────────────────────────────────────────────────────────

    def scan_installed_apps(self) -> Registry:
        """
        Detect traditional EXE applications from PATH and Program Files.

        Returns a partial registry dict (key → AppEntry).
        """
        found: Registry = {}

        # 1. Fixed Windows system tools
        for key, display, path in _FIXED_EXE_APPS:
            if Path(path).exists():
                found[key] = {"type": "exe", "path": path, "display": display}

        # 2. Well-known apps from PATH
        for key, exe in _PATH_APPS:
            full = shutil.which(exe)
            if full:
                found[key] = {
                    "type":    "exe",
                    "path":    full.replace("\\", "/"),
                    "display": key.title(),
                }

        # 3. Chrome (absolute path fallback)
        chrome_paths = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            str(Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe"),
        ]
        for cp in chrome_paths:
            if Path(cp).exists():
                found["chrome"]        = {"type": "exe", "path": cp.replace("\\", "/"), "display": "Google Chrome"}
                found["google chrome"] = {"type": "exe", "path": cp.replace("\\", "/"), "display": "Google Chrome"}
                break

        # 4. VS Code (absolute path fallback)
        vscode_paths = [
            r"C:\Program Files\Microsoft VS Code\Code.exe",
            str(Path.home() / r"AppData\Local\Programs\Microsoft VS Code\Code.exe"),
        ]
        for vp in vscode_paths:
            if Path(vp).exists():
                found["code"]                = {"type": "exe", "path": vp.replace("\\", "/"), "display": "Visual Studio Code"}
                found["vscode"]              = {"type": "exe", "path": vp.replace("\\", "/"), "display": "Visual Studio Code"}
                found["vs code"]             = {"type": "exe", "path": vp.replace("\\", "/"), "display": "Visual Studio Code"}
                found["visual studio code"]  = {"type": "exe", "path": vp.replace("\\", "/"), "display": "Visual Studio Code"}
                break

        # 5. GitHub Desktop
        gh_path = str(Path.home() / r"AppData\Local\GitHubDesktop\GitHubDesktop.exe")
        if Path(gh_path).exists():
            found["github desktop"] = {"type": "exe", "path": gh_path.replace("\\", "/"), "display": "GitHub Desktop"}

        print(f"[DISCOVERY] EXE scan: {len(found)} apps found")
        return found

    def scan_uwp_apps(self) -> Registry:
        """
        Query Windows UWP / Microsoft Store apps via ``Get-StartApps``.

        Uses the ``data/apps.json`` seed file (already populated from ORBIT's
        existing registry) merged with a live PowerShell query for any new
        entries.

        Returns a partial registry dict (key → AppEntry).
        """
        found: Registry = {}

        # ── A. Load the existing apps.json seed ──────────────────────────────
        seed_path = self._registry_path.parent / "apps.json"
        if seed_path.exists():
            try:
                with open(seed_path, encoding="utf-8") as fh:
                    seed: List[Dict[str, str]] = json.load(fh)
                for item in seed:
                    name  = item.get("Name", "").strip()
                    appid = item.get("AppID", "").strip()
                    if name and appid:
                        key = _normalise(name)
                        found[key] = {"type": "uwp", "appid": appid, "display": name}
            except Exception as exc:
                print(f"[DISCOVERY] Could not load apps.json seed: {exc}")

        # ── B. Live PowerShell scan for any NEW UWP apps ─────────────────────
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "Get-StartApps | ConvertTo-Json -Compress"],
                capture_output=True, text=True, timeout=15,
            )
            if result.returncode == 0 and result.stdout.strip():
                raw = json.loads(result.stdout.strip())
                if isinstance(raw, dict):   # single app returned as object
                    raw = [raw]
                for item in raw:
                    name  = str(item.get("Name",  "")).strip()
                    appid = str(item.get("AppID", "")).strip()
                    if name and appid:
                        key = _normalise(name)
                        # Only add if not already in seed (live data wins for existing)
                        found[key] = {"type": "uwp", "appid": appid, "display": name}
        except Exception as exc:
            print(f"[DISCOVERY] PowerShell UWP scan failed (non-critical): {exc}")

        print(f"[DISCOVERY] UWP scan: {len(found)} apps found")
        return found

    def scan_start_menu_apps(self) -> Registry:
        """
        Walk Start Menu directories and harvest .lnk shortcut names.

        Returns a partial registry dict (key → AppEntry).
        """
        found: Registry = {}

        for base in _START_MENU_DIRS:
            bp = Path(base)
            if not bp.exists():
                continue
            try:
                for lnk in bp.rglob("*.lnk"):
                    display = lnk.stem.strip()
                    if not display:
                        continue
                    key = _normalise(display)
                    # Don't overwrite an EXE or UWP entry with a weaker lnk entry
                    if key not in found:
                        found[key] = {
                            "type":    "lnk",
                            "path":    str(lnk).replace("\\", "/"),
                            "display": display,
                        }
            except (PermissionError, OSError):
                continue

        print(f"[DISCOVERY] Start Menu scan: {len(found)} shortcuts found")
        return found

    # ── Registry management ───────────────────────────────────────────────────

    def refresh_registry(self, silent: bool = False) -> Registry:
        """
        Run all three scans, merge results (EXE > UWP > LNK priority),
        persist to disk, and update the in-memory registry.

        Args:
            silent: Suppress scan progress prints.

        Returns:
            The updated registry dict.
        """
        if not silent:
            print("[DISCOVERY] Refreshing application registry…")

        t0 = time.perf_counter()

        # Scans run in priority order; later writes do NOT overwrite earlier ones
        merged: Registry = {}

        # 1. Start Menu (lowest priority — may be overridden)
        lnk = self.scan_start_menu_apps()
        merged.update(lnk)

        # 2. UWP / Store apps
        uwp = self.scan_uwp_apps()
        merged.update(uwp)

        # 3. EXE apps (highest priority — always win)
        exe = self.scan_installed_apps()
        merged.update(exe)

        self._registry     = merged
        self._last_refresh = time.time()

        # Persist to disk
        try:
            with open(self._registry_path, "w", encoding="utf-8") as fh:
                json.dump(merged, fh, indent=2, ensure_ascii=False)
            if not silent:
                elapsed = time.perf_counter() - t0
                print(
                    f"[DISCOVERY] Registry saved → {self._registry_path}  "
                    f"({len(merged)} apps, {elapsed:.1f}s)"
                )
        except OSError as exc:
            print(f"[DISCOVERY] Could not save registry: {exc}")

        return merged

    def _load_from_disk(self) -> None:
        """Load the persisted registry from disk (called at startup)."""
        if self._registry_path.exists():
            try:
                with open(self._registry_path, encoding="utf-8") as fh:
                    self._registry = json.load(fh)
                self._last_refresh = self._registry_path.stat().st_mtime
                print(
                    f"[DISCOVERY] Loaded registry: {len(self._registry)} apps "
                    f"from {self._registry_path}"
                )
                return
            except Exception as exc:
                print(f"[DISCOVERY] Registry load failed ({exc}) — will rescan.")

        # No cache → run a silent initial scan
        self.refresh_registry(silent=True)

    def _maybe_refresh(self) -> None:
        """Auto-refresh if the registry is stale (older than _REFRESH_INTERVAL_S)."""
        if time.time() - self._last_refresh > _REFRESH_INTERVAL_S:
            self.refresh_registry(silent=True)

    # ── Search ────────────────────────────────────────────────────────────────

    def search_app(self, name: str, threshold: float = 0.55) -> Optional[AppEntry]:
        """
        Find the best-matching application for *name* using fuzzy matching.

        Search order:
          1. Exact key match
          2. Substring match (key contains query or vice-versa)
          3. SequenceMatcher best ratio ≥ threshold

        Args:
            name:      User-supplied app name (e.g. "vs code", "apple music").
            threshold: Minimum similarity score to accept (default 0.55).

        Returns:
            AppEntry dict (with injected ``key`` field) or None if no match.
        """
        self._maybe_refresh()

        if not name or not name.strip():
            return None

        query = _normalise(name)

        # 1. Exact match
        if query in self._registry:
            return {**self._registry[query], "key": query}

        # 2. Substring match
        for key, entry in self._registry.items():
            if query in key or key in query:
                return {**entry, "key": key}

        # 3. Fuzzy best-ratio
        best_key:   Optional[str]   = None
        best_ratio: float            = 0.0
        for key in self._registry:
            ratio = _fuzzy_ratio(query, key)
            if ratio > best_ratio:
                best_ratio = ratio
                best_key   = key

        if best_key and best_ratio >= threshold:
            return {**self._registry[best_key], "key": best_key}

        return None

    # ── Public inspection helpers ─────────────────────────────────────────────

    @property
    def registry(self) -> Registry:
        """Read-only view of the current in-memory registry."""
        return dict(self._registry)

    def list_apps(
        self,
        type_filter: Optional[str] = None,
        limit: int = 100,
    ) -> List[Tuple[str, AppEntry]]:
        """
        Return (key, entry) pairs sorted alphabetically.

        Args:
            type_filter: Optional "exe" | "uwp" | "lnk" to restrict results.
            limit:       Maximum number of results (default 100).
        """
        self._maybe_refresh()
        items = sorted(self._registry.items())
        if type_filter:
            items = [(k, v) for k, v in items if v.get("type") == type_filter]
        return items[:limit]

    def stats(self) -> Dict[str, Any]:
        """Return a summary dict with app counts by type."""
        self._maybe_refresh()
        by_type: Dict[str, int] = {}
        for entry in self._registry.values():
            t = entry.get("type", "unknown")
            by_type[t] = by_type.get(t, 0) + 1
        return {
            "total":        len(self._registry),
            "by_type":      by_type,
            "last_refresh": self._last_refresh,
            "registry_path": str(self._registry_path),
        }

    def __len__(self) -> int:
        return len(self._registry)

    def __repr__(self) -> str:
        return (
            f"<ApplicationDiscovery apps={len(self._registry)} "
            f"path={self._registry_path}>"
        )


# ══════════════════════════════════════════════════════════════════════════════
# Module-level singleton — import this everywhere
# ══════════════════════════════════════════════════════════════════════════════
DISCOVERY = ApplicationDiscovery()
