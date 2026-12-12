import gzip
import json
import logging
import random
import shutil
import unicodedata
from dataclasses import dataclass, asdict, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Literal
from zoneinfo import ZoneInfo

from deubot.scheduler import FSRS, MemoryState, Rating

logger = logging.getLogger(__name__)

ReviewMode = Literal["scheduled", "weakest", "random", "new"]
VocabularySort = Literal["alphabetical", "proficiency", "id", "due"]

LEGACY_KEYS = {"ease_factor", "interval_days", "repetition", "next_review"}
LEECH_LAPSES = 5


@dataclass
class ReviewEntry:
    reviewed_at: str
    rating: int
    mode: str
    direction: str
    elapsed_days: float
    retrievability: float | None


@dataclass
class Phrase:
    id: str
    german: str
    english: str
    created_at: str | None = None
    stability: float | None = None
    difficulty: float | None = None
    due: str | None = None
    last_review: str | None = None
    reps: int = 0
    lapses: int = 0
    reviews: list[ReviewEntry] = field(default_factory=list)
    card: str | None = None
    card_key: str | None = None
    card_generated_at: str | None = None

    @property
    def is_new(self) -> bool:
        return self.stability is None

    @property
    def memory(self) -> MemoryState | None:
        if self.stability is None or self.difficulty is None:
            return None
        return MemoryState(self.stability, self.difficulty)


@dataclass
class StoredCard:
    text: str
    key: str


@dataclass
class ReviewOutcome:
    next_due_days: int
    retrievability_before: float | None


@dataclass
class ReviewSelection:
    phrases: list[Phrase]
    due_total: int
    new_total: int
    new_budget_left: int


@dataclass
class VocabStats:
    total: int
    new: int
    learning: int
    young: int
    mature: int
    due_now: int
    due_next_7_days: int
    new_introduced_today: int
    new_cards_per_day: int
    reviews_last_7_days: int
    reviews_last_30_days: int
    recall_rate_30_days: float | None
    leeches: list[str]


def _days_between(earlier: str, later: datetime) -> float:
    return (later - datetime.fromisoformat(earlier)).total_seconds() / 86400


def _migrate_legacy(data: dict[str, Any]) -> dict[str, Any]:
    """Convert an SM-2 record (ease_factor/interval_days/repetition/next_review) into FSRS fields."""
    ease = data.pop("ease_factor", 2.5)
    interval = data.pop("interval_days", 0)
    repetition = data.pop("repetition", 0)
    next_review = data.pop("next_review", None)

    if repetition == 0 and interval == 0:
        return data

    data["stability"] = float(max(interval, 1))
    data["difficulty"] = min(max(5 + (2.5 - ease) * (4 / 1.2), 1.0), 10.0)
    data["reps"] = max(repetition, 1)
    data["lapses"] = 1 if repetition == 0 else 0
    if next_review:
        data["due"] = next_review
        data["last_review"] = (datetime.fromisoformat(next_review) - timedelta(days=interval)).isoformat()
    return data


