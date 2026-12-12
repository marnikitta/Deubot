from dataclasses import dataclass

from deubot.database import ReviewMode
from deubot.translations import ReviewDirection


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
