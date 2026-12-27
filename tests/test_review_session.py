"""Tests for ReviewSession state machine."""

import pytest

from deubot.outputs import ShowReviewOutput, ShowReviewBatchOutput
from deubot.database import PhrasesDB
from deubot.review_session import ReviewSession
from deubot.translations import ReviewDirection

pytestmark = pytest.mark.unit


def test_start_batch_returns_first_card(test_db: PhrasesDB):
    session = ReviewSession(test_db)
    batch = ShowReviewBatchOutput(
        reviews=[
            ShowReviewOutput("1", "Eins", "one", "One", 0, ReviewDirection.GERMAN_TO_ENGLISH),
            ShowReviewOutput("2", "Zwei", "two", "Two", 1, ReviewDirection.GERMAN_TO_ENGLISH),
            ShowReviewOutput("3", "Drei", "three", "Three", 2, ReviewDirection.GERMAN_TO_ENGLISH),
        ]
    )

    first = session.start_batch(batch)

    assert first is not None
    assert first.phrase_id == "1"
    assert first.german == "Eins"
    assert first.explanation == "One"


def test_batch_presentation_order(test_db: PhrasesDB):
    session = ReviewSession(test_db)
    batch = ShowReviewBatchOutput(
        reviews=[
            ShowReviewOutput("1", "Eins", "one", "One", 0, ReviewDirection.GERMAN_TO_ENGLISH),
            ShowReviewOutput("2", "Zwei", "two", "Two", 1, ReviewDirection.GERMAN_TO_ENGLISH),
            ShowReviewOutput("3", "Drei", "three", "Three", 2, ReviewDirection.GERMAN_TO_ENGLISH),
        ]
    )

    first = session.start_batch(batch)
    assert first is not None
    assert first.german == "Eins"

    second = session.advance()
    assert second is not None
    assert second.german == "Zwei"

    third = session.advance()
    assert third is not None
    assert third.german == "Drei"

    fourth = session.advance()
    assert fourth is None


def test_empty_batch_returns_none(test_db: PhrasesDB):
    session = ReviewSession(test_db)
    batch = ShowReviewBatchOutput(reviews=[])

    first = session.start_batch(batch)

    assert first is None
    assert not session.is_active


def test_is_active_with_current_card(test_db: PhrasesDB):
    session = ReviewSession(test_db)
    batch = ShowReviewBatchOutput(
        reviews=[ShowReviewOutput("1", "Eins", "one", "One", 0, ReviewDirection.GERMAN_TO_ENGLISH)]
    )

    assert not session.is_active

    session.start_batch(batch)
    assert session.is_active

    session.advance()
    assert not session.is_active


def test_is_active_with_pending_cards(test_db: PhrasesDB):
    session = ReviewSession(test_db)
    batch = ShowReviewBatchOutput(
        reviews=[
            ShowReviewOutput("1", "Eins", "one", "One", 0, ReviewDirection.GERMAN_TO_ENGLISH),
            ShowReviewOutput("2", "Zwei", "two", "Two", 1, ReviewDirection.GERMAN_TO_ENGLISH),
        ]
    )

    session.start_batch(batch)
    assert session.is_active
    assert len(session.pending_cards) == 1


def test_record_quality_updates_database(test_db: PhrasesDB):
    test_db.add_phrase("Guten Morgen", "good morning")

    session = ReviewSession(test_db)
    batch = ShowReviewBatchOutput(
        reviews=[
            ShowReviewOutput("1", "Guten Morgen", "good morning", "Good morning", 0, ReviewDirection.GERMAN_TO_ENGLISH)
        ]
    )
    session.start_batch(batch)

    result = session.record_quality("1", quality=3)

    assert result is not None
    assert result.next_due_days >= 1
    updated_phrase = test_db.get_all_phrases()[0]
    assert updated_phrase.schedule is not None
    assert updated_phrase.reviews[0].mode == "scheduled"


def test_record_quality_wrong_phrase_id_rejected(test_db: PhrasesDB):
    session = ReviewSession(test_db)
    batch = ShowReviewBatchOutput(
        reviews=[ShowReviewOutput("1", "Eins", "one", "One", 0, ReviewDirection.GERMAN_TO_ENGLISH)]
    )
    session.start_batch(batch)

    result = session.record_quality("999", quality=3)

    assert result is None


def test_record_quality_no_current_card_rejected(test_db: PhrasesDB):
    session = ReviewSession(test_db)

    result = session.record_quality("1", quality=3)

    assert result is None