class PhrasesDB:
    def __init__(
        self,
        db_path: str | None = None,
        new_cards_per_day: int = 15,
        fsrs: FSRS | None = None,
        tz: ZoneInfo | None = None,
    ):
        self.db_path = Path(db_path) if db_path else None
        self.tz = tz
        self.new_cards_per_day = new_cards_per_day
        self.fsrs = fsrs or FSRS()
        self.phrases: dict[str, Phrase] = {}
        self._load()

    def _load(self) -> None:
        if not (self.db_path and self.db_path.exists()):
            return
        migrated = 0
        with gzip.open(self.db_path, "rt", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                data = json.loads(line)
                if "_id" in data:
                    data["id"] = data.pop("_id")
                if LEGACY_KEYS & data.keys():
                    data = _migrate_legacy(data)
                    migrated += 1
                data["reviews"] = [ReviewEntry(**r) for r in data.get("reviews", [])]
                phrase = Phrase(**data)
                self.phrases[phrase.id] = phrase
        logger.info(f"Loaded {len(self.phrases)} phrases from database")

        if migrated:
            backup = self.db_path.with_name(self.db_path.name + ".bak-sm2")
            if not backup.exists():
                shutil.copy2(self.db_path, backup)
            self._save()
            new_count = sum(1 for p in self.phrases.values() if p.is_new)
            logger.info(
                f"Migrated {migrated} SM-2 phrases to FSRS ({new_count} new, "
                f"{len(self.phrases) - new_count} studied), backup at {backup}"
            )

    def _save(self) -> None:
        if not self.db_path:
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.db_path.with_name(self.db_path.name + ".tmp")
        with gzip.open(tmp_path, "wt", encoding="utf-8") as f:
            for phrase in self.phrases.values():
                phrase_dict = asdict(phrase)
                phrase_dict["_id"] = phrase_dict.pop("id")
                f.write(json.dumps(phrase_dict, ensure_ascii=False) + "\n")
        tmp_path.replace(self.db_path)

    def now(self) -> datetime:
        """Naive local time in the configured timezone; all stored timestamps use it."""
        return datetime.now(self.tz).replace(tzinfo=None)

    def _normalize_phrase(self, phrase: str) -> str:
        normalized = unicodedata.normalize("NFC", phrase)
        normalized = normalized.lower().strip()
        normalized = " ".join(normalized.split())

        # Remove common German articles for comparison
        for article in ["der ", "die ", "das ", "ein ", "eine ", "einen ", "einem ", "einer ", "eines "]:
            if normalized.startswith(article):
                normalized = normalized[len(article) :]
                break

        return normalized

    def _calculate_similarity(self, phrase1: str, phrase2: str) -> float:
        def get_trigrams(text: str) -> set[str]:
            text = f"  {text} "
            return {text[i : i + 3] for i in range(len(text) - 2)}

        trigrams1 = get_trigrams(phrase1)
        trigrams2 = get_trigrams(phrase2)

        if not trigrams1 or not trigrams2:
            return 1.0 if phrase1 == phrase2 else 0.0

        intersection = len(trigrams1 & trigrams2)
        union = len(trigrams1 | trigrams2)
        return intersection / union if union > 0 else 0.0

    def find_similar_phrase(self, german: str, threshold: float = 0.85) -> Phrase | None:
        normalized_input = self._normalize_phrase(german)

        for phrase in self.phrases.values():
            normalized_existing = self._normalize_phrase(phrase.german)
            similarity = self._calculate_similarity(normalized_input, normalized_existing)

            if similarity >= threshold:
                return phrase

        return None

    def add_phrase(self, german: str, english: str) -> tuple[str, bool, str | None]:
        existing_phrase = self.find_similar_phrase(german)

        if existing_phrase:
            return (existing_phrase.id, False, existing_phrase.german)

        # Generate new ID as max(existing) + 1
        if self.phrases:
            max_id = max(int(phrase_id) for phrase_id in self.phrases.keys())
            phrase_id = f"{max_id + 1}"
        else:
            phrase_id = "1"
        phrase = Phrase(id=phrase_id, german=german, english=english, created_at=self.now().isoformat())
        self.phrases[phrase_id] = phrase
        self._save()
        return (phrase_id, True, None)

    def retrievability(self, phrase: Phrase, now: datetime | None = None) -> float | None:
        if phrase.stability is None:
            return None
        if phrase.last_review is None:
            return 1.0
        return self.fsrs.retrievability(phrase.stability, _days_between(phrase.last_review, now or self.now()))

    def record_review(
        self, phrase_id: str, rating: Rating, mode: ReviewMode, direction: str, now: datetime | None = None
    ) -> ReviewOutcome | None:
        phrase = self.phrases.get(phrase_id)
        if phrase is None:
            return None
        now = now or self.now()
        elapsed = _days_between(phrase.last_review, now) if phrase.last_review else 0.0
        r_before = self.retrievability(phrase, now)
        was_new = phrase.is_new

        state = self.fsrs.review(phrase.memory, rating, elapsed)
        interval = self.fsrs.next_interval_days(state.stability)

        phrase.stability, phrase.difficulty = state.stability, state.difficulty
        phrase.last_review = now.isoformat()
        phrase.due = (now + timedelta(days=interval)).isoformat()
        phrase.reps += 1
        if rating == Rating.AGAIN and not was_new:
            phrase.lapses += 1
        phrase.reviews.append(
            ReviewEntry(
                reviewed_at=now.isoformat(),
                rating=int(rating),
                mode=mode,
                direction=direction,
                elapsed_days=round(elapsed, 3),
                retrievability=None if r_before is None else round(r_before, 4),
            )
        )
        self._save()
        logger.info(
            f"Phrase {phrase_id} rated {rating.name} ({mode}), stability {state.stability:.2f}d, next in {interval}d"
        )
        return ReviewOutcome(next_due_days=interval, retrievability_before=r_before)

    def new_introduced_today(self, now: datetime | None = None) -> int:
        today = (now or self.now()).date()
        return sum(
            1
            for p in self.phrases.values()
            if p.reviews and datetime.fromisoformat(p.reviews[0].reviewed_at).date() == today
        )

    def _is_due(self, phrase: Phrase, now: datetime) -> bool:
        return not phrase.is_new and (phrase.due is None or datetime.fromisoformat(phrase.due) <= now)

    def select_for_review(
        self,
        mode: ReviewMode = "scheduled",
        limit: int = 20,
        phrase_ids: list[str] | None = None,
        now: datetime | None = None,
    ) -> ReviewSelection:
        """Pick phrases for a session. phrase_ids restricts the pool; the mode decides order."""
        now = now or self.now()
        if phrase_ids is None:
            pool = list(self.phrases.values())
        else:
            pool = [self.phrases[pid] for pid in dict.fromkeys(phrase_ids) if pid in self.phrases]

        def r_key(p: Phrase) -> float:
            r = self.retrievability(p, now)
            return -1.0 if r is None else r

        new_cards = sorted((p for p in pool if p.is_new), key=lambda p: int(p.id))
        due_cards = sorted((p for p in pool if self._is_due(p, now)), key=r_key)
        budget_left = max(0, self.new_cards_per_day - self.new_introduced_today(now))

        selected: list[Phrase]
        if mode == "scheduled":
            new_slots = min(budget_left, len(new_cards), max(limit - len(due_cards), limit // 4))
            selected = _interleave(due_cards[: limit - new_slots], new_cards[:new_slots])
        elif mode == "weakest":
            candidates = pool if phrase_ids is not None else [p for p in pool if not p.is_new]
            selected = sorted(candidates, key=r_key)[:limit]
        elif mode == "random":
            selected = random.sample(pool, min(limit, len(pool)))
        else:
            selected = new_cards[:limit]

        selected = self._spread_similar(selected)
        logger.info(
            f"Selected {len(selected)} phrases (mode={mode}, pool={len(pool)}, due={len(due_cards)}, "
            f"new={len(new_cards)}, new budget left={budget_left})"
        )
        return ReviewSelection(
            phrases=selected, due_total=len(due_cards), new_total=len(new_cards), new_budget_left=budget_left
        )

    def _spread_similar(self, phrases: list[Phrase], threshold: float = 0.4) -> list[Phrase]:
        """Reorder so neighbouring cards are not near-duplicates (der Arzt / die Ärztin)."""
        remaining = list(phrases)
        result: list[Phrase] = []
        while remaining:
            pick = 0
            if result:
                prev = self._normalize_phrase(result[-1].german)
                for i, candidate in enumerate(remaining):
                    if self._calculate_similarity(prev, self._normalize_phrase(candidate.german)) < threshold:
                        pick = i
                        break
            result.append(remaining.pop(pick))
        return result

    def get_stats(self, now: datetime | None = None) -> VocabStats:
        now = now or self.now()
        phrases = list(self.phrases.values())
        studied = [p for p in phrases if p.stability is not None]
        week_ahead = now + timedelta(days=7)
        entries = [e for p in phrases for e in p.reviews]
        last_30 = [e for e in entries if _days_between(e.reviewed_at, now) <= 30]
        return VocabStats(
            total=len(phrases),
            new=len(phrases) - len(studied),
            learning=sum(1 for p in studied if (p.stability or 0) < 7),
            young=sum(1 for p in studied if 7 <= (p.stability or 0) < 30),
            mature=sum(1 for p in studied if (p.stability or 0) >= 30),
            due_now=sum(1 for p in studied if self._is_due(p, now)),
            due_next_7_days=sum(1 for p in studied if p.due and now < datetime.fromisoformat(p.due) <= week_ahead),
            new_introduced_today=self.new_introduced_today(now),
            new_cards_per_day=self.new_cards_per_day,
            reviews_last_7_days=sum(1 for e in last_30 if _days_between(e.reviewed_at, now) <= 7),
            reviews_last_30_days=len(last_30),
            recall_rate_30_days=(
                sum(1 for e in last_30 if e.rating != Rating.AGAIN) / len(last_30) if last_30 else None
            ),
            leeches=[p.german for p in studied if p.lapses >= LEECH_LAPSES],
        )

    def get_all_phrases(self) -> list[Phrase]:
        return list(self.phrases.values())

    def store_cards(self, cards: dict[str, StoredCard], now: datetime | None = None) -> None:
        generated_at = (now or self.now()).isoformat()
        stored = 0
        for phrase_id, card in cards.items():
            phrase = self.phrases.get(phrase_id)
            if phrase is None:
                continue
            phrase.card, phrase.card_key, phrase.card_generated_at = card.text, card.key, generated_at
            stored += 1
        if stored:
            self._save()
            logger.info(f"Stored {stored} generated card(s)")

    def get_vocabulary(
        self,
        limit: int = 100,
        offset: int = 0,
        sort_by: VocabularySort = "id",
        ascending: bool = True,
    ) -> list[Phrase]:
        key_funcs: dict[str, Callable[[Phrase], Any]] = {
            "alphabetical": lambda p: p.german.lower(),
            "proficiency": lambda p: p.stability or 0.0,
            "id": lambda p: int(p.id),
            "due": lambda p: (p.due is None, p.due or ""),
        }
        sorted_phrases = sorted(self.phrases.values(), key=key_funcs[sort_by], reverse=not ascending)
        return sorted_phrases[offset : offset + limit]

    def remove_phrases(self, phrase_ids: list[str]) -> tuple[list[str], list[str]]:
        """Remove phrases by their IDs.

        Args:
            phrase_ids: List of phrase IDs to remove

        Returns:
            Tuple of (removed_ids, not_found_ids)
        """
        removed_ids = []
        not_found_ids = []

        for phrase_id in phrase_ids:
            if phrase_id in self.phrases:
                removed_ids.append(phrase_id)
                del self.phrases[phrase_id]
                logger.info(f"Removed phrase with ID {phrase_id}")
            else:
                not_found_ids.append(phrase_id)
                logger.warning(f"Phrase with ID {phrase_id} not found")

        if removed_ids:
            self._save()

        return removed_ids, not_found_ids

    def update_phrase(self, phrase_id: str, german: str | None = None, english: str | None = None) -> bool:
        """Update German and/or English text for an existing phrase, preserving review stats.

        Args:
            phrase_id: ID of the phrase to update
            german: New German text (optional)
            english: New English translation (optional)

        Returns:
            True if phrase was found and updated, False if not found
        """
        if phrase_id not in self.phrases:
            logger.warning(f"Phrase with ID {phrase_id} not found for update")
            return False

        phrase = self.phrases[phrase_id]
        old_german, old_english = phrase.german, phrase.english

        if german is not None:
            phrase.german = german
        if english is not None:
            phrase.english = english

        logger.info(
            f"Updated phrase {phrase_id}: '{old_german}' → '{phrase.german}', '{old_english}' → '{phrase.english}'"
        )
        self._save()
        return True


def _interleave(primary: list[Phrase], secondary: list[Phrase]) -> list[Phrase]:
    """Spread secondary items evenly through primary."""
    total = len(primary) + len(secondary)
    slots = {round((k + 0.5) * total / len(secondary) - 0.5) for k in range(len(secondary))} if secondary else set()
    primary_iter, secondary_iter = iter(primary), iter(secondary)
    return [next(secondary_iter) if i in slots else next(primary_iter) for i in range(total)]
