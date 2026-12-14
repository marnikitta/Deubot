from collections import Counter
from dataclasses import dataclass, field

from deubot.outputs import ShowReviewBatchOutput
from deubot.database import PhrasesDB, ReviewMode, ReviewOutcome
from deubot.scheduler import Rating
from deubot.translations import ReviewDirection


@dataclass
class ReviewCard:
    phrase_id: str
    german: str
    english: str
    explanation: str
    repetition: int
    direction: ReviewDirection
    opened_examples: int = 0


@dataclass
class SessionSummary:
    reviewed: int
    ratings: Counter[Rating] = field(default_factory=Counter)

    def describe(self) -> str:
        known = self.ratings[Rating.GOOD] + self.ratings[Rating.EASY]
        return (
            f"{self.reviewed} ratings: {known} knew it/instantly, {self.ratings[Rating.HARD]} with effort, "
            f"{self.ratings[Rating.AGAIN]} forgot"
        )


class ReviewSession:
    """Manages the review card presentation state machine."""

    def __init__(self, db: PhrasesDB, requeue_gap: int = 3, max_requeues: int = 2):
        self.db = db
        self.requeue_gap = requeue_gap
        self.max_requeues = max_requeues
        self.current_card: ReviewCard | None = None
        self.pending_cards: list[ReviewCard] = []
        self.mode: ReviewMode = "scheduled"
        self.due_total = 0
        self.new_total = 0
        self.shown = 0
        self.total = 0
        self.summary = SessionSummary(reviewed=0)
        self._requeues: Counter[str] = Counter()
        self.batch_number = 0

    @property
    def is_active(self) -> bool:
        return self.current_card is not None or len(self.pending_cards) > 0

    def start_batch(self, batch: ShowReviewBatchOutput) -> ReviewCard | None:
        """Start a batch session, return first card to show."""
        self.pending_cards = [
            ReviewCard(r.phrase_id, r.german, r.english, r.explanation, r.repetition, r.direction)
            for r in batch.reviews
        ]
        self.mode = batch.mode
        self.due_total = batch.due_total
        self.new_total = batch.new_total
        self.shown = 0
        self.total = len(self.pending_cards)
        self.summary = SessionSummary(reviewed=0)
        self._requeues = Counter()
        self.batch_number += 1
        return self.advance()

    def advance(self) -> ReviewCard | None:
        """Advance to next card, return it or None if done."""
        if self.pending_cards:
            self.current_card = self.pending_cards.pop(0)
            self.current_card.opened_examples = 0
            self.shown += 1
            return self.current_card
        self.current_card = None
        return None

    def record_quality(self, phrase_id: str, quality: int) -> ReviewOutcome | None:
        """Record a rating for the current card. Returns None if phrase_id doesn't match it."""
        card = self.current_card
        if not card or card.phrase_id != phrase_id:
            return None
        rating = Rating(quality)
        outcome = self.db.record_review(phrase_id, rating, mode=self.mode, direction=card.direction.value)
        self.summary.reviewed += 1
        self.summary.ratings[rating] += 1
        if rating == Rating.AGAIN and self._requeues[phrase_id] < self.max_requeues:
            self._requeues[phrase_id] += 1
            self.pending_cards.insert(min(self.requeue_gap, len(self.pending_cards)), card)
            self.total += 1
        return outcome

    def interrupt(self) -> None:
        """Clear session when user sends a new message."""
        self.pending_cards = []
        self.current_card = None
