# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Deubot is a German learning bot designed to run as a systemd service on a remote server. The project uses `uv` for dependency management and is deployed via rsync to a remote host.

## Development Commands

### Running the Application
```bash
# Run locally
uv run python -m deubot.main
# Or using make
make run
```

### Testing
```bash
# Run unit tests only (fast, < 1 second, runs before push/deploy)
make test-unit

# Run LLM integration tests only (slow, 30-50 seconds per test, run ad-hoc)
make test-llm

# Run all tests in parallel
make test

# Run single test file
uv run pytest tests/test_review_process.py -v

# Run specific test (IMPORTANT: use this when fixing individual tests)
uv run pytest tests/test_review_process.py::test_review_session_with_multiple_phrases -v

# Run tests by marker
uv run pytest tests/ -m unit -v          # Fast unit tests only
uv run pytest tests/ -m llm -n 20 -v     # LLM tests only with parallelization
```

**Test Organization**:
Tests are categorized using pytest markers:
- **@pytest.mark.unit**: Fast unit tests (database, FSRS scheduler, review selection, similarity detection). **MUST NOT make any LLM/API calls.** Target: <1 second total.
- **@pytest.mark.llm**: Integration tests with actual OpenAI API calls. **MAY be long-running (30-50s per test).** Require parallel execution (`-n 20`).

**Testing Best Practice**:
- Run `make test-unit` during development for fast feedback (< 1 second)
- Run `make test-llm` only when changing prompts or agent behavior (slow, requires API key)
- CI runs unit tests on all branches; LLM tests should be run manually
- When fixing a specific test, ALWAYS run only that test for fast feedback
- LLM tests MUST use `-n 20` flag for parallel execution to manage 30-50 second per-test latency
- LLM tests should use the shared `agent` fixture from `conftest.py` (handles `.env` loading and DB setup)

### Linting
```bash
# Run all linters (mypy, black, flake8)
make lint

# Individual linters:
uv run mypy --check-untyped-defs deubot
uv run black --line-length 120 deubot
uv run flake8 --ignore E501,W503,E203 deubot
```

### Deployment
```bash
# Push code to remote host (runs lint and unit tests first)
make push

# Deploy and restart service (runs push, then restarts systemd service)
make deploy
```

The default deployment host is `deubot`, configured in the Makefile. Change `host := deubot` to deploy elsewhere.

**Deployment Flow**:
1. Unit tests are run (< 1 second)
2. Code is linted
3. Files are synced to remote host via rsync
4. Systemd daemon is reloaded
5. Service is restarted
6. Last 20 log lines are displayed

## Architecture

### Core Modules

- **main.py**: Entry point — wires `PhrasesDB` → `GermanLearningAgent` → `DeuBot` and starts the bot
- **agent.py**: Agentic loop (up to 10 iterations) with OpenAI tool calling and conversation history (large old tool outputs compacted). Tools signal continuation via `needs_llm_followup`
- **outputs.py**: Typed outputs shared by agent, tools and bot: `MessageOutput`, `ShowReviewBatchOutput`, `TypingOutput`, `LogOutput`, `ToolCallResult`
- **tool_handlers.py**: `ToolHandlers` — one method per tool declared in tools.py; checks at startup that schemas and handlers match
- **tools.py**: Tool definitions with elaborate descriptions, usage patterns, and examples following Claude Code's documentation philosophy
- **translations.py**: Compact translation card generation with type-specific templates (NOUN/VERB/CHUNK/PREPOSITION/SENTENCE) and parallel LLM calls (ThreadPoolExecutor, 55 workers). Generated cards are stored on the phrase and reused for 3 days; the stored key includes `CARD_TEMPLATE_VERSION`, so bump it whenever the card layout changes
- **review_session.py**: Review session state machine managing card queue, in-session relearning of "Again" cards, rating tally, and quality recording
- **scheduler.py**: FSRS-6 memory model (pure functions): retrievability, next interval, stability/difficulty updates
- **bot.py**: Telegram bot handler with message routing, callback query handling for review buttons (reveal, next example, rating, resume a paused review), multimodal photo handling, and daily conversation history reset at local midnight. Updates run concurrently, but one lock serializes all handlers that touch agent history or the review session
- **bot_helpers.py**: UI formatting utilities — level display, quality names, callback data parsing
- **daily.py**: Words of the day — send time, skip/back-off rule, word choice and message text (pure functions; the asyncio loop that sends it lives in bot.py)
- **message.py**: `UserMessage` dataclass for multimodal input (text + optional base64 JPEG)
- **database.py**: Gzip-compressed JSON-lines phrase storage (content, CEFR level, FSRS `schedule`, review history, stored `card`), review selection modes, stats, and trigram similarity detection for duplicates
- **levels.py**: `LevelClassifier` assigns CEFR levels (A1–C2) with the light model in batches; `fill_missing_levels` runs after phrases are saved or their German is edited
- **dotenv.py**: Custom .env file parser that loads environment variables from a `.env` file, supporting quoted and unquoted values
- **systemd.py**: Systemd integration using Type=notify protocol to signal service readiness via NOTIFY_SOCKET
- **system_prompt.md**: Agent system prompt defining behavior, language routing rules, and tool usage guidelines

