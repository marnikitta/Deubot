"""Tests for targeted review with phrase_ids parameter."""

import pytest

from deubot.scheduler import Rating

from deubot.agent import GermanLearningAgent
from deubot.outputs import LogOutput, ShowReviewBatchOutput, MessageOutput
from deubot.database import PhrasesDB

pytestmark = pytest.mark.llm


def test_default_review_behavior_unchanged(agent: GermanLearningAgent, test_db: PhrasesDB):
    """Test that default review (no phrase_ids) still works as before."""
    test_db.add_phrase("der Hund", "the dog")
    test_db.add_phrase("die Katze", "the cat")

    outputs = list(agent.process_message("/review"))

    # start_review was called
    log_outputs = [o for o in outputs if isinstance(o, LogOutput)]
    start_review_calls = [log.message for log in log_outputs if "Tool call: start_review" in log.message]
    assert len(start_review_calls) > 0

    # Got review batch with both phrases
    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batch_outputs) == 1
    assert len(batch_outputs[0].reviews) == 2


def test_review_with_specific_phrase_ids(agent: GermanLearningAgent, test_db: PhrasesDB):
    """Test that explicit phrase IDs limit review to those specific phrases."""
    test_db.add_phrase("der Hund", "the dog")  # ID: 1
    test_db.add_phrase("die Katze", "the cat")  # ID: 2
    test_db.add_phrase("das Pferd", "the horse")  # ID: 3

    outputs = list(agent.process_message("Review only phrases 1 and 3"))

    # Got review batch
    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batch_outputs) == 1

    # Only phrases 1 and 3 are in the batch
    reviews = batch_outputs[0].reviews
    review_ids = {r.phrase_id for r in reviews}
    assert review_ids == {"1", "3"}, f"Expected phrases 1 and 3, got {review_ids}"


def test_hardest_phrases_uses_weakest_mode(agent: GermanLearningAgent, test_db: PhrasesDB):
    """'Hardest phrases' is a backend-ordered weakest-first review."""
    id1, _, _ = test_db.add_phrase("der Hund", "the dog")
    id2, _, _ = test_db.add_phrase("die Katze", "the cat")
    id3, _, _ = test_db.add_phrase("das Pferd", "the horse")
    test_db.record_review(id1, Rating.EASY, "scheduled", "english_to_german")
    test_db.record_review(id2, Rating.EASY, "scheduled", "english_to_german")
    test_db.record_review(id3, Rating.AGAIN, "scheduled", "english_to_german")

    outputs = list(agent.process_message("Practice my hardest phrases"))

    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batch_outputs) == 1
    assert batch_outputs[0].mode == "weakest"
    assert batch_outputs[0].reviews[0].phrase_id == id3


def test_random_words_uses_random_mode(agent: GermanLearningAgent, test_db: PhrasesDB):
    for german, english in [("der Hund", "the dog"), ("die Katze", "the cat"), ("das Pferd", "the horse")]:
        test_db.add_phrase(german, english)

    outputs = list(agent.process_message("Let's just do some random words"))

    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batch_outputs) == 1
    assert batch_outputs[0].mode == "random"


def test_progress_question_uses_review_stats(agent: GermanLearningAgent, test_db: PhrasesDB):
    phrase_id, _, _ = test_db.add_phrase("der Hund", "the dog")
    test_db.add_phrase("die Katze", "the cat")
    test_db.record_review(phrase_id, Rating.GOOD, "scheduled", "english_to_german")

    outputs = list(agent.process_message("How am I doing with my vocabulary?"))

    log_outputs = [o for o in outputs if isinstance(o, LogOutput)]
    assert any("Tool call: get_review_stats" in log.message for log in log_outputs)
    assert not any(isinstance(o, ShowReviewBatchOutput) for o in outputs)


