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
