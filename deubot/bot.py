import asyncio
import base64
import html
import logging
import os
from datetime import datetime, time
from zoneinfo import ZoneInfo
from typing import Any, Iterator
from telegram import Bot, Update, InlineKeyboardButton, InlineKeyboardMarkup, Message
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, filters, ContextTypes
from telegram.error import BadRequest, NetworkError, TelegramError
from deubot.agent import GermanLearningAgent
from deubot.daily import format_words, next_run, parse_practice_callback, pick_words, practice_callback, should_send
from deubot.database import PhrasesDB
from deubot.outputs import LogOutput, MessageOutput, ShowReviewBatchOutput, TypingOutput, UserOutput, escape_html
from deubot.bot_helpers import (
    CallbackData,
    continue_offers,
    count_spoilers,
    format_interval,
    format_level,
    get_quality_name,
    open_spoilers,
    parse_callback_data,
    parse_review_callback,
    split_message,
    strip_html,
)
from deubot.message import UserMessage
from deubot.review_session import ReviewSession, ReviewCard
from deubot.translations import ReviewDirection
from deubot.systemd import notify_systemd

logger = logging.getLogger(__name__)

SET_ASIDE_CALLBACK = "set_aside"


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
    def __init__(
        self,
        token: str,
        allowed_user_id: int,
        agent: GermanLearningAgent,
        db: PhrasesDB,
        tz: ZoneInfo | None = None,
        daily_words_time: time | None = None,
    ):
        self.token = token
        self.allowed_user_id = allowed_user_id
        self.agent = agent
        self.db = db
        self.tz = tz
        self.daily_words_time = daily_words_time
        self._daily_task: asyncio.Task[None] | None = None
        self._unused_daily_message: Message | None = None
        self.last_reset: datetime | None = None
        self.review_session = ReviewSession(db)
        self.debug_enabled: bool = False
        # Updates run concurrently so button taps get an instant answer; this lock keeps the actual
        # handling sequential, because agent history and the review session are shared state.
        self._lock = asyncio.Lock()

    def _should_reset_daily(self) -> bool:
        return self.last_reset is None or datetime.now(self.tz).date() != self.last_reset.date()

    def _clear_history(self) -> None:
        self.agent.clear_history()
        self.last_reset = datetime.now(self.tz)

    def _start_new_day(self) -> None:
        """Reset the agent history once a day. A review in progress survives: its state goes with each message."""
        if self._should_reset_daily():
            self._clear_history()

    async def start_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return

        async with self._lock:
            self._clear_history()
            self.review_session.interrupt()
        await update.message.reply_text(
            "Hallo! Ich bin dein Deutschlernassistent.\n"
            "<i>Hello! I'm your German learning assistant.</i>\n\n"
            "Schicke mir deutschen oder englischen Text und ich übersetze ihn für dich.\n"
            "<i>Send me German or English text and I'll translate it for you.</i>\n\n"
            "Befehle / <i>Commands:</i>\n"
            "/words - Wörter des Tages / <i>Words of the day</i>\n"
            "/clear - Verlauf löschen / <i>Clear history</i>\n"
            "/debug - Debug-Logging umschalten / <i>Toggle debug logging</i>\n"
            "/history - Agentverlauf anzeigen / <i>Show agent history</i>",
            parse_mode="HTML",
        )

    async def clear_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return

        async with self._lock:
            self._clear_history()
            self.review_session.interrupt()
        await update.message.reply_text("Verlauf gelöscht!\n<i>Conversation history cleared!</i>", parse_mode="HTML")

    async def words_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return

        async with self._lock:
            sent = await self._send_words(context.bot)
        if not sent:
            await update.message.reply_text(
                "Gerade nichts zu üben!\n<i>Nothing due and no new words left for today.</i>",
                parse_mode="HTML",
                reply_markup=self._continue_keyboard(),
            )

    async def debug_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return

        async with self._lock:
            self.debug_enabled = not self.debug_enabled
            self.agent.enable_logs = self.debug_enabled

        status = "aktiviert / enabled" if self.debug_enabled else "deaktiviert / disabled"
        await update.message.reply_text(f"Debug-Logging {status}", parse_mode="HTML")

    async def history_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return

        async with self._lock:
            messages = list(self.agent.messages)
        if not messages:
            await update.message.reply_text("History is empty.")
            return

        lines = []
        for msg in messages:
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

    async def _run_agent(self, message, user_message: UserMessage | str, reply_markup=None) -> None:
        """Drive the blocking agent generator in a worker thread, sending each output as it appears."""
        outputs: Iterator[UserOutput] = self.agent.process_message(user_message)
        while (output := await asyncio.to_thread(next, outputs, None)) is not None:
            await self._handle_output(message, output, reply_markup)

    async def _handle_output(self, message, output: UserOutput, reply_markup=None) -> None:
        if isinstance(output, TypingOutput):
            await message.chat.send_action(action="typing")
        elif isinstance(output, MessageOutput):
            if output.message:
                await reply_html(message, output.message, reply_markup=reply_markup)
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
        card.revealed = False
        keyboard = [[InlineKeyboardButton("Zeigen / Reveal", callback_data=f"reveal_{card.phrase_id}")]]
        reply_markup = InlineKeyboardMarkup(keyboard)

        if card.direction == ReviewDirection.GERMAN_TO_ENGLISH:
            front = card.german
            prompt = "Was bedeutet das? / What does this mean?"
        else:  # english_to_german
            front = card.english
            prompt = "Wie sagt man das auf Deutsch? / How do you say this in German?"
        session = self.review_session
        progress = f"{session.shown}/{session.total} · {self._level(card.phrase_id)}"
        text = f"<i>{progress}</i>\n\n<b>{escape_html(front)}</b>\n\n<i>{prompt}</i>"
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
        phrase = self.db.phrases.get(phrase_id)
        return format_level(phrase.schedule.stability if phrase and phrase.schedule else None)

    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not query or not query.data or not query.from_user:
            return

        if query.from_user.id != self.allowed_user_id:
            logger.warning(f"Unauthorized callback from user {query.from_user.id}")
            await query.answer("Not authorized")
            return

        if query.data == SET_ASIDE_CALLBACK:
            await query.answer()
            async with self._lock:
                await self._handle_set_aside(query)
            return

        practice_ids = parse_practice_callback(query.data)
        review = parse_review_callback(query.data)
        if practice_ids or review:
            arguments: dict[str, Any] = (
                {"mode": review[0], "limit": review[1]} if review else {"phrase_ids": practice_ids}
            )
            await query.answer()
            async with self._lock:
                await self._handle_start_button(query, arguments)
            return

        callback = parse_callback_data(query.data)
        card = self.review_session.current_card
        if not callback or not card or card.phrase_id != callback.phrase_id:
            await query.answer("Diese Karte ist nicht mehr aktiv / This card is no longer active")
            return
        if self._lock.locked():
            await query.answer("Einen Moment… / One moment…")
        else:
            await query.answer()

        async with self._lock:
            await self._dispatch_callback(query, callback)

    async def _run_daily_words(self, bot: Bot, send_at: time) -> None:
        run_at = datetime.now(self.tz)
        while True:
            run_at = next_run(send_at, max(run_at, datetime.now(self.tz)))
            logger.info(f"Next words of the day at {run_at}")
            await asyncio.sleep(max(0.0, run_at.timestamp() - datetime.now(self.tz).timestamp()))
            try:
                async with self._lock:
                    await self._send_daily_words(bot)
            except Exception:
                logger.exception("Sending words of the day failed")

    async def _send_daily_words(self, bot: Bot) -> None:
        last_practiced = self.db.last_practiced()
        if not should_send(last_practiced, self.db.now().date()):
            logger.info(f"Words of the day skipped, last practiced {last_practiced}")
            return
        if not await self._send_words(bot):
            logger.info("Words of the day skipped, nothing due or new")

    async def _send_words(self, bot: Bot) -> bool:
        words = pick_words(self.db)
        if not words:
            return False

        text = format_words(words)
        message = await bot.send_message(
            chat_id=self.allowed_user_id,
            text=text,
            parse_mode="HTML",
            reply_markup=self._practice_keyboard([w.id for w in words]),
        )
        logger.info(f"Sent {len(words)} words of the day")
        self._start_new_day()
        self.agent.add_history("assistant", strip_html(text))

        # Unused messages are replaced instead of piling up. Telegram refuses deletion after 48 hours.
        previous, self._unused_daily_message = self._unused_daily_message, message
        if previous:
            try:
                await previous.delete()
            except TelegramError as e:
                logger.info(f"Could not delete the previous words of the day: {e}")
        return True

    def _practice_keyboard(self, phrase_ids: list[str]) -> InlineKeyboardMarkup:
        button = InlineKeyboardButton("Üben / Practice", callback_data=practice_callback(phrase_ids))
        return InlineKeyboardMarkup([[button]])

    def _continue_keyboard(self) -> InlineKeyboardMarkup | None:
        offers = continue_offers(self.db.select_for_review("scheduled"))
        rows = [[InlineKeyboardButton(o.label, callback_data=o.callback_data) for o in offers]] if offers else []
        if set_aside := self.review_session.set_aside:
            label = f"Zurück / Back to the {len(set_aside.reviews)} left"
            rows.insert(0, [InlineKeyboardButton(label, callback_data=SET_ASIDE_CALLBACK)])
        return InlineKeyboardMarkup(rows) if rows else None

    async def _claim_button(self, query) -> bool:
        """Remove the tapped button. False for a duplicate tap, when it is already gone."""
        try:
            await query.edit_message_reply_markup(None)
        except BadRequest as e:
            if "message is not modified" in str(e).lower():
                return False
            raise
        return True

    async def _handle_set_aside(self, query) -> None:
        if not await self._claim_button(query):
            return
        batch = self.review_session.take_set_aside()
        if batch:
            await self._handle_review_batch(query.message, batch)
        else:
            await reply_html(
                query.message,
                "Nichts mehr übrig! / <i>That review is no longer available.</i>",
                reply_markup=self._continue_keyboard(),
            )

    async def _handle_start_button(self, query, arguments: dict[str, Any]) -> None:
        """Start a review from a button; arguments are those of the start_review tool."""
        if not await self._claim_button(query):
            return
        if "phrase_ids" in arguments:
            self._unused_daily_message = None
        self._start_new_day()

        if not self.db.select_for_review(**{"mode": "scheduled", **arguments}).phrases:
            await reply_html(
                query.message,
                "Schon geübt! / <i>Nothing left to practice here today.</i>",
                reply_markup=self._continue_keyboard(),
            )
            return
        await query.message.chat.send_action(action="typing")
        result = await asyncio.to_thread(self.agent.tool_handlers.start_review, arguments)
        if not result.user_outputs:
            retry = InlineKeyboardButton("Nochmal / Try again", callback_data=query.data)
            await reply_html(
                query.message,
                "Das hat nicht geklappt. / <i>Couldn't prepare the cards.</i>",
                reply_markup=InlineKeyboardMarkup([[retry]]),
            )
            return
        for output in result.user_outputs:
            await self._handle_output(query.message, output)

    async def _dispatch_callback(self, query, callback: CallbackData) -> None:
        if callback.action == "reveal":
            await self._handle_reveal(query, callback.phrase_id)
        elif callback.action == "quality" and callback.quality is not None:
            await self._handle_quality(query, callback.phrase_id, callback.quality)
        elif callback.action == "open" and callback.count is not None:
            await self._handle_open_example(query, callback.phrase_id, callback.count)
        elif callback.action == "resume":
            await self._handle_resume(query, callback.phrase_id)

    async def _handle_resume(self, query, phrase_id: str) -> None:
        card = self.review_session.current_card
        if not card or card.phrase_id != phrase_id:
            return
        await edit_html(query, "▶ Weiter / Resumed")
        await self._show_review_card(query.message, card)

    async def _return_to_review(self, message, batch_number: int, card: ReviewCard | None) -> None:
        """After a mid-review message, bring the user back to the card instead of leaving it scrolled away."""
        session = self.review_session
        session.sync_with_db()
        if card is None or session.batch_number != batch_number:
            return
        current = session.current_card
        if current is None:
            await self._finish_review(message)
        elif current is not card:
            await self._show_review_card(message, current)
        else:
            remaining = len(session.pending_cards) + 1
            button = InlineKeyboardButton("Weiter / Continue", callback_data=f"resume_{current.phrase_id}")
            await reply_html(
                message, f"⏸ Review paused · {remaining} left", reply_markup=InlineKeyboardMarkup([[button]])
            )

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
        card.revealed = True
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
                InlineKeyboardButton(get_quality_name(4), callback_data=f"quality_{phrase_id}_4"),
                InlineKeyboardButton(get_quality_name(2), callback_data=f"quality_{phrase_id}_2"),
            ],
            [
                InlineKeyboardButton(get_quality_name(3), callback_data=f"quality_{phrase_id}_3"),
                InlineKeyboardButton(get_quality_name(1), callback_data=f"quality_{phrase_id}_1"),
            ],
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)

        await edit_html(query, open_spoilers(card.explanation, card.opened_examples), reply_markup=reply_markup)

    async def _handle_quality(self, query, phrase_id: str, quality: int) -> None:
        card = self.review_session.current_card
        if not card or card.phrase_id != phrase_id:
            return

        quality_name = get_quality_name(quality)

        outcome = self.review_session.record_quality(phrase_id, quality)
        self.agent.add_history("user", f"Rated '{card.german}' as {quality_name}")

        next_info = f" · next {format_interval(outcome.next_due_days)}" if outcome else ""
        explanation = open_spoilers(card.explanation, card.opened_examples)
        text = f"{explanation}\n\n✓ {quality_name}{next_info}"
        await edit_html(query, text)

        next_card = self.review_session.advance()
        if next_card:
            await self._show_review_card(query.message, next_card)
        else:
            await self._finish_review(query.message)

    async def _finish_review(self, message) -> None:
        keyboard = self._continue_keyboard()
        await self._run_agent(message, self._finished_message(keyboard), reply_markup=keyboard)

    def _finished_message(self, keyboard: InlineKeyboardMarkup | None) -> str:
        stats = self.db.get_stats()
        labels = [button.text for row in keyboard.inline_keyboard for button in row] if keyboard else []
        buttons = f" Buttons shown under your reply: {', '.join(labels)}." if labels else ""
        return (
            f"I just finished reviewing all the cards ({self.review_session.mode} mode): "
            f"{self.review_session.summary.describe()}. "
            f"Still due: {stats.due_now}. New words waiting: {stats.new}, "
            f"introduced today: {stats.new_introduced_today}/{stats.new_cards_per_day}.{buttons}"
        )

    async def _handle_user_message(self, message, user_message: UserMessage) -> None:
        self._start_new_day()
        session = self.review_session
        batch_number, card = session.batch_number, session.current_card
        user_message.context = session.describe_for_agent()
        await self._run_agent(message, user_message)
        await self._return_to_review(message, batch_number, card)

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message or not update.message.text:
            return

        user_text = update.message.text
        logger.info(f"Message received ({len(user_text)} chars)")

        async with self._lock:
            await self._handle_user_message(update.message, UserMessage(text=user_text))

    async def handle_photo(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message or not update.message.photo:
            return

        photo = update.message.photo[-1]  # Highest resolution
        file = await context.bot.get_file(photo.file_id)
        image_bytes = await file.download_as_bytearray()
        image_base64 = base64.b64encode(image_bytes).decode("utf-8")

        caption = update.message.caption
        logger.info(f"Photo received ({len(image_bytes)} bytes, caption={caption is not None})")

        async with self._lock:
            await self._handle_user_message(update.message, UserMessage(text=caption, image_base64=image_base64))

    async def on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        error = context.error
        if isinstance(error, NetworkError) and not isinstance(error, BadRequest):
            logger.warning(f"Telegram network error: {error}")
            return
        logger.error("Unhandled error while processing update", exc_info=error)
        if isinstance(update, Update) and update.effective_message:
            await update.effective_message.reply_text(f"Fehler / Error: {error}")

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
        if self.daily_words_time:
            self._daily_task = asyncio.create_task(self._run_daily_words(application.bot, self.daily_words_time))

    async def post_shutdown(self, application: Application) -> None:
        if self._daily_task:
            self._daily_task.cancel()

    def run(self) -> None:
        application = (
            Application.builder()
            .token(self.token)
            .post_init(self.post_init)
            .post_shutdown(self.post_shutdown)
            .concurrent_updates(True)
            .build()
        )
        auth_filter = AuthFilter(self.allowed_user_id)

        application.add_handler(CommandHandler("start", self.start_command, filters=auth_filter))
        application.add_handler(CommandHandler("words", self.words_command, filters=auth_filter))
        application.add_handler(CommandHandler("clear", self.clear_command, filters=auth_filter))
        application.add_handler(CommandHandler("debug", self.debug_command, filters=auth_filter))
        application.add_handler(CommandHandler("history", self.history_command, filters=auth_filter))
        application.add_handler(CallbackQueryHandler(self.handle_callback))
        application.add_handler(MessageHandler(auth_filter & filters.TEXT & ~filters.COMMAND, self.handle_message))
        application.add_handler(MessageHandler(auth_filter & filters.PHOTO, self.handle_photo))
        application.add_error_handler(self.on_error)

        application.run_polling(allowed_updates=Update.ALL_TYPES)
