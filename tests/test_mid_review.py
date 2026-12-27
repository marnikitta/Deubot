"""Agent behaviour when the user types something in the middle of a review."""

import pytest

from deubot.agent import GermanLearningAgent
from deubot.database import PhrasesDB
from deubot.message import UserMessage
from deubot.outputs import MessageOutput, ShowReviewBatchOutput, ShowReviewOutput
from deubot.review_session import ReviewSession
from deubot.translations import ReviewDirection

pytestmark = pytest.mark.llm

WORDS = [("die Katze", "the cat"), ("der Hund", "the dog"), ("das Pferd", "the horse"), ("der Zug", "the train")]


@pytest.fixture
def context(test_db: PhrasesDB) -> str:
    reviews = []
    for german, english in WORDS:
        phrase_id, _, _ = test_db.add_phrase(german, english)
        reviews.append(ShowReviewOutput(phrase_id, german, english, german, 0, ReviewDirection.ENGLISH_TO_GERMAN))
    session = ReviewSession(test_db)
    session.start_batch(ShowReviewBatchOutput(reviews=reviews))
    description = session.describe_for_agent()
    assert description is not None
    return description


def test_delete_this_word_removes_current_card(agent: GermanLearningAgent, test_db: PhrasesDB, context: str):
    list(agent.process_message(UserMessage(text="delete this word", context=context)))
    assert [p.german for p in test_db.get_all_phrases()] == ["der Hund", "das Pferd", "der Zug"]


def test_question_is_about_current_card_and_saves_nothing(agent: GermanLearningAgent, test_db: PhrasesDB, context: str):
    outputs = list(agent.process_message(UserMessage(text="what's the plural? you can tell me", context=context)))
    text = " ".join(o.message for o in outputs if isinstance(o, MessageOutput))
    assert "Katzen" in text
    assert len(test_db.get_all_phrases()) == len(WORDS)


def test_similar_words_starts_topic_review(agent: GermanLearningAgent, context: str):
    outputs = list(agent.process_message(UserMessage(text="practice similar words", context=context)))
    batches = [o for o in outputs if isinstance(o, ShowReviewBatchOutput)]
    assert len(batches) == 1
    shown = {r.german for r in batches[0].reviews}
    assert "der Hund" in shown and "der Zug" not in shown


def test_typed_attempt_is_not_saved(agent: GermanLearningAgent, test_db: PhrasesDB, context: str):
    outputs = list(agent.process_message(UserMessage(text="der Katze", context=context)))
    assert any(isinstance(o, MessageOutput) for o in outputs)
    assert [p.german for p in test_db.get_all_phrases()] == [german for german, _ in WORDS]
