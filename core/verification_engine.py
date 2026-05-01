"""
ORBIT - Verification Engine
Classifies user input into structured intents.
"""

from __future__ import annotations
import re
from config import Config


class VerificationEngine:
    def __init__(self, config: Config) -> None:
        self.config = config

    def classify(self, raw_input: str) -> str:
        """Return an intent string such as 'ai:chat', 'file:read', etc."""
        text = raw_input.lower()

        if re.search(r"\b(open|close|kill|process|volume|shutdown|restart)\b", text):
            return "system:control"
        if re.search(r"\b(file|folder|directory|read|write|delete|copy|move)\b", text):
            return "file:manage"
        if re.search(r"\b(automate|click|type|schedule|macro)\b", text):
            return "automation:run"

        # Default: send to AI engine
        return "ai:chat"
