"""
ORBIT - Command Processor
Routes raw user input to the appropriate module or engine.
"""

from __future__ import annotations
from config import Config
from core.execution_engine import ExecutionEngine
from core.permission_engine import PermissionEngine
from core.verification_engine import VerificationEngine


class CommandProcessor:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.permission_engine = PermissionEngine(config)
        self.execution_engine = ExecutionEngine(config)
        self.verification_engine = VerificationEngine(config)

    def process(self, raw_input: str) -> str:
        """Parse, verify, and execute a user command."""
        # 1. Verify intent
        intent = self.verification_engine.classify(raw_input)

        # 2. Check permissions
        if not self.permission_engine.is_allowed(intent):
            return f"[ORBIT] Permission denied for action: '{intent}'."

        # 3. Execute
        result = self.execution_engine.run(intent, raw_input)
        return result
