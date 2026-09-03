
from __future__ import annotations
import logging, time
from typing import Optional
from core.presence.models import PresenceEvent, PresenceEventType, UserActivityState
log = logging.getLogger("orbit.presence.activity")
_DEFAULT_IDLE_THRESHOLD_S: float = 60.0

def _get_system_idle_s() -> Optional[float]:
    try:
        import ctypes
        class _LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
        lii = _LASTINPUTINFO(); lii.cbSize = ctypes.sizeof(lii)
        ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii))
        millis = ctypes.windll.kernel32.GetTickCount() - lii.dwTime
        return millis / 1000.0
    except Exception: return None

class ActivityTracker:
    """Tracks user idle/active state. Uses system idle time (ctypes) when available,
    falls back to window-change event tracking otherwise."""
    def __init__(self, idle_threshold_s: float = _DEFAULT_IDLE_THRESHOLD_S):
        self._idle_threshold_s = max(10.0, idle_threshold_s)
        self._last_activity_ts = time.time()
        self._last_state = UserActivityState.UNKNOWN
        self._use_system_idle = _get_system_idle_s() is not None
    def record_event(self, event: PresenceEvent) -> None:
        if event.event_type in {PresenceEventType.APPLICATION_ACTIVATED,
                                 PresenceEventType.WINDOW_CHANGED,
                                 PresenceEventType.USER_BECAME_ACTIVE}:
            self._last_activity_ts = event.timestamp
    def idle_duration_s(self) -> float:
        s = _get_system_idle_s()
        return s if s is not None else time.time() - self._last_activity_ts
    def get_state(self) -> UserActivityState:
        idle = self.idle_duration_s()
        self._last_state = (UserActivityState.ACTIVE if idle < self._idle_threshold_s
                            else UserActivityState.IDLE)
        return self._last_state
    def last_activity_timestamp(self) -> float: return self._last_activity_ts
    def to_dict(self) -> dict:
        return {"state": str(self.get_state()),
                "idle_duration_s": round(self.idle_duration_s(), 1),
                "last_activity_ts": self._last_activity_ts,
                "idle_threshold_s": self._idle_threshold_s,
                "use_system_idle": self._use_system_idle}
