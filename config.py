"""
ORBIT Configuration
"""

import os


class Config:
    """Central configuration for the ORBIT assistant."""

    # General
    ASSISTANT_NAME: str = "ORBIT"
    VERSION: str = "0.1.0"
    DEBUG: bool = os.getenv("ORBIT_DEBUG", "false").lower() == "true"

    # Paths
    BASE_DIR: str = os.path.dirname(os.path.abspath(__file__))
    DATA_DIR: str = os.path.join(BASE_DIR, "data")
    MEMORY_FILE: str = os.path.join(DATA_DIR, "memory.json")

    # AI engine settings (override via environment variables)
    AI_MODEL: str = os.getenv("ORBIT_MODEL", "gpt-4o")
    AI_API_KEY: str = os.getenv("ORBIT_API_KEY", "")
    MAX_TOKENS: int = int(os.getenv("ORBIT_MAX_TOKENS", "2048"))

    # Permission levels: "low" | "medium" | "high"
    PERMISSION_LEVEL: str = os.getenv("ORBIT_PERMISSION_LEVEL", "medium")
