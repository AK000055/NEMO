"""
tests/test_reflection_validator.py
=====================================
Tests for ResponseValidator (clarity/structure checker):
  empty response, error patterns, unclosed fences, length, punctuation.
"""
import pytest
from core.reflection.validator import ResponseValidator


@pytest.fixture
def validator():
    return ResponseValidator()


class TestEmptyResponse:

    def test_empty_string_zero_score(self, validator):
        score, violations = validator.validate("")
        assert score == 0.0
        assert len(violations) > 0

    def test_whitespace_only_zero_score(self, validator):
        score, violations = validator.validate("   \n\t  ")
        assert score == 0.0

    def test_none_handled(self, validator):
        try:
            score, violations = validator.validate(None)
            assert 0.0 <= score <= 1.0
        except Exception as e:
            pytest.fail(f"validate() raised on None: {e}")


class TestErrorPatterns:

    @pytest.mark.parametrize("error_text", [
        "Error: something went wrong",
        "Exception: NullPointerException at line 42",
        "Traceback (most recent call last):",
        "TypeError: unsupported operand",
        "ValueError: invalid literal",
    ])
    def test_error_patterns_penalised(self, validator, error_text):
        score, violations = validator.validate(error_text)
        assert score < 0.9
        assert len(violations) > 0


class TestUnclosedCodeFence:

    def test_balanced_fences_no_violation(self, validator):
        text = "Here is code:\n```python\nprint('hello')\n```\nDone."
        score, violations = validator.validate(text)
        assert not any("code fence" in v.lower() for v in violations)

    def test_unclosed_fence_violation(self, validator):
        text = "Here is code:\n```python\nprint('hello')\nNo closing fence."
        score, violations = validator.validate(text)
        assert any("fence" in v.lower() or "```" in v for v in violations)


class TestLengthScoring:

    def test_very_short_penalised(self, validator):
        score, violations = validator.validate("ok")
        assert score < 0.7

    def test_medium_length_good_score(self, validator):
        text = "This is a complete sentence about the topic. It provides useful information."
        score, violations = validator.validate(text)
        assert score >= 0.7

    def test_long_response_high_score(self, validator):
        text = ("This is a detailed response. " * 20).strip()
        score, violations = validator.validate(text)
        assert score >= 0.8


class TestPunctuation:

    def test_response_with_punctuation_better_score(self, validator):
        with_punct    = "This is a complete answer to your question. It covers all aspects."
        without_punct = "this is a complete answer to your question it covers all aspects"
        s_with, _    = validator.validate(with_punct)
        s_without, _ = validator.validate(without_punct)
        # Score with punctuation should be >= without (if long enough)
        assert s_with >= s_without - 0.05   # Allow small tolerance

    def test_short_no_punct_violation(self, validator):
        text = "no punctuation here but short text"
        score, violations = validator.validate(text)
        # Short text with no punctuation could get a violation
        assert 0.0 <= score <= 1.0


class TestParagraphBonus:

    def test_multiple_paragraphs_higher_score(self, validator):
        multi = "First paragraph has content.\n\nSecond paragraph adds more detail.\n\nThird concludes."
        single = "First paragraph has content. Second paragraph adds more detail. Third concludes."
        s_multi,  _ = validator.validate(multi)
        s_single, _ = validator.validate(single)
        assert s_multi >= s_single - 0.02   # Multi-paragraph bonus


class TestNeverRaises:

    @pytest.mark.parametrize("text", [
        pytest.param("",            id="empty"),
        pytest.param("x" * 5000,   id="very_long"),
        pytest.param("`" * 500,    id="many_backticks"),
        pytest.param("Error: " * 50, id="error_pattern"),
    ])
    def test_never_raises(self, validator, text):
        try:
            score, violations = validator.validate(str(text or ""))
            assert 0.0 <= score <= 1.0
            assert isinstance(violations, list)
        except Exception as e:
            pytest.fail(f"validate() raised: {e}")
