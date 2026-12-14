"""Pytest configuration and shared fixtures."""

import os
from pathlib import Path
from typing import Generator, cast

import pytest

from deubot.database import Phrase, PhrasesDB
from deubot.translations import ReviewDirection, TranslationCard
from deubot.agent import GermanLearningAgent, ReasoningEffort
from deubot.dotenv import load_dotenv


@pytest.fixture(scope="session")
def openai_credentials() -> dict[str, str]:
    """Load OpenAI credentials from .env file."""
    load_dotenv(Path(".env"))

    api_key = os.getenv("OPENAI_API_KEY")
    model = os.getenv("OPENAI_MODEL", "gpt-6.2-sol")
    light_model = os.getenv("OPENAI_LIGHT_MODEL", "gpt-6-luna")

    reasoning_effort = os.getenv("OPENAI_REASONING_EFFORT", "low")

    if not api_key:
        pytest.skip("OPENAI_API_KEY not set in .env")

    return {"api_key": api_key, "model": model, "light_model": light_model, "reasoning_effort": reasoning_effort}


@pytest.fixture
def test_db(tmp_path: Path) -> Generator[PhrasesDB, None, None]:
    """Create a temporary test database."""
    db_path = tmp_path / "test_phrases.json"
    db = PhrasesDB(str(db_path))
    yield db


@pytest.fixture
def agent(openai_credentials: dict[str, str], test_db: PhrasesDB) -> GermanLearningAgent:
    """Create a test agent with temporary database."""
    return GermanLearningAgent(
        api_key=openai_credentials["api_key"],
        model=openai_credentials["model"],
        light_model=openai_credentials["light_model"],
        reasoning_effort=cast(ReasoningEffort, openai_credentials["reasoning_effort"]),
        db=test_db,
        enable_logs=True,
    )


@pytest.fixture
def agent_no_logs(openai_credentials: dict[str, str], test_db: PhrasesDB) -> GermanLearningAgent:
    """Create a test agent without logging."""
    return GermanLearningAgent(
        api_key=openai_credentials["api_key"],
        model=openai_credentials["model"],
        light_model=openai_credentials["light_model"],
        reasoning_effort=cast(ReasoningEffort, openai_credentials["reasoning_effort"]),
        db=test_db,
        enable_logs=False,
    )


def make_card(service, phrase_id: str, german: str, english: str, direction) -> TranslationCard:
    """Generate one card through the public parallel API."""
    cards = service.get_translation_cards_parallel(
        [Phrase(id=phrase_id, german=german, english=english)],
        direction=ReviewDirection(direction),
    )
    assert cards, f"Card generation failed for {german}"
    return cards[0]
