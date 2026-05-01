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
            print("\nShutting down ORBIT...")
            break


if __name__ == "__main__":
    main()
