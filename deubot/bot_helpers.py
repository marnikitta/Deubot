import html
import re
from dataclasses import dataclass

TELEGRAM_MESSAGE_LIMIT = 4096


def format_level(repetition: int) -> str:
    """Map repetition count to human-readable level string."""
    if repetition == 0:
        return "New"
    elif repetition < 3:
        return "Learning"
    elif repetition < 6:
        return "Familiar"
    return "Mastered"


QUALITY_NAMES = {
    1: "Nochmal / Again",
    2: "Schwer / Hard",
    3: "Gut / Good",
    4: "Leicht / Easy",
}


def get_quality_name(quality: int) -> str:
    """Map quality rating (1-4) to display string."""
    return QUALITY_NAMES.get(quality, "")


@dataclass
class CallbackData:
    action: str
    phrase_id: str
    quality: int | None = None


def parse_callback_data(data: str) -> CallbackData | None:
    """Parse callback data from Telegram button clicks.

    Formats:
        - "reveal_{phrase_id}" -> CallbackData("reveal", phrase_id, None)
        - "quality_{phrase_id}_{quality}" -> CallbackData("quality", phrase_id, quality)
        - Invalid format -> None
    """
    if data.startswith("reveal_"):
        parts = data.split("_", 1)
        if len(parts) == 2:
            return CallbackData(action="reveal", phrase_id=parts[1])
    elif data.startswith("quality_"):
        parts = data.split("_")
        if len(parts) == 3:
            try:
                quality = int(parts[2])
                return CallbackData(action="quality", phrase_id=parts[1], quality=quality)
            except ValueError:
                return None
    return None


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
