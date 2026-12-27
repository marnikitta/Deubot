from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from deubot.daily import format_words, next_run, parse_practice_callback, pick_words, practice_callback, should_send
from deubot.database import PhrasesDB
from deubot.scheduler import FSRS, Rating

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 12, 9, 0)
NINE = time(9, 0)
BERLIN = ZoneInfo("Europe/Berlin")


def test_next_run_is_strictly_later():
    assert next_run(NINE, datetime(2026, 12, 12, 8, 59)) == datetime(2026, 12, 12, 9, 0)
    assert next_run(NINE, datetime(2026, 12, 12, 9, 0)) == datetime(2026, 12, 13, 9, 0)


def test_next_run_keeps_local_time_across_dst_change():
    before = datetime(2026, 3, 28, 9, 0, tzinfo=BERLIN)
    after = next_run(NINE, before)
    assert (after.day, after.hour) == (29, 9)
    assert after.timestamp() - before.timestamp() == 23 * 3600


def test_should_send_skips_practiced_days_and_slows_down_when_ignored():
    today = date(2026, 12, 31)
    sent_after = [idle for idle in range(0, 22) if should_send(today - timedelta(days=idle), today)]
    assert sent_after == [1, 2, 3, 4, 5, 6, 7, 14, 21]
    assert should_send(None, today)


def test_words_hide_german_only_for_studied_phrases():
    db = PhrasesDB(fsrs=FSRS(enable_fuzz=False))
    db.add_phrase("der Hund", "the dog")
    db.add_phrase("Salz & Pfeffer", "salt & pepper")
    db.record_review("1", Rating.GOOD, "scheduled", "english_to_german", now=NOW - timedelta(days=30))

    words = pick_words(db, NOW)
    assert {w.id for w in words} == {"1", "2"}
    text = format_words(words)
    assert "the dog — <tg-spoiler><b>der Hund</b></tg-spoiler>" in text
    assert "<b>Salz &amp; Pfeffer</b> — salt &amp; pepper" in text


def test_no_words_when_nothing_is_due_or_new():
    db = PhrasesDB(fsrs=FSRS(enable_fuzz=False))
    db.add_phrase("der Hund", "the dog")
    db.record_review("1", Rating.EASY, "scheduled", "english_to_german", now=NOW)
    assert pick_words(db, NOW) == []
    assert db.last_practiced() == NOW.date()


def test_practice_callback_round_trip():
    assert parse_practice_callback(practice_callback(["12", "2045", "7"])) == ["12", "2045", "7"]
    assert parse_practice_callback("practice_") is None
    assert parse_practice_callback("reveal_12") is None
