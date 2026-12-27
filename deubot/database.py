import gzip
import json
import logging
import random
import unicodedata
from dataclasses import dataclass, asdict, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Literal, get_args
from zoneinfo import ZoneInfo

from deubot.scheduler import FSRS, MemoryState, Rating

logger = logging.getLogger(__name__)

ReviewMode = Literal["scheduled", "weakest", "random", "new"]
VocabularySort = Literal["alphabetical", "proficiency", "id", "due"]
CefrLevel = Literal["A1", "A2", "B1", "B2", "C1", "C2"]

CEFR_LEVELS: tuple[CefrLevel, ...] = get_args(CefrLevel)
UNRATED_LEVEL: CefrLevel = "B1"
LEECH_LAPSES = 5
KNOWN_STABILITY_DAYS = 7


@dataclass
class ReviewEntry:
    reviewed_at: str
    rating: int
    mode: str
    direction: str
    elapsed_days: float
    retrievability: float | None


@dataclass
class Schedule:
    """FSRS memory state of a studied phrase."""

    stability: float
    difficulty: float
    due: str
    last_review: str
    reps: int
    lapses: int

    @property
    def memory(self) -> MemoryState:
        return MemoryState(self.stability, self.difficulty)


@dataclass
class StoredCard:
    text: str
    key: str
    generated_at: str


@dataclass
class Phrase:
    id: str
    german: str
    english: str
    level: CefrLevel | None = None
    schedule: Schedule | None = None
    reviews: list[ReviewEntry] = field(default_factory=list)
    card: StoredCard | None = None

    @property
    def is_new(self) -> bool:
        return self.schedule is None

    @property
    def reps(self) -> int:
        return self.schedule.reps if self.schedule else 0

    @property
    def level_rank(self) -> int:
        return CEFR_LEVELS.index(self.level or UNRATED_LEVEL)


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
class LevelProgress:
    level: CefrLevel | None
    saved: int
    studied: int
    known: int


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
    by_level: list[LevelProgress]


def _days_between(earlier: str, later: datetime) -> float:
    return (later - datetime.fromisoformat(earlier)).total_seconds() / 86400


