import gzip
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from deubot.database import PhrasesDB
from deubot.scheduler import FSRS, Rating

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 12, 12, 0)
WORDS = ["der Hund", "die Katze", "das Pferd", "der Vogel", "die Maus", "der Fisch", "die Kuh", "das Schaf"]


def _db(new_cards_per_day: int = 15) -> PhrasesDB:
    db = PhrasesDB(db_path=None, new_cards_per_day=new_cards_per_day, fsrs=FSRS(enable_fuzz=False))
    for word in WORDS:
        db.add_phrase(word, word)
    return db


def _study(db: PhrasesDB, phrase_id: str, days_ago: float, rating: Rating = Rating.GOOD) -> None:
    db.record_review(phrase_id, rating, "scheduled", "english_to_german", now=NOW - timedelta(days=days_ago))


def test_new_phrases_are_not_due_reviews():
    db = _db()
    selection = db.select_for_review("scheduled", limit=20, now=NOW)
    assert selection.due_total == 0
    assert selection.new_total == len(WORDS)


def test_scheduled_puts_most_forgotten_due_card_first_and_caps_new():
    db = _db(new_cards_per_day=2)
    _study(db, "1", days_ago=30)
    _study(db, "2", days_ago=5)

    selection = db.select_for_review("scheduled", limit=20, now=NOW)
    ids = [p.id for p in selection.phrases]

    assert set(ids) == {"1", "2", "3", "4"}
    assert ids.index("1") < ids.index("2")
    assert selection.due_total == 2


def test_new_budget_counts_words_first_reviewed_today():
    db = _db(new_cards_per_day=3)
    _study(db, "1", days_ago=0)
    _study(db, "2", days_ago=0)

    selection = db.select_for_review("scheduled", limit=20, now=NOW)
    new_ids = [p.id for p in selection.phrases if p.is_new]

    assert selection.new_budget_left == 1
    assert new_ids == ["3"]


def test_scheduled_keeps_slots_for_new_words_when_backlog_is_large():
    db = _db()
    for phrase_id in ["1", "2", "3", "4", "5", "6"]:
        _study(db, phrase_id, days_ago=30)

    selection = db.select_for_review("scheduled", limit=4, now=NOW)

    assert sum(1 for p in selection.phrases if p.is_new) == 1
    assert len(selection.phrases) == 4


def test_weakest_with_ids_restricts_pool_and_puts_unseen_first():
    db = _db()
    _study(db, "1", days_ago=1)
    _study(db, "2", days_ago=20)

    selection = db.select_for_review("weakest", limit=10, phrase_ids=["1", "2", "3", "999"], now=NOW)

    assert [p.id for p in selection.phrases] == ["3", "2", "1"]


def test_weakest_without_ids_skips_new_words():
    db = _db()
    _study(db, "1", days_ago=1)

    selection = db.select_for_review("weakest", limit=10, now=NOW)

    assert [p.id for p in selection.phrases] == ["1"]


def test_new_mode_ignores_daily_budget():
    db = _db(new_cards_per_day=0)
    selection = db.select_for_review("new", limit=5, now=NOW)
    assert [p.id for p in selection.phrases] == ["1", "2", "3", "4", "5"]


def test_similar_words_are_not_neighbours():
    db = PhrasesDB(db_path=None)
    for word in ["der Arzt", "die Ärzte", "der Tisch", "das Fenster"]:
        db.add_phrase(word, word)
    db.phrases["2"].german = "die Arzte"

    ordered = [p.german for p in db.select_for_review("new", limit=4, now=NOW).phrases]

    assert abs(ordered.index("der Arzt") - ordered.index("die Arzte")) > 1


def test_legacy_sm2_records_are_migrated_with_backup(tmp_path: Path):
    db_path = tmp_path / "phrases.json.gz"
    legacy = [
        {"_id": "1", "german": "der Hund", "english": "dog", "ease_factor": 2.5, "interval_days": 0, "repetition": 0},
        {
            "_id": "2",
            "german": "die Katze",
            "english": "cat",
            "ease_factor": 1.9,
            "interval_days": 10,
            "repetition": 3,
            "next_review": "2026-12-01T10:00:00",
        },
    ]
    with gzip.open(db_path, "wt", encoding="utf-8") as f:
        for record in legacy:
            f.write(json.dumps(record) + "\n")

    db = PhrasesDB(str(db_path))

    assert db.phrases["1"].is_new
    katze = db.phrases["2"]
    assert katze.stability == 10.0
    assert katze.difficulty == pytest.approx(7.0)
    assert katze.reps == 3
    assert katze.due == "2026-12-01T10:00:00"
    assert katze.last_review == "2026-11-21T10:00:00"
    assert (tmp_path / "phrases.json.gz.bak-sm2").exists()

    reloaded = PhrasesDB(str(db_path))
    assert reloaded.phrases["2"].stability == 10.0


def test_new_card_budget_follows_local_date():
    from zoneinfo import ZoneInfo

    db = PhrasesDB(db_path=None, new_cards_per_day=5, tz=ZoneInfo("Europe/Berlin"))
    for word in WORDS[:2]:
        db.add_phrase(word, word)
    # 23:30 and 00:30 Berlin time on Dec 12/13 are different local days.
    db.record_review("1", Rating.GOOD, "scheduled", "english_to_german", now=datetime(2026, 12, 12, 23, 30))
    db.record_review("2", Rating.GOOD, "scheduled", "english_to_german", now=datetime(2026, 12, 13, 0, 30))

    assert db.new_introduced_today(datetime(2026, 12, 13, 9, 0)) == 1
    assert db.now().tzinfo is None
