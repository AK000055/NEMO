"""
ORBIT / NEMO — tests/test_phase23c_nlp_parser.py
=================================================
Phase 23C: Unit tests verifying GAP-23-004 fix:
- "type <text>" command parsing in NLPWorkflowParser
- module="keyboard", action="type_text"
- Preserving casing and punctuation in "type Hello, World!"
- Handling edge cases: "type hello", "type hello world", "type", whitespace, empty string
- Chained commands with "type"
- Aliases: "keyboard type", "enter text"
- Regressions on existing commands (browser, system, file)
- Security: safe parsing of payloads without shell execution
"""

import pytest
from core.nlp_workflow_parser import NLPWorkflowParser


@pytest.fixture
def parser() -> NLPWorkflowParser:
    return NLPWorkflowParser(verbose=False)


class TestNLPParserTypeText:
    """Test suite for type <text> workflow step extraction."""

    def test_type_hello_single_token(self, parser: NLPWorkflowParser):
        """'type hello' parses to keyboard.type_text with text='hello'."""
        steps = parser.parse("type hello")
        assert len(steps) == 1
        s = steps[0]
        assert s["module"] == "keyboard"
        assert s["action"] == "type_text"
        assert s["params"] == {"text": "hello"}
        assert s["label"] == "Type: 'hello'"
        assert s["meta"]["intent"] == "type_text"
        assert s["meta"]["confidence"] >= 0.8

    def test_type_hello_world_multi_word(self, parser: NLPWorkflowParser):
        """'type hello world' parses multi-word text payload."""
        steps = parser.parse("type hello world")
        assert len(steps) == 1
        s = steps[0]
        assert s["module"] == "keyboard"
        assert s["action"] == "type_text"
        assert s["params"] == {"text": "hello world"}
        assert s["label"] == "Type: 'hello world'"

    def test_type_preserves_casing_and_punctuation(self, parser: NLPWorkflowParser):
        """'type Hello, World!' must preserve uppercase letters and punctuation."""
        steps = parser.parse("type Hello, World!")
        assert len(steps) == 1
        s = steps[0]
        assert s["module"] == "keyboard"
        assert s["action"] == "type_text"
        assert s["params"] == {"text": "Hello, World!"}
        assert s["label"] == "Type: 'Hello, World!'"
        assert s["meta"]["raw"] == "type Hello, World!"

    def test_type_empty_arg(self, parser: NLPWorkflowParser):
        """'type' with no argument must not crash, producing empty text."""
        steps = parser.parse("type")
        assert len(steps) == 1
        s = steps[0]
        assert s["module"] == "keyboard"
        assert s["action"] == "type_text"
        assert s["params"] == {"text": ""}
        assert s["label"] == "Type text"

    def test_type_whitespace_only(self, parser: NLPWorkflowParser):
        """'type    ' with only whitespace argument produces empty text."""
        steps = parser.parse("type   ")
        assert len(steps) == 1
        s = steps[0]
        assert s["module"] == "keyboard"
        assert s["action"] == "type_text"
        assert s["params"] == {"text": ""}
        assert s["label"] == "Type text"

    def test_empty_string_input(self, parser: NLPWorkflowParser):
        """Empty input produces fallback unknown step gracefully."""
        steps = parser.parse("")
        assert len(steps) == 1
        s = steps[0]
        assert s["module"] == "unknown"
        assert s["action"] == "unrecognised"

    def test_keyboard_type_alias(self, parser: NLPWorkflowParser):
        """'keyboard type Special string #123' routes to keyboard.type_text."""
        steps = parser.parse("keyboard type Special string #123")
        assert len(steps) == 1
        s = steps[0]
        assert s["module"] == "keyboard"
        assert s["action"] == "type_text"
        assert s["params"] == {"text": "Special string #123"}

    def test_enter_text_alias(self, parser: NLPWorkflowParser):
        """'enter text my_password' routes to keyboard.type_text."""
        steps = parser.parse("enter text my_password")
        assert len(steps) == 1
        s = steps[0]
        assert s["module"] == "keyboard"
        assert s["action"] == "type_text"
        assert s["params"] == {"text": "my_password"}

    def test_chained_command_open_and_type(self, parser: NLPWorkflowParser):
        """'open notepad and type Hello, World!' produces 2 distinct steps."""
        steps = parser.parse("open notepad and type Hello, World!")
        assert len(steps) == 2

        step1 = steps[0]
        assert step1["module"] == "system"
        assert step1["action"] == "open_application"
        assert step1["params"]["app_name"] == "notepad"

        step2 = steps[1]
        assert step2["module"] == "keyboard"
        assert step2["action"] == "type_text"
        assert step2["params"] == {"text": "Hello, World!"}

    def test_chained_command_type_then_next(self, parser: NLPWorkflowParser):
        """'type Hello, World!, then open notepad' splits correctly."""
        steps = parser.parse("type Hello, World!, then open notepad")
        assert len(steps) == 2

        step1 = steps[0]
        assert step1["module"] == "keyboard"
        assert step1["action"] == "type_text"
        assert step1["params"] == {"text": "Hello, World!"}

        step2 = steps[1]
        assert step2["module"] == "system"
        assert step2["action"] == "open_application"
        assert step2["params"]["app_name"] == "notepad"

    def test_build_step_direct_call(self, parser: NLPWorkflowParser):
        """Direct call to parser.build_step('type Hello, World!') works without error."""
        step = parser.build_step("type Hello, World!")
        assert step["module"] == "keyboard"
        assert step["action"] == "type_text"
        assert step["params"] == {"text": "Hello, World!"}

    def test_no_shell_injection(self, parser: NLPWorkflowParser):
        """Parsing shell metacharacters produces literal string parameters with no side effects."""
        malicious_input = "type $(calc.exe) && rm -rf / ; dir"
        steps = parser.parse(malicious_input)
        assert len(steps) >= 1
        # First step is type_text with literal content
        assert steps[0]["module"] == "keyboard"
        assert steps[0]["action"] == "type_text"
        assert "$(calc.exe)" in steps[0]["params"]["text"]


class TestNLPParserRegressions:
    """Ensure existing commands still function without regression."""

    def test_regression_open_application(self, parser: NLPWorkflowParser):
        steps = parser.parse("open notepad")
        assert len(steps) == 1
        assert steps[0]["module"] == "system"
        assert steps[0]["action"] == "open_application"
        assert steps[0]["params"]["app_name"] == "notepad"

    def test_regression_google_search(self, parser: NLPWorkflowParser):
        steps = parser.parse("search quantum computing")
        assert len(steps) == 1
        assert steps[0]["module"] == "browser"
        assert steps[0]["action"] == "google_search"
        assert "quantum computing" in steps[0]["params"]["query"]

    def test_regression_browser_tab(self, parser: NLPWorkflowParser):
        steps = parser.parse("new tab")
        assert len(steps) == 1
        assert steps[0]["module"] == "browser"
        assert steps[0]["action"] == "new_tab"

    def test_regression_create_folder(self, parser: NLPWorkflowParser):
        steps = parser.parse("create folder project_omega")
        assert len(steps) == 1
        assert steps[0]["module"] == "file"
        assert steps[0]["action"] == "create_folder"
        assert "project_omega" in steps[0]["params"]["folder_path"]
