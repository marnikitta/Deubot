"""CEFR level assignment for saved phrases."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed

from openai import OpenAI

from deubot.database import CEFR_LEVELS, CefrLevel, Phrase, PhrasesDB

logger = logging.getLogger(__name__)

LEVEL_PROMPT = """You assign CEFR levels to German vocabulary saved by a learner.

Each input line is "id | German | English". Give the level at which a learner typically meets the item, following the Goethe-Institut word lists and Profile Deutsch: der Hund, essen, Guten Morgen → A1; die Erfahrung, sich beschweren → B1; die Nachhaltigkeit, beeinträchtigen → C1.
For a chunk or sentence, rate its hardest word or structure. Return exactly one entry per input id."""

LEVELS_SCHEMA = {
    "type": "object",
    "properties": {
        "levels": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "level": {"type": "string", "enum": list(CEFR_LEVELS)},
                },
                "required": ["id", "level"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["levels"],
    "additionalProperties": False,
}


class LevelClassifier:
    def __init__(
        self, client: OpenAI, model: str, batch_size: int = 100, max_workers: int = 8, timeout_seconds: float = 60.0
    ):
        self.client = client.with_options(timeout=timeout_seconds, max_retries=1)
        self.model = model
        self.batch_size = batch_size
        self.max_workers = max_workers

    def _classify_batch(self, batch: list[Phrase]) -> dict[str, CefrLevel]:
        response = self.client.responses.create(
            model=self.model,
            instructions=LEVEL_PROMPT,
            input=[{"role": "user", "content": "\n".join(f"{p.id} | {p.german} | {p.english}" for p in batch)}],
            reasoning={"effort": "none"},
            text={"format": {"type": "json_schema", "name": "levels", "schema": LEVELS_SCHEMA, "strict": True}},
        )
        ids = {p.id for p in batch}
        entries = json.loads(response.output_text)["levels"]
        return {e["id"]: e["level"] for e in entries if e["id"] in ids}

    def classify(self, phrases: list[Phrase]) -> dict[str, CefrLevel]:
        """Levels by phrase ID; phrases in a failed batch are left out."""
        batches = [phrases[i : i + self.batch_size] for i in range(0, len(phrases), self.batch_size)]
        levels: dict[str, CefrLevel] = {}
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {executor.submit(self._classify_batch, batch): batch for batch in batches}
            for future in as_completed(futures):
                try:
                    levels.update(future.result())
                except Exception as e:
                    logger.warning(f"Level classification failed for a batch of {len(futures[future])}: {e}")
        return levels


def fill_missing_levels(db: PhrasesDB, classifier: LevelClassifier) -> int:
    """Classify every phrase that has no level yet; returns how many got one."""
    missing = [p for p in db.phrases.values() if p.level is None]
    if not missing:
        return 0
    logger.info(f"Assigning CEFR levels to {len(missing)} phrase(s)")
    levels = classifier.classify(missing)
    db.set_levels(levels)
    logger.info(f"Assigned levels to {len(levels)}/{len(missing)} phrase(s)")
    return len(levels)
