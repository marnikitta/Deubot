"""Tests for pronunciation and transcription formats in translation cards."""

import re

import pytest
from openai import OpenAI

from deubot.translations import ReviewDirection, TranslationService


def has_pronunciation_section(text: str) -> bool:
    """Check if text contains a proper pronunciation section with IPA and approximation.

    Expected format: <b>Pronunciation:</b> /IPA/ (approx)
    Example: <b>Pronunciation:</b> /tɪʃ/ (TISH)
    """
    # Look for pronunciation pattern: /something/ followed by (something)
    # This captures the format: /IPA/ (approx) where IPA contains phonetic chars
    # and approx is a short English approximation
    pronunciation_pattern = re.compile(
        r"pronunciation.*?/[^/]+/\s*\([A-Za-zÀ-ž][A-Za-zÀ-ž \-]*\)", re.IGNORECASE | re.DOTALL
    )
    return bool(pronunciation_pattern.search(text))


class TestNounPronunciation:
    """Test pronunciation format in noun cards."""

    pytestmark = pytest.mark.llm

    @pytest.fixture
    def translation_service(self, openai_credentials):
        client = OpenAI(api_key=openai_credentials["api_key"])
        return TranslationService(client, openai_credentials["light_model"])

    def test_masculine_noun_pronunciation(self, translation_service):
        """Test pronunciation for masculine noun."""
        card = translation_service.get_translation_card(
            "1", "der Tisch", "the table", ReviewDirection.GERMAN_TO_ENGLISH
        )
        assert has_pronunciation_section(
            card.explanation
        ), f"Missing pronunciation for noun, got: {card.explanation[:500]}"

    def test_feminine_noun_pronunciation(self, translation_service):
        """Test pronunciation for feminine noun."""
        card = translation_service.get_translation_card("1", "die Katze", "the cat", ReviewDirection.GERMAN_TO_ENGLISH)
        assert has_pronunciation_section(
            card.explanation
        ), f"Missing pronunciation for feminine noun, got: {card.explanation[:500]}"

    def test_neuter_noun_pronunciation(self, translation_service):
        """Test pronunciation for neuter noun."""
        card = translation_service.get_translation_card("1", "das Buch", "the book", ReviewDirection.GERMAN_TO_ENGLISH)
        assert has_pronunciation_section(
            card.explanation
        ), f"Missing pronunciation for neuter noun, got: {card.explanation[:500]}"


class TestVerbPronunciation:
    """Test pronunciation format in verb cards."""

    pytestmark = pytest.mark.llm

    @pytest.fixture
    def translation_service(self, openai_credentials):
        client = OpenAI(api_key=openai_credentials["api_key"])
        return TranslationService(client, openai_credentials["light_model"])

    def test_irregular_verb_pronunciation(self, translation_service):
        """Test that irregular verb cards include pronunciation."""
        card = translation_service.get_translation_card("1", "fahren", "to drive", ReviewDirection.GERMAN_TO_ENGLISH)
        assert has_pronunciation_section(
            card.explanation
        ), f"Missing pronunciation for irregular verb, got: {card.explanation[:500]}"

    def test_regular_verb_pronunciation(self, translation_service):
        """Test pronunciation for regular verb."""
        card = translation_service.get_translation_card("1", "spielen", "to play", ReviewDirection.GERMAN_TO_ENGLISH)
        assert has_pronunciation_section(
            card.explanation
        ), f"Missing pronunciation for regular verb, got: {card.explanation[:500]}"

    def test_sein_verb_pronunciation(self, translation_service):
        """Test pronunciation for highly irregular 'sein'."""
        card = translation_service.get_translation_card("1", "sein", "to be", ReviewDirection.GERMAN_TO_ENGLISH)
        assert has_pronunciation_section(
            card.explanation
        ), f"Missing pronunciation for 'sein', got: {card.explanation[:500]}"


