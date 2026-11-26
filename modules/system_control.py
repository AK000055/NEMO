"""
ORBIT — modules/system_control.py
====================================
OS-level operations for Windows: application launcher, power management,
and process inspection.

Public functions (called by TaskAutomationEngine via module dispatch):
    open_application(app_name)      — launch any installed app
    shutdown(delay_s)               — schedule system shutdown
    restart(delay_s)                — schedule system restart
    sleep()                         — put system to sleep
    cancel_shutdown()               — cancel a pending shutdown/restart
    get_running_processes(limit)    — list top CPU-consuming processes

Application resolution order
------------------------------
  1. ApplicationDiscovery.search_app()  — dynamic registry (EXE/UWP/LNK)
  2. _STATIC_ALIASES                    — hardcoded fallback for core Windows tools
  3. shutil.which()                     — PATH look-up last resort

UWP apps are launched with:
    explorer.exe shell:AppsFolder\\<AppID>

EXE apps are launched with:
    subprocess.Popen([path])  or  shutil.which(name) via subprocess

All functions return:
    {"status": "success"|"error", "message": str, ...extra}
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional

# ── Type alias ────────────────────────────────────────────────────────────────
Result = Dict[str, Any]

# ── Static fallback aliases (never deleted — always available) ────────────────
# Maps normalised user input → executable name or special token.
_STATIC_ALIASES: Dict[str, str] = {
    # Browsers
    "chrome":             "chrome",
    "google chrome":      "chrome",
    "firefox":            "firefox",
    "msedge":             "msedge",
    "edge":               "msedge",
    "microsoft edge":     "msedge",
    "opera":              "opera",
    # Editors / IDEs
    "code":               "code",
    "vscode":             "code",
    "vs code":            "code",
    "visual studio code": "code",
    "notepad":            "notepad",
    "notepad++":          "notepad++",
    "pycharm":            "pycharm64",
    # System tools
    "calc":               "calc",
    "calculator":         "calc",
    "cmd":                "cmd",
    "command prompt":     "cmd",
    "powershell":         "powershell",
    "explorer":           "explorer",
    "file explorer":      "explorer",
    "taskmgr":            "taskmgr",
    "task manager":       "taskmgr",
    "paint":              "mspaint",
    "mspaint":            "mspaint",
    "regedit":            "regedit",
    "control panel":      "control",
    "control":            "control",
    "settings":           "ms-settings:",        # URI scheme
    "snipping tool":      "SnippingTool",
    "snip":               "SnippingTool",
    "remote desktop":     "mstsc",
    # Communication / productivity
    "teams":              "teams",
    "microsoft teams":    "teams",
    "slack":              "slack",
    "zoom":               "zoom",
    "discord":            "discord",
    "outlook":            "outlook",
    "word":               "winword",
    "excel":              "excel",
    "powerpoint":         "powerpnt",
    "onenote":            "onenote",
    # Media / fun
    "spotify":            "spotify",
    "vlc":                "vlc",
    "steam":              "steam",
    "obs":                "obs64",
    # Dev tools
    "git":                "git",
    "github desktop":     "GitHubDesktop",
    "postman":            "Postman",
    "docker":             "docker",
    # Terminal aliases
    "terminal":           "wt",           # Windows Terminal
    "wt":                 "wt",
}

# ── Helpers ───────────────────────────────────────────────────────────────────

def _ok(message: str, **extra: Any) -> Result:
    return {"status": "success", "message": message, **extra}


def _err(message: str, **extra: Any) -> Result:
    return {"status": "error", "message": message, **extra}


def _get_discovery():
    """
    Lazily import and return the ApplicationDiscovery singleton.
    Returns None if the module is unavailable (graceful degradation).
    """
    try:
        from modules.app_discovery import DISCOVERY
        return DISCOVERY
    except Exception:
        return None


# ══════════════════════════════════════════════════════════════════════════════
# Application launcher
# ══════════════════════════════════════════════════════════════════════════════

def open_application(app_name: str) -> Result:
    """
    Launch an installed application by name.

    Resolution order:
      1. ApplicationDiscovery registry (EXE / UWP / LNK)
      2. Static alias table
      3. shutil.which() PATH look-up

    Args:
        app_name: Display name or alias (e.g. "chrome", "vs code", "apple music").

    Returns:
        Result dict with status and message.
    """
    if not app_name or not app_name.strip():
        return _err("app_name cannot be empty.")

    query     = app_name.strip().lower()
    discovery = _get_discovery()

    # ── 1. Dynamic registry lookup ────────────────────────────────────────────
    if discovery is not None:
        entry = discovery.search_app(query)
        if entry is not None:
            app_type = entry.get("type")
            display  = entry.get("display", app_name)

            if app_type == "uwp":
                return _launch_uwp(entry["appid"], display)

            if app_type in ("exe", "lnk"):
                path = entry.get("path", "")
                if path:
                    return _launch_exe(path, display)

    # ── 2. Static alias fallback ──────────────────────────────────────────────
    cmd = _STATIC_ALIASES.get(query)
    if cmd is None:
        # Partial alias match (e.g. "vs" → "vs code")
        for alias, resolved in sorted(_STATIC_ALIASES.items(), key=lambda x: -len(x[0])):
            if alias in query or query in alias:
                cmd = resolved
                break

    if cmd:
        # URI scheme (e.g. ms-settings:)
        if cmd.endswith(":"):
            return _launch_uri(cmd, app_name)
        return _launch_by_name(cmd, app_name)

    # ── 3. PATH look-up last resort ───────────────────────────────────────────
    which = shutil.which(query)
    if which:
        return _launch_exe(which, app_name)

    return _err(
        f"Application '{app_name}' not found. "
        f"Run 'refresh apps' to update the registry, or check the spelling."
    )


def _validate_safe_executable_path(path: str) -> bool:
    """Returns True only if path is an absolute path to an existing executable with no shell metacharacters."""
    if not path or not os.path.isabs(path):
        return False
    if re.search(r'[;&|`$()]', path):
        return False
    return os.path.isfile(path)


def _launch_exe(path: str, display: str) -> Result:
    """Launch a .exe / .lnk by absolute path."""
    if not _validate_safe_executable_path(path):
        return _err(f"Refused to launch invalid or unsafe path for '{display}': {path}")
    try:
        subprocess.Popen([path], shell=False)
        print(f"[SYSTEM] Launched (exe): {display} → {path}")
        return _ok(f"Opened {display}.", path=path, type="exe")
    except Exception as exc:
        # Fallback: try os.startfile (Windows-native, handles .lnk files without shell)
        if hasattr(os, "startfile"):
            try:
                os.startfile(path)  # type: ignore[attr-defined]
                return _ok(f"Opened {display} (via startfile).", path=path)
            except Exception:
                pass
        try:
            subprocess.Popen(["explorer", path], shell=False)
            return _ok(f"Opened {display} (via explorer).", path=path)
        except Exception:
            return _err(f"Failed to launch '{display}': {exc}")


def _launch_by_name(cmd: str, display: str) -> Result:
    """Launch by executable name (resolved from PATH or Windows App Paths without a shell)."""
    if not cmd or re.search(r'[;&|`$()]', cmd):
        return _err(f"Refused to launch unsafe command name for '{display}': {cmd!r}")
    try:
        subprocess.Popen([cmd], shell=False)
        print(f"[SYSTEM] Launched (cmd): {display} → {cmd}")
        return _ok(f"Opened {display}.", command=cmd, type="exe")
    except FileNotFoundError as exc:
        resolved = shutil.which(cmd)
        if resolved and _validate_safe_executable_path(resolved):
            try:
                subprocess.Popen([resolved], shell=False)
                print(f"[SYSTEM] Launched (resolved): {display} → {resolved}")
                return _ok(f"Opened {display}.", command=cmd, path=resolved, type="exe")
            except Exception:
                pass
        if hasattr(os, "startfile"):
            try:
                os.startfile(cmd)  # type: ignore[attr-defined]
                print(f"[SYSTEM] Launched (startfile): {display} → {cmd}")
                return _ok(f"Opened {display} (via startfile).", command=cmd)
            except Exception as start_exc:
                return _err(f"Command '{cmd}' not found on PATH: {start_exc}")
        return _err(f"Command '{cmd}' not found on PATH: {exc}")
    except Exception as exc:
        return _err(f"Failed to launch '{display}': {exc}")


def _launch_uwp(appid: str, display: str) -> Result:
    """Launch a UWP / Microsoft Store app by its AppID."""
    try:
        subprocess.Popen(
            ["explorer.exe", f"shell:AppsFolder\\{appid}"],
            shell=False,
        )
        print(f"[SYSTEM] Launched (UWP): {display} → {appid}")
        return _ok(f"Opened {display}.", appid=appid, type="uwp")
    except Exception as exc:
        return _err(f"Failed to launch UWP app '{display}': {exc}")


def _launch_uri(uri: str, display: str) -> Result:
    """Launch a URI scheme (ms-settings:, etc.)."""
    try:
        subprocess.Popen(["explorer.exe", uri], shell=False)
        print(f"[SYSTEM] Launched (URI): {display} → {uri}")
        return _ok(f"Opened {display}.", uri=uri, type="uri")
    except Exception as exc:
        return _err(f"Failed to open URI '{uri}': {exc}")


# ══════════════════════════════════════════════════════════════════════════════
# Filesystem folder opener
# ══════════════════════════════════════════════════════════════════════════════

def open_folder(path: str) -> Result:
    """
    Open a filesystem folder in Windows Explorer.

    Args:
        path: Absolute or relative filesystem path (e.g. "D:/Projects").

    Returns:
        Result dict with status and message.
    """
    import os
    from pathlib import Path as _Path

    if not path or not path.strip():
        return _err("path cannot be empty.")

    clean = _Path(path.strip()).expanduser()

    # Resolve forward-slashes on Windows
    clean_str = str(clean).replace("/", "\\")

    print(f"[PLANNER] Routing to filesystem opener")
    print(f"[MEMORY] Detected filesystem path: {clean_str}")

    if not clean.exists():
        # Path doesn't exist — still open Explorer at it (user may create it)
        print(f"[SYSTEM] open_folder: path does not exist yet: {clean_str}")

    try:
        subprocess.Popen(["explorer", clean_str], shell=False)
        print(f"[SYSTEM] Opened folder: {clean_str}")
        return _ok(f"Opened folder: {clean_str}", path=clean_str, type="folder")
    except Exception as exc:
        # Fallback: os.startfile
        try:
            os.startfile(str(clean))  # type: ignore[attr-defined]
            return _ok(f"Opened folder (startfile): {clean_str}", path=clean_str)
        except Exception as exc2:
            return _err(f"Failed to open folder '{clean_str}': {exc} / {exc2}")


# ══════════════════════════════════════════════════════════════════════════════
# Power management
# ══════════════════════════════════════════════════════════════════════════════

def shutdown(delay_s: int = 60) -> Result:
    """
    Schedule a system shutdown.

    Args:
        delay_s: Seconds before shutdown (default 60).
    """
    try:
        subprocess.run(["shutdown", "/s", "/t", str(delay_s)], check=False)
        return _ok(f"Shutdown scheduled in {delay_s} second(s).")
    except Exception as exc:
        return _err(f"Shutdown failed: {exc}")


def restart(delay_s: int = 60) -> Result:
    """
    Schedule a system restart.

    Args:
        delay_s: Seconds before restart (default 60).
    """
    try:
        subprocess.run(["shutdown", "/r", "/t", str(delay_s)], check=False)
        return _ok(f"Restart scheduled in {delay_s} second(s).")
    except Exception as exc:
        return _err(f"Restart failed: {exc}")


def sleep() -> Result:
    """Put the system to sleep / hibernate."""
    try:
        subprocess.run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                       check=False)
        return _ok("System going to sleep.")
    except Exception as exc:
        return _err(f"Sleep failed: {exc}")


def cancel_shutdown() -> Result:
    """Cancel a pending shutdown or restart."""
    try:
        subprocess.run(["shutdown", "/a"], check=False)
        return _ok("Pending shutdown/restart cancelled.")
    except Exception as exc:
        return _err(f"Cancel shutdown failed: {exc}")


# ══════════════════════════════════════════════════════════════════════════════
# Process inspection
# ══════════════════════════════════════════════════════════════════════════════

def get_running_processes(limit: int = 10) -> Result:
    """
    Return a list of running processes sorted by CPU usage.

    Args:
        limit: Maximum number of processes to return (default 10).
    """
    try:
        import psutil
        procs: List[Dict[str, Any]] = []
        for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
            try:
                procs.append(p.info)  # type: ignore[arg-type]
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        procs.sort(key=lambda x: x.get("cpu_percent", 0) or 0, reverse=True)
        top = procs[:limit]
        return _ok(
            f"Top {len(top)} processes by CPU.",
            processes=top,
        )
    except ImportError:
        return _err("psutil not installed. Run: pip install psutil")
    except Exception as exc:
        return _err(f"Failed to get processes: {exc}")


# ══════════════════════════════════════════════════════════════════════════════
# Legacy class wrapper  (keeps config.py / old imports from breaking)
# ══════════════════════════════════════════════════════════════════════════════

class SystemControl:
    """
    Compatibility shim — wraps the functional API above.

    The TaskAutomationEngine uses the module-level functions directly,
    but some older code may instantiate this class.
    """

    def __init__(self, config: Any = None) -> None:
        self.config = config

    def handle(self, intent: str, raw_input: str) -> str:
        sub = intent.split(":")[1] if ":" in intent else ""
        if sub == "control":
            return self._control(raw_input)
        return "[SystemControl] Unknown sub-intent."

    def _control(self, raw_input: str) -> str:
        text = raw_input.lower()
        if "shutdown" in text:
            r = shutdown()
            return r["message"]
        if "restart" in text:
            r = restart()
            return r["message"]
        try:
            import psutil
            cpu = psutil.cpu_percent(interval=1)
            mem = psutil.virtual_memory().percent
            return f"CPU: {cpu}%  |  Memory: {mem}%"
        except ImportError:
            return "psutil not installed."
