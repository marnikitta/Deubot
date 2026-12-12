import base64
import html
import logging
import os
from datetime import datetime, timedelta
from typing import Iterable
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, Message
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, filters, ContextTypes
from telegram.error import BadRequest
from deubot.agent import (
    GermanLearningAgent,
    MessageOutput,
    ShowReviewBatchOutput,
    LogOutput,
    TypingOutput,
    UserOutput,
    escape_html,
)
from deubot.bot_helpers import (
    count_spoilers,
    format_interval,
    format_level,
    get_quality_name,
    open_spoilers,
    parse_callback_data,
    split_message,
    strip_html,
)
from deubot.message import UserMessage
from deubot.review_session import ReviewSession, ReviewCard
from deubot.translations import ReviewDirection
from deubot.systemd import notify_systemd

logger = logging.getLogger(__name__)


def _is_parse_error(e: BadRequest) -> bool:
    return "can't parse entities" in str(e).lower()


async def reply_html(message, text: str, reply_markup=None) -> None:
    """Send HTML in Telegram-sized chunks; fall back to plain text if Telegram rejects the markup."""
    chunks = split_message(text)
    for i, chunk in enumerate(chunks):
        markup = reply_markup if i == len(chunks) - 1 else None
        try:
            await message.reply_text(chunk, parse_mode="HTML", reply_markup=markup)
        except BadRequest as e:
            if not _is_parse_error(e):
                raise
            logger.warning(f"Telegram rejected HTML, resending as plain text: {e}")
            await message.reply_text(strip_html(chunk), reply_markup=markup)


async def edit_html(query, text: str, reply_markup=None) -> None:
    try:
        await query.edit_message_text(text, reply_markup=reply_markup, parse_mode="HTML")
    except BadRequest as e:
        if "message is not modified" in str(e).lower():
            logger.debug(f"Message not modified (duplicate click): {e}")
        elif _is_parse_error(e):
            logger.warning(f"Telegram rejected HTML on edit, using plain text: {e}")
            await query.edit_message_text(strip_html(text), reply_markup=reply_markup)
        else:
            raise


class AuthFilter(filters.MessageFilter):
    def __init__(self, allowed_user_id: int):
        super().__init__()
        self.allowed_user_id = allowed_user_id

    def filter(self, message: Message) -> bool:
        if message.from_user is None:
            return False

        if message.from_user.id == self.allowed_user_id:
            return True
        else:
            logger.warning(f"Unauthorized access attempt from user {message.from_user.id}")
            return False


