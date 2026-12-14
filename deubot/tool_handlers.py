import logging
from typing import Any, Callable

from deubot.database import LevelProgress, Phrase, PhrasesDB, ReviewMode, StoredCard, VocabStats
from deubot.levels import LevelClassifier, fill_missing_levels
from deubot.outputs import (
    MessageOutput,
    ShowReviewBatchOutput,
    ShowReviewOutput,
    ToolCallResult,
    UserOutput,
    escape_html,
)
from deubot.tools import get_tools
from deubot.translations import ReviewDirection, TranslationCard, TranslationService, card_key

logger = logging.getLogger(__name__)

ToolHandler = Callable[[dict[str, Any]], ToolCallResult]

DEFAULT_REVIEW_LIMIT = 20
MAX_REVIEW_LIMIT = 50


def format_vocabulary_line(phrase: Phrase, retrievability: float | None) -> str:
    if phrase.schedule is None or retrievability is None:
        status = "new"
    else:
        status = f"seen {phrase.schedule.reps}×, recall {retrievability:.0%}"
        if phrase.schedule.lapses:
            status += f", forgotten {phrase.schedule.lapses}×"
    return f"{phrase.id} | {phrase.german} | {phrase.english} | {phrase.level or '?'} | {status}"


def format_level_progress(progress: LevelProgress) -> str:
    return f"{progress.level or '?'}: {progress.saved} saved, {progress.studied} studied, {progress.known} known"


def format_stats(stats: VocabStats) -> str:
    recall = "n/a" if stats.recall_rate_30_days is None else f"{stats.recall_rate_30_days:.0%}"
    lines = [
        f"Total phrases: {stats.total}",
        f"Never reviewed (new): {stats.new}",
        f"Learning (memory < 7 days): {stats.learning}",
        f"Young (7-30 days): {stats.young}",
        f"Mature (30+ days): {stats.mature}",
        f"Due now: {stats.due_now}; due in the next 7 days: {stats.due_next_7_days}",
        f"New words introduced today: {stats.new_introduced_today}/{stats.new_cards_per_day}",
        f"Reviews: {stats.reviews_last_7_days} in 7 days, {stats.reviews_last_30_days} in 30 days",
        f"Recall rate over 30 days: {recall}",
    ]
    if stats.by_level:
        lines.append("By CEFR level (known = memory of a week or more):")
        lines.extend(f"  {format_level_progress(p)}" for p in stats.by_level)
    if stats.leeches:
        lines.append(f"Often forgotten: {', '.join(stats.leeches[:20])}")
    return "\n".join(lines)


