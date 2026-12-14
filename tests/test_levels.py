from datetime import datetime

import pytest
from openai import OpenAI

from deubot.database import PhrasesDB
from deubot.levels import LevelClassifier, fill_missing_levels
from deubot.scheduler import FSRS, Rating

NOW = datetime(2026, 12, 12, 12, 0)


def _db_with_levels(levels: list[str | None]) -> PhrasesDB:
    db = PhrasesDB(db_path=None, fsrs=FSRS(enable_fuzz=False))
    for i, level in enumerate(levels):
        phrase_id, _, _ = db.add_phrase(f"Wort{i}", f"word {i}")
        db.phrases[phrase_id].level = level  # type: ignore[assignment]
    return db


@pytest.mark.unit
def test_new_words_come_easiest_level_first_and_unrated_counts_as_b1():
    db = _db_with_levels(["C1", "A2", None, "A1", "B2", "A1"])

    selection = db.select_for_review("new", limit=10, now=NOW)

    assert [p.level for p in selection.phrases] == ["A1", "A1", "A2", None, "B2", "C1"]
    assert [p.id for p in selection.phrases][:2] == ["4", "6"]


@pytest.mark.unit
def test_level_does_not_reorder_due_cards():
    db = _db_with_levels(["C1", "A1"])
    db.record_review("1", Rating.AGAIN, "scheduled", "english_to_german", now=datetime(2026, 11, 1))
    db.record_review("2", Rating.EASY, "scheduled", "english_to_german", now=datetime(2026, 11, 1))

    selection = db.select_for_review("scheduled", limit=10, now=NOW)

    assert [p.id for p in selection.phrases] == ["1", "2"]


@pytest.mark.unit
def test_level_range_restricts_pool_and_includes_unseen_words():
    db = _db_with_levels(["A1", "B2", "A2", None, "A1"])
    db.record_review("5", Rating.GOOD, "scheduled", "english_to_german", now=NOW)

    selection = db.select_for_review("weakest", limit=10, levels=["A1", "A2"], now=NOW)

    assert {p.id for p in selection.phrases} == {"1", "3", "5"}
    assert [p.id for p in db.get_vocabulary(levels=["B2"])] == ["2"]


@pytest.mark.unit
def test_editing_german_clears_level_but_editing_english_keeps_it():
    db = _db_with_levels(["A1", "A1"])

    db.update_phrase("1", german="das Wort")
    db.update_phrase("2", english="a word")

    assert db.phrases["1"].level is None
    assert db.phrases["2"].level == "A1"


@pytest.mark.unit
def test_stats_count_saved_studied_and_known_per_level():
    db = _db_with_levels(["A1", "A1", "A1", "C1", None])
    for _ in range(3):
        db.record_review("1", Rating.EASY, "scheduled", "english_to_german", now=NOW)
    db.record_review("2", Rating.AGAIN, "scheduled", "english_to_german", now=NOW)

    by_level = {p.level: (p.saved, p.studied, p.known) for p in db.get_stats(now=NOW).by_level}

    assert by_level == {"A1": (3, 2, 1), "C1": (1, 0, 0), None: (1, 0, 0)}


@pytest.mark.llm
def test_classifier_separates_basic_and_advanced_words(openai_credentials: dict[str, str]):
    db = PhrasesDB(db_path=None)
    for german, english in [
        ("der Hund", "the dog"),
        ("Guten Morgen", "good morning"),
        ("die Nachhaltigkeit", "sustainability"),
        ("beeinträchtigen", "to impair"),
    ]:
        db.add_phrase(german, english)
    classifier = LevelClassifier(OpenAI(api_key=openai_credentials["api_key"]), openai_credentials["light_model"])

    assert fill_missing_levels(db, classifier) == 4

    levels = {p.german: p.level for p in db.phrases.values()}
    assert levels["der Hund"] in ("A1", "A2")
    assert levels["Guten Morgen"] in ("A1", "A2")
    assert levels["die Nachhaltigkeit"] in ("B2", "C1", "C2")
    assert levels["beeinträchtigen"] in ("B2", "C1", "C2")
