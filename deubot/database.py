import gzip
import json
import logging
import random
import unicodedata
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal

logger = logging.getLogger(__name__)


@dataclass
class Phrase:
    id: str
    german: str
    english: str
    ease_factor: float = 2.5
    interval_days: int = 0
    repetition: int = 0
    next_review: str | None = None


class PhrasesDB:
    def __init__(self, db_path: str | None = None):
        self.db_path = Path(db_path) if db_path else None
        self.phrases: dict[str, Phrase] = {}
        self._load()

    def _load(self) -> None:
        if self.db_path and self.db_path.exists():
            with gzip.open(self.db_path, "rt", encoding="utf-8") as f:
                for line in f:
                    phrase_data = json.loads(line.strip())
                    # Convert _id to id for dataclass
                    if "_id" in phrase_data:
                        phrase_data["id"] = phrase_data.pop("_id")
                    phrase = Phrase(**phrase_data)
                    self.phrases[phrase.id] = phrase
            logger.info(f"Loaded {len(self.phrases)} phrases from database")

    def _save(self) -> None:
        if not self.db_path:
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(self.db_path, "wt", encoding="utf-8") as f:
            for phrase in self.phrases.values():
                phrase_dict = asdict(phrase)
                # Convert id to _id for JSON
                phrase_dict["_id"] = phrase_dict.pop("id")
                f.write(json.dumps(phrase_dict, ensure_ascii=False) + "\n")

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
        now = datetime.now().isoformat()
        phrase = Phrase(
            id=phrase_id,
            german=german,
            english=english,
            next_review=now,
        )
        self.phrases[phrase_id] = phrase
        self._save()
        return (phrase_id, True, None)

    def update_review(self, phrase_id: str, quality: int) -> None:
        if phrase_id not in self.phrases:
            return

        phrase = self.phrases[phrase_id]

        if quality >= 2:
            phrase.ease_factor = max(1.3, phrase.ease_factor + (0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02)))
            phrase.repetition += 1

            if phrase.repetition == 1:
                phrase.interval_days = 1
            elif phrase.repetition == 2:
                phrase.interval_days = 6
            else:
                phrase.interval_days = int(phrase.interval_days * phrase.ease_factor)
        else:
            phrase.repetition = 0
            phrase.interval_days = 1

        next_review_date = datetime.now()
        from datetime import timedelta

        next_review_date += timedelta(days=phrase.interval_days)
        phrase.next_review = next_review_date.isoformat()

        logger.info(f"Phrase {phrase_id} reviewed as quality {quality}, next review in {phrase.interval_days} days")
        self._save()

    def get_all_phrases(self) -> list[dict[str, Any]]:
        return [asdict(phrase) for phrase in self.phrases.values()]

    def get_due_phrases(self, limit: int | None = None) -> list[dict[str, Any]]:
        now = datetime.now().isoformat()
        due_phrases = [
            asdict(phrase) for phrase in self.phrases.values() if phrase.next_review and phrase.next_review <= now
        ]

        # If no phrases are due but database has phrases, return earliest phrases
        if not due_phrases and self.phrases:
            sorted_phrases = sorted(self.phrases.values(), key=lambda p: p.next_review if p.next_review else "")
            due_phrases = [asdict(phrase) for phrase in sorted_phrases]

        # Shuffle to mix old and new cards, avoid predictable topic groupings
        random.shuffle(due_phrases)

        if limit is not None:
            return due_phrases[:limit]
        return due_phrases

    def get_phrases_by_ids(self, phrase_ids: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
        """Fetch phrases by ID. Returns (found_phrases, not_found_ids)."""
        found, not_found = [], []
        for pid in phrase_ids:
            if pid in self.phrases:
                found.append(asdict(self.phrases[pid]))
            else:
                not_found.append(pid)
        return found, not_found

    def get_vocabulary(
        self,
        limit: int = 100,
        offset: int = 0,
        sort_by: Literal["alphabetical", "proficiency", "id"] = "id",
        ascending: bool = True,
    ) -> list[dict[str, Any]]:
        """Get vocabulary with custom sorting and limit.

        Args:
            limit: Maximum number of phrases to return (default: 100, max: 5000)
            sort_by: Sort order - "alphabetical", "proficiency", or "id" (default: "id")
            ascending: Sort in ascending order if True, descending if False (default: True)

        Returns:
            List of phrase dictionaries
        """
        phrases_list = list(self.phrases.values())

        # Define sort key based on sort_by parameter
        def alphabetical_key(p: Phrase) -> str:
            return p.german.lower()

        def proficiency_key(p: Phrase) -> tuple[float, float]:
            return (p.ease_factor * p.interval_days, p.ease_factor)

        def id_key(p: Phrase) -> int:
            return int(p.id)

        key_func: Callable[[Phrase], Any]
        if sort_by == "alphabetical":
            key_func = alphabetical_key
        elif sort_by == "proficiency":
            key_func = proficiency_key
        else:
            key_func = id_key

        sorted_phrases = sorted(phrases_list, key=key_func, reverse=not ascending)
        return [asdict(phrase) for phrase in sorted_phrases[offset : offset + limit]]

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
