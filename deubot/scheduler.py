"""FSRS-6 memory model, following open-spaced-repetition/py-fsrs."""

import math
import random
from dataclasses import dataclass
from enum import IntEnum

DEFAULT_WEIGHTS = (
    0.212,
    1.2931,
    2.3065,
    8.2956,
    6.4133,
    0.8334,
    3.0194,
    0.001,
    1.8722,
    0.1666,
    0.796,
    1.4835,
    0.0614,
    0.2629,
    1.6483,
    0.6014,
    1.8729,
    0.5425,
    0.0912,
    0.0658,
    0.1542,
)

STABILITY_MIN = 0.001
MIN_DIFFICULTY = 1.0
MAX_DIFFICULTY = 10.0


class Rating(IntEnum):
    AGAIN = 1
    HARD = 2
    GOOD = 3
    EASY = 4


@dataclass(frozen=True)
class MemoryState:
    stability: float
    difficulty: float


@dataclass(frozen=True)
class FSRS:
    weights: tuple[float, ...] = DEFAULT_WEIGHTS
    desired_retention: float = 0.9
    max_interval_days: int = 3650
    enable_fuzz: bool = True

    @property
    def decay(self) -> float:
        return -self.weights[20]

    @property
    def factor(self) -> float:
        return 0.9 ** (1 / self.decay) - 1

    def retrievability(self, stability: float, elapsed_days: float) -> float:
        return (1 + self.factor * max(0.0, elapsed_days) / stability) ** self.decay

    def next_interval_days(self, stability: float, rng: random.Random | None = None) -> int:
        raw = stability / self.factor * (self.desired_retention ** (1 / self.decay) - 1)
        interval = max(1, round(raw))
        if self.enable_fuzz and interval > 2:
            spread = max(1, round(interval * 0.05))
            interval += (rng or random).randint(-spread, spread)
        return max(1, min(interval, self.max_interval_days))

    def review(self, state: MemoryState | None, rating: Rating, elapsed_days: float) -> MemoryState:
        if state is None:
            return MemoryState(self._initial_stability(rating), self._clamp_d(self._initial_difficulty(rating)))

        if elapsed_days < 1:
            stability = self._short_term_stability(state.stability, rating)
        else:
            r = self.retrievability(state.stability, elapsed_days)
            if rating == Rating.AGAIN:
                stability = self._forget_stability(state.difficulty, state.stability, r)
            else:
                stability = self._recall_stability(state.difficulty, state.stability, r, rating)

        return MemoryState(max(stability, STABILITY_MIN), self._next_difficulty(state.difficulty, rating))

    def _initial_stability(self, rating: Rating) -> float:
        return max(self.weights[rating - 1], STABILITY_MIN)

    def _initial_difficulty(self, rating: Rating) -> float:
        w = self.weights
        return w[4] - math.exp(w[5] * (rating - 1)) + 1

    @staticmethod
    def _clamp_d(difficulty: float) -> float:
        return min(max(difficulty, MIN_DIFFICULTY), MAX_DIFFICULTY)

    def _next_difficulty(self, difficulty: float, rating: Rating) -> float:
        w = self.weights
        delta = -w[6] * (rating - 3)
        damped = difficulty + (10.0 - difficulty) * delta / 9.0
        reverted = w[7] * self._initial_difficulty(Rating.EASY) + (1 - w[7]) * damped
        return self._clamp_d(reverted)

    def _short_term_stability(self, stability: float, rating: Rating) -> float:
        w = self.weights
        increase = math.exp(w[17] * (rating - 3 + w[18])) * stability ** -w[19]
        if rating != Rating.AGAIN:
            increase = max(increase, 1.0)
        return stability * increase

    def _forget_stability(self, difficulty: float, stability: float, r: float) -> float:
        w = self.weights
        long_term = w[11] * difficulty ** -w[12] * ((stability + 1) ** w[13] - 1) * math.exp((1 - r) * w[14])
        short_term = stability / math.exp(w[17] * w[18])
        return min(long_term, short_term)

    def _recall_stability(self, difficulty: float, stability: float, r: float, rating: Rating) -> float:
        w = self.weights
        hard_penalty = w[15] if rating == Rating.HARD else 1.0
        easy_bonus = w[16] if rating == Rating.EASY else 1.0
        return stability * (
            1
            + math.exp(w[8])
            * (11 - difficulty)
            * stability ** -w[9]
            * (math.exp((1 - r) * w[10]) - 1)
            * hard_penalty
            * easy_bonus
        )
