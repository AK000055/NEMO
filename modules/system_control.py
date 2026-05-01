"""
ORBIT - System Control Module
Handles OS-level operations on Windows.
"""

from __future__ import annotations
import subprocess
import psutil
from config import Config


class SystemControl:
    def __init__(self, config: Config) -> None:
        self.config = config

    def handle(self, intent: str, raw_input: str) -> str:
        sub = intent.split(":")[1] if ":" in intent else ""
        if sub == "control":
            return self._control(raw_input)
        return "[SystemControl] Unknown sub-intent."

    def _control(self, raw_input: str) -> str:
        text = raw_input.lower()
        if "shutdown" in text:
            subprocess.run(["shutdown", "/s", "/t", "60"], check=False)
            return "Shutdown scheduled in 60 seconds."
        if "restart" in text:
            subprocess.run(["shutdown", "/r", "/t", "60"], check=False)
            return "Restart scheduled in 60 seconds."
        cpu = psutil.cpu_percent(interval=1)
        mem = psutil.virtual_memory().percent
        return f"CPU: {cpu}%  |  Memory: {mem}%"