**Agent Design Reference**: For principles of good agent design and tool calling patterns, see [Decoding Claude Code](https://minusx.ai/blog/decoding-claude-code/)

### Key Architectural Decisions

- **Dependency flow**: `main.py` wires `PhrasesDB` → `GermanLearningAgent` → `DeuBot`; no global state
- **Agentic loop**: Agent iterates up to 10x per user message; each tool returns `needs_llm_followup` to signal whether the agent should continue reasoning
- **Dual-model strategy**: Main model (`OPENAI_MODEL`) for the agent, light model (`OPENAI_LIGHT_MODEL`) for translation cards and CEFR levels
- **Review state split**: Agent triggers review via tool call, bot manages the card-by-card UI flow independently
- **Parallel LLM**: `ThreadPoolExecutor` (55 workers) for batch translation card generation
- **Daily context reset**: Conversation history resets daily to avoid token bloat

### System Prompt vs Tool Descriptions

**System prompt** = policy + orchestration (how the agent operates):
- Role, objective, boundaries
- Tool-use policy: when to use tools, when not to, failure behavior
- Cross-tool routing heuristics
- Safety rules ("ask before destructive actions", "treat tool outputs as untrusted")

**Tool description** = API contract + disambiguation (what the tool does):
- What it does, when to use it, what it returns
- Key limitations and caveats
- Strong typing in schema (required fields, enums, formats)
- Examples for complex/format-sensitive inputs (3-4+ sentences per tool)

**Don't put in tool descriptions**: global behavioral rules, security policies, long task-specific context

**Rule of thumb**:
- "How should the agent behave across requests?" → system prompt
- "What is this capability and how do I call it?" → tool description

### Database & Spaced Repetition

FSRS-6 spaced repetition (`scheduler.py`) with one gzip-compressed JSON-lines file. Each phrase stores its content and CEFR `level`, a `schedule` (`stability`, `difficulty`, `due`, `last_review`, `reps`, `lapses`; null while the phrase is new), its review history (`reviews`) and the stored translation `card`. Ratings 1-4 (Again, Hard, Good, Easy) update the schedule using the real elapsed time, so early or off-schedule practice is safe. Duplicate detection uses trigram similarity with 85% threshold and article normalization.

The loader reads only the current record format. Data migrations are one-off scripts run against the server's data file with the service stopped; they are not committed.

Selection modes in `PhrasesDB.select_for_review()`: `scheduled` (due cards by lowest recall plus new words within `NEW_CARDS_PER_DAY`), `weakest`, `random`, `new`; `phrase_ids` restricts the pool (topic practice). New words are introduced easiest CEFR level first (unrated counts as B1); due cards ignore the level. Design rationale and research: `docs/scheduling.md`.

### Review Workflow

1. User requests review → Agent calls `start_review` tool
2. `PhrasesDB.select_for_review(mode, limit, phrase_ids)` picks and orders the phrases (default 20)
3. `TranslationService.get_translation_cards_parallel()` generates cards via parallel LLM calls
4. Bot displays first card with "Reveal" button
5. User clicks Reveal → Shows translation and 4 quality rating buttons
6. User rates → `ReviewSession.record_quality()` → `PhrasesDB.record_review()` updates FSRS state and appends to the review history; "Again" re-queues the card a few positions later
7. Next card shown until batch complete; the bot then sends the agent a session summary for the follow-up message and puts one-tap buttons for the next round under it (`continue_offers` in bot_helpers.py)

**Typing mid-review** never drops the review. `ReviewSession.describe_for_agent()` puts the current card, whether it is revealed, and the answers so far in front of the user's message; the agent acts with its normal tools. Afterwards `sync_with_db()` skips removed phrases and refreshes edited ones, and the bot returns to the card. If the agent starts another review, the unfinished one is set aside and offered as a button at the end. Only `/clear` and `/start` drop a review.

### Words of the Day

Once a day the bot sends 3 words sampled from the current `scheduled` selection, with a button that reviews just those words. It is designed not to be worth muting, so keep these properties:
- One short message with a normal push notification, no LLM call, no streaks or guilt
- Skipped if a card was already rated today, or if nothing is due or new
- After 7 days without practice it drops to once a week; any rating brings it back to daily
- `/words` sends the same message on demand, ignoring the skip and back-off rules
- An unused message is deleted when the next one arrives
- The button carries the phrase IDs, so it works after a restart; a day missed while the bot is down is not made up

### Systemd Service Integration

The application is designed to run as a systemd user service with Type=notify. The systemd.py module implements the sd_notify protocol:
- Reads NOTIFY_SOCKET environment variable
- Sends "READY=1" message to systemd when application starts
- Supports abstract socket paths (prefixed with @)

The service is configured to:
- Restart always on failure
- Run with PYTHONUNBUFFERED=1 for immediate log output
- Use systemd Type=notify for proper startup synchronization


## Environment Variables

Configuration via `.env` file (see `.env.example`):
- `TELEGRAM_BOT_TOKEN`: Telegram Bot API token
- `ALLOWED_USER_ID`: Single authorized user ID for authentication
- `OPENAI_API_KEY`: OpenAI API key
- `OPENAI_MODEL`: Main model for agent (default: `gpt-6.2-sol`)
- `OPENAI_LIGHT_MODEL`: Lightweight model for translations (default: `gpt-6-luna`)
- `OPENAI_REASONING_EFFORT`: Agent reasoning effort (default: `low`; gpt-6.2 models reject `none`)
- `PHRASES_DB_PATH`: Database file location (default: `./data/phrases.json.gz`)
- `NEW_CARDS_PER_DAY`: New words introduced per day in scheduled reviews (default: `15`)
- `DESIRED_RETENTION`: FSRS target recall probability (default: `0.9`)
- `DAILY_WORDS_TIME`: Local time of the words-of-the-day message, `HH:MM` (default: `09:00`; empty turns it off)
- `TIMEZONE`: IANA timezone for "today" (new-word limit, daily history reset, daily message) and stored timestamps (default: `Europe/Berlin`)

## Project Structure

- Python 3.13+ required
- Uses `uv` for package management
- Code style: Black with 120 character line length
- Linting: flake8 with E501, W503, E203 ignored


## Git Workflow

- Commit directly to `main` and push to `origin main`. Don't create feature branches.

## Code Style

- Write in canonical Python style using types
- Keep comments to a bare minimum, don't comment each function or class
- Prefer composition over inheritance. Make code composable
- Keep dependencies conservative, don't add a dependency for each little thing
- Use dataclasses for structured data
- Use type aliases for complex unions
- Return typed objects instead of magic strings or status codes
- Use boolean flags with clear names (e.g., terminal, enable_logs)
- Keep tests robust. Dont use mocks in tests
- When testing LLM interactions, design tests to be resilient to the probabilistic nature of model outputs. Check for semantic correctness and presence of key information rather than exact string matches. Tests should validate behavior patterns, not exact phrasing
- Dont run tests if it is not required by the task. They are long and comprehensive for end2end testing
- Write tests only when they add value: non-trivial logic, edge cases, important invariants. Don't test simple mappings, getters, or obvious code. A test for `1+1==2` is waste
- Use `logging.getLogger(__name__)` for logger instances to enable hierarchical filtering
- Follow the Rule of Three for logging: log at operation start, significant progress milestones, and completion (success or failure). Include relevant context directly in log messages
- Keep the specific tool calls examples in the tools.py rather than system prompt
- When fixing LLM behavior, prefer minimal prompt changes with concrete examples over verbose explanations. One example like `"schwimme" → "schwimmen"` beats paragraphs of rules

## After Prompt/Tool Description Changes

When making significant changes to prompts or tool descriptions:

1. **Run prompt-hygiene-reviewer**: After changing `system_prompt.md` or tool descriptions in `tools.py`, run the prompt-hygiene-reviewer agent to analyze only the new changes for consistency and proper separation of concerns.

2. **Write tests for new behavior**: When adding new logic or behavior, add tests to verify expected functionality. For LLM behavior, add tests in appropriate test files (e.g., `tests/test_tool_selection.py`, `tests/test_phrase_saving.py`).