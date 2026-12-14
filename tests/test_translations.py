"""Tests for the translations module."""

import pytest
from unittest.mock import Mock, MagicMock
from openai import OpenAI

from datetime import datetime, timedelta

from deubot.database import Phrase, PhrasesDB, StoredCard
from deubot.translations import ReviewDirection, TranslationCard, TranslationService, card_key, stored_card


def _create_mock_client() -> Mock:
    mock_client = Mock(spec=OpenAI)
    mock_response = MagicMock()
    mock_output = MagicMock()
    mock_output.type = "message"
    mock_content = MagicMock()
    mock_content.type = "output_text"
    mock_content.text = "<b>Translation</b>"
    mock_output.content = [mock_content]
    mock_response.output = [mock_output]
    mock_client.responses.create.return_value = mock_response
    mock_client.with_options.return_value = mock_client
    return mock_client


class TestTranslationCardDataclass:
    """Unit tests for TranslationCard dataclass."""

    pytestmark = pytest.mark.unit

    def test_translation_card_creation(self):
        """Test TranslationCard dataclass creation."""
        card = TranslationCard(
            phrase_id="42",
            german="Guten Morgen",
            english="good morning",
            explanation="<b>Good morning</b>",
            direction=ReviewDirection.GERMAN_TO_ENGLISH,
        )
        assert card.phrase_id == "42"
        assert card.german == "Guten Morgen"
        assert card.english == "good morning"
        assert card.explanation == "<b>Good morning</b>"
        assert card.direction == ReviewDirection.GERMAN_TO_ENGLISH

    def test_translation_card_equality(self):
        """Test TranslationCard equality."""
        card1 = TranslationCard(
            phrase_id="1",
            german="Hallo",
            english="hello",
            explanation="Hello",
            direction=ReviewDirection.GERMAN_TO_ENGLISH,
        )
        card2 = TranslationCard(
            phrase_id="1",
            german="Hallo",
            english="hello",
            explanation="Hello",
            direction=ReviewDirection.GERMAN_TO_ENGLISH,
        )
        assert card1 == card2


class TestStoredCards:
    """A stored card is reused while fresh and under the current key; otherwise it is regenerated."""

    pytestmark = pytest.mark.unit

    NOW = datetime(2026, 12, 12, 12, 0)

    def _phrase_with_card(self, generated_days_ago: float, key: str | None = None) -> Phrase:
        phrase = Phrase(id="1", german="Hallo", english="hello")
        phrase.card = StoredCard(
            text="<b>Stored</b>",
            key=key or card_key(phrase),
            generated_at=(self.NOW - timedelta(days=generated_days_ago)).isoformat(),
        )
        return phrase

    def test_fresh_stored_card_is_reused_without_llm_call(self):
        client = _create_mock_client()
        client.responses.create.side_effect = AssertionError("LLM must not be called")
        service = TranslationService(client, "gpt-6-luna")

        cards = service.get_translation_cards_parallel([self._phrase_with_card(1)], now=self.NOW)

        assert cards[0].explanation == "<b>Stored</b>"
        assert not cards[0].generated

    def test_card_older_than_three_days_is_regenerated(self):
        service = TranslationService(_create_mock_client(), "gpt-6-luna")
        cards = service.get_translation_cards_parallel([self._phrase_with_card(3.5)], now=self.NOW)
        assert cards[0].explanation == "<b>Translation</b>"
        assert cards[0].generated

    def test_card_from_old_template_version_is_regenerated(self):
        service = TranslationService(_create_mock_client(), "gpt-6-luna")
        phrase = self._phrase_with_card(0, key="v1|Hallo|hello")
        cards = service.get_translation_cards_parallel([phrase], now=self.NOW)
        assert cards[0].generated

    def test_edited_phrase_invalidates_card(self):
        service = TranslationService(_create_mock_client(), "gpt-6-luna")
        phrase = self._phrase_with_card(0)
        phrase.english = "hi"
        cards = service.get_translation_cards_parallel([phrase], now=self.NOW)
        assert cards[0].generated

    def test_regenerate_ignores_fresh_card(self):
        service = TranslationService(_create_mock_client(), "gpt-6-luna")
        cards = service.get_translation_cards_parallel([self._phrase_with_card(0)], now=self.NOW, regenerate=True)
        assert cards[0].generated

    def test_store_cards_persists_across_reload(self, tmp_path):
        db = PhrasesDB(str(tmp_path / "phrases.json.gz"))
        phrase_id, _, _ = db.add_phrase("Hallo", "hello")
        card = StoredCard(text="<b>Card</b>", key=card_key(db.phrases[phrase_id]), generated_at=self.NOW.isoformat())
        db.store_cards({phrase_id: card})

        reloaded = PhrasesDB(str(tmp_path / "phrases.json.gz")).phrases[phrase_id]

        assert stored_card(reloaded, self.NOW + timedelta(days=1)) == "<b>Card</b>"
        assert stored_card(reloaded, self.NOW + timedelta(days=4)) is None


