from collections import Counter
from dataclasses import dataclass, field, replace

from deubot.bot_helpers import get_quality_name
from deubot.outputs import ShowReviewBatchOutput, ShowReviewOutput
from deubot.database import PhrasesDB, ReviewMode, ReviewOutcome
from deubot.scheduler import Rating
from deubot.translations import ReviewDirection, stored_card


@dataclass
class ReviewCard:
    phrase_id: str
    german: str
    english: str
    explanation: str
    repetition: int
    direction: ReviewDirection
    opened_examples: int = 0
    revealed: bool = False


@dataclass
class SessionSummary:
    reviewed: int
    ratings: Counter[Rating] = field(default_factory=Counter)
    answers: list[str] = field(default_factory=list)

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
        self.set_aside: ShowReviewBatchOutput | None = None

    @property
    def is_active(self) -> bool:
        return self.current_card is not None or len(self.pending_cards) > 0

    def start_batch(self, batch: ShowReviewBatchOutput) -> ReviewCard | None:
        """Start a batch session, return first card to show. An unfinished session is set aside, not lost."""
        if self.is_active:
            self.set_aside = self._remaining_batch()
        if self.set_aside:
            new_ids = {r.phrase_id for r in batch.reviews}
            self._keep_set_aside([r for r in self.set_aside.reviews if r.phrase_id not in new_ids])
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
        self.summary.answers.append(f"{card.german} (id: {phrase_id}) - {get_quality_name(quality)}")
        if rating == Rating.AGAIN and self._requeues[phrase_id] < self.max_requeues:
            self._requeues[phrase_id] += 1
            self.pending_cards.insert(min(self.requeue_gap, len(self.pending_cards)), card)
            self.total += 1
        return outcome

    def interrupt(self) -> None:
        """Drop the session and anything set aside."""
        self.pending_cards = []
        self.current_card = None
        self.set_aside = None

    def _remaining_batch(self) -> ShowReviewBatchOutput:
        cards = ([self.current_card] if self.current_card else []) + self.pending_cards
        reviews = {
            c.phrase_id: ShowReviewOutput(c.phrase_id, c.german, c.english, c.explanation, c.repetition, c.direction)
            for c in cards
        }
        return ShowReviewBatchOutput(list(reviews.values()), self.mode, self.due_total, self.new_total)

    def _keep_set_aside(self, reviews: list[ShowReviewOutput]) -> None:
        self.set_aside = replace(self.set_aside, reviews=reviews) if self.set_aside and reviews else None

    def take_set_aside(self) -> ShowReviewBatchOutput | None:
        batch, self.set_aside = self.set_aside, None
        return batch

    def sync_with_db(self) -> None:
        """Pick up what the agent changed mid-review: skip removed phrases, refresh edited ones."""
        if self.set_aside:
            self._keep_set_aside([r for r in self.set_aside.reviews if r.phrase_id in self.db.phrases])
        kept = [c for c in self.pending_cards if c.phrase_id in self.db.phrases]
        self.total -= len(self.pending_cards) - len(kept)
        self.pending_cards = kept
        if self.current_card and self.current_card.phrase_id not in self.db.phrases:
            self.total -= 1
            self.shown -= 1
            self.advance()
        for card in ([self.current_card] if self.current_card else []) + self.pending_cards:
            phrase = self.db.phrases[card.phrase_id]
            card.german, card.english = phrase.german, phrase.english
            card.explanation = stored_card(phrase, self.db.now()) or card.explanation

    def describe_for_agent(self) -> str | None:
        """What the agent needs to know when the user types something mid-review."""
        card = self.current_card
        if card is None:
            return None
        front = "English" if card.direction == ReviewDirection.ENGLISH_TO_GERMAN else "German"
        state = "answer revealed" if card.revealed else f"only the {front} side shown, answer not revealed yet"
        answers = "; ".join(self.summary.answers) or "none"
        return (
            f"[Review in progress: card {self.shown} of {self.total}. "
            f"Current card: {card.german} = {card.english} (id: {card.phrase_id}), {state}. "
            f"Answers so far: {answers}.]"
        )
