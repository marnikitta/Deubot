import pytest

from deubot.bot_helpers import parse_callback_data, CallbackData, split_message, strip_html

pytestmark = pytest.mark.unit


class TestParseCallbackData:
    """Test callback parsing - the only non-trivial logic extracted from bot.py."""

    def test_reveal(self):
        result = parse_callback_data("reveal_123")
        assert result == CallbackData(action="reveal", phrase_id="123", quality=None)

    def test_quality(self):
        result = parse_callback_data("quality_123_4")
        assert result == CallbackData(action="quality", phrase_id="123", quality=4)

    def test_invalid_returns_none(self):
        assert parse_callback_data("") is None
        assert parse_callback_data("unknown_123") is None
        assert parse_callback_data("quality_123_abc") is None
        assert parse_callback_data("quality_123") is None


class TestSplitMessage:
    def test_short_text_is_single_chunk(self):
        assert split_message("Hallo\nWelt") == ["Hallo\nWelt"]

    def test_splits_on_line_boundaries_and_preserves_content(self):
        lines = [f"word {i}" for i in range(500)]
        text = "\n".join(lines)
        chunks = split_message(text, limit=100)
        assert all(len(c) <= 100 for c in chunks)
        assert "\n".join(chunks) == text

    def test_hard_splits_overlong_line(self):
        chunks = split_message("a" * 250, limit=100)
        assert chunks == ["a" * 100, "a" * 100, "a" * 50]


def test_strip_html_removes_tags_and_unescapes():
    assert strip_html("<b>der Tisch</b><br>1 &lt; 2 &amp; <tg-spoiler>x</tg-spoiler>") == "der Tisch1 < 2 & x"
