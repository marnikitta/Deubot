import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Generator, Literal

from openai import OpenAI

from deubot.database import Phrase, PhrasesDB, ReviewMode, VocabStats
from deubot.message import UserMessage
from deubot.tools import get_tools
from deubot.translations import ReviewDirection, TranslationService

logger = logging.getLogger(__name__)


def escape_html(text: str) -> str:
    """Escape HTML special characters to prevent parsing errors."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


@dataclass
class MessageOutput:
    message: str


@dataclass
class ShowReviewOutput:
    phrase_id: str
    german: str
    english: str
    explanation: str
    repetition: int
    direction: ReviewDirection


@dataclass
class ShowReviewBatchOutput:
    reviews: list[ShowReviewOutput]
    mode: ReviewMode = "scheduled"
    due_total: int = 0
    new_total: int = 0


@dataclass
class LogOutput:
    message: str


@dataclass
class TypingOutput:
    pass


UserOutput = MessageOutput | ShowReviewOutput | ShowReviewBatchOutput | LogOutput | TypingOutput


@dataclass
class ToolCallResult:
    result: str
    needs_llm_followup: bool
    user_outputs: list[UserOutput]


ReasoningEffort = Literal["none", "low", "medium", "high", "xhigh", "max"]

DEFAULT_REVIEW_LIMIT = 20
MAX_REVIEW_LIMIT = 50


def format_vocabulary_line(phrase: Phrase, retrievability: float | None) -> str:
    if phrase.is_new or retrievability is None:
        status = "new"
    else:
        status = f"seen {phrase.reps}×, recall {retrievability:.0%}"
        if phrase.lapses:
            status += f", forgotten {phrase.lapses}×"
    return f"{phrase.id} | {phrase.german} | {phrase.english} | {status}"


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
    if stats.leeches:
        lines.append(f"Often forgotten: {', '.join(stats.leeches[:20])}")
    return "\n".join(lines)


def _load_system_prompt() -> str:
    prompt_path = Path(__file__).parent / "system_prompt.md"
    return prompt_path.read_text()


class GermanLearningAgent:
    def __init__(
        self,
        api_key: str,
        model: str,
        light_model: str,
        db: PhrasesDB,
        enable_logs: bool = False,
        reasoning_effort: ReasoningEffort = "low",
    ):
        self.client = OpenAI(api_key=api_key)
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.light_model = light_model
        self.db = db
        self.enable_logs = enable_logs
        self.system_prompt = _load_system_prompt()
        self.messages: list[dict[str, Any]] = []
        self.tools = get_tools()
        self.translation_service = TranslationService(self.client, light_model)

    def _execute_save_phrases(self, arguments: dict[str, Any]) -> ToolCallResult:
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

    def _execute_start_review(self, arguments: dict[str, Any]) -> ToolCallResult:
        direction = ReviewDirection(arguments.get("direction") or "english_to_german")
        mode: ReviewMode = arguments.get("mode") or "scheduled"
        phrase_ids = arguments.get("phrase_ids") or None
        limit = min(max(arguments.get("limit") or DEFAULT_REVIEW_LIMIT, 1), MAX_REVIEW_LIMIT)

        selection = self.db.select_for_review(mode=mode, limit=limit, phrase_ids=phrase_ids)
        if not selection.phrases:
            if phrase_ids:
                missing = [pid for pid in phrase_ids if pid not in self.db.phrases]
                result = f"No phrases to review in mode '{mode}' among the given IDs"
                if missing:
                    result += f" (not found: {', '.join(missing)})"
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
        phrases = [{"id": p.id, "german": p.german, "english": p.english} for p in selection.phrases]
        cards = self.translation_service.get_translation_cards_parallel(phrases, direction=direction)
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

    def _execute_get_vocabulary(self, arguments: dict[str, Any]) -> ToolCallResult:
        limit = arguments.get("limit", 1000)
        offset = arguments.get("offset", 0)
        sort_by = arguments.get("sort_by", "id")
        ascending = arguments.get("ascending", True)
        phrases = self.db.get_vocabulary(limit=limit, offset=offset, sort_by=sort_by, ascending=ascending)
        if phrases:
            lines = "\n".join(format_vocabulary_line(p, self.db.retrievability(p)) for p in phrases)
            result = f"Found {len(phrases)} phrase(s), format: ID | German | English | status\n{lines}"
            logger.info(
                f"Retrieved {len(phrases)} phrases from vocabulary (sort_by={sort_by}, ascending={ascending}, offset={offset})"
            )
        else:
            result = "No phrases in vocabulary"
            logger.info("No phrases in vocabulary")
        return ToolCallResult(result=result, needs_llm_followup=True, user_outputs=[])

    def _execute_get_review_stats(self) -> ToolCallResult:
        logger.info("Computing review stats")
        return ToolCallResult(result=format_stats(self.db.get_stats()), needs_llm_followup=True, user_outputs=[])

    def _execute_remove_phrases(self, arguments: dict[str, Any]) -> ToolCallResult:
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

    def _execute_get_translation_card(self, arguments: dict[str, Any]) -> ToolCallResult:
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

        phrases = [
            {"id": pid, "german": self.db.phrases[pid].german, "english": self.db.phrases[pid].english}
            for pid in phrase_ids
        ]

        cards = self.translation_service.get_translation_cards_parallel(
            phrases, direction=ReviewDirection.GERMAN_TO_ENGLISH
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

    def _execute_update_phrases(self, arguments: dict[str, Any]) -> ToolCallResult:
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

    def _execute_tool(self, tool_name: str, arguments: dict[str, Any]) -> ToolCallResult:
        match tool_name:
            case "save_phrases":
                return self._execute_save_phrases(arguments)
            case "start_review":
                return self._execute_start_review(arguments)
            case "get_vocabulary":
                return self._execute_get_vocabulary(arguments)
            case "remove_phrases":
                return self._execute_remove_phrases(arguments)
            case "get_translation_card":
                return self._execute_get_translation_card(arguments)
            case "update_phrases":
                return self._execute_update_phrases(arguments)
            case "get_review_stats":
                return self._execute_get_review_stats()
            case _:
                return ToolCallResult(result="Unknown tool", needs_llm_followup=False, user_outputs=[])

    def _run_tool_call(self, tool_name: str, raw_arguments: str, log_outputs: list[UserOutput]) -> ToolCallResult:
        try:
            tool_args = json.loads(raw_arguments)
            if self.enable_logs:
                args_str = ", ".join([f"{k}={str(v)[:20]}" for k, v in tool_args.items()])
                log_outputs.append(LogOutput(message=f"Tool call: {tool_name}({args_str})"))
            return self._execute_tool(tool_name, tool_args)
        except Exception as e:
            logger.exception(f"Tool {tool_name} failed")
            return ToolCallResult(result=f"Tool {tool_name} failed: {e}", needs_llm_followup=True, user_outputs=[])

    def add_history(self, role: Literal["user", "assistant"], text: str) -> None:
        self.messages.append({"role": role, "content": text})

    def clear_history(self) -> None:
        """Clear the conversation history and translation cache."""
        self.messages = []
        self.translation_service.clear_cache()

    def _call_llm(self, input_list: list[dict], iteration: int):
        """Call the LLM API and log statistics."""
        response = self.client.responses.create(  # type: ignore[call-overload]
            model=self.model,
            instructions=self.system_prompt,
            input=input_list,
            tools=self.tools,
            reasoning={"effort": self.reasoning_effort},
            text={"verbosity": "low"},
        )

        # Log API call stats
        has_reasoning = any(item.type == "reasoning" for item in response.output)
        tool_calls = [item.name for item in response.output if item.type == "function_call"]
        tool_calls_str = f", tool_calls=[{', '.join(tool_calls)}]" if tool_calls else ""
        reasoning_str = ", with reasoning" if has_reasoning else ""
        logger.info(
            f"GPT API call completed (iteration {iteration}){reasoning_str}{tool_calls_str}, "
            f"input_tokens={getattr(response.usage, 'input_tokens', 'N/A')}, "
            f"output_tokens={getattr(response.usage, 'output_tokens', 'N/A')}"
        )

        return response

    def _extract_text(self, response, item_type: str) -> str:
        """Extract text from response output items of given type (e.g., 'reasoning', 'message')."""
        texts = []
        for output_item in response.output:
            if output_item.type == item_type and hasattr(output_item, "content") and output_item.content:
                for content_item in output_item.content:
                    if content_item.type == "output_text":
                        texts.append(content_item.text)
        return "".join(texts)

    def _build_user_content(self, message: UserMessage) -> str | list[dict]:
        """Build OpenAI content array from UserMessage."""
        if message.image_base64 is None:
            return message.text or ""

        content: list[dict] = []
        content.append({"type": "input_text", "text": message.text or "What's in this image?"})
        content.append(
            {
                "type": "input_image",
                "image_url": f"data:image/jpeg;base64,{message.image_base64}",
            }
        )
        return content

    def process_message(self, message: UserMessage | str) -> Generator[UserOutput, None, None]:
        """Process a user message and yield structured outputs as they appear."""
        if isinstance(message, str):
            message = UserMessage(text=message)

        self.messages.append({"role": "user", "content": self._build_user_content(message)})

        yield TypingOutput()

        response = self._call_llm(self.messages, iteration=1)

        max_iterations = 10
        iterations = 0

        while response.status == "completed" and iterations < max_iterations:
            iterations += 1
            has_continuation_tools = False

            if self.enable_logs:
                reasoning_text = self._extract_text(response, "reasoning")
                if reasoning_text:
                    yield LogOutput(message=f"Reasoning: {reasoning_text}")

            # Every function_call must be paired with its output in history before anything is yielded:
            # a failed Telegram send mid-yield would otherwise leave an orphaned call and break all later turns.
            self.messages += response.output
            pending_outputs: list[UserOutput] = []

            for output_item in response.output:
                if output_item.type != "function_call":
                    continue

                tool_call_result = self._run_tool_call(output_item.name, output_item.arguments, pending_outputs)

                self.messages.append(
                    {
                        "type": "function_call_output",
                        "call_id": output_item.call_id,
                        "output": tool_call_result.result,
                    }
                )
                pending_outputs.extend(tool_call_result.user_outputs)

                if tool_call_result.needs_llm_followup:
                    has_continuation_tools = True

            yield from pending_outputs

            if has_continuation_tools:
                yield TypingOutput()
                response = self._call_llm(self.messages, iteration=iterations + 1)
            else:
                break

        response_text = self._extract_text(response, "message")
        if response_text:
            yield MessageOutput(message=response_text)
