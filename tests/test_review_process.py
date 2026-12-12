"""Tests for the review process with spaced repetition."""

import pytest

from deubot.scheduler import Rating

from deubot.agent import GermanLearningAgent
from deubot.outputs import ShowReviewBatchOutput, MessageOutput

pytestmark = pytest.mark.llm


def test_review_session_with_multiple_phrases(agent: GermanLearningAgent):
    """Test complete review session with multiple phrases."""
    # Add phrases that are due for review
    agent.db.add_phrase("Guten Morgen", "good morning")
    agent.db.add_phrase("Guten Abend", "good evening")
    agent.db.add_phrase("Danke schön", "thank you very much")

    # Start review session
    outputs = list(agent.process_message("I want to start a review session"))

    # Extract ShowReviewBatchOutput
    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]

    # Should show batch of review cards
    assert len(batch_outputs) == 1
    batch = batch_outputs[0]
    assert len(batch.reviews) == 3

    # Verify all reviews have required fields
    for review in batch.reviews:
        assert review.phrase_id in ["1", "2", "3"]
        assert review.german in ["Guten Morgen", "Guten Abend", "Danke schön"]
        assert len(review.explanation) > 0


def test_review_session_with_no_due_phrases(agent: GermanLearningAgent):
    """Test review session when there are no phrases due for review."""
    # Don't add any phrases

    # Start review session
    outputs = list(agent.process_message("I want to start a review session"))

    # Should NOT show any batch
    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batch_outputs) == 0

    # Should show message indicating no reviews
    message_outputs = [o for o in outputs if isinstance(o, MessageOutput)]
    assert len(message_outputs) > 0

    message_text = " ".join([o.message for o in message_outputs]).lower()
    assert any(word in message_text for word in ["no", "nothing", "none", "completed"])


def test_review_updates_database(agent: GermanLearningAgent):
    """Test that completing reviews updates the database correctly (simulating bot.py behavior)."""
    # Add phrase
    phrase_id, _, _ = agent.db.add_phrase("Auf Wiedersehen", "goodbye")

    # Get initial state
    initial_phrase = [p for p in agent.db.get_all_phrases() if p.id == phrase_id][0]
    assert initial_phrase.stability is None

    # Start review session - agent sends batch
    outputs = list(agent.process_message("I want to start a review session"))
    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batch_outputs) == 1
    assert len(batch_outputs[0].reviews) == 1

    # Simulate bot.py updating database when user clicks "Good" button (quality=3)
    agent.db.record_review(phrase_id, Rating(3), "scheduled", "english_to_german")

    # Check that database was updated
    updated_phrase = [p for p in agent.db.get_all_phrases() if p.id == phrase_id][0]
    assert updated_phrase.stability is not None
    assert updated_phrase.due is not None


def test_review_with_different_quality_ratings(agent: GermanLearningAgent):
    """Test that different quality ratings affect the review schedule (simulating bot.py behavior)."""
    # Add two phrases
    phrase_id_1, _, _ = agent.db.add_phrase("Entschuldigung", "excuse me")
    phrase_id_2, _, _ = agent.db.add_phrase("Bitte", "please")

    # Start review session - get batch
    outputs = list(agent.process_message("I want to start a review session"))
    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batch_outputs) == 1
    batch = batch_outputs[0]
    assert len(batch.reviews) == 2

    # Simulate bot.py updating database with "Easy" rating (quality=4) for first phrase
    agent.db.record_review(phrase_id_1, Rating(4), "scheduled", "english_to_german")

    # Verify that Easy rating gave longer interval
    phrase1 = [p for p in agent.db.get_all_phrases() if p.id == phrase_id_1][0]
    assert phrase1.due is not None

    # Simulate bot.py updating database with "Again" rating (quality=1) for second phrase
    agent.db.record_review(phrase_id_2, Rating(1), "scheduled", "english_to_german")

    phrase2 = [p for p in agent.db.get_all_phrases() if p.id == phrase_id_2][0]
    assert phrase1.stability is not None and phrase2.stability is not None
    assert phrase2.stability < phrase1.stability


def test_review_explanation_format(agent: GermanLearningAgent):
    """Test that review explanations are properly formatted."""
    agent.db.add_phrase("Guten Morgen", "good morning")

    outputs = list(agent.process_message("I want to start a review session"))
    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]

    assert len(batch_outputs) == 1
    batch = batch_outputs[0]
    assert len(batch.reviews) == 1
    explanation = batch.reviews[0].explanation

    # Explanation should be substantial
    assert len(explanation) > 50

    # Should not contain excessive rambling questions (bad pattern)
    # Allow up to 5 since example sentences may legitimately contain questions
    assert "?" not in explanation or explanation.count("?") <= 5


def test_user_can_interrupt_review_session(agent: GermanLearningAgent):
    """Test that user can interrupt review session with a question."""
    agent.db.add_phrase("Guten Morgen", "good morning")

    # Start review - agent sends batch
    outputs = list(agent.process_message("I want to start a review session"))
    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batch_outputs) == 1

    # User asks a question instead of completing reviews (bot.py clears cache)
    outputs = list(agent.process_message("What does 'Tschüss' mean?"))

    # Should get a normal message response, not a review batch
    message_outputs = [o for o in outputs if isinstance(o, MessageOutput)]
    assert len(message_outputs) > 0

    response = " ".join([o.message for o in message_outputs]).lower()
    assert "tschüss" in response or "bye" in response or "goodbye" in response
