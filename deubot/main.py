import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import cast, get_args
from deubot.dotenv import load_dotenv
from deubot.database import PhrasesDB
from deubot.scheduler import FSRS
from deubot.agent import GermanLearningAgent, ReasoningEffort
from deubot.bot import DeuBot
import telegram
import httpx


def configure_logger():
    logging.getLogger(telegram.__name__).setLevel(logging.INFO)
    logging.getLogger(httpx.__name__).setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    # Exclude {asctime} from logging message because it is duplicated by systemd
    logging.basicConfig(
        format="[{levelname}] {name}: {message}", datefmt="%Y-%m-%d %H:%M:%S", style="{", level=logging.INFO
    )


def main():
    configure_logger()
    logger = logging.getLogger(__name__)

    load_dotenv(Path(".env"))

    telegram_token = os.getenv("TELEGRAM_BOT_TOKEN")
    allowed_user_id_str = os.getenv("ALLOWED_USER_ID")
    openai_api_key = os.getenv("OPENAI_API_KEY")
    openai_model = os.getenv("OPENAI_MODEL", "gpt-6.2-sol")
    openai_light_model = os.getenv("OPENAI_LIGHT_MODEL", "gpt-6-luna")
    reasoning_effort = os.getenv("OPENAI_REASONING_EFFORT", "low")
    db_path = os.getenv("PHRASES_DB_PATH", "./data/phrases.json.gz")
    new_cards_per_day_str = os.getenv("NEW_CARDS_PER_DAY", "15")
    desired_retention_str = os.getenv("DESIRED_RETENTION", "0.9")
    timezone_name = os.getenv("TIMEZONE", "Europe/Berlin")
    daily_words_time_str = os.getenv("DAILY_WORDS_TIME", "09:00")

    if not telegram_token:
        logger.error("TELEGRAM_BOT_TOKEN not set in .env")
        sys.exit(1)

    if not allowed_user_id_str:
        logger.error("ALLOWED_USER_ID not set in .env")
        sys.exit(1)

    if not openai_api_key:
        logger.error("OPENAI_API_KEY not set in .env")
        sys.exit(1)

    if reasoning_effort not in get_args(ReasoningEffort):
        logger.error(f"OPENAI_REASONING_EFFORT must be one of {get_args(ReasoningEffort)}")
        sys.exit(1)

    try:
        allowed_user_id = int(allowed_user_id_str)
    except ValueError:
        logger.error("ALLOWED_USER_ID must be a valid integer")
        sys.exit(1)

    try:
        new_cards_per_day = int(new_cards_per_day_str)
        desired_retention = float(desired_retention_str)
    except ValueError:
        logger.error("NEW_CARDS_PER_DAY must be an integer and DESIRED_RETENTION a float")
        sys.exit(1)

    if not 0.7 <= desired_retention <= 0.97:
        logger.error("DESIRED_RETENTION must be between 0.7 and 0.97")
        sys.exit(1)

    try:
        tz = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        logger.error(f"TIMEZONE '{timezone_name}' is not a valid IANA timezone name")
        sys.exit(1)

    try:
        daily_words_time = datetime.strptime(daily_words_time_str, "%H:%M").time() if daily_words_time_str else None
    except ValueError:
        logger.error("DAILY_WORDS_TIME must be HH:MM, or empty to turn the daily message off")
        sys.exit(1)

    logger.info(
        f"Initializing DeuBot (new cards/day={new_cards_per_day}, retention={desired_retention}, tz={timezone_name})..."
    )
    db = PhrasesDB(db_path, new_cards_per_day=new_cards_per_day, fsrs=FSRS(desired_retention=desired_retention), tz=tz)

    agent = GermanLearningAgent(
        api_key=openai_api_key,
        model=openai_model,
        light_model=openai_light_model,
        db=db,
        reasoning_effort=cast(ReasoningEffort, reasoning_effort),
    )
    bot = DeuBot(
        token=telegram_token,
        allowed_user_id=allowed_user_id,
        agent=agent,
        db=db,
        tz=tz,
        daily_words_time=daily_words_time,
    )

    logger.info("DeuBot is running...")
    bot.run()


if __name__ == "__main__":
    main()
