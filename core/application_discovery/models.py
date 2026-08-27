"""
core/application_discovery/models.py
=======================================
NEMO Phase 19B -- Application Discovery: Data Models

Defines the canonical ApplicationRecord used throughout the
automatic application discovery subsystem.

Design:
  - ApplicationRecord is the normalized, source-agnostic record.
  - AvailabilityState tracks whether the app is launchable RIGHT NOW.
  - DiscoverySource records where the record came from.
  - IdentityKey provides deterministic deduplication.

Security note:
  - Records are DATA only. No execution happens here.
  - Launch paths are stored but never executed until ActionDispatcher
    passes through the existing permission/safety pipeline.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


# =============================================================================
# Enumerations
# =============================================================================

class AvailabilityState(str, Enum):
    """Current availability of a discovered application."""
    AVAILABLE   = "available"    # launch mechanism verified to exist
    UNAVAILABLE = "unavailable"  # launch mechanism verified missing/broken
    UNKNOWN     = "unknown"      # not yet verified after discovery


class DiscoverySource(str, Enum):
    """The Windows source a record was discovered from."""
    WIN_REGISTRY  = "win_registry"   # HKCU/HKLM Uninstall keys
    START_MENU    = "start_menu"     # .lnk shortcuts
    UWP_STORE     = "uwp_store"      # Microsoft Store / Get-StartApps
    PATH_EXE      = "path_exe"       # PATH + Program Files scan
    FIXED_SYSTEM  = "fixed_system"   # well-known Windows system paths
    NEMO_BUILTIN  = "nemo_builtin"   # explicitly defined in CapabilityRegistry
    MANUAL        = "manual"         # user-added via nemo_apps add
    UNKNOWN       = "unknown"        # source not determined


class LaunchMechanism(str, Enum):
    """How the application is launched."""
    EXE_PATH      = "exe_path"       # direct executable path
    LNK_SHORTCUT  = "lnk_shortcut"  # .lnk Start Menu shortcut
    UWP_APPID     = "uwp_appid"      # explorer.exe shell:AppsFolder\<AppUserModelId>
    COMMAND       = "command"         # shell command (system_control)
    UNKNOWN       = "unknown"


# =============================================================================
# ApplicationRecord
# =============================================================================

@dataclass
class ApplicationRecord:
    """
    Normalized, source-agnostic record for a discovered application.

    Fields
    ------
    id : str
        Deterministic, normalized key (e.g. "google_chrome").
    name : str
        Raw display name from discovery source.
    normalized_name : str
        Lowercase, whitespace-collapsed name for matching.
    executable : str
        Executable filename (e.g. "chrome.exe"), without path.
    executable_path : str
        Full absolute path to executable, if known.
    launch_command : str
        The command/path/AppID used to launch the app.
    app_user_model_id : str
        UWP AppUserModelId (e.g. "Spotify.exe"), if applicable.
    install_location : str
        Install directory, if discoverable.
    source : DiscoverySource
        Which source found this record.
    publisher : str
        Publisher/vendor name, if available.
    version : str
        Application version string, if available.
    icon_path : str
        Path to icon file, if discoverable.
    launch_mechanism : LaunchMechanism
        How to launch this app.
    availability : AvailabilityState
        Current availability — AVAILABLE, UNAVAILABLE, or UNKNOWN.
    discovered_at : float
        Unix timestamp when first discovered.
    last_verified : float
        Unix timestamp of last health check. 0.0 = never.
    aliases : List[str]
        Additional names/aliases for fuzzy matching.
    metadata : Dict[str, Any]
        Extra source-specific data.
    """
    id:                 str
    name:               str
    normalized_name:    str
    executable:         str                = ""
    executable_path:    str                = ""
    launch_command:     str                = ""
    app_user_model_id:  str                = ""
    install_location:   str                = ""
    source:             DiscoverySource    = DiscoverySource.UNKNOWN
    publisher:          str                = ""
    version:            str                = ""
    icon_path:          str                = ""
    launch_mechanism:   LaunchMechanism    = LaunchMechanism.UNKNOWN
    availability:       AvailabilityState  = AvailabilityState.UNKNOWN
    discovered_at:      float              = field(default_factory=time.time)
    last_verified:      float              = 0.0
    aliases:            List[str]          = field(default_factory=list)
    metadata:           Dict[str, Any]     = field(default_factory=dict)

    def is_available(self) -> bool:
        return self.availability == AvailabilityState.AVAILABLE

    def best_launch_target(self) -> str:
        """Return the best string to pass to the launcher."""
        if self.executable_path:
            return self.executable_path
        if self.launch_command:
            return self.launch_command
        if self.app_user_model_id:
            return self.app_user_model_id
        return self.id

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id":                self.id,
            "name":              self.name,
            "normalized_name":   self.normalized_name,
            "executable":        self.executable,
            "executable_path":   self.executable_path,
            "launch_command":    self.launch_command,
            "app_user_model_id": self.app_user_model_id,
            "install_location":  self.install_location,
            "source":            self.source.value,
            "publisher":         self.publisher,
            "version":           self.version,
            "icon_path":         self.icon_path,
            "launch_mechanism":  self.launch_mechanism.value,
            "availability":      self.availability.value,
            "discovered_at":     self.discovered_at,
            "last_verified":     self.last_verified,
            "aliases":           self.aliases,
            "metadata":          self.metadata,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ApplicationRecord":
        def _safe_source(val: str) -> "DiscoverySource":
            try:
                return DiscoverySource(val)
            except ValueError:
                return DiscoverySource.UNKNOWN

        def _safe_mechanism(val: str) -> "LaunchMechanism":
            try:
                return LaunchMechanism(val)
            except ValueError:
                return LaunchMechanism.UNKNOWN

        def _safe_availability(val: str) -> "AvailabilityState":
            try:
                return AvailabilityState(val)
            except ValueError:
                return AvailabilityState.UNKNOWN

        return cls(
            id=d.get("id", ""),
            name=d.get("name", ""),
            normalized_name=d.get("normalized_name", ""),
            executable=d.get("executable", ""),
            executable_path=d.get("executable_path", ""),
            launch_command=d.get("launch_command", ""),
            app_user_model_id=d.get("app_user_model_id", ""),
            install_location=d.get("install_location", ""),
            source=_safe_source(d.get("source", "unknown")),
            publisher=d.get("publisher", ""),
            version=d.get("version", ""),
            icon_path=d.get("icon_path", ""),
            launch_mechanism=_safe_mechanism(d.get("launch_mechanism", "unknown")),
            availability=_safe_availability(d.get("availability", "unknown")),
            discovered_at=d.get("discovered_at", 0.0),
            last_verified=d.get("last_verified", 0.0),
            aliases=d.get("aliases", []),
            metadata=d.get("metadata", {}),
        )

    def __repr__(self) -> str:
        return (
            f"<ApplicationRecord id={self.id!r} name={self.name!r} "
            f"availability={self.availability.value} "
            f"source={self.source.value}>"
        )


# =============================================================================
# ScanResult — returned by individual discovery sources
# =============================================================================

@dataclass
class ScanResult:
    """Result from a single discovery source scan."""
    source:        DiscoverySource
    records:       List[ApplicationRecord] = field(default_factory=list)
    success:       bool                    = True
    error:         str                     = ""
    duration_s:    float                   = 0.0
    apps_found:    int                     = 0

    def __post_init__(self) -> None:
        self.apps_found = len(self.records)
