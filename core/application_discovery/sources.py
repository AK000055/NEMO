"""
core/application_discovery/sources.py
========================================
NEMO Phase 19B -- Application Discovery: Windows Source Implementations

Four failure-isolated discovery sources:

  1. WindowsRegistrySource  — HKCU + HKLM Uninstall registry keys
  2. StartMenuSource        — .lnk shortcuts from Start Menu
  3. UWPStoreSource         — Microsoft Store / Get-StartApps (PowerShell)
  4. PathExeSource          — PATH + Program Files + known system paths

Architecture guarantees:
  - Each source catches ALL exceptions internally and returns ScanResult.
  - No source's failure can prevent others from running.
  - No source executes applications — DATA COLLECTION ONLY.
  - No shell=True unless the only available mechanism requires it, with sandboxing.
  - Windows Registry access uses winreg (stdlib) — no subprocess needed.

Security:
  - Registry values are read-only (OpenKey with KEY_READ).
  - Paths are never executed — stored in ApplicationRecord only.
  - Malformed/oversized registry values are rejected.
  - Path traversal is prevented by validating absolute paths.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import List, Optional

from core.application_discovery.models import (
    ApplicationRecord,
    AvailabilityState,
    DiscoverySource,
    LaunchMechanism,
    ScanResult,
)
from core.application_discovery.normalizer import (
    make_app_id,
    normalize_exe_name,
    normalize_name,
    normalize_path,
)

log = logging.getLogger("orbit.application_discovery.sources")

# Maximum length for registry string values to prevent DoS / injection
_MAX_VALUE_LEN = 1024


def _safe_str(value: object, max_len: int = _MAX_VALUE_LEN) -> str:
    """Coerce to str, strip whitespace, truncate — never raises."""
    try:
        s = str(value).strip()
        return s[:max_len] if len(s) > max_len else s
    except Exception:
        return ""


def _is_safe_path(path: str) -> bool:
    """
    Return True if the path looks like a safe, absolute Windows path.

    Rejects: empty, relative, UNC with suspicious patterns, shell metacharacters.
    """
    if not path or len(path) < 3:
        return False
    # Must be absolute (drive letter or UNC)
    if not (re.match(r"^[a-zA-Z]:[/\\]", path) or path.startswith(r"\\")):
        return False
    # Reject shell metacharacters
    dangerous = set("|&;<>$`(){}[]!#~")
    if any(c in path for c in dangerous):
        return False
    # Reject path traversal
    if ".." in path:
        return False
    return True


# =============================================================================
# 1. Windows Registry Source (HKCU + HKLM Uninstall keys)
# =============================================================================

_UNINSTALL_KEYS = [
    (False, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    (False, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    (True,  r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
]


class WindowsRegistrySource:
    """
    Discovers installed applications from Windows Uninstall registry.

    Reads:
      HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall
      HKLM\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall
      HKLM\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall

    DATA COLLECTION ONLY -- never writes to registry, never executes values.
    """

    def scan(self) -> ScanResult:
        t0 = time.perf_counter()
        records: List[ApplicationRecord] = []

        try:
            import winreg
        except ImportError:
            return ScanResult(
                source=DiscoverySource.WIN_REGISTRY,
                success=False,
                error="winreg not available (not running on Windows)",
                duration_s=time.perf_counter() - t0,
            )

        for is_hkcu, subkey in _UNINSTALL_KEYS:
            hive = winreg.HKEY_CURRENT_USER if is_hkcu else winreg.HKEY_LOCAL_MACHINE
            hive_name = "HKCU" if is_hkcu else "HKLM"
            try:
                records.extend(
                    self._scan_hive(winreg, hive, hive_name, subkey)
                )
            except Exception as exc:
                log.debug("[WIN_REG] %s\\%s scan failed: %s", hive_name, subkey, exc)

        duration = time.perf_counter() - t0
        log.info("[WIN_REG] Scanned %d registry entries (%.2fs)", len(records), duration)
        return ScanResult(
            source=DiscoverySource.WIN_REGISTRY,
            records=records,
            success=True,
            duration_s=duration,
        )

    def _scan_hive(
        self, winreg, hive, hive_name: str, subkey: str
    ) -> List[ApplicationRecord]:
        records: List[ApplicationRecord] = []
        try:
            key = winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ)
        except OSError:
            return records

        try:
            idx = 0
            while True:
                try:
                    subkey_name = winreg.EnumKey(key, idx)
                    idx += 1
                    rec = self._read_entry(winreg, hive, subkey, subkey_name, hive_name)
                    if rec is not None:
                        records.append(rec)
                except OSError:
                    break  # No more subkeys
        finally:
            winreg.CloseKey(key)

        return records

    def _read_entry(
        self, winreg, hive, base_subkey: str, entry_name: str, hive_name: str
    ) -> Optional[ApplicationRecord]:
        """Read a single Uninstall registry entry. Returns None if invalid/system."""
        full_key = f"{base_subkey}\\{entry_name}"
        try:
            key = winreg.OpenKey(hive, full_key, 0, winreg.KEY_READ)
        except OSError:
            return None

        def _val(name: str) -> str:
            try:
                v, _ = winreg.QueryValueEx(key, name)
                return _safe_str(v)
            except OSError:
                return ""

        try:
            display_name = _val("DisplayName")
            if not display_name:
                return None  # Ignore entries without a display name

            # Skip system components, updates, and runtime libraries
            system_hints = (
                "microsoft visual c++", "windows sdk", "security update",
                "hotfix", "kb[0-9]", "update for windows", "redistributable",
                ".net framework", "service pack",
            )
            name_lower = display_name.lower()
            if any(h in name_lower for h in system_hints[:6]) or re.search(r"kb\d{6,}", name_lower):
                return None
            # Skip pure uninstallers (no launch path)
            system_only = _val("SystemComponent")
            if system_only == "1":
                return None

            display_version = _val("DisplayVersion")
            publisher      = _val("Publisher")
            install_loc    = _val("InstallLocation")
            install_src    = _val("InstallSource")
            display_icon   = _val("DisplayIcon")

            # Extract executable path from DisplayIcon (often points to .exe)
            exe_path = ""
            if display_icon and _is_safe_path(display_icon.split(",")[0].strip()):
                candidate = display_icon.split(",")[0].strip().strip('"')
                if candidate.lower().endswith(".exe") and _is_safe_path(candidate):
                    exe_path = candidate

            # Fallback: look for exe in install location
            if not exe_path and install_loc and _is_safe_path(install_loc):
                loc_path = Path(install_loc)
                if loc_path.exists():
                    name_hint = make_app_id(display_name).replace("_", "")
                    for exe in loc_path.glob("*.exe"):
                        if name_hint in exe.stem.lower() or exe.stem.lower() in name_hint:
                            exe_path = str(exe)
                            break
                    if not exe_path:
                        exes = list(loc_path.glob("*.exe"))
                        if exes:
                            exe_path = str(exes[0])

            norm_name = normalize_name(display_name)
            app_id = make_app_id(display_name, publisher)

            return ApplicationRecord(
                id=app_id,
                name=display_name,
                normalized_name=norm_name,
                executable=Path(exe_path).name if exe_path else "",
                executable_path=exe_path.replace("\\", "/") if exe_path else "",
                launch_command=exe_path.replace("\\", "/") if exe_path else "",
                install_location=install_loc.replace("\\", "/"),
                source=DiscoverySource.WIN_REGISTRY,
                publisher=publisher,
                version=display_version,
                icon_path=display_icon.split(",")[0].strip().replace("\\", "/"),
                launch_mechanism=(
                    LaunchMechanism.EXE_PATH if exe_path else LaunchMechanism.UNKNOWN
                ),
                availability=AvailabilityState.UNKNOWN,
                aliases=[norm_name, app_id.replace("_", " ")],
                metadata={
                    "registry_hive": hive_name,
                    "registry_key": entry_name,
                    "install_source": install_src,
                },
            )

        except Exception as exc:
            log.debug("[WIN_REG] Error reading %s\\%s: %s", full_key, entry_name, exc)
            return None
        finally:
            try:
                winreg.CloseKey(key)
            except Exception:
                pass


# =============================================================================
# 2. Start Menu Source (.lnk shortcuts)
# =============================================================================

_START_MENU_DIRS = [
    Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
    / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    / "Microsoft" / "Windows" / "Start Menu" / "Programs",
]

# Skip shortcuts that are clearly utility/uninstall items
_LNK_SKIP_PATTERNS = re.compile(
    r"(uninstall|readme|help|documentation|license|changelog|release.?notes"
    r"|what.?s.?new|about|support|website|online.?manual|quick.?start"
    r"|getting.?started|reinstall|repair|migrate|update|upgrade)",
    re.IGNORECASE,
)


class StartMenuSource:
    """
    Discovers applications from Start Menu .lnk shortcuts.

    Only harvests metadata — does NOT resolve .lnk targets
    (which would require win32com). Stores the .lnk path as
    the launch mechanism.
    """

    def scan(self) -> ScanResult:
        t0 = time.perf_counter()
        records: List[ApplicationRecord] = []

        for base_dir in _START_MENU_DIRS:
            if not base_dir.exists():
                continue
            try:
                for lnk in base_dir.rglob("*.lnk"):
                    if _LNK_SKIP_PATTERNS.search(lnk.stem):
                        continue
                    rec = self._record_from_lnk(lnk)
                    if rec:
                        records.append(rec)
            except (PermissionError, OSError) as exc:
                log.debug("[START_MENU] Scan error in %s: %s", base_dir, exc)

        # Optionally resolve .lnk targets if win32com available
        records = self._try_resolve_lnk_targets(records)

        duration = time.perf_counter() - t0
        log.info("[START_MENU] Scanned %d shortcuts (%.2fs)", len(records), duration)
        return ScanResult(
            source=DiscoverySource.START_MENU,
            records=records,
            success=True,
            duration_s=duration,
        )

    def _record_from_lnk(self, lnk: Path) -> Optional[ApplicationRecord]:
        try:
            name = lnk.stem.strip()
            if not name:
                return None
            norm = normalize_name(name)
            app_id = make_app_id(name)
            lnk_path = str(lnk).replace("\\", "/")
            return ApplicationRecord(
                id=app_id,
                name=name,
                normalized_name=norm,
                launch_command=lnk_path,
                source=DiscoverySource.START_MENU,
                launch_mechanism=LaunchMechanism.LNK_SHORTCUT,
                availability=AvailabilityState.UNKNOWN,
                aliases=[norm, app_id.replace("_", " ")],
                metadata={"lnk_path": lnk_path},
            )
        except Exception as exc:
            log.debug("[START_MENU] Error processing %s: %s", lnk, exc)
            return None

    def _try_resolve_lnk_targets(
        self, records: List[ApplicationRecord]
    ) -> List[ApplicationRecord]:
        """
        Attempt to resolve .lnk targets using win32com (if available).
        Enhances records with actual executable paths.
        Updates records in-place; never raises.
        """
        try:
            import win32com.client
            shell = win32com.client.Dispatch("WScript.Shell")
        except Exception:
            return records  # win32com not available — keep records as-is

        import dataclasses
        result = []
        for rec in records:
            lnk_path = rec.metadata.get("lnk_path", "")
            if not lnk_path:
                result.append(rec)
                continue
            try:
                shortcut = shell.CreateShortCut(lnk_path)
                target = shortcut.Targetpath
                if target and _is_safe_path(target) and target.lower().endswith(".exe"):
                    norm_target = target.replace("\\", "/")
                    rec = dataclasses.replace(
                        rec,
                        executable=Path(target).name,
                        executable_path=norm_target,
                        launch_command=norm_target,
                        launch_mechanism=LaunchMechanism.EXE_PATH,
                        metadata={**rec.metadata, "resolved_lnk_target": norm_target},
                    )
            except Exception:
                pass  # Keep unresolved record
            result.append(rec)
        return result


# =============================================================================
# 3. UWP / Microsoft Store Source
# =============================================================================

class UWPStoreSource:
    """
    Discovers UWP / Microsoft Store applications via PowerShell Get-StartApps.

    Uses subprocess with explicit argument list (no shell=True).
    Gracefully degrades if PowerShell is unavailable.
    """

    def scan(self) -> ScanResult:
        t0 = time.perf_counter()
        records: List[ApplicationRecord] = []

        try:
            import json
            result = subprocess.run(
                [
                    "powershell", "-NoProfile", "-NonInteractive",
                    "-Command", "Get-StartApps | ConvertTo-Json -Compress",
                ],
                capture_output=True,
                text=True,
                timeout=20,
                # shell=False (default) — safe subprocess invocation
            )
            if result.returncode != 0 or not result.stdout.strip():
                raise RuntimeError(
                    f"Get-StartApps returned {result.returncode}: {result.stderr[:200]}"
                )

            raw = json.loads(result.stdout.strip())
            if isinstance(raw, dict):
                raw = [raw]  # single app returned as object

            for item in raw:
                rec = self._record_from_item(item)
                if rec:
                    records.append(rec)

        except subprocess.TimeoutExpired:
            log.warning("[UWP] PowerShell timeout — UWP scan skipped")
            return ScanResult(
                source=DiscoverySource.UWP_STORE,
                success=False,
                error="PowerShell timeout",
                duration_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            log.warning("[UWP] Scan failed (non-critical): %s", exc)
            return ScanResult(
                source=DiscoverySource.UWP_STORE,
                success=False,
                error=str(exc),
                duration_s=time.perf_counter() - t0,
            )

        duration = time.perf_counter() - t0
        log.info("[UWP] Scanned %d Store apps (%.2fs)", len(records), duration)
        return ScanResult(
            source=DiscoverySource.UWP_STORE,
            records=records,
            success=True,
            duration_s=duration,
        )

    def _record_from_item(self, item: dict) -> Optional[ApplicationRecord]:
        try:
            name = _safe_str(item.get("Name", ""))
            appid = _safe_str(item.get("AppID", ""))
            if not name or not appid:
                return None
            norm = normalize_name(name)
            app_id = make_app_id(name)
            # UWP apps launch via explorer.exe shell:AppsFolder\<AppID>
            launch_cmd = f"shell:AppsFolder\\{appid}"
            return ApplicationRecord(
                id=app_id,
                name=name,
                normalized_name=norm,
                app_user_model_id=appid,
                launch_command=launch_cmd,
                source=DiscoverySource.UWP_STORE,
                launch_mechanism=LaunchMechanism.UWP_APPID,
                availability=AvailabilityState.UNKNOWN,
                aliases=[norm, app_id.replace("_", " ")],
                metadata={"app_user_model_id": appid},
            )
        except Exception as exc:
            log.debug("[UWP] Error parsing item %s: %s", item, exc)
            return None


# =============================================================================
# 4. PATH + Program Files Source
# =============================================================================

_PROGRAM_DIRS = [
    r"C:\Program Files",
    r"C:\Program Files (x86)",
    str(Path.home() / "AppData" / "Local" / "Programs"),
    str(Path.home() / "AppData" / "Roaming"),
]

_WINDOWS_SYSTEM_EXE_PATHS = [
    ("notepad",      "Notepad",           r"C:\Windows\System32\notepad.exe",       "Microsoft"),
    ("calc",         "Calculator",        r"C:\Windows\System32\calc.exe",          "Microsoft"),
    ("mspaint",      "Paint",             r"C:\Windows\System32\mspaint.exe",       "Microsoft"),
    ("cmd",          "Command Prompt",    r"C:\Windows\System32\cmd.exe",           "Microsoft"),
    ("powershell",   "PowerShell",        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe", "Microsoft"),
    ("explorer",     "File Explorer",     r"C:\Windows\explorer.exe",               "Microsoft"),
    ("taskmgr",      "Task Manager",      r"C:\Windows\System32\Taskmgr.exe",       "Microsoft"),
    ("snippingtool", "Snipping Tool",     r"C:\Windows\System32\SnippingTool.exe",  "Microsoft"),
    ("mstsc",        "Remote Desktop",    r"C:\Windows\System32\mstsc.exe",         "Microsoft"),
]


class PathExeSource:
    """
    Discovers applications via:
      - Windows system tool paths (known absolute paths)
      - shutil.which() for PATH-accessible executables
      - Shallow scan of Program Files directories

    Does NOT recursively scan C:\\ — only well-known locations.
    """

    def scan(self) -> ScanResult:
        t0 = time.perf_counter()
        records: List[ApplicationRecord] = []

        # 1. Known Windows system tools
        for app_id, display, path, publisher in _WINDOWS_SYSTEM_EXE_PATHS:
            p = Path(path)
            if p.exists():
                records.append(ApplicationRecord(
                    id=app_id,
                    name=display,
                    normalized_name=normalize_name(display),
                    executable=p.name,
                    executable_path=str(p).replace("\\", "/"),
                    launch_command=str(p).replace("\\", "/"),
                    source=DiscoverySource.FIXED_SYSTEM,
                    publisher=publisher,
                    launch_mechanism=LaunchMechanism.EXE_PATH,
                    availability=AvailabilityState.AVAILABLE,  # system tools always there
                    aliases=[app_id, display.lower()],
                ))

        # 2. Program Files shallow scan (one level deep per app)
        records.extend(self._scan_program_dirs())

        duration = time.perf_counter() - t0
        log.info("[PATH_EXE] Scanned %d apps (%.2fs)", len(records), duration)
        return ScanResult(
            source=DiscoverySource.PATH_EXE,
            records=records,
            success=True,
            duration_s=duration,
        )

    def _scan_program_dirs(self) -> List[ApplicationRecord]:
        """
        Walk Program Files one level deep.
        For each vendor directory, find the main .exe (by name match or first).
        """
        records: List[ApplicationRecord] = []
        seen_paths: set = set()

        for base_str in _PROGRAM_DIRS:
            base = Path(base_str)
            if not base.exists():
                continue
            try:
                for vendor_dir in base.iterdir():
                    if not vendor_dir.is_dir():
                        continue
                    # Skip Microsoft system dirs (covered by FIXED_SYSTEM)
                    if vendor_dir.name.lower() in (
                        "microsoft", "windows", "common files", "internet explorer",
                        "windowsapps", "windowspowershell",
                    ):
                        continue
                    exe = self._find_main_exe(vendor_dir)
                    if exe and str(exe) not in seen_paths:
                        seen_paths.add(str(exe))
                        name = vendor_dir.name.strip()
                        norm = normalize_name(name)
                        app_id = make_app_id(name)
                        records.append(ApplicationRecord(
                            id=app_id,
                            name=name,
                            normalized_name=norm,
                            executable=exe.name,
                            executable_path=str(exe).replace("\\", "/"),
                            launch_command=str(exe).replace("\\", "/"),
                            install_location=str(vendor_dir).replace("\\", "/"),
                            source=DiscoverySource.PATH_EXE,
                            launch_mechanism=LaunchMechanism.EXE_PATH,
                            availability=AvailabilityState.UNKNOWN,
                            aliases=[norm, app_id.replace("_", " "), exe.stem.lower()],
                        ))
            except (PermissionError, OSError):
                continue

        return records

    def _find_main_exe(self, vendor_dir: Path) -> Optional[Path]:
        """
        Find the most likely main executable in a vendor directory.

        Heuristic:
          1. .exe whose stem matches the directory name (best)
          2. Largest .exe in the directory
        """
        try:
            dir_name_lower = vendor_dir.name.lower()
            exes = [f for f in vendor_dir.iterdir()
                    if f.is_file() and f.suffix.lower() == ".exe"]
            if not exes:
                return None
            # Filter out uninstallers
            exes = [e for e in exes
                    if "uninstall" not in e.stem.lower() and "setup" not in e.stem.lower()]
            if not exes:
                return None
            # Prefer name match
            for e in exes:
                if dir_name_lower in e.stem.lower() or e.stem.lower() in dir_name_lower:
                    return e
            # Largest exe as fallback
            return max(exes, key=lambda f: f.stat().st_size, default=None)
        except (PermissionError, OSError):
            return None
