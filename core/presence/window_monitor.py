
from __future__ import annotations
import logging, time
from typing import Optional, Tuple
from core.presence.models import PresenceEvent, PresenceEventType, PresenceMode, PrivacyLevel
log = logging.getLogger("orbit.presence.window")
_APP_MAP = [
    ("visual studio code","Visual Studio Code"),("vscode","Visual Studio Code"),
    ("pycharm","PyCharm"),("notepad++","Notepad++"),("notepad","Notepad"),
    ("microsoft word","Microsoft Word"),("microsoft excel","Microsoft Excel"),
    ("microsoft powerpoint","Microsoft PowerPoint"),("word","Microsoft Word"),
    ("excel","Microsoft Excel"),("powerpoint","Microsoft PowerPoint"),
    ("google chrome","Google Chrome"),("mozilla firefox","Firefox"),
    ("microsoft edge","Microsoft Edge"),("opera","Opera"),
    ("microsoft teams","Microsoft Teams"),("slack","Slack"),
    ("discord","Discord"),("zoom","Zoom"),("spotify","Spotify"),
    ("task manager","Task Manager"),("file explorer","File Explorer"),
    ("windows explorer","File Explorer"),("powershell","PowerShell"),
    ("command prompt","Command Prompt"),("terminal","Terminal"),
]
def _infer_app_name(title: str) -> str:
    low = title.lower()
    for pat, name in _APP_MAP:
        if pat in low: return name
    if " - " in title: return title.split(" - ")[-1].strip()
    return title[:40] if title else "Unknown"
class WindowMonitor:
    """Monitors active desktop window; emits Presence events on changes.
    Delegates all window queries to core.computer_use.window.WindowManager."""
    def __init__(self, privacy_policy=None, debounce_s: float = 0.3):
        self._privacy_policy = privacy_policy
        self._debounce_s = debounce_s
        self._last_title = ""; self._last_app = ""
        self._pending_title = ""; self._pending_app = ""; self._pending_since = 0.0
        self._wm = None
    def _get_wm(self):
        if self._wm is None:
            try:
                from core.computer_use.window import WindowManager
                self._wm = WindowManager()
            except Exception as e: log.debug("WindowManager unavailable: %s", e)
        return self._wm
    def get_active_window(self) -> Tuple[str, str]:
        try:
            m = self._get_wm()
            if m is None: return "", ""
            t = m.active_window_title()
            return (_infer_app_name(t), t) if t else ("", "")
        except Exception as e: log.debug("get_active_window: %s", e); return "", ""
    def poll(self, mode=PresenceMode.SIMPLE,
             privacy_level=PrivacyLevel.SAFE) -> Optional[PresenceEvent]:
        if mode == PresenceMode.OFF: return None
        app, title = self.get_active_window()
        now = time.monotonic()
        if app == self._last_app and title == self._last_title: return None
        if app != self._pending_app or title != self._pending_title:
            self._pending_app = app; self._pending_title = title
            self._pending_since = now; return None
        if (now - self._pending_since) < self._debounce_s: return None
        et = (PresenceEventType.APPLICATION_ACTIVATED
              if app != self._last_app else PresenceEventType.WINDOW_CHANGED)
        meta = {"previous_app": self._last_app, "previous_title": self._last_title}
        self._last_app = app; self._last_title = title
        self._pending_app = ""; self._pending_title = ""
        return PresenceEvent(event_type=et, timestamp=time.time(), application=app,
                             window_title=title, mode=mode, privacy_level=privacy_level,
                             metadata=meta)
    def current_app(self) -> str: return self._last_app
    def current_title(self) -> str: return self._last_title
    def is_available(self) -> bool: return self._get_wm() is not None
