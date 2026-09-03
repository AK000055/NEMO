
from __future__ import annotations
import logging, threading
from collections import deque
from typing import Callable, Deque, List
from core.presence.models import PresenceEvent
log = logging.getLogger("orbit.presence.events")
_DEFAULT_BUFFER_SIZE = 50

class EventMonitor:
    """Thread-safe event bus for Presence events."""
    def __init__(self, buffer_size: int = _DEFAULT_BUFFER_SIZE):
        self._buffer: Deque[PresenceEvent] = deque(maxlen=buffer_size)
        self._subscribers: List[Callable[[PresenceEvent], None]] = []
        self._lock = threading.Lock()
        self._event_count: int = 0
    def subscribe(self, callback: Callable[[PresenceEvent], None]) -> None:
        with self._lock:
            if callback not in self._subscribers: self._subscribers.append(callback)
    def unsubscribe(self, callback: Callable[[PresenceEvent], None]) -> None:
        with self._lock:
            try: self._subscribers.remove(callback)
            except ValueError: pass
    def publish(self, event: PresenceEvent) -> None:
        with self._lock:
            self._buffer.append(event); self._event_count += 1
            subs = list(self._subscribers)
        for cb in subs:
            try: cb(event)
            except Exception as e: log.debug("Subscriber error: %s", e)
    def recent_events(self, n: int = 10) -> List[PresenceEvent]:
        with self._lock: events = list(self._buffer)
        return list(reversed(events[-n:]))
    def clear(self) -> None:
        with self._lock: self._buffer.clear(); self._event_count = 0
    @property
    def event_count(self) -> int: return self._event_count
    @property
    def subscriber_count(self) -> int:
        with self._lock: return len(self._subscribers)