class DeuBot:
    def __init__(self, token: str, allowed_user_id: int, agent: GermanLearningAgent):
        self.token = token
        self.allowed_user_id = allowed_user_id
        self.agent = agent
        self.last_reset: datetime | None = None
        self.review_session = ReviewSession(agent.db)
        self.debug_enabled: bool = False

    def _should_reset_daily(self) -> bool:
        if self.last_reset is None:
            return True
        now = datetime.now()
        return now - self.last_reset > timedelta(days=1)

    def _clear_history(self) -> None:
        self.agent.clear_history()
        self.review_session.interrupt()
        self.last_reset = datetime.now()

    async def start_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return

        self._clear_history()
        await update.message.reply_text(
            "Hallo! Ich bin dein Deutschlernassistent.\n"
            "<i>Hello! I'm your German learning assistant.</i>\n\n"
            "Schicke mir deutschen oder englischen Text und ich übersetze ihn für dich.\n"
            "<i>Send me German or English text and I'll translate it for you.</i>\n\n"
            "Befehle / <i>Commands:</i>\n"
            "/clear - Verlauf löschen / <i>Clear history</i>\n"
            "/debug - Debug-Logging umschalten / <i>Toggle debug logging</i>\n"
            "/history - Agentverlauf anzeigen / <i>Show agent history</i>",
            parse_mode="HTML",
        )

    async def clear_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return

        self._clear_history()
        await update.message.reply_text("Verlauf gelöscht!\n<i>Conversation history cleared!</i>", parse_mode="HTML")

    async def debug_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return

        self.debug_enabled = not self.debug_enabled
        self.agent.enable_logs = self.debug_enabled

        status = "aktiviert / enabled" if self.debug_enabled else "deaktiviert / disabled"
        await update.message.reply_text(f"Debug-Logging {status}", parse_mode="HTML")

    async def history_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return

        if not self.agent.messages:
            await update.message.reply_text("History is empty.")
            return

        lines = []
        for msg in self.agent.messages:
            if isinstance(msg, dict):
                role = msg.get("role", msg.get("type", "?"))
                content = str(msg.get("content", msg.get("output", "")))[:500]
            else:
                role = getattr(msg, "type", type(msg).__name__)
                content = str(getattr(msg, "content", getattr(msg, "name", "")))[:500]
            lines.append(f"<b>{role}</b>: <pre>{html.escape(content)}</pre>")

        chunk = ""
        for line in lines:
            if chunk and len(chunk) + len(line) + 2 > 4000:
                await update.message.reply_text(chunk, parse_mode="HTML")
                chunk = ""
            chunk = chunk + "\n\n" + line if chunk else line
        if chunk:
            await update.message.reply_text(chunk, parse_mode="HTML")

    async def _handle_outputs(self, message, outputs: Iterable[UserOutput]) -> None:
        for output in outputs:
            if isinstance(output, TypingOutput):
                await message.chat.send_action(action="typing")
            elif isinstance(output, MessageOutput):
                if output.message:
                    await reply_html(message, output.message)
            elif isinstance(output, ShowReviewBatchOutput):
                await self._handle_review_batch(message, output)
            elif isinstance(output, LogOutput):
                if output.message:
                    for chunk in split_message(f"[{output.message}]"):
                        await message.reply_text(chunk)

    async def _handle_review_batch(self, message, batch: ShowReviewBatchOutput) -> None:
        """Start batch session and show first card."""
        first_card = self.review_session.start_batch(batch)
        if first_card:
            await self._show_review_card(message, first_card)

    async def _show_review_card(self, message, card: ReviewCard) -> None:
        keyboard = [[InlineKeyboardButton("Zeigen / Reveal", callback_data=f"reveal_{card.phrase_id}")]]
        reply_markup = InlineKeyboardMarkup(keyboard)

        if card.direction == ReviewDirection.GERMAN_TO_ENGLISH:
            front = card.german
            prompt = "Was bedeutet das? / What does this mean?"
        else:  # english_to_german
            front = card.english
            prompt = "Wie sagt man das auf Deutsch? / How do you say this in German?"
        session = self.review_session
        text = f"<i>{session.shown}/{session.total}</i>\n\n<b>{escape_html(front)}</b>\n\n<i>{prompt}</i>"
        if session.shown == 1:
            text = f"{self._session_header()}\n\n{text}"
        await reply_html(message, text, reply_markup=reply_markup)
        self.agent.add_history("assistant", f"Showing review card: {card.german} (id: {card.phrase_id})")

    def _session_header(self) -> str:
        session = self.review_session
        mode_names = {"scheduled": "Review", "weakest": "Weakest words", "random": "Random words", "new": "New words"}
        return (
            f"<b>{mode_names[session.mode]}</b> · {session.total} cards · "
            f"{session.due_total} due, {session.new_total} new in total"
        )

    def _level(self, phrase_id: str) -> str:
        phrase = self.agent.db.phrases.get(phrase_id)
        return format_level(phrase.stability if phrase else None)

    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not query or not query.data or not query.from_user:
            return

        if query.from_user.id != self.allowed_user_id:
            logger.warning(f"Unauthorized callback from user {query.from_user.id}")
            await query.answer("Not authorized")
            return

        await query.answer()

        callback = parse_callback_data(query.data)
        if not callback:
            return

        if callback.action == "reveal":
            await self._handle_reveal(query, callback.phrase_id)
        elif callback.action == "quality" and callback.quality is not None:
            await self._handle_quality(query, callback.phrase_id, callback.quality)
        elif callback.action == "open" and callback.count is not None:
            await self._handle_open_example(query, callback.phrase_id, callback.count)

    async def _handle_reveal(self, query, phrase_id: str) -> None:
        card = self.review_session.current_card
        if not card or card.phrase_id != phrase_id:
            return
        await self._show_revealed(query, card)

    async def _handle_open_example(self, query, phrase_id: str, count: int) -> None:
        card = self.review_session.current_card
        if not card or card.phrase_id != phrase_id or count <= card.opened_examples:
            return
        card.opened_examples = count
        await self._show_revealed(query, card)

    async def _show_revealed(self, query, card: ReviewCard) -> None:
        phrase_id = card.phrase_id
        hidden = count_spoilers(card.explanation) - card.opened_examples
        keyboard = []
        if hidden > 0:
            keyboard.append(
                [
                    InlineKeyboardButton(
                        f"Nächstes / Next example ({hidden})",
                        callback_data=f"open_{phrase_id}_{card.opened_examples + 1}",
                    )
                ]
            )
        keyboard += [
            [
                InlineKeyboardButton("Leicht / Easy (4)", callback_data=f"quality_{phrase_id}_4"),
                InlineKeyboardButton("Schwer / Hard (2)", callback_data=f"quality_{phrase_id}_2"),
            ],
            [
                InlineKeyboardButton("Gut / Good (3)", callback_data=f"quality_{phrase_id}_3"),
                InlineKeyboardButton("Nochmal / Again (1)", callback_data=f"quality_{phrase_id}_1"),
            ],
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)

        level = self._level(card.phrase_id)
        text = f"{open_spoilers(card.explanation, card.opened_examples)}\n\nLevel: {level}\n\n<i>Wie gut konntest du dich erinnern? / How well did you remember?</i>"
        await edit_html(query, text, reply_markup=reply_markup)

    async def _handle_quality(self, query, phrase_id: str, quality: int) -> None:
        card = self.review_session.current_card
        if not card or card.phrase_id != phrase_id:
            return

        quality_name = get_quality_name(quality)

        level_before = self._level(phrase_id)
        outcome = self.review_session.record_quality(phrase_id, quality)
        self.agent.add_history("user", f"Rated '{card.german}' as {quality_name}")

        next_info = f" · next {format_interval(outcome.next_due_days)}" if outcome else ""
        explanation = open_spoilers(card.explanation, card.opened_examples)
        text = f"{explanation}\n\nLevel: {level_before}\n\n✓ {quality_name}{next_info}"
        await edit_html(query, text)

        try:
            next_card = self.review_session.advance()
            if next_card:
                await self._show_review_card(query.message, next_card)
            else:
                outputs = self.agent.process_message(self._finished_message())
                await self._handle_outputs(query.message, outputs)
        except Exception as e:
            await query.message.reply_text(f"Error: {str(e)}")

    def _finished_message(self) -> str:
        stats = self.agent.db.get_stats()
        return (
            f"I just finished reviewing all the cards ({self.review_session.mode} mode): "
            f"{self.review_session.summary.describe()}. "
            f"Still due: {stats.due_now}. New words waiting: {stats.new}, "
            f"introduced today: {stats.new_introduced_today}/{stats.new_cards_per_day}."
        )

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message or not update.message.text:
            return

        user_text = update.message.text
        logger.info(f"Message received ({len(user_text)} chars)")

        if self._should_reset_daily():
            self._clear_history()

        try:
            user_message = UserMessage(text=user_text)
            outputs = self.agent.process_message(user_message)
            await self._handle_outputs(update.message, outputs)
        except Exception as e:
            logger.error(f"Failed to process message: {str(e)}")
            await update.message.reply_text(f"Fehler / Error: {str(e)}")
            raise

    async def handle_photo(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message or not update.message.photo:
            return

        if self._should_reset_daily():
            self._clear_history()

        photo = update.message.photo[-1]  # Highest resolution
        file = await context.bot.get_file(photo.file_id)
        image_bytes = await file.download_as_bytearray()
        image_base64 = base64.b64encode(image_bytes).decode("utf-8")

        caption = update.message.caption
        logger.info(f"Photo received ({len(image_bytes)} bytes, caption={caption is not None})")

        try:
            user_message = UserMessage(text=caption, image_base64=image_base64)
            outputs = self.agent.process_message(user_message)
            await self._handle_outputs(update.message, outputs)
        except Exception as e:
            logger.error(f"Failed to process photo: {str(e)}")
            await update.message.reply_text(f"Fehler / Error: {str(e)}")
            raise

    async def post_init(self, application: Application) -> None:
        logger.info("Bot initialized successfully")
        notify_socket = os.getenv("NOTIFY_SOCKET")
        if notify_socket:
            notify_systemd(notify_socket)

        await application.bot.send_message(
            chat_id=self.allowed_user_id,
            text="Der Bot wurde neu gestartet.\n<i>The bot has been restarted.</i>",
            parse_mode="HTML",
        )

    def run(self) -> None:
        application = Application.builder().token(self.token).post_init(self.post_init).build()
        auth_filter = AuthFilter(self.allowed_user_id)

        application.add_handler(CommandHandler("start", self.start_command, filters=auth_filter))
        application.add_handler(CommandHandler("clear", self.clear_command, filters=auth_filter))
        application.add_handler(CommandHandler("debug", self.debug_command, filters=auth_filter))
        application.add_handler(CommandHandler("history", self.history_command, filters=auth_filter))
        application.add_handler(CallbackQueryHandler(self.handle_callback))
        application.add_handler(MessageHandler(auth_filter & filters.TEXT & ~filters.COMMAND, self.handle_message))
        application.add_handler(MessageHandler(auth_filter & filters.PHOTO, self.handle_photo))

        application.run_polling(allowed_updates=Update.ALL_TYPES)