class TestPrepositionPronunciation:
    """Test pronunciation format in preposition cards."""

    pytestmark = pytest.mark.llm

    @pytest.fixture
    def translation_service(self, openai_credentials):
        client = OpenAI(api_key=openai_credentials["api_key"])
        return TranslationService(client, openai_credentials["light_model"])

    def test_mit_pronunciation(self, translation_service):
        """Test pronunciation for 'mit'."""
        card = translation_service.get_translation_card("1", "mit", "with", ReviewDirection.GERMAN_TO_ENGLISH)
        assert has_pronunciation_section(
            card.explanation
        ), f"Missing pronunciation for 'mit', got: {card.explanation[:500]}"

    def test_fur_pronunciation(self, translation_service):
        """Test pronunciation for 'für'."""
        card = translation_service.get_translation_card("1", "für", "for", ReviewDirection.GERMAN_TO_ENGLISH)
        assert has_pronunciation_section(
            card.explanation
        ), f"Missing pronunciation for 'für', got: {card.explanation[:500]}"


SECTION_HEADER = re.compile(r"^<b>([^<]+):</b>", re.IGNORECASE)
ITEM_LINE = re.compile(r"^\s*(?:\d+\.|[-•])\s+\S")
NOTE_AFTER_SPOILER = re.compile(r"</tg-spoiler>\s*(\([^()]*\))?\s*$")

SPOILERED_SECTIONS = {"examples", "variations"}
GERMAN_FIRST_SECTIONS = {"see also", "word-by-word", "uses", "structure"}


def lines_by_section(text: str, sections: set[str]) -> list[str]:
    """Collect the content lines of the given card sections (the header line itself included)."""
    collected = []
    inside = False
    for line in text.split("\n"):
        header = SECTION_HEADER.match(line.strip())
        if header:
            inside = header.group(1).strip().lower() in sections
            if inside:
                collected.append(line)
            continue
        if inside and line.strip():
            collected.append(line)
    return collected


def example_item_lines(text: str) -> list[str]:
    return [line for line in lines_by_section(text, SPOILERED_SECTIONS) if ITEM_LINE.match(line)]


class TestExampleSpoilers:
    """German half of example sentences must be hidden behind Telegram spoilers."""

    pytestmark = pytest.mark.llm

    @pytest.fixture
    def translation_service(self, openai_credentials):
        client = OpenAI(api_key=openai_credentials["api_key"])
        return TranslationService(client, openai_credentials["light_model"])

    def _assert_spoilered(self, explanation: str) -> None:
        items = example_item_lines(explanation)
        assert items, f"No example/variation lines found, got: {explanation[:500]}"
        for line in items:
            assert "<tg-spoiler>" in line and "</tg-spoiler>" in line, f"Unspoilered example line: {line}"
            assert NOTE_AFTER_SPOILER.search(line), f"Grammar note must stay outside the spoiler: {line}"
        for line in lines_by_section(explanation, GERMAN_FIRST_SECTIONS):
            assert "<tg-spoiler>" not in line, f"German-first line must stay visible: {line}"

    def test_noun_examples_spoilered(self, translation_service):
        card = translation_service.get_translation_card(
            "1", "der Tisch", "the table", ReviewDirection.GERMAN_TO_ENGLISH
        )
        self._assert_spoilered(card.explanation)

    def test_verb_examples_spoilered(self, translation_service):
        card = translation_service.get_translation_card("1", "fahren", "to drive", ReviewDirection.GERMAN_TO_ENGLISH)
        self._assert_spoilered(card.explanation)

    def test_sentence_variations_spoilered(self, translation_service):
        card = translation_service.get_translation_card(
            "1",
            "Ich fahre morgen mit dem Bus nach Berlin",
            "I'm going to Berlin by bus tomorrow",
            ReviewDirection.GERMAN_TO_ENGLISH,
        )
        self._assert_spoilered(card.explanation)
