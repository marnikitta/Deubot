import logging
import os
import sys
from pathlib import Path
from typing import cast, get_args
from deubot.dotenv import load_dotenv
from deubot.database import PhrasesDB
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

    logger.info("Initializing DeuBot...")
    db = PhrasesDB(db_path)

    agent = GermanLearningAgent(
        api_key=openai_api_key,
        model=openai_model,
        light_model=openai_light_model,
        db=db,
        reasoning_effort=cast(ReasoningEffort, reasoning_effort),
    )
    bot = DeuBot(token=telegram_token, allowed_user_id=allowed_user_id, agent=agent)

    logger.info("DeuBot is running...")
    bot.run()


if __name__ == "__main__":
    main()
