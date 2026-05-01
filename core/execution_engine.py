"""
ORBIT - Execution Engine
Dispatches verified intents to the correct module.
"""

from __future__ import annotations
from config import Config


class ExecutionEngine:
    def __init__(self, config: Config) -> None:
        self.config = config
        self._modules: dict = {}
        self._load_modules()

    def _load_modules(self) -> None:
        from modules.system_control import SystemControl
        from modules.file_manager import FileManager
        from modules.ai_engine import AIEngine
        from modules.automation import Automation

        self._modules = {
            "system": SystemControl(self.config),
            "file": FileManager(self.config),
            "ai": AIEngine(self.config),
            "automation": Automation(self.config),
        }

    def run(self, intent: str, raw_input: str) -> str:
        """Route the intent to the appropriate module."""
        module_key = intent.split(":")[0] if ":" in intent else "ai"
        module = self._modules.get(module_key, self._modules["ai"])
        return module.handle(intent, raw_input)