class ToolHandlers:
    """Executes the tools declared in tools.py; one public method per tool, named like the tool."""

    def __init__(self, db: PhrasesDB, translation_service: TranslationService, level_classifier: LevelClassifier):
        self.db = db
        self.translation_service = translation_service
        self.level_classifier = level_classifier
        self.handlers: dict[str, ToolHandler] = {
            "save_phrases": self.save_phrases,
            "start_review": self.start_review,
            "get_vocabulary": self.get_vocabulary,
            "get_review_stats": self.get_review_stats,
            "remove_phrases": self.remove_phrases,
            "update_phrases": self.update_phrases,
            "get_translation_card": self.get_translation_card,
        }
        declared = {tool["name"] for tool in get_tools()}
        if declared != set(self.handlers):
            raise ValueError(f"Tool schemas and handlers differ: {declared ^ set(self.handlers)}")

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> ToolCallResult:
        handler = self.handlers.get(tool_name)
        if handler is None:
            return ToolCallResult(result="Unknown tool", needs_llm_followup=False, user_outputs=[])
        return handler(arguments)

    def _build_cards(
        self, phrases: list[Phrase], direction: ReviewDirection, regenerate: bool = False
    ) -> list[TranslationCard]:
        now = self.db.now()
        cards = self.translation_service.get_translation_cards_parallel(
            phrases, direction=direction, now=now, regenerate=regenerate
        )
        generated = {
            c.phrase_id: StoredCard(
                text=c.explanation, key=card_key(self.db.phrases[c.phrase_id]), generated_at=now.isoformat()
            )
            for c in cards
            if c.generated and c.phrase_id in self.db.phrases
        }
        self.db.store_cards(generated)
        return cards

    def save_phrases(self, arguments: dict[str, Any]) -> ToolCallResult:
        phrases = arguments["phrases"]
        if not isinstance(phrases, list):
            phrases = [phrases]

        saved_ids = []
        new_phrases = []
        duplicate_phrases = []

        for phrase in phrases:
            german = phrase["german"]
            english = phrase["english"]
            phrase_id, is_new, existing_german = self.db.add_phrase(german=german, english=english)
            saved_ids.append(phrase_id)

            if is_new:
                new_phrases.append(german)
                logger.info(f"Saved new phrase '{german}' with ID {phrase_id}")
            else:
                duplicate_phrases.append((german, existing_german))
                logger.info(f"Phrase '{german}' already exists as '{existing_german}' with ID {phrase_id}")

        if new_phrases:
            fill_missing_levels(self.db, self.level_classifier)

        user_message_parts = []

        if new_phrases:
            if len(new_phrases) == 1:
                user_message_parts.append(f"✓ Saved: <b>{escape_html(new_phrases[0])}</b>")
            else:
                escaped_phrases = ", ".join(escape_html(p) for p in new_phrases)
                user_message_parts.append(f"✓ Saved {len(new_phrases)} phrases: <b>{escaped_phrases}</b>")

        if duplicate_phrases:
            for user_phrase, existing_phrase in duplicate_phrases:
                assert existing_phrase is not None
                if user_phrase.lower() == existing_phrase.lower():
                    user_message_parts.append(f"Already saved: <b>{escape_html(existing_phrase)}</b>")
                else:
                    user_message_parts.append(
                        f"Already saved: <b>{escape_html(existing_phrase)}</b> "
                        f"(you entered: {escape_html(user_phrase)})"
                    )

        user_message = "\n".join(user_message_parts)

        if len(phrases) == 1:
            result = f"Phrase saved successfully with ID: {saved_ids[0]}"
        else:
            result = f"{len(phrases)} phrases saved successfully with IDs: {', '.join(saved_ids)}"

        return ToolCallResult(
            result=result,
            needs_llm_followup=len(new_phrases) <= 3,
            user_outputs=[MessageOutput(message=user_message)],
        )

    def start_review(self, arguments: dict[str, Any]) -> ToolCallResult:
        direction = ReviewDirection(arguments.get("direction") or "english_to_german")
        mode: ReviewMode = arguments.get("mode") or "scheduled"
        phrase_ids = arguments.get("phrase_ids") or None
        levels = arguments.get("levels") or None
        limit = min(max(arguments.get("limit") or DEFAULT_REVIEW_LIMIT, 1), MAX_REVIEW_LIMIT)

        selection = self.db.select_for_review(mode=mode, limit=limit, phrase_ids=phrase_ids, levels=levels)
        if not selection.phrases:
            if phrase_ids or levels:
                result = f"No phrases to review in mode '{mode}' among the given IDs and levels"
                missing = [pid for pid in phrase_ids or [] if pid not in self.db.phrases]
                if missing:
                    result += f" (IDs not found: {', '.join(missing)})"
            elif mode == "scheduled":
                result = (
                    f"Nothing due right now and today's new-word limit is used up "
                    f"({selection.new_total} new words waiting). Offer mode 'new', 'random' or 'weakest'."
                )
            else:
                result = f"No phrases available for mode '{mode}'"
            logger.info(result)
            return ToolCallResult(result=result, needs_llm_followup=True, user_outputs=[])

        logger.info(
            f"Starting review session with {len(selection.phrases)} phrases, mode={mode}, direction={direction}"
        )
        cards = self._build_cards(selection.phrases, direction)
        if not cards:
            return ToolCallResult(
                result="Could not generate any review cards (translation service timed out or failed). Ask the user to try again.",
                needs_llm_followup=True,
                user_outputs=[],
            )
        reps_by_id = {p.id: p.reps for p in selection.phrases}
        review_outputs = [
            ShowReviewOutput(
                phrase_id=card.phrase_id,
                german=card.german,
                english=card.english,
                explanation=card.explanation,
                repetition=reps_by_id[card.phrase_id],
                direction=card.direction,
            )
            for card in cards
        ]

        return ToolCallResult(
            result=f"Review session started with {len(cards)} phrases (mode={mode}). Bot will handle reviews locally.",
            needs_llm_followup=False,
            user_outputs=[
                ShowReviewBatchOutput(
                    reviews=review_outputs, mode=mode, due_total=selection.due_total, new_total=selection.new_total
                )
            ],
        )

    def get_vocabulary(self, arguments: dict[str, Any]) -> ToolCallResult:
        limit = arguments.get("limit", 1000)
        offset = arguments.get("offset", 0)
        sort_by = arguments.get("sort_by", "id")
        ascending = arguments.get("ascending", True)
        levels = arguments.get("levels") or None
        phrases = self.db.get_vocabulary(
            limit=limit, offset=offset, sort_by=sort_by, ascending=ascending, levels=levels
        )
        if phrases:
            lines = "\n".join(format_vocabulary_line(p, self.db.retrievability(p)) for p in phrases)
            result = f"Found {len(phrases)} phrase(s), format: ID | German | English | CEFR level | status\n{lines}"
            logger.info(
                f"Retrieved {len(phrases)} phrases from vocabulary (sort_by={sort_by}, ascending={ascending}, offset={offset}, levels={levels})"
            )
        else:
            result = "No phrases in vocabulary" if levels is None else f"No phrases at levels {', '.join(levels)}"
            logger.info(result)
        return ToolCallResult(result=result, needs_llm_followup=True, user_outputs=[])

    def get_review_stats(self, arguments: dict[str, Any]) -> ToolCallResult:
        logger.info("Computing review stats")
        return ToolCallResult(result=format_stats(self.db.get_stats()), needs_llm_followup=True, user_outputs=[])

    def remove_phrases(self, arguments: dict[str, Any]) -> ToolCallResult:
        phrase_ids = arguments["phrase_ids"]
        if not isinstance(phrase_ids, list):
            phrase_ids = [phrase_ids]

        phrases_to_remove = []
        for phrase_id in phrase_ids:
            if phrase_id in self.db.phrases:
                phrases_to_remove.append((phrase_id, self.db.phrases[phrase_id].german))

        removed_ids, not_found_ids = self.db.remove_phrases(phrase_ids)

        user_message_parts = []

        if removed_ids:
            if len(removed_ids) == 1:
                removed_german = next(german for pid, german in phrases_to_remove if pid == removed_ids[0])
                user_message_parts.append(f"✗ Removed: <b>{escape_html(removed_german)}</b> (ID: {removed_ids[0]})")
            else:
                user_message_parts.append(f"✗ Removed {len(removed_ids)} phrases:")
                for phrase_id in removed_ids[:5]:
                    removed_german = next(german for pid, german in phrases_to_remove if pid == phrase_id)
                    user_message_parts.append(f"  - <b>{escape_html(removed_german)}</b> (ID: {phrase_id})")
                if len(removed_ids) > 5:
                    user_message_parts.append(f"  ... and {len(removed_ids) - 5} more")

        if not_found_ids:
            if len(not_found_ids) == 1:
                user_message_parts.append(f"⚠ Phrase ID {not_found_ids[0]} not found")
            else:
                user_message_parts.append(f"⚠ {len(not_found_ids)} phrase IDs not found: {', '.join(not_found_ids)}")

        user_message = "\n".join(user_message_parts)

        if len(removed_ids) == 1:
            result = f"Phrase {removed_ids[0]} removed successfully"
        elif removed_ids:
            result = f"{len(removed_ids)} phrases removed successfully: {', '.join(removed_ids)}"
        else:
            result = "No phrases were removed (all IDs not found)"

        if not_found_ids:
            result += f". {len(not_found_ids)} ID(s) not found: {', '.join(not_found_ids)}"

        return ToolCallResult(
            result=result,
            needs_llm_followup=True,
            user_outputs=[MessageOutput(message=user_message)],
        )

    def get_translation_card(self, arguments: dict[str, Any]) -> ToolCallResult:
        phrase_ids = arguments["phrase_ids"]
        if not isinstance(phrase_ids, list):
            phrase_ids = [phrase_ids]

        not_found = [pid for pid in phrase_ids if pid not in self.db.phrases]
        if not_found:
            return ToolCallResult(
                result=f"Phrase IDs not found: {', '.join(not_found)}",
                needs_llm_followup=True,
                user_outputs=[],
            )

        phrases = [self.db.phrases[pid] for pid in phrase_ids]
        cards = self._build_cards(
            phrases, ReviewDirection.GERMAN_TO_ENGLISH, regenerate=bool(arguments.get("regenerate"))
        )

        user_outputs: list[UserOutput] = [MessageOutput(message=card.explanation) for card in cards]
        missing = [pid for pid in phrase_ids if pid not in {card.phrase_id for card in cards}]
        if missing:
            return ToolCallResult(
                result=f"Cards displayed for {len(cards)} phrase(s); generation failed for IDs: {', '.join(missing)}",
                needs_llm_followup=True,
                user_outputs=user_outputs,
            )

        logger.info(f"Generated {len(cards)} translation card(s) for phrase IDs: {phrase_ids}")

        return ToolCallResult(
            result=f"Translation cards displayed for {len(cards)} phrase(s)",
            needs_llm_followup=False,
            user_outputs=user_outputs,
        )

    def update_phrases(self, arguments: dict[str, Any]) -> ToolCallResult:
        updates = arguments["updates"]
        if not isinstance(updates, list):
            updates = [updates]

        updated_phrases = []
        not_found_ids = []
        no_changes_ids = []

        for update in updates:
            phrase_id = update["id"]
            german = update.get("german")
            english = update.get("english")

            if german is None and english is None:
                no_changes_ids.append(phrase_id)
                continue

            if phrase_id in self.db.phrases:
                old_phrase = self.db.phrases[phrase_id]
                old_german, old_english = old_phrase.german, old_phrase.english
                self.db.update_phrase(phrase_id, german=german, english=english)
                updated_phrases.append(
                    (phrase_id, old_german, old_english, german or old_german, english or old_english)
                )
            else:
                not_found_ids.append(phrase_id)

        if updated_phrases:
            fill_missing_levels(self.db, self.level_classifier)

        user_message_parts = []

        if updated_phrases:
            if len(updated_phrases) == 1:
                pid, old_de, old_en, new_de, new_en = updated_phrases[0]
                user_message_parts.append(f"✓ Updated ID {pid}:")
                if old_de != new_de:
                    user_message_parts.append(f"  German: {escape_html(old_de)} → <b>{escape_html(new_de)}</b>")
                if old_en != new_en:
                    user_message_parts.append(f"  English: {escape_html(old_en)} → <b>{escape_html(new_en)}</b>")
            else:
                user_message_parts.append(f"✓ Updated {len(updated_phrases)} phrases")

        if not_found_ids:
            if len(not_found_ids) == 1:
                user_message_parts.append(f"⚠ Phrase ID {not_found_ids[0]} not found")
            else:
                user_message_parts.append(f"⚠ {len(not_found_ids)} phrase IDs not found: {', '.join(not_found_ids)}")

        if no_changes_ids:
            user_message_parts.append(f"⚠ No changes provided for ID(s): {', '.join(no_changes_ids)}")

        user_message = "\n".join(user_message_parts)

        if len(updated_phrases) == 1:
            result = f"Phrase {updated_phrases[0][0]} updated successfully"
        elif updated_phrases:
            result = f"{len(updated_phrases)} phrases updated successfully"
        else:
            result = "No phrases were updated"

        if not_found_ids:
            result += f". {len(not_found_ids)} ID(s) not found: {', '.join(not_found_ids)}"

        return ToolCallResult(
            result=result,
            needs_llm_followup=True,
            user_outputs=[MessageOutput(message=user_message)],
        )
