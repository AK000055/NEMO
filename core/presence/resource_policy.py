"""
core/presence/resource_policy.py
==================================
NEMO Phase 21A — Presence Resource Policy

Controls observation throttle rates based on:
  - Current PresenceMode (OFF / SIMPLE / LIVE / HYPER)
  - System CPU load (NORMAL / HIGH_LOAD / VERY_HIGH_LOAD)

Target hardware: Intel Core i5-13420H, 16 GB DDR5, no discrete GPU.
NEMO must coexist with Chrome, VS Code, Word, PowerPoint, Excel, Spotify.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional

from core.presence.models import PresenceMode, ResourceLoadState

log = logging.getLogger("orbit.presence.resource")

# CPU load thresholds
_DEFAULT_CPU_HIGH_THRESHOLD:      float = 70.0   # %
_DEFAULT_CPU_VERY_HIGH_THRESHOLD: float = 85.0   # %


@dataclass
class ObservationThrottle:
    """
    Throttle settings controlling observation frequency.

    All values are in seconds.  0 means the component is disabled.

    Attributes
    ----------
    window_poll_s    : Interval between active-window polls.
    idle_check_s     : Interval between user-idle state checks.
    context_agg_s    : Interval between context aggregation runs.
    screen_capture_s : Interval between screen captures (0 = disabled).
    """
    window_poll_s:    float = 2.0
    idle_check_s:     float = 5.0
    context_agg_s:   float = 10.0
    screen_capture_s: float = 0.0   # 0 = disabled

    def to_dict(self) -> Dict:
        return {
            "window_poll_s":    self.window_poll_s,
            "idle_check_s":     self.idle_check_s,
            "context_agg_s":   self.context_agg_s,
            "screen_capture_s": self.screen_capture_s,
        }


# Base throttle settings per mode
_THROTTLE_BY_MODE: Dict[PresenceMode, ObservationThrottle] = {
    # OFF: all components disabled
    PresenceMode.OFF:    ObservationThrottle(0.0, 0.0, 0.0, 0.0),
    # SIMPLE: lightweight — no screenshots, gentle polling
    PresenceMode.SIMPLE: ObservationThrottle(2.0, 5.0, 10.0, 0.0),
    # LIVE: more responsive, still no auto-screenshots in Phase 21A
    PresenceMode.LIVE:   ObservationThrottle(1.0, 3.0, 5.0,  0.0),
    # HYPER: higher frequency, infrastructure for future phases
    PresenceMode.HYPER:  ObservationThrottle(0.5, 2.0, 3.0,  0.0),
}

# Load multipliers — applied on top of base throttle under load
_LOAD_MULTIPLIERS: Dict[ResourceLoadState, float] = {
    ResourceLoadState.NORMAL:         1.0,
    ResourceLoadState.HIGH_LOAD:      2.0,   # double intervals
    ResourceLoadState.VERY_HIGH_LOAD: 4.0,   # quadruple intervals
}


class ResourcePolicy:
    """
    Manages observation throttle based on mode and system load.

    Usage
    -----
    policy = ResourcePolicy(config={})
    throttle = policy.get_throttle(mode, cpu_percent)
    time.sleep(throttle.window_poll_s)
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        cfg = config or {}
        self._cpu_high_threshold: float      = float(
            cfg.get("resource_cpu_high_threshold",      _DEFAULT_CPU_HIGH_THRESHOLD)
        )
        self._cpu_very_high_threshold: float = float(
            cfg.get("resource_cpu_very_high_threshold", _DEFAULT_CPU_VERY_HIGH_THRESHOLD)
        )

    def classify_load(self, cpu_percent: float) -> ResourceLoadState:
        """
        Classify current CPU load into a ResourceLoadState.

        Parameters
        ----------
        cpu_percent : Current CPU usage 0..100.
        """
        if cpu_percent >= self._cpu_very_high_threshold:
            return ResourceLoadState.VERY_HIGH_LOAD
        if cpu_percent >= self._cpu_high_threshold:
            return ResourceLoadState.HIGH_LOAD
        return ResourceLoadState.NORMAL

    def get_throttle(
        self,
        mode: PresenceMode,
        cpu_percent: float = 0.0,
    ) -> ObservationThrottle:
        """
        Return the effective ObservationThrottle for the given mode and CPU load.

        OFF mode always returns all-zero throttle (nothing runs).
        Under high load, intervals are multiplied to reduce observation frequency.

        Parameters
        ----------
        mode        : Current PresenceMode.
        cpu_percent : Current CPU usage percentage (0..100).
        """
        base = _THROTTLE_BY_MODE.get(mode, _THROTTLE_BY_MODE[PresenceMode.OFF])
        if mode == PresenceMode.OFF:
            return base  # short-circuit — all zeros

        load_state = self.classify_load(cpu_percent)
        multiplier = _LOAD_MULTIPLIERS[load_state]

        if multiplier == 1.0:
            return base

        return ObservationThrottle(
            window_poll_s    = base.window_poll_s    * multiplier,
            idle_check_s     = base.idle_check_s     * multiplier,
            context_agg_s   = base.context_agg_s   * multiplier,
            screen_capture_s = 0.0,   # never capture under load
        )

    def should_observe(self, mode: PresenceMode) -> bool:
        """Return True when any observation should run (mode is not OFF)."""
        return mode.is_observing()
