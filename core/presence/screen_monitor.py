
from __future__ import annotations
import logging, time
from typing import Any, Optional
from core.presence.models import PresenceMode, PrivacyLevel
log = logging.getLogger("orbit.presence.screen")
SCREEN_DATA_CLOUD_UPLOAD: bool = False

class ScreenMonitor:
    """Screen monitoring infrastructure. Phase 21A: auto-capture DISABLED in all modes.
    Delegates capture to core.computer_use.screen.ScreenCapture when permitted."""
    def __init__(self, privacy_policy=None):
        self._privacy_policy = privacy_policy
        self._screen_capture = None
        self._last_capture_ts: float = 0.0
        self._capture_count: int = 0
    def _get_capture(self):
        if self._screen_capture is None:
            try:
                from core.computer_use.screen import ScreenCapture
                self._screen_capture = ScreenCapture()
            except Exception as e: log.debug("ScreenCapture unavailable: %s", e)
        return self._screen_capture
    def is_available(self) -> bool:
        cap = self._get_capture()
        try: return cap.is_available() if cap else False
        except Exception: return False
    def capture_if_permitted(self, privacy_level: PrivacyLevel,
                             mode: PresenceMode) -> Optional[Any]:
        """Phase 21A: always returns None. Auto-capture disabled in all modes."""
        return None   # Phase 21A guard
    @property
    def capture_count(self) -> int: return self._capture_count
    def to_dict(self) -> dict:
        return {"available": self.is_available(), "capture_count": self._capture_count,
                "screen_cloud_upload": SCREEN_DATA_CLOUD_UPLOAD,
                "phase21a_auto_capture": False}
