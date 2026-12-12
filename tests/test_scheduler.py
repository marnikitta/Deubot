import pytest

from deubot.scheduler import FSRS, MemoryState, Rating

pytestmark = pytest.mark.unit

fsrs = FSRS(enable_fuzz=False)


def test_retrievability_is_desired_retention_after_one_stability():
    assert fsrs.retrievability(10.0, 10.0) == pytest.approx(0.9, abs=1e-6)
    assert fsrs.retrievability(10.0, 0.0) == pytest.approx(1.0)


def test_interval_equals_stability_at_ninety_percent_retention():
    assert fsrs.next_interval_days(25.0) == 25
    assert FSRS(desired_retention=0.8, enable_fuzz=False).next_interval_days(25.0) > 25


def test_first_rating_sets_initial_stability_ordered_by_grade():
    stabilities = [fsrs.review(None, rating, 0).stability for rating in Rating]
    assert stabilities == sorted(stabilities)


def test_on_time_review_grows_and_lapse_shrinks_stability():
    state = MemoryState(stability=10.0, difficulty=5.0)
    assert fsrs.review(state, Rating.GOOD, 10).stability > 20
    assert fsrs.review(state, Rating.AGAIN, 10).stability < 10


def test_early_review_gains_much_less_than_on_time_review():
    state = MemoryState(stability=10.0, difficulty=5.0)
    early = fsrs.review(state, Rating.GOOD, 1.5).stability
    on_time = fsrs.review(state, Rating.GOOD, 10).stability
    assert early - 10 < (on_time - 10) / 3


def test_difficulty_stays_in_bounds():
    state = fsrs.review(None, Rating.AGAIN, 0)
    for _ in range(20):
        state = fsrs.review(state, Rating.AGAIN, 2)
    assert 1.0 <= state.difficulty <= 10.0
    for _ in range(20):
        state = fsrs.review(state, Rating.EASY, state.stability)
    assert 1.0 <= state.difficulty <= 10.0