def test_interrupt_clears_session(test_db: PhrasesDB):
    session = ReviewSession(test_db)
    batch = ShowReviewBatchOutput(
        reviews=[
            ShowReviewOutput("1", "Eins", "one", "One", 0, ReviewDirection.GERMAN_TO_ENGLISH),
            ShowReviewOutput("2", "Zwei", "two", "Two", 1, ReviewDirection.GERMAN_TO_ENGLISH),
        ]
    )
    session.start_batch(batch)
    assert session.is_active

    session.interrupt()

    assert session.current_card is None
    assert session.pending_cards == []
    assert not session.is_active


def test_start_new_batch_replaces_old(test_db: PhrasesDB):
    session = ReviewSession(test_db)
    batch1 = ShowReviewBatchOutput(
        reviews=[
            ShowReviewOutput("1", "Eins", "one", "One", 0, ReviewDirection.GERMAN_TO_ENGLISH),
            ShowReviewOutput("2", "Zwei", "two", "Two", 1, ReviewDirection.GERMAN_TO_ENGLISH),
        ]
    )
    batch2 = ShowReviewBatchOutput(
        reviews=[ShowReviewOutput("3", "Drei", "three", "Three", 2, ReviewDirection.GERMAN_TO_ENGLISH)]
    )

    session.start_batch(batch1)
    assert session.current_card is not None
    assert session.current_card.german == "Eins"

    first = session.start_batch(batch2)
    assert first is not None
    assert first.german == "Drei"
    assert len(session.pending_cards) == 0


def _batch_of(db: PhrasesDB, words: list[str]) -> ShowReviewBatchOutput:
    reviews = []
    for word in words:
        phrase_id, _, _ = db.add_phrase(word, word)
        reviews.append(ShowReviewOutput(phrase_id, word, word, word, 0, ReviewDirection.ENGLISH_TO_GERMAN))
    return ShowReviewBatchOutput(reviews=reviews)


def test_again_requeues_card_a_few_cards_later(test_db: PhrasesDB):
    session = ReviewSession(test_db, requeue_gap=2)
    first = session.start_batch(_batch_of(test_db, ["der Hund", "die Katze", "das Pferd", "der Vogel"]))
    assert first is not None

    session.record_quality(first.phrase_id, quality=1)
    order = []
    while (card := session.advance()) is not None:
        order.append(card.german)
        session.record_quality(card.phrase_id, quality=3)

    assert order == ["die Katze", "das Pferd", "der Hund", "der Vogel"]
    assert session.total == 5
    assert session.summary.reviewed == 5


def test_again_requeues_at_most_twice(test_db: PhrasesDB):
    session = ReviewSession(test_db, max_requeues=2)
    card = session.start_batch(_batch_of(test_db, ["der Hund"]))
    shown = 0
    while card is not None:
        shown += 1
        session.record_quality(card.phrase_id, quality=1)
        card = session.advance()

    assert shown == 3
    assert test_db.phrases["1"].reps == 3


def test_batch_number_increments_per_batch(test_db: PhrasesDB):
    session = ReviewSession(test_db)
    session.start_batch(_batch_of(test_db, ["der Hund"]))
    session.start_batch(_batch_of(test_db, ["die Katze"]))
    assert session.batch_number == 2


def test_new_batch_sets_unfinished_review_aside(test_db: PhrasesDB):
    session = ReviewSession(test_db)
    session.start_batch(_batch_of(test_db, ["der Hund", "die Katze", "das Pferd"]))
    session.record_quality("1", quality=3)
    session.advance()

    session.start_batch(_batch_of(test_db, ["das Pferd", "der Vogel"]))
    session.advance()
    assert session.advance() is None

    batch = session.take_set_aside()
    assert batch is not None
    assert [r.german for r in batch.reviews] == ["die Katze"]
    assert session.take_set_aside() is None


def test_sync_skips_removed_and_refreshes_edited_phrases(test_db: PhrasesDB):
    session = ReviewSession(test_db)
    session.start_batch(_batch_of(test_db, ["der Hund", "die Katze", "das Pferd", "der Vogel"]))

    test_db.remove_phrases(["1", "3"])
    test_db.update_phrase("2", english="the cat")
    session.sync_with_db()

    assert session.current_card is not None
    assert (session.current_card.phrase_id, session.current_card.english) == ("2", "the cat")
    assert [c.phrase_id for c in session.pending_cards] == ["4"]
    assert (session.shown, session.total) == (1, 2)


def test_describe_for_agent_has_current_card_and_answers(test_db: PhrasesDB):
    session = ReviewSession(test_db)
    assert session.describe_for_agent() is None
    session.start_batch(_batch_of(test_db, ["der Hund", "die Katze"]))
    session.record_quality("1", quality=1)
    session.advance()

    description = session.describe_for_agent()
    assert description is not None
    assert "Current card: die Katze = die Katze (id: 2)" in description
    assert "not revealed yet" in description
    assert "der Hund (id: 1) - Forgot" in description
