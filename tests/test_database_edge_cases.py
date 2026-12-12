import tempfile
from pathlib import Path

import pytest

from deubot.scheduler import Rating

from deubot.database import PhrasesDB

pytestmark = pytest.mark.unit


@pytest.fixture
def temp_db():
    with tempfile.NamedTemporaryFile(suffix=".db.gz", delete=False) as f:
        db_path = f.name
    db = PhrasesDB(db_path=db_path)
    yield db
    Path(db_path).unlink(missing_ok=True)


def test_record_review_nonexistent_phrase(temp_db):
    """record_review with unknown phrase_id should not crash."""
    temp_db.add_phrase("der Hund", "the dog")
    temp_db.record_review("nonexistent_id", Rating.EASY, "scheduled", "english_to_german")
    assert len(temp_db.phrases) == 1


def test_in_memory_db_works():
    """Database with db_path=None should work without file operations."""
    db = PhrasesDB(db_path=None)
    phrase_id, is_new, _ = db.add_phrase("der Hund", "the dog")
    assert is_new
    db.record_review(phrase_id, Rating.EASY, "scheduled", "english_to_german")
    assert db.phrases[phrase_id].reps == 1
    assert len(db.phrases[phrase_id].reviews) == 1


def test_update_phrase_preserves_review_state(temp_db):
    """update_phrase should preserve scheduling state when updating text."""
    phrase_id, _, _ = temp_db.add_phrase("der Hund", "the dog")

    # Build up some review history
    temp_db.record_review(phrase_id, Rating.EASY, "scheduled", "english_to_german")
    temp_db.record_review(phrase_id, Rating.EASY, "scheduled", "english_to_german")
    original = temp_db.phrases[phrase_id]
    original_state = (original.stability, original.difficulty, original.due, original.reps, len(original.reviews))

    # Update the phrase
    result = temp_db.update_phrase(phrase_id, german="der große Hund", english="the big dog")

    # Verify update succeeded
    assert result is True
    assert temp_db.phrases[phrase_id].german == "der große Hund"
    assert temp_db.phrases[phrase_id].english == "the big dog"

    updated = temp_db.phrases[phrase_id]
    assert (updated.stability, updated.difficulty, updated.due, updated.reps, len(updated.reviews)) == original_state


def test_update_phrase_german_only(temp_db):
    """update_phrase with only german should preserve english."""
    phrase_id, _, _ = temp_db.add_phrase("der Hund", "the dog")

    result = temp_db.update_phrase(phrase_id, german="der große Hund")

    assert result is True
    assert temp_db.phrases[phrase_id].german == "der große Hund"
    assert temp_db.phrases[phrase_id].english == "the dog"


def test_update_phrase_english_only(temp_db):
    """update_phrase with only english should preserve german."""
    phrase_id, _, _ = temp_db.add_phrase("der Hund", "the dog")

    result = temp_db.update_phrase(phrase_id, english="the big dog")

    assert result is True
    assert temp_db.phrases[phrase_id].german == "der Hund"
    assert temp_db.phrases[phrase_id].english == "the big dog"


def test_update_phrase_nonexistent(temp_db):
    """update_phrase with unknown phrase_id should return False."""
    temp_db.add_phrase("der Hund", "the dog")

    result = temp_db.update_phrase("nonexistent_id", german="der Katze")

    assert result is False
    assert len(temp_db.phrases) == 1


def test_get_vocabulary_offset_paging(temp_db):
    """get_vocabulary with offset should return non-overlapping pages."""
    temp_db.add_phrase("der Hund", "the dog")
    temp_db.add_phrase("die Katze", "the cat")
    temp_db.add_phrase("das Pferd", "the horse")
    temp_db.add_phrase("der Vogel", "the bird")

    page1 = temp_db.get_vocabulary(limit=2, offset=0, sort_by="id")
    page2 = temp_db.get_vocabulary(limit=2, offset=2, sort_by="id")

    assert len(page1) == 2
    assert len(page2) == 2
    page1_ids = {p.id for p in page1}
    page2_ids = {p.id for p in page2}
    assert page1_ids.isdisjoint(page2_ids)
    assert page1_ids | page2_ids == {"1", "2", "3", "4"}

    # Offset beyond total returns empty
    page3 = temp_db.get_vocabulary(limit=2, offset=10, sort_by="id")
    assert page3 == []