def test_numbers_topic_uses_english_meaning(agent: GermanLearningAgent, test_db: PhrasesDB):
    numbers = {"eins": "one", "zwei": "two", "elf": "eleven", "sieben": "seven"}
    other = {"Auf Wiederhören": "goodbye (on the phone)", "der Saft": "the juice", "die Insel": "the island"}
    ids = {german: test_db.add_phrase(german, english)[0] for german, english in {**numbers, **other}.items()}
    number_ids = {ids[g] for g in numbers}

    outputs = list(agent.process_message("Let's review numbers only"))

    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batch_outputs) == 1
    review_ids = {r.phrase_id for r in batch_outputs[0].reviews}
    assert review_ids <= number_ids, f"Off-topic phrases in batch: {review_ids - number_ids}"
    assert len(review_ids) >= 3


def test_review_nonexistent_ids_graceful_handling(agent: GermanLearningAgent, test_db: PhrasesDB):
    """Test that requesting nonexistent phrase IDs is handled gracefully."""
    test_db.add_phrase("der Hund", "the dog")  # ID: 1

    outputs = list(agent.process_message("Review phrase 999"))

    # No review batch (phrase doesn't exist)
    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batch_outputs) == 0

    # Got a message response (agent informs about the issue)
    message_outputs = [o for o in outputs if isinstance(o, MessageOutput)]
    assert len(message_outputs) > 0


def test_review_mixed_existing_and_nonexistent_ids(agent: GermanLearningAgent, test_db: PhrasesDB):
    """Test review with mix of valid and invalid IDs proceeds with valid ones."""
    test_db.add_phrase("der Hund", "the dog")  # ID: 1
    test_db.add_phrase("die Katze", "the cat")  # ID: 2

    outputs = list(agent.process_message("Review phrases 1 and 999"))

    # Got review batch with phrase 1 only
    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batch_outputs) == 1

    reviews = batch_outputs[0].reviews
    assert len(reviews) == 1
    assert reviews[0].phrase_id == "1"


def test_topic_review_selects_matching_phrases(agent: GermanLearningAgent, test_db: PhrasesDB):
    """Test that a topic request reviews only phrases on that topic."""
    clothing = ["die Jacke", "die Hose", "das Hemd", "der Schuh"]
    other = ["der Apfel", "das Brot", "die Milch", "der Bahnhof", "der Zug", "die Fahrkarte"]
    english = {
        "die Jacke": "the jacket",
        "die Hose": "the trousers",
        "das Hemd": "the shirt",
        "der Schuh": "the shoe",
        "der Apfel": "the apple",
        "das Brot": "the bread",
        "die Milch": "the milk",
        "der Bahnhof": "the train station",
        "der Zug": "the train",
        "die Fahrkarte": "the ticket",
    }
    ids = {german: test_db.add_phrase(german, english[german])[0] for german in clothing + other}
    clothing_ids = {ids[g] for g in clothing}

    outputs = list(agent.process_message("I want to practice vocabulary for a clothes shop"))

    log_outputs = [o for o in outputs if isinstance(o, LogOutput)]
    assert any("Tool call: get_vocabulary" in log.message for log in log_outputs)

    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batch_outputs) == 1

    review_ids = {r.phrase_id for r in batch_outputs[0].reviews}
    assert review_ids <= clothing_ids, f"Off-topic phrases in batch: {review_ids - clothing_ids}"
    assert len(review_ids) >= 3, f"Expected most clothing phrases, got {review_ids}"


def test_level_range_review_uses_levels_filter(agent: GermanLearningAgent, test_db: PhrasesDB):
    levels = {"der Hund": "A1", "die Wohnung": "A2", "die Nachhaltigkeit": "C1", "beeinträchtigen": "C1"}
    for german, level in levels.items():
        phrase_id, _, _ = test_db.add_phrase(german, german)
        test_db.phrases[phrase_id].level = level  # type: ignore[assignment]

    outputs = list(agent.process_message("Let's practice my A1-A2 vocabulary"))

    batch_outputs = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batch_outputs) == 1
    assert {r.german for r in batch_outputs[0].reviews} == {"der Hund", "die Wohnung"}
