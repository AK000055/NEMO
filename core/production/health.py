"""
NEMO — core/production/health.py
===================================
Subsystem health status model.

Provides types for representing NEMO subsystem health without exposing
any secrets, API keys, or credentials.

Statuses:
    READY       — subsystem is fully operational
    DEGRADED    — subsystem works but at reduced capacity
    UNAVAILABLE — subsystem could not be reached or activated
    DISABLED    — subsystem intentionally disabled by configuration
    ERROR       — subsystem failed with an error

SECURITY: diagnostics dicts must never contain API keys, tokens,
passwords, or any secret-bearing content.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional


class HealthStatus(Enum):
    READY       = "READY"
    DEGRADED    = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"
    DISABLED    = "DISABLED"
    ERROR       = "ERROR"

    @property
    def is_operational(self) -> bool:
        """True if the subsystem can serve requests."""
        return self in (HealthStatus.READY, HealthStatus.DEGRADED)

    @property
    def symbol(self) -> str:
        """Terminal-friendly one-character symbol."""
        return {
            HealthStatus.READY:       "✓",
            HealthStatus.DEGRADED:    "~",
            HealthStatus.UNAVAILABLE: "✗",
            HealthStatus.DISABLED:    "-",
            HealthStatus.ERROR:       "!",
        }[self]


@dataclass
class SubsystemHealth:
    """
    Health report for a single NEMO subsystem.

    SECURITY: The diagnostics dict MUST NOT contain secrets.
    """
    name:           str
    status:         HealthStatus
    message:        str                    = ""
    version:        Optional[str]          = None
    latency_ms:     Optional[float]        = None
    last_check:     datetime               = field(default_factory=lambda: datetime.now(timezone.utc))
    error_category: Optional[str]          = None   # NEMOErrorCategory.name
    diagnostics:    Dict[str, Any]         = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "name":           self.name,
            "status":         self.status.value,
            "message":        self.message,
            "version":        self.version,
            "latency_ms":     round(self.latency_ms, 2) if self.latency_ms is not None else None,
            "last_check":     self.last_check.isoformat(),
            "error_category": self.error_category,
            "diagnostics":    self.diagnostics,
        }

    def format_row(self, name_width: int = 28) -> str:
        """Format as a single terminal table row."""
        status_str = f"[{self.status.value:<12}]"
        name_str   = self.name.ljust(name_width)
        latency    = f" ({self.latency_ms:.0f}ms)" if self.latency_ms is not None else ""
        note       = f"  {self.message}" if self.message else ""
        return f"  {name_str}  {status_str}{latency}{note}"


@dataclass
class SystemHealth:
    """
    Aggregate health report for the entire NEMO system.

    SECURITY: to_dict() and format_table() must never expose secrets.
    """
    overall:      HealthStatus
    subsystems:   List[SubsystemHealth]
    timestamp:    datetime              = field(default_factory=lambda: datetime.now(timezone.utc))
    nemo_version: str                   = ""

    @classmethod
    def from_subsystems(cls, subsystems: List[SubsystemHealth], nemo_version: str = "") -> "SystemHealth":
        """Derive overall status from subsystem statuses."""
        statuses = {s.status for s in subsystems}
        if HealthStatus.ERROR in statuses:
            overall = HealthStatus.ERROR
        elif HealthStatus.DEGRADED in statuses:
            overall = HealthStatus.DEGRADED
        elif HealthStatus.UNAVAILABLE in statuses:
            overall = HealthStatus.DEGRADED
        elif all(s.status == HealthStatus.DISABLED for s in subsystems):
            overall = HealthStatus.DISABLED
        else:
            overall = HealthStatus.READY
        return cls(overall=overall, subsystems=subsystems, nemo_version=nemo_version)

    def to_dict(self) -> dict:
        """Serialise to a plain dict. Never contains secrets."""
        return {
            "overall":      self.overall.value,
            "nemo_version": self.nemo_version,
            "timestamp":    self.timestamp.isoformat(),
            "subsystems":   [s.to_dict() for s in self.subsystems],
        }

    def to_json(self, indent: int = 2) -> str:
        """Serialise to JSON string for nemo_diagnostics output."""
        return json.dumps(self.to_dict(), indent=indent, default=str)

    def format_table(self) -> str:
        """Return a human-readable terminal table of all subsystems."""
        name_width = max((len(s.name) for s in self.subsystems), default=20) + 2
        header = [
            f"NEMO System Health  (v{self.nemo_version})",
            "=" * (name_width + 30),
            f"  {'Subsystem'.ljust(name_width)}  {'Status'}",
            "-" * (name_width + 30),
        ]
        rows = [s.format_row(name_width) for s in self.subsystems]
        footer = [
            "-" * (name_width + 30),
            f"  Overall: {self.overall.value}",
            f"  Checked: {self.timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')}",
        ]
        return "\n".join(header + rows + footer)

    def format_degraded_warning(self) -> str:
        """Return a concise one-line warning for degraded starts."""
        problems = [
            s.name for s in self.subsystems
            if s.status in (HealthStatus.ERROR, HealthStatus.UNAVAILABLE)
        ]
        if not problems:
            return ""
        names = ", ".join(problems[:3])
        suffix = f" (+{len(problems) - 3} more)" if len(problems) > 3 else ""
        return (
            f"NEMO started with degraded capabilities "
            f"({names}{suffix}).\n"
            f"Run `nemo_status` for details."
        )