def _phrase_from_record(data: dict[str, Any]) -> Phrase:
    return Phrase(
        **{
            **data,
            "reviews": [ReviewEntry(**r) for r in data["reviews"]],
            "schedule": Schedule(**data["schedule"]) if data["schedule"] else None,
            "card": StoredCard(**data["card"]) if data["card"] else None,
        }
    )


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
        with gzip.open(self.db_path, "rt", encoding="utf-8") as f:
            for line in f:
                phrase = _phrase_from_record(json.loads(line))
                self.phrases[phrase.id] = phrase
        logger.info(f"Loaded {len(self.phrases)} phrases from database")

    def _save(self) -> None:
        if not self.db_path:
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.db_path.with_name(self.db_path.name + ".tmp")
        with gzip.open(tmp_path, "wt", encoding="utf-8") as f:
            for phrase in self.phrases.values():
                f.write(json.dumps(asdict(phrase), ensure_ascii=False) + "\n")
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
        phrase = Phrase(id=phrase_id, german=german, english=english)
        self.phrases[phrase_id] = phrase
        self._save()
        return (phrase_id, True, None)

    def retrievability(self, phrase: Phrase, now: datetime | None = None) -> float | None:
        if phrase.schedule is None:
            return None
        return self.fsrs.retrievability(
            phrase.schedule.stability, _days_between(phrase.schedule.last_review, now or self.now())
        )

    def record_review(
        self, phrase_id: str, rating: Rating, mode: ReviewMode, direction: str, now: datetime | None = None
    ) -> ReviewOutcome | None:
        phrase = self.phrases.get(phrase_id)
        if phrase is None:
            return None
        now = now or self.now()
        previous = phrase.schedule
        elapsed = _days_between(previous.last_review, now) if previous else 0.0
        r_before = self.retrievability(phrase, now)

        state = self.fsrs.review(previous.memory if previous else None, rating, elapsed)
        interval = self.fsrs.next_interval_days(state.stability)

        phrase.schedule = Schedule(
            stability=state.stability,
            difficulty=state.difficulty,
            due=(now + timedelta(days=interval)).isoformat(),
            last_review=now.isoformat(),
            reps=phrase.reps + 1,
            lapses=previous.lapses + int(rating == Rating.AGAIN) if previous else 0,
        )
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

    def last_practiced(self) -> date | None:
        latest = max((p.schedule.last_review for p in self.phrases.values() if p.schedule), default=None)
        return datetime.fromisoformat(latest).date() if latest else None

    def _is_due(self, phrase: Phrase, now: datetime) -> bool:
        return phrase.schedule is not None and datetime.fromisoformat(phrase.schedule.due) <= now

    def select_for_review(
        self,
        mode: ReviewMode = "scheduled",
        limit: int = 20,
        phrase_ids: list[str] | None = None,
        levels: list[CefrLevel] | None = None,
        now: datetime | None = None,
    ) -> ReviewSelection:
        """Pick phrases for a session. phrase_ids and levels restrict the pool; the mode decides order."""
        now = now or self.now()
        if phrase_ids is None:
            pool = list(self.phrases.values())
        else:
            pool = [self.phrases[pid] for pid in dict.fromkeys(phrase_ids) if pid in self.phrases]
        if levels is not None:
            pool = [p for p in pool if p.level in levels]
        restricted = phrase_ids is not None or levels is not None

        def r_key(p: Phrase) -> float:
            r = self.retrievability(p, now)
            return -1.0 if r is None else r

        new_cards = sorted((p for p in pool if p.is_new), key=lambda p: (p.level_rank, int(p.id)))
        due_cards = sorted((p for p in pool if self._is_due(p, now)), key=r_key)
        budget_left = max(0, self.new_cards_per_day - self.new_introduced_today(now))

        selected: list[Phrase]
        if mode == "scheduled":
            new_slots = min(budget_left, len(new_cards), max(limit - len(due_cards), limit // 4))
            selected = _interleave(due_cards[: limit - new_slots], new_cards[:new_slots])
        elif mode == "weakest":
            candidates = pool if restricted else [p for p in pool if not p.is_new]
            selected = sorted(candidates, key=lambda p: (r_key(p), p.level_rank))[:limit]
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
        schedules = [p.schedule for p in phrases if p.schedule]
        week_ahead = now + timedelta(days=7)
        entries = [e for p in phrases for e in p.reviews]
        last_30 = [e for e in entries if _days_between(e.reviewed_at, now) <= 30]
        return VocabStats(
            total=len(phrases),
            new=len(phrases) - len(schedules),
            learning=sum(1 for s in schedules if s.stability < KNOWN_STABILITY_DAYS),
            young=sum(1 for s in schedules if KNOWN_STABILITY_DAYS <= s.stability < 30),
            mature=sum(1 for s in schedules if s.stability >= 30),
            due_now=sum(1 for p in phrases if self._is_due(p, now)),
            due_next_7_days=sum(1 for s in schedules if now < datetime.fromisoformat(s.due) <= week_ahead),
            new_introduced_today=self.new_introduced_today(now),
            new_cards_per_day=self.new_cards_per_day,
            reviews_last_7_days=sum(1 for e in last_30 if _days_between(e.reviewed_at, now) <= 7),
            reviews_last_30_days=len(last_30),
            recall_rate_30_days=(
                sum(1 for e in last_30 if e.rating != Rating.AGAIN) / len(last_30) if last_30 else None
            ),
            leeches=[p.german for p in phrases if p.schedule and p.schedule.lapses >= LEECH_LAPSES],
            by_level=_progress_by_level(phrases),
        )

    def get_all_phrases(self) -> list[Phrase]:
        return list(self.phrases.values())

    def store_cards(self, cards: dict[str, StoredCard]) -> None:
        stored = 0
        for phrase_id, card in cards.items():
            phrase = self.phrases.get(phrase_id)
            if phrase is None:
                continue
            phrase.card = card
            stored += 1
        if stored:
            self._save()
            logger.info(f"Stored {stored} generated card(s)")

    def set_levels(self, levels: dict[str, CefrLevel]) -> None:
        for phrase_id, level in levels.items():
            if phrase_id in self.phrases:
                self.phrases[phrase_id].level = level
        if levels:
            self._save()

    def get_vocabulary(
        self,
        limit: int = 100,
        offset: int = 0,
        sort_by: VocabularySort = "id",
        ascending: bool = True,
        levels: list[CefrLevel] | None = None,
    ) -> list[Phrase]:
        key_funcs: dict[str, Callable[[Phrase], Any]] = {
            "alphabetical": lambda p: p.german.lower(),
            "proficiency": lambda p: p.schedule.stability if p.schedule else 0.0,
            "id": lambda p: int(p.id),
            "due": lambda p: (p.schedule is None, p.schedule.due if p.schedule else ""),
        }
        phrases = [p for p in self.phrases.values() if levels is None or p.level in levels]
        sorted_phrases = sorted(phrases, key=key_funcs[sort_by], reverse=not ascending)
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

        if german is not None and german != phrase.german:
            phrase.german = german
            phrase.level = None
        if english is not None:
            phrase.english = english

        logger.info(
            f"Updated phrase {phrase_id}: '{old_german}' → '{phrase.german}', '{old_english}' → '{phrase.english}'"
        )
        self._save()
        return True


def _progress_by_level(phrases: list[Phrase]) -> list[LevelProgress]:
    """Saved, studied and known (memory of a week or more) counts per CEFR level; unrated phrases last."""
    groups: list[CefrLevel | None] = [*CEFR_LEVELS, None]
    progress = {level: LevelProgress(level=level, saved=0, studied=0, known=0) for level in groups}
    for p in phrases:
        entry = progress[p.level]
        entry.saved += 1
        if p.schedule:
            entry.studied += 1
            entry.known += int(p.schedule.stability >= KNOWN_STABILITY_DAYS)
    return [entry for entry in progress.values() if entry.saved]


def _interleave(primary: list[Phrase], secondary: list[Phrase]) -> list[Phrase]:
    """Spread secondary items evenly through primary."""
    total = len(primary) + len(secondary)
    slots = {round((k + 0.5) * total / len(secondary) - 0.5) for k in range(len(secondary))} if secondary else set()
    primary_iter, secondary_iter = iter(primary), iter(secondary)
    return [next(secondary_iter) if i in slots else next(primary_iter) for i in range(total)]
