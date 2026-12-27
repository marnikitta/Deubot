"""Words of the day: when to send the daily message, which words it carries and how it looks."""

import random
from datetime import date, datetime, time, timedelta

from deubot.database import Phrase, PhrasesDB
from deubot.outputs import escape_html

WORDS_PER_DAY = 3
CANDIDATE_POOL = 20
DAILY_WHILE_IDLE_DAYS = 7
PRACTICE_PREFIX = "practice_"


def next_run(send_at: time, after: datetime) -> datetime:
    """First occurrence of send_at strictly later than `after`, in the timezone of `after`."""
    candidate = datetime.combine(after.date(), send_at, tzinfo=after.tzinfo)
    if candidate <= after:
        candidate = datetime.combine(after.date() + timedelta(days=1), send_at, tzinfo=after.tzinfo)
    return candidate


def should_send(last_practiced: date | None, today: date) -> bool:
    """Stay quiet on days already practiced; after a week without practice, drop to one message a week."""
    if last_practiced is None:
        return True
    idle_days = (today - last_practiced).days
    if idle_days <= 0:
        return False
    return idle_days <= DAILY_WHILE_IDLE_DAYS or idle_days % 7 == 0


def pick_words(db: PhrasesDB, now: datetime | None = None) -> list[Phrase]:
    """Sample from what a review would show now, so ignored words don't repeat every morning."""
    candidates = db.select_for_review("scheduled", limit=CANDIDATE_POOL, now=now).phrases
    return random.sample(candidates, min(WORDS_PER_DAY, len(candidates)))


def format_words(words: list[Phrase]) -> str:
    """New words are shown openly; studied ones hide the German as a one-tap self-check."""
    lines = []
    for word in words:
        german, english = escape_html(word.german), escape_html(word.english)
        if word.is_new:
            lines.append(f"🆕 <b>{german}</b> — {english}")
        else:
            lines.append(f"🔁 {english} — <tg-spoiler><b>{german}</b></tg-spoiler>")
    return "<b>Wörter des Tages / Words of the day</b>\n\n" + "\n".join(lines)


def practice_callback(phrase_ids: list[str]) -> str:
    return PRACTICE_PREFIX + "_".join(phrase_ids)


def parse_practice_callback(data: str) -> list[str] | None:
    if not data.startswith(PRACTICE_PREFIX):
        return None
    return [pid for pid in data.removeprefix(PRACTICE_PREFIX).split("_") if pid] or None
