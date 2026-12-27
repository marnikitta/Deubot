import json
import logging
from pathlib import Path
from typing import Any, Generator, Literal

from openai import OpenAI

from deubot.database import PhrasesDB
from deubot.levels import LevelClassifier
from deubot.message import UserMessage
from deubot.outputs import LogOutput, MessageOutput, ToolCallResult, TypingOutput, UserOutput
from deubot.tool_handlers import ToolHandlers
from deubot.tools import get_tools
from deubot.translations import TranslationService

logger = logging.getLogger(__name__)


ReasoningEffort = Literal["none", "low", "medium", "high", "xhigh", "max"]

HISTORY_OUTPUT_MAX_CHARS = 2000


def compact_history(messages: list[Any], max_chars: int = HISTORY_OUTPUT_MAX_CHARS) -> list[Any]:
    """Shrink large tool outputs from earlier turns (vocabulary dumps) so they aren't resent on every call."""
    compacted: list[Any] = []
    for item in messages:
        if isinstance(item, dict) and item.get("type") == "function_call_output" and len(item["output"]) > max_chars:
            summary = item["output"].split("\n", 1)[0][:200]
            item = {**item, "output": f"{summary} [full output of {len(item['output'])} chars omitted from history]"}
        compacted.append(item)
    return compacted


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
        self.tool_handlers = ToolHandlers(db, self.translation_service, LevelClassifier(self.client, light_model))

    def _run_tool_call(self, tool_name: str, raw_arguments: str, log_outputs: list[UserOutput]) -> ToolCallResult:
        try:
            tool_args = json.loads(raw_arguments)
            if self.enable_logs:
                args_str = ", ".join([f"{k}={str(v)[:20]}" for k, v in tool_args.items()])
                log_outputs.append(LogOutput(message=f"Tool call: {tool_name}({args_str})"))
            return self.tool_handlers.execute(tool_name, tool_args)
        except Exception as e:
            logger.exception(f"Tool {tool_name} failed")
            return ToolCallResult(result=f"Tool {tool_name} failed: {e}", needs_llm_followup=True, user_outputs=[])

    def add_history(self, role: Literal["user", "assistant"], text: str) -> None:
        self.messages.append({"role": role, "content": text})

    def clear_history(self) -> None:
        self.messages = []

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
        prefix = f"{message.context}\n\n" if message.context else ""
        if message.image_base64 is None:
            return prefix + (message.text or "")

        content: list[dict] = []
        content.append({"type": "input_text", "text": prefix + (message.text or "What's in this image?")})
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

        self.messages = compact_history(self.messages)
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
