"""
ORBIT Project Structure Generator
Automatically generates the full folder and file structure
for the ORBIT Windows-based AI assistant.
"""

import os
import json

# ── Project root ──────────────────────────────────────────────────────────────
BASE_DIR = "."

# ── File contents ─────────────────────────────────────────────────────────────

FILES = {
    # Root files
    "main.py": '''\
"""
ORBIT - AI Assistant Entry Point
"""

from core.command_processor import CommandProcessor
from config import Config


def main():
    config = Config()
    processor = CommandProcessor(config)

    print("ORBIT AI Assistant initialised. Type 'exit' to quit.")
    while True:
        try:
            user_input = input("ORBIT> ").strip()
            if user_input.lower() in ("exit", "quit"):
                print("Shutting down ORBIT...")
                break
            if user_input:
                response = processor.process(user_input)
                print(response)
        except KeyboardInterrupt:
            print("\\nShutting down ORBIT...")
            break


if __name__ == "__main__":
    main()
''',

    "config.py": '''\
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
''',

    "requirements.txt": '''\
# ORBIT dependencies
openai>=1.30.0
requests>=2.31.0
pyautogui>=0.9.54
psutil>=5.9.8
rich>=13.7.1
python-dotenv>=1.0.1
''',

    # core/
    "core/command_processor.py": '''\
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
''',

    "core/execution_engine.py": '''\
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
''',

    "core/permission_engine.py": '''\
"""
ORBIT - Permission Engine
Enforces action-level permissions based on the configured level.
"""

from __future__ import annotations
from config import Config

# Map permission levels to allowed intent prefixes
PERMISSION_MAP: dict[str, set[str]] = {
    "low":    {"ai"},
    "medium": {"ai", "file"},
    "high":   {"ai", "file", "system", "automation"},
}


class PermissionEngine:
    def __init__(self, config: Config) -> None:
        self.level = config.PERMISSION_LEVEL
        self.allowed = PERMISSION_MAP.get(self.level, set())

    def is_allowed(self, intent: str) -> bool:
        prefix = intent.split(":")[0] if ":" in intent else intent
        return prefix in self.allowed
''',

    "core/verification_engine.py": '''\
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
        """Return an intent string such as \'ai:chat\', \'file:read\', etc."""
        text = raw_input.lower()

        if re.search(r"\\b(open|close|kill|process|volume|shutdown|restart)\\b", text):
            return "system:control"
        if re.search(r"\\b(file|folder|directory|read|write|delete|copy|move)\\b", text):
            return "file:manage"
        if re.search(r"\\b(automate|click|type|schedule|macro)\\b", text):
            return "automation:run"

        # Default: send to AI engine
        return "ai:chat"
''',

    # modules/
    "modules/system_control.py": '''\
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
''',

    "modules/file_manager.py": '''\
"""
ORBIT - File Manager Module
Provides safe file and directory operations.
"""

from __future__ import annotations
import os
import shutil
from config import Config


class FileManager:
    def __init__(self, config: Config) -> None:
        self.config = config

    def handle(self, intent: str, raw_input: str) -> str:
        return f"[FileManager] Received: {raw_input!r}. Implement specific file commands here."

    # ── Helpers ───────────────────────────────────────────────────────────────

    def read_file(self, path: str) -> str:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    def write_file(self, path: str, content: str) -> None:
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)

    def delete_file(self, path: str) -> None:
        os.remove(path)

    def copy(self, src: str, dst: str) -> None:
        shutil.copy2(src, dst)

    def move(self, src: str, dst: str) -> None:
        shutil.move(src, dst)

    def list_dir(self, path: str = ".") -> list[str]:
        return os.listdir(path)
''',

    "modules/ai_engine.py": '''\
"""
ORBIT - AI Engine Module
Handles natural-language conversations via an LLM backend.
"""

from __future__ import annotations
from config import Config
from utils.helpers import load_memory, save_memory


class AIEngine:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.memory = load_memory(config.MEMORY_FILE)

    def handle(self, intent: str, raw_input: str) -> str:
        """Send input to the LLM and return its response."""
        try:
            import openai
            client = openai.OpenAI(api_key=self.config.AI_API_KEY)

            # Build message history from memory
            messages = [{"role": "system", "content": f"You are {self.config.ASSISTANT_NAME}, a helpful Windows AI assistant."}]
            messages += self.memory.get("history", [])[-10:]  # last 10 turns
            messages.append({"role": "user", "content": raw_input})

            response = client.chat.completions.create(
                model=self.config.AI_MODEL,
                messages=messages,
                max_tokens=self.config.MAX_TOKENS,
            )
            reply = response.choices[0].message.content

            # Persist turn to memory
            self.memory.setdefault("history", [])
            self.memory["history"].append({"role": "user", "content": raw_input})
            self.memory["history"].append({"role": "assistant", "content": reply})
            save_memory(self.config.MEMORY_FILE, self.memory)

            return reply

        except ImportError:
            return "[AIEngine] openai package not installed. Run: pip install openai"
        except Exception as exc:  # noqa: BLE001
            return f"[AIEngine] Error: {exc}"
''',

    "modules/automation.py": '''\
"""
ORBIT - Automation Module
Provides GUI automation and task scheduling on Windows.
"""

from __future__ import annotations
from config import Config


class Automation:
    def __init__(self, config: Config) -> None:
        self.config = config

    def handle(self, intent: str, raw_input: str) -> str:
        return self._run(raw_input)

    def _run(self, raw_input: str) -> str:
        try:
            import pyautogui  # noqa: F401
            # Example placeholder — extend with real automation logic.
            return f"[Automation] Ready to automate: {raw_input!r}. Add your pyautogui logic here."
        except ImportError:
            return "[Automation] pyautogui not installed. Run: pip install pyautogui"

    def click(self, x: int, y: int) -> None:
        import pyautogui
        pyautogui.click(x, y)

    def type_text(self, text: str) -> None:
        import pyautogui
        pyautogui.typewrite(text, interval=0.05)
''',

    # utils/
    "utils/helpers.py": '''\
"""
ORBIT - Helper Utilities
"""

from __future__ import annotations
import json
import os


def load_memory(path: str) -> dict:
    """Load memory from JSON file; return empty dict if not found."""
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except json.JSONDecodeError:
            return {}
    return {}


def save_memory(path: str, data: dict) -> None:
    """Persist memory dict to JSON file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def clamp(value: float, minimum: float, maximum: float) -> float:
    """Clamp a value between minimum and maximum."""
    return max(minimum, min(value, maximum))


def truncate(text: str, max_len: int = 200, suffix: str = "...") -> str:
    """Truncate text to max_len characters."""
    return text if len(text) <= max_len else text[: max_len - len(suffix)] + suffix
''',

    # data/
    "data/memory.json": json.dumps({"history": [], "notes": {}}, indent=2) + "\n",
}

