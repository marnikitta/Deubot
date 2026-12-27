"""
Tool definitions for the German Learning Agent.

This module contains comprehensive tool descriptions with usage patterns, examples,
and guidance for when to use each tool. Following Claude Code's philosophy:
"Help the poor model out, will ya?"
"""

from typing import Any


def get_tools() -> list[dict[str, Any]]:
    """
    Returns the list of tools available to the German Learning Agent.

    Each tool has elaborate documentation including:
    - Clear purpose and usage patterns
    - Concrete examples of when to use
    - Parameter guidance and defaults
    - Edge cases and special considerations
    """
    return [
        {
            "type": "function",
            "name": "save_phrases",
            "description": """Save German phrases with English translations to the learning database.

ALWAYS call this tool BEFORE responding to any translation, in either direction. Examples:
- "How to say hello?" → save_phrases([{"german": "Hallo", "english": "hello"}])
- "What does Tisch mean?" → save_phrases([{"german": "der Tisch", "english": "the table"}])
- "Guten Morgen" → save_phrases([{"german": "Guten Morgen", "english": "good morning"}])

REQUIRED FIELDS:
Each phrase must have both 'german' and 'english' fields:
- german: The German phrase (with article for nouns)
- english: Short English translation (2-5 words)

ENGLISH TRANSLATION GUIDELINES:
- Nouns: include article ("the dog", "a house")
- Verbs: use infinitive ("to run", "to eat")
- Phrases: natural equivalent ("good morning")

ARTICLE HANDLING:
- "Hund" → save as "der Hund" (add article)
- "der Tisch" → save as-is (already has article)
- "Guten Morgen" → save as-is (greeting, no article needed)
When unsure, add the article.

BATCH SAVING:
- Single: save_phrases([{"german": "der Hund", "english": "the dog"}])
- Multiple: save_phrases([{"german": "der Hund", "english": "the dog"}, {"german": "die Katze", "english": "the cat"}])

When NOT to Use:
- Grammar questions without concrete phrases ("What is the dative case?")
- User explicitly asks not to save

ONE FORM PER CONCEPT:
Save canonical form only:
- Nouns: "der Arzt" not both "der Arzt" and "die Ärztin"
- Verbs: infinitive only. "schwimme" → save "schwimmen" (not "schwimmen, ich schwimme")
- No related words: "koche" → "kochen" only, not also "die Küche"

VOCABULARY TYPE EXAMPLES:

Nouns (always with article):
- {"german": "der Tisch", "english": "the table"}
- {"german": "die Katze", "english": "the cat"}

Verbs (infinitive only):
- {"german": "fahren", "english": "to drive"}
- User says "ich fahre" → save as "fahren"

Chunks (fixed phrases, use ... for slots):
- {"german": "Ich möchte...", "english": "I would like..."}
- {"german": "Kann ich ... haben?", "english": "Can I have...?"}
- {"german": "Es gibt...", "english": "There is/are..."}

Prepositions (just the word):
- {"german": "mit", "english": "with"}
- {"german": "für", "english": "for"}

Sentence Templates (full example):
- {"german": "Ich fahre morgen mit dem Bus nach Berlin", "english": "I'm going to Berlin by bus tomorrow"}

TYPO HANDLING:
Auto-correct obvious typos ("Krankenhuas" → "das Krankenhaus"). Ask if ambiguous.
""",
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": {
                    "phrases": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "german": {"type": "string", "description": "German phrase with article for nouns"},
                                "english": {"type": "string", "description": "Short English translation (2-5 words)"},
                            },
                            "required": ["german", "english"],
                            "additionalProperties": False,
                        },
                        "description": "Array of phrase objects with german and english fields.",
                    }
                },
                "required": ["phrases"],
                "additionalProperties": False,
            },
        },
        {
            "type": "function",
            "name": "start_review",
            "description": """Start a spaced repetition review session. The backend schedules and orders the cards (FSRS); you only choose the mode and, for topics, the candidate IDs.

Call this tool when the user wants to practice their vocabulary:
- "/review", "review", "let's practice", "practice", "quiz me"
- Any request to test or review saved vocabulary, including a topic, level or subset

Modes:
- "scheduled" (default): cards due today, most forgotten first, mixed with a few new words within the daily new-word limit. New words come easiest CEFR level first
- "weakest": lowest recall first. Without phrase_ids or levels: only already-studied words. With them: unseen words in that set come first, then the weakest
- "random": a random sample of the vocabulary (or of phrase_ids)
- "new": only words never reviewed, easiest CEFR level first, ignoring the daily limit

Every rating counts toward the schedule in every mode; practicing a word early is safe.

Direction:
- "english_to_german" (default): show English, produce German
- "german_to_english": show German, recall English
- "mixed": random per card

Examples:
- "review" / "let's practice" → start_review(direction="english_to_german", mode="scheduled", phrase_ids=null, levels=null, limit=null)
- "practice translating to English" → start_review(direction="german_to_english", mode="scheduled", phrase_ids=null, levels=null, limit=null)
- "just random words" → start_review(direction="mixed", mode="random", phrase_ids=null, levels=null, limit=null)
- "my hardest words" / "words I keep forgetting" → start_review(direction="english_to_german", mode="weakest", phrase_ids=null, levels=null, limit=null)
- "let's learn new words" / "10 new words" → start_review(direction="english_to_german", mode="new", phrase_ids=null, levels=null, limit=10)
- "quick 5-card review" → start_review(direction="english_to_german", mode="scheduled", phrase_ids=null, levels=null, limit=5)

Level practice ("A1 words", "A1-A2 vocabulary", "my B1 gaps"): filter by CEFR level directly, no get_vocabulary needed.
- "practice A1-A2 vocabulary" → start_review(direction="english_to_german", mode="weakest", phrase_ids=null, levels=["A1", "A2"], limit=null)

Topic practice ("hospital and pain words", "public transport nouns", "numbers"):
1. get_vocabulary(limit=5000, sort_by="id", ascending=True, offset=0, levels=null) and pick EVERY ID whose German or English fits the topic. Use the English column: for "numbers", pick eins, zwei, elf, not Auf Wiederhören.
2. start_review(direction="english_to_german", mode="weakest", phrase_ids=[all matching IDs], levels=null, limit=null). Pass all matches, even 100+; the backend picks which ones to show, so repeated topic sessions rotate through the set.
Mid-review "practice similar words": same two steps with the current card's topic. The unfinished review is set aside, not lost.
For a topic at a level ("A1 food words"), pass both phrase_ids and levels=["A1"].
If no saved phrases match, tell the user instead of starting a review.

Returns "No phrases to review" when nothing fits; for "scheduled" it says how many new words are waiting so you can offer "new", "random" or "weakest".

CRITICAL: After this tool starts a session, STOP and WAIT. The bot shows the cards and records ratings without you.

When NOT to Use:
- User asks to see vocabulary list → get_vocabulary
- User asks about progress or how many words they know → get_review_stats
- User wants to save new phrases → save_phrases
""",
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": {
                    "direction": {
                        "type": "string",
                        "enum": ["german_to_english", "english_to_german", "mixed"],
                        "description": "Review direction. 'english_to_german' shows English and tests German production (default). 'german_to_english' shows German and tests English recall. 'mixed' randomly alternates between directions.",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["scheduled", "weakest", "random", "new"],
                        "description": "Card selection. 'scheduled' (default) = due cards plus a few new ones. 'weakest' = lowest recall first; also the mode for topic or level practice (phrase_ids/levels). 'random' = random sample. 'new' = unseen words only.",
                    },
                    "phrase_ids": {
                        "type": ["array", "null"],
                        "items": {"type": "string"},
                        "description": "Restrict the session to these phrase IDs (topic practice). Pass every matching ID. Null = whole vocabulary.",
                    },
                    "levels": {
                        "type": ["array", "null"],
                        "items": {"type": "string", "enum": ["A1", "A2", "B1", "B2", "C1", "C2"]},
                        "description": 'Restrict the session to these CEFR levels, e.g. ["A1", "A2"]. Combines with phrase_ids. Words without an assigned level are excluded. Null = all levels.',
                    },
                    "limit": {
                        "type": ["integer", "null"],
                        "description": "Number of cards. Null = 20. Maximum 50. Set only when the user asks for a specific amount.",
                    },
                },
                "required": ["direction", "mode", "phrase_ids", "levels", "limit"],
                "additionalProperties": False,
            },
        },
        {
            "type": "function",
            "name": "get_vocabulary",
            "description": """Retrieve the user's vocabulary for browsing, topic selection, or sentence creation.

When to Use:
- "Show my saved phrases" → limit=100, sort_by="id", ascending=True
- "What are my newest words?" → limit=20, sort_by="id", ascending=False
- "Which words do I know best?" → limit=30, sort_by="proficiency", ascending=False
- "Show my A1-A2 words" → limit=500, sort_by="id", ascending=True, offset=0, levels=["A1", "A2"]
- "Practice clothes shop words" → limit=5000, sort_by="id", ascending=True, offset=0, levels=null, then start_review(mode="weakest", phrase_ids=[every matching ID])

When NOT to Use:
- Plain review, "hardest words" or level practice with no topic → start_review directly (with levels for a level)
- Progress numbers (how many known, due, retention) → get_review_stats

Sorting Options:
- "proficiency": memory stability; ascending=False for best known first, new words last
- "alphabetical": A-Z by German text
- "id": addition order; ascending=False for newest first
- "due": next review date; ascending=True for soonest first, new words last

Limit Guidelines: 5000 for topic selection or full analysis, 100-200 for browsing, 30-50 for sentences.

Return Format, one line per phrase: "42 | der Arzt | the doctor | A1 | seen 3×, recall 85%" or "57 | die Nase | the nose | A1 | new". The CEFR level is "?" until it is assigned. Recall is the estimated chance the user remembers the word right now.
""",
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of phrases to return. Maximum: 5000. Use 5000 for topic selection or full analysis, 30-50 for sentence creation, 200 for general viewing.",
                    },
                    "sort_by": {
                        "type": "string",
                        "enum": ["alphabetical", "proficiency", "id", "due"],
                        "description": "Sort order. 'alphabetical': A-Z by German text. 'proficiency': by memory stability. 'id': by addition order. 'due': by next review date.",
                    },
                    "ascending": {
                        "type": "boolean",
                        "description": "Sort direction. For proficiency, False = best known first. For id, False = newest first. For due, True = soonest first.",
                    },
                    "offset": {
                        "type": "integer",
                        "description": "Number of phrases to skip before returning results. Default: 0. Use with limit for paging.",
                    },
                    "levels": {
                        "type": ["array", "null"],
                        "items": {"type": "string", "enum": ["A1", "A2", "B1", "B2", "C1", "C2"]},
                        "description": 'Only phrases at these CEFR levels, e.g. ["A1", "A2"]. Null = all phrases, including those without a level.',
                    },
                },
                "required": ["limit", "sort_by", "ascending", "offset", "levels"],
                "additionalProperties": False,
            },
        },
        {
            "type": "function",
            "name": "get_review_stats",
            "description": """Get learning progress numbers: words by memory strength (new, learning, young, mature), cards due now and this week, new words introduced today against the daily limit, reviews in the last 7/30 days, recall rate, often-forgotten words, and saved/studied/known counts per CEFR level.

When to Use:
- "How am I doing?", "How many words do I know?", "What's my progress?"
- "How much is due?", "Should I review today?"
- "Where are my gaps?", "How is my A1 vocabulary?" → the per-level counts
- "Estimate my level" → the per-level known counts show which levels are covered and where the gaps are

When NOT to Use:
- User wants to practice → start_review
- User wants the word list itself → get_vocabulary

Takes no arguments. Summarize the numbers in 2-4 short lines. Per-level "known" = memory of 7+ days; "mature" = 30+ days, the words the user reliably knows. Words without a level yet are listed as "?".
""",
            "strict": True,
            "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        },
        {
            "type": "function",
            "name": "remove_phrases",
            "description": """Remove phrases from the learning database by ID.

Call when user explicitly asks to remove/delete specific phrases.

When to Use:
- "Remove phrase 42" → remove_phrases(["42"])
- "Delete phrases 10, 15, 20" → remove_phrases(["10", "15", "20"])
- "Remove my hardest phrases" → get_vocabulary(limit=5000, sort_by="proficiency", ascending=True, offset=0, levels=null), pick words showing "seen N×" with low recall (skip "new" ones) → remove_phrases([ids])
- Mid-review "delete this word" → take the current card's id from the [Review in progress: ...] block → remove_phrases(["42"])
- "Delete the card I just reviewed" → mid-review: the last id under "Answers so far" in the block; otherwise the id from the most recent "Showing review card: die Katze (id: 7)" in history → remove_phrases(["7"])

When NOT to Use:
- User doesn't explicitly ask to remove
- User wants to reset review schedule (this permanently deletes)

Always pass IDs as array of strings: ["42", "123"]. Removal is permanent.
""",
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": {
                    "phrase_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Array of phrase IDs (as strings) to remove. Examples: ['42'], ['1', '5', '10'], or even 100+ IDs.",
                    }
                },
                "required": ["phrase_ids"],
                "additionalProperties": False,
            },
        },
        {
            "type": "function",
            "name": "update_phrases",
            "description": """Update German and/or English text for existing vocabulary entries.

Call when user asks to correct, fix, or modify saved phrases.

When to Use:
- "Change phrase 42 to 'der Hund'" → update_phrases([{"id": "42", "german": "der Hund", "english": null}])
- "Fix the English for phrase 15 to 'the dog'" → update_phrases([{"id": "15", "german": null, "english": "the dog"}])
- "Update phrase 10: German 'laufen', English 'to run'" → update_phrases([{"id": "10", "german": "laufen", "english": "to run"}])

Batch Updates:
- update_phrases([{"id": "1", "german": "der Hund", "english": null}, {"id": "2", "german": null, "english": "the cat"}])

When NOT to Use:
- User wants to add new phrases → use save_phrases instead
- User wants to remove phrases → use remove_phrases instead
- User doesn't know the phrase ID → use get_vocabulary first to find it

Preserves review history and schedule - only the text changes.
Pass null for fields you want to keep unchanged; at least one must be non-null.
""",
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": {
                    "updates": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "description": "ID of the phrase to update"},
                                "german": {
                                    "type": ["string", "null"],
                                    "description": "New German text, or null to keep unchanged",
                                },
                                "english": {
                                    "type": ["string", "null"],
                                    "description": "New English translation, or null to keep unchanged",
                                },
                            },
                            "required": ["id", "german", "english"],
                            "additionalProperties": False,
                        },
                        "description": "Array of update objects. Each must have id and at least one non-null text field.",
                    }
                },
                "required": ["updates"],
                "additionalProperties": False,
            },
        },
        {
            "type": "function",
            "name": "get_translation_card",
            "description": """Generate and display translation cards for saved phrases.

Shows detailed cards with grammar notes, examples, and usage context.

When to Use:
- After save_phrases succeeds (pass returned IDs) → get_translation_card(phrase_ids=[IDs], regenerate=false)
- When user asks for elaboration: "show card", "tell me more about [phrase]" → get_translation_card(phrase_ids=[ID], regenerate=false)
- "This card is wrong" / "make a new card for der Hund" → get_translation_card(phrase_ids=["42"], regenerate=true) (ID from earlier save_phrases, get_vocabulary or review history)

regenerate=true replaces the stored card with a fresh one.

When NOT to Use:
- To display cards during a review (the bot shows them)
- The saved German/English itself is wrong → update_phrases (the card refreshes automatically)

Behavior: Cards displayed directly. No further response needed.
""",
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": {
                    "phrase_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Array of phrase IDs to generate cards for",
                    },
                    "regenerate": {
                        "type": "boolean",
                        "description": "True only when the user says a card is wrong or asks for a new one.",
                    },
                },
                "required": ["phrase_ids", "regenerate"],
                "additionalProperties": False,
            },
        },
    ]
