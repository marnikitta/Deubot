import html
import re
from dataclasses import dataclass
from typing import get_args

from deubot.database import ReviewMode, ReviewSelection

TELEGRAM_MESSAGE_LIMIT = 4096
SHORT_ROUND = 5
NEW_WORDS_ROUND = 10
SPOILER_RE = re.compile(r"<tg-spoiler>(.*?)</tg-spoiler>", re.DOTALL)


def format_level(stability: float | None) -> str:
    """Map FSRS memory stability (days) to a human-readable level."""
    if stability is None:
        return "New"
    elif stability < 7:
        return "Learning"
    elif stability < 30:
        return "Familiar"
    return "Mastered"


def format_interval(days: int) -> str:
    if days == 1:
        return "tomorrow"
    if days < 60:
        return f"in {days} days"
    if days < 730:
        return f"in {round(days / 30)} months"
    return f"in {days / 365:.1f} years"


QUALITY_NAMES = {
    1: "Forgot",
    2: "With effort",
    3: "Knew it",
    4: "Instantly",
}


def get_quality_name(quality: int) -> str:
    """Map quality rating (1-4) to display string."""
    return QUALITY_NAMES.get(quality, "")


@dataclass
class CallbackData:
    action: str
    phrase_id: str
    quality: int | None = None
    count: int | None = None


def parse_callback_data(data: str) -> CallbackData | None:
    """Parse callback data from Telegram button clicks.

    Formats:
        - "reveal_{phrase_id}" -> CallbackData("reveal", phrase_id, None)
        - "quality_{phrase_id}_{quality}" -> CallbackData("quality", phrase_id, quality)
        - "open_{phrase_id}_{count}" -> CallbackData("open", phrase_id, count=count)
        - "resume_{phrase_id}" -> CallbackData("resume", phrase_id)
        - Invalid format -> None
    """
    if data.startswith(("reveal_", "resume_")):
        action, phrase_id = data.split("_", 1)
        if phrase_id:
            return CallbackData(action=action, phrase_id=phrase_id)
    elif data.startswith("quality_"):
        parts = data.split("_")
        if len(parts) == 3:
            try:
                quality = int(parts[2])
                return CallbackData(action="quality", phrase_id=parts[1], quality=quality)
            except ValueError:
                return None
    elif data.startswith("open_"):
        parts = data.split("_")
        if len(parts) == 3 and parts[2].isdigit():
            return CallbackData(action="open", phrase_id=parts[1], count=int(parts[2]))
    return None


@dataclass
class ReviewOffer:
    """A one-tap review: the button label and what it starts."""

    label: str
    mode: ReviewMode
    limit: int

    @property
    def callback_data(self) -> str:
        return f"review_{self.mode}_{self.limit}"


def continue_offers(selection: ReviewSelection) -> list[ReviewOffer]:
    """What to offer next, given the current scheduled selection: a short and a long round, else new words."""
    available = len(selection.phrases)
    if available:
        limits = sorted({min(SHORT_ROUND, available), available})
        return [ReviewOffer(f"{n} weitere / {n} more", "scheduled", n) for n in limits]
    if selection.new_total:
        n = min(NEW_WORDS_ROUND, selection.new_total)
        return [ReviewOffer(f"{n} neue / {n} new", "new", n)]
    return []


def parse_review_callback(data: str) -> tuple[ReviewMode, int] | None:
    prefix, _, rest = data.partition("_")
    mode_name, _, limit = rest.partition("_")
    if prefix != "review" or not limit.isdigit():
        return None
    return next(((mode, int(limit)) for mode in get_args(ReviewMode) if mode == mode_name), None)


def count_spoilers(text: str) -> int:
    return len(SPOILER_RE.findall(text))


def open_spoilers(text: str, count: int) -> str:
    """Unwrap the first `count` spoilers, leaving the rest hidden."""
    if count <= 0:
        return text
    return SPOILER_RE.sub(r"\1", text, count=count)


def strip_html(text: str) -> str:
    """Turn Telegram HTML into plain text, used when Telegram rejects the markup."""
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def split_message(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> list[str]:
    """Split text into chunks under the Telegram limit, preferring line boundaries."""
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current or not chunks:
        chunks.append(current)
    return chunks