# ── __init__.py stubs ─────────────────────────────────────────────────────────

INIT_DIRS = ["core", "modules", "utils"]


# ── Generator ─────────────────────────────────────────────────────────────────

def create_structure() -> None:
    print(f"\n🚀  Generating ORBIT project under '{BASE_DIR}/'...\n")

    for rel_path, content in FILES.items():
        full_path = os.path.join(BASE_DIR, rel_path)
        dir_path = os.path.dirname(full_path)

        # Create parent directories
        os.makedirs(dir_path, exist_ok=True)

        # Write file
        with open(full_path, "w", encoding="utf-8") as f:
            f.write(content)
        print(f"  ✔  {os.path.join(BASE_DIR, rel_path)}")

    # Write __init__.py for each package directory
    for pkg in INIT_DIRS:
        init_path = os.path.join(BASE_DIR, pkg, "__init__.py")
        if not os.path.exists(init_path):
            with open(init_path, "w", encoding="utf-8") as f:
                f.write(f'"""ORBIT – {pkg} package"""\n')
            print(f"  ✔  {init_path}")

    print(f"\n✅  ORBIT project structure created successfully!\n")
    print("Next steps:")
    print("  1. pip install -r requirements.txt")
    print("  2. set ORBIT_API_KEY=<your-openai-key>   (or add to .env)")
    print("  3. python main.py\n")


if __name__ == "__main__":
    create_structure()