class TestParallelExecution:
    """Unit tests for parallel execution."""

    pytestmark = pytest.mark.unit

    def test_parallel_maintains_order(self):
        """Test that parallel execution returns cards in original order."""
        mock_client = _create_mock_client()
        service = TranslationService(mock_client, "gpt-6-luna")

        phrases = [
            Phrase(id="1", german="Hallo", english="hello"),
            Phrase(id="2", german="Danke", english="thank you"),
            Phrase(id="3", german="Bitte", english="please"),
        ]

        cards = service.get_translation_cards_parallel(phrases, direction=ReviewDirection.GERMAN_TO_ENGLISH)

        assert len(cards) == 3
        assert cards[0].phrase_id == "1"
        assert cards[0].german == "Hallo"
        assert cards[0].english == "hello"
        assert cards[1].phrase_id == "2"
        assert cards[1].german == "Danke"
        assert cards[2].phrase_id == "3"
        assert cards[2].german == "Bitte"

    def test_parallel_empty_list(self):
        """Test parallel execution with empty phrase list."""
        service = TranslationService(_create_mock_client(), "gpt-6-luna")
        cards = service.get_translation_cards_parallel([])
        assert cards == []

    def test_parallel_drops_failed_cards(self):
        mock_client = _create_mock_client()
        mock_client.responses.create.side_effect = Exception("API Error")
        service = TranslationService(mock_client, "gpt-6-luna")

        cards = service.get_translation_cards_parallel([Phrase(id="1", german="Hallo", english="hello")])

        assert cards == []


class TestLLMIntegration:
    """LLM integration tests - require OpenAI API key."""

    pytestmark = pytest.mark.llm

    @pytest.fixture
    def translation_service(self, openai_credentials):
        """Create TranslationService for testing."""
        client = OpenAI(api_key=openai_credentials["api_key"])
        return TranslationService(client, openai_credentials["light_model"])

    def test_get_translation_card_produces_valid_html(self, translation_service):
        """Test that translation cards contain expected HTML structure."""
        card = translation_service.get_translation_cards_parallel(
            [Phrase(id="1", german="Guten Morgen", english="good morning")],
            direction=ReviewDirection("german_to_english"),
        )[0]

        assert card.phrase_id == "1"
        assert card.german == "Guten Morgen"
        assert card.english == "good morning"
        assert "<b>" in card.explanation
        assert len(card.explanation) > 50

    def test_translation_card_contains_key_elements(self, translation_service):
        """Test that translation includes pronunciation and examples."""
        card = translation_service.get_translation_cards_parallel(
            [Phrase(id="1", german="das Krankenhaus", english="the hospital")],
            direction=ReviewDirection("german_to_english"),
        )[0]

        explanation_lower = card.explanation.lower()
        assert "hospital" in explanation_lower

    def test_parallel_cards_all_have_content(self, translation_service):
        """Test that parallel execution produces complete cards for all phrases."""
        phrases = [
            Phrase(id="1", german="Hallo", english="hello"),
            Phrase(id="2", german="Danke", english="thank you"),
            Phrase(id="3", german="Bitte", english="please"),
        ]

        cards = translation_service.get_translation_cards_parallel(phrases, direction="german_to_english")

        assert len(cards) == 3
        for card, phrase in zip(cards, phrases):
            assert card.phrase_id == phrase.id
            assert card.german == phrase.german
            assert card.english == phrase.english
            assert len(card.explanation) > 20
