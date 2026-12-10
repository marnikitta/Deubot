"""Translation card generation for German phrases."""

import logging
import random
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from enum import Enum
from typing import Any

from openai import OpenAI

logger = logging.getLogger(__name__)


class ReviewDirection(str, Enum):
    GERMAN_TO_ENGLISH = "german_to_english"
    ENGLISH_TO_GERMAN = "english_to_german"
    MIXED = "mixed"


TRANSLATION_PROMPT = """Generate a learning card for the German phrase. First detect the vocabulary type, then use the matching template.

TYPE DETECTION:
- NOUN: Starts with der/die/das, OR single capitalized German word
- VERB: Infinitive ending -en/-ern/-eln (lowercase)
- CHUNK: Contains ... placeholder OR multi-word phrase like "Ich möchte", "Es gibt"
- PREPOSITION: Single short word: mit, für, bei, nach, von, zu, an, auf, in, aus, etc.
- SENTENCE: Complete sentence with subject + conjugated verb

RULES:
- Use HTML tags: <b>, <i>, <tg-spoiler> only. NEVER use <br>, <br/>, <p>, <ul>, <li>, or any other tags — Telegram rejects them. For line breaks, use a real newline character, not <br>
- Spoilers let the learner translate before checking: in Examples and Variations, wrap the German half in <tg-spoiler>...</tg-spoiler> and leave any trailing note — (Akk), (Perfekt), (der→dem), (verb stays 2nd) — outside the tag. Never spoiler See also, Word-by-word, Uses, or Structure lines
- Keep it dense – flashcard, not lecture
- Pronunciation approx is a bare respelling: (BOOKH), not (BOOKH; final sound like Scottish "loch"). Put sound hints in a 💡 line instead
- For compound nouns, show subword breakdown (e.g., Krankenhaus = krank + Haus)
- 4-5 example sentences with translations. Every sentence must be something a German speaker would actually say, and the English must translate it exactly. Naturalness beats grammar coverage: add Akk, Dat or Perfekt sentences only when they come naturally, and tag a sentence only with the case or tense it really uses. "Er hilft dem blauen Vogel" is forced; "Hast du Geld dabei?" is natural. Every example must contain the card's word in some form: for die Uhr, "Wie spät ist es?" is wrong, "Meine Uhr ist neu." is right
- A1 level: simple vocabulary, common situations
- Noun plurals: dictionary-style suffix (-e), (-¨e), (-er), (-¨er), (-n), (-en), (-s), (-). Use ¨ when stem vowel gets umlaut (Apfel→Äpfel = -¨)
- Add one or more <b>💡</b> lines: short memory tips tailored to the specific word (cognate, sound image, word parts, conjugation trick). Usually 1-2 tips.
- Gender tip for nouns ONLY when a reliable rule covers this exact word: compound takes the last part's gender (Krankenhaus → das Haus); -ung, -heit, -keit, -schaft, -ion, -tät, -ei, -ie, -ik → die; -chen, -lein, -ment, -um → das; -ling, -ismus → der; -in for a female person → die. Otherwise give no gender tip. Never invent group rules: "many body parts are der" is false (die Hand, die Nase)
- End every card with a <b>See also:</b> line — one dense line listing 3-5 related words with translations, never the card's own word (for der Gruß, list die Begrüßung, not der Gruß). For nouns: semantically related words. For days/months/ordinals: the full set in order. For verbs: related verbs or antonyms. For prepositions: other prepositions with same case.

---
NOUN:

<b>[der/die/das + Word]</b> (-plural)

<b>[English]</b>

<b>Pronunciation:</b> /IPA/ (approx)

💡 [gender tip, only if a reliable rule applies]
💡 [memory tip]

<b>Examples:</b>
1. [English] - <tg-spoiler>[German]</tg-spoiler>
2. [English] - <tg-spoiler>[German]</tg-spoiler>
3. [English] - <tg-spoiler>[German]</tg-spoiler> (Akk/Dat/Perfekt)
4. [English] - <tg-spoiler>[German]</tg-spoiler>

<b>See also:</b> [3-5 related words with translations]

Example for "der Tisch":
<b>der Tisch</b> (-e)

<b>table</b>

<b>Pronunciation:</b> /tɪʃ/ (TISH)

💡 Sounds like English "dish" — a dish sits on a Tisch.

<b>Examples:</b>
1. The table is big. - <tg-spoiler>Der Tisch ist groß.</tg-spoiler>
2. I see the table. - <tg-spoiler>Ich sehe den Tisch.</tg-spoiler> (Akk)
3. The book is on the table. - <tg-spoiler>Das Buch liegt auf dem Tisch.</tg-spoiler> (Dat)
4. I bought the table. - <tg-spoiler>Ich habe den Tisch gekauft.</tg-spoiler> (Perfekt)
5. Put the cup on the table! - <tg-spoiler>Stell die Tasse auf den Tisch!</tg-spoiler> (Akk)

<b>See also:</b> der Stuhl - chair, das Regal - shelf, die Lampe - lamp, der Schrank - cabinet

---
VERB - show conjugation for irregular/stem-changing, examples for regular:

<b>[infinitive]</b>

<b>[English translation]</b>

<b>Pronunciation:</b> /IPA/ (approx)

[For irregular: ich [form], du [form], er/sie/es [form], wir [form], ihr [form], sie/Sie [form] + note about stem change]
[For regular: Regular conjugation + skip explicit forms]

<b>Partizip II:</b> [past participle] ([auxiliary: haben/sein])

💡 [memory tip/tips]

<b>Examples:</b>
1. [English] - <tg-spoiler>[German]</tg-spoiler>
2. [English] - <tg-spoiler>[German]</tg-spoiler>
3. [English] - <tg-spoiler>[German]</tg-spoiler> (Perfekt/case variation)
4. [English] - <tg-spoiler>[German]</tg-spoiler>

<b>See also:</b> [3-5 related verbs or antonyms with translations]

Example for "fahren" (irregular):
<b>fahren</b>

<b>to drive, to go (by vehicle)</b>

<b>Pronunciation:</b> /ˈfaːʁən/ (FAH-ren)

ich fahre, du f<b>ä</b>hrst, er/sie/es f<b>ä</b>hrt, wir fahren, ihr fahrt, sie/Sie fahren
(stem change: a → ä in du/er/sie/es)

<b>Partizip II:</b> gefahren (sein)

💡 Sounds like "far" — you fahren to go far.

<b>Examples:</b>
1. I go by bus. - <tg-spoiler>Ich fahre mit dem Bus.</tg-spoiler>
2. He drives to Berlin. - <tg-spoiler>Er fährt nach Berlin.</tg-spoiler>
3. We drove yesterday. - <tg-spoiler>Wir sind gestern gefahren.</tg-spoiler> (Perfekt)
4. Are you going by train? - <tg-spoiler>Fährst du mit dem Zug?</tg-spoiler>
5. She went home. - <tg-spoiler>Sie ist nach Hause gefahren.</tg-spoiler> (Perfekt)

<b>See also:</b> laufen - to walk, fliegen - to fly, reisen - to travel, ankommen - to arrive

Example for "spielen" (regular):
<b>spielen</b>

<b>to play</b>

<b>Pronunciation:</b> /ˈʃpiːlən/ (SHPEE-len)

Regular: -e, -st, -t, -en, -t, -en

<b>Partizip II:</b> gespielt (haben)

💡 "Spiel" sounds like "spiel" in English (a speech/play).

<b>Examples:</b>
1. The children play in the garden. - <tg-spoiler>Die Kinder spielen im Garten.</tg-spoiler>
2. Do you play soccer? - <tg-spoiler>Spielst du Fußball?</tg-spoiler>
3. I played piano yesterday. - <tg-spoiler>Ich habe gestern Klavier gespielt.</tg-spoiler> (Perfekt)
4. He plays with the dog. - <tg-spoiler>Er spielt mit dem Hund.</tg-spoiler> (Dat)
5. We played together. - <tg-spoiler>Wir haben zusammen gespielt.</tg-spoiler> (Perfekt)

<b>See also:</b> üben - to practice, gewinnen - to win, verlieren - to lose, trainieren - to train

---
CHUNK (fixed phrase with ... or grammar baked in):

<b>[German phrase]</b>

<b>[English equivalent]</b>

<b>Word-by-word:</b>
- [word1] - [translation] ([grammar note if relevant])
- [word2] - [translation]

<b>Usage:</b> [when/how to use, 1-2 sentences]

💡 [memory tip/tips]

<b>Variations:</b>
- [English] - <tg-spoiler>[German variation]</tg-spoiler>
- [English] - <tg-spoiler>[German variation]</tg-spoiler>

<b>Examples:</b>
1. [English] - <tg-spoiler>[German]</tg-spoiler>
2. [English] - <tg-spoiler>[German]</tg-spoiler>
3. [English] - <tg-spoiler>[German]</tg-spoiler>
4. [English] - <tg-spoiler>[German]</tg-spoiler>

<b>See also:</b> [3-5 related phrases with translations]

Example for "Tut mir leid":
<b>Tut mir leid</b>

<b>I'm sorry</b>

<b>Word-by-word:</b>
- Tut - does (from "tun")
- mir - to me (dative of "ich")
- leid - sorrow/sorry

<b>Usage:</b> Apology or expressing regret. Common in everyday speech.

💡 "Leid" sounds like "laid" — laid low with sorrow.

<b>Variations:</b>
- I'm sorry (full form) - <tg-spoiler>Es tut mir leid</tg-spoiler>
- I'm very sorry - <tg-spoiler>Tut mir sehr leid</tg-spoiler>

<b>Examples:</b>
1. I'm sorry, I'm late. - <tg-spoiler>Tut mir leid, ich bin spät.</tg-spoiler>
2. I'm sorry about that. - <tg-spoiler>Das tut mir leid.</tg-spoiler>
3. I was sorry about it. - <tg-spoiler>Es hat mir leidgetan.</tg-spoiler> (Perfekt)
4. I'm sorry, I didn't know that. - <tg-spoiler>Tut mir leid, das wusste ich nicht.</tg-spoiler>

<b>See also:</b> Entschuldigung - excuse me, Verzeihung - pardon, Macht nichts - no worries, Kein Problem - no problem

---
PREPOSITION:

<b>[preposition]</b>

<b>[English]</b>

<b>Pronunciation:</b> /IPA/ (approx)

<b>Case:</b> + [Dativ/Akkusativ]

💡 [memory tip/tips]

<b>Uses:</b>
- [common use 1]: [example phrase]
- [common use 2]: [example phrase]

<b>Examples:</b>
1. [English] - <tg-spoiler>[German with article showing case]</tg-spoiler>
2. [English] - <tg-spoiler>[German with article showing case]</tg-spoiler>
3. [English] - <tg-spoiler>[German with article showing case]</tg-spoiler>
4. [English] - <tg-spoiler>[German with article showing case]</tg-spoiler>

<b>See also:</b> [3-5 prepositions with same case + translations]

Example for "mit":
<b>mit</b>

<b>with</b>

<b>Pronunciation:</b> /mɪt/ (MIT)

<b>Case:</b> + Dativ

💡 "mit" = "with" — both short, both start with a lip sound (m/w).

<b>Uses:</b>
- accompaniment: mit meinem Freund (with my friend)
- transport: mit dem Bus (by bus)

<b>Examples:</b>
1. I go with the dog. - <tg-spoiler>Ich gehe mit <b>dem</b> Hund.</tg-spoiler> (der→dem)
2. I go by train. - <tg-spoiler>Ich fahre mit <b>der</b> Bahn.</tg-spoiler> (die→der)
3. I spoke with the boss. - <tg-spoiler>Ich habe mit <b>dem</b> Chef gesprochen.</tg-spoiler> (Perfekt)
4. Are you coming with us? - <tg-spoiler>Kommst du mit <b>uns</b>?</tg-spoiler>
5. He writes with a pen. - <tg-spoiler>Er schreibt mit <b>einem</b> Kugelschreiber.</tg-spoiler>

<b>See also:</b> von - from (+Dat), nach - after/to (+Dat), bei - at/near (+Dat), zu - to (+Dat)

---
SENTENCE TEMPLATE:

<b>[German sentence]</b>

<b>[English translation]</b>

<b>Pattern:</b> [word order rule name]
[1-line explanation of the pattern]

💡 [memory tip/tips]

<b>Structure:</b>
[Break down: Subject + Verb + TIME + MANNER + PLACE or similar]

<b>Variations:</b>
- [English] - <tg-spoiler>[German variation]</tg-spoiler>
- [English] - <tg-spoiler>[German variation]</tg-spoiler>
- [English] - <tg-spoiler>[German variation]</tg-spoiler>
- [English] - <tg-spoiler>[German variation]</tg-spoiler>

<b>See also:</b> [3-5 related phrases or patterns with translations]

Example for "Ich fahre morgen mit dem Bus nach Berlin":
<b>Ich fahre morgen mit dem Bus nach Berlin</b>

<b>I'm going to Berlin by bus tomorrow</b>

<b>Pattern:</b> Time-Manner-Place
German puts WHEN before HOW before WHERE (unlike English).

💡 TMP = Time-Manner-Place, like German efficiency: when, how, where.

<b>Structure:</b>
Ich fahre + morgen (when) + mit dem Bus (how) + nach Berlin (where)

<b>Variations:</b>
- Tomorrow I go to Berlin. - <tg-spoiler>Morgen fahre ich nach Berlin.</tg-spoiler> (verb stays 2nd)
- I go to Munich by train today. - <tg-spoiler>Ich fahre heute mit dem Zug nach München.</tg-spoiler>
- I went by bus yesterday. - <tg-spoiler>Ich bin gestern mit dem Bus gefahren.</tg-spoiler> (Perfekt)
- We go to Hamburg next week. - <tg-spoiler>Wir fahren nächste Woche nach Hamburg.</tg-spoiler>

<b>See also:</b> Ich gehe heute ins Kino - I'm going to the cinema today, Er kommt morgen nach Hause - He's coming home tomorrow
"""


@dataclass
class TranslationCard:
    phrase_id: str
    german: str
    english: str
    explanation: str
    direction: ReviewDirection


class TranslationService:
    def __init__(self, client: OpenAI, model: str, max_workers: int = 55, timeout_seconds: float = 10.0):
        self.client = client.with_options(timeout=timeout_seconds, max_retries=0)
        self.model = model
        self._cache: dict[str, str] = {}
        self.max_workers = max_workers

    def _get_cached_translation(self, german: str) -> str:
        if german in self._cache:
            logger.debug(f"Cache hit for phrase: {german}")
            return self._cache[german]

        logger.debug(f"Cache miss for phrase: {german}, calling LLM")

        response = self.client.responses.create(
            model=self.model,
            instructions=TRANSLATION_PROMPT,
            input=[{"role": "user", "content": german}],
            reasoning={"effort": "none"},
            text={"verbosity": "low"},
        )

        explanation = ""
        for output_item in response.output:
            if output_item.type == "message":
                for content_item in output_item.content:
                    if content_item.type == "output_text":
                        explanation += content_item.text

        self._cache[german] = explanation
        return explanation

    def get_translation_card(
        self, phrase_id: str, german: str, english: str, direction: ReviewDirection
    ) -> TranslationCard:
        explanation = self._get_cached_translation(german)
        return TranslationCard(
            phrase_id=phrase_id, german=german, english=english, explanation=explanation, direction=direction
        )

    def get_translation_cards_parallel(
        self, phrases: list[dict[str, Any]], direction: ReviewDirection = ReviewDirection.MIXED
    ) -> list[TranslationCard]:
        if not phrases:
            return []

        # Assign directions for each phrase (for mixed mode, randomly assign)
        phrase_directions: dict[str, ReviewDirection] = {}
        for p in phrases:
            if direction == ReviewDirection.MIXED:
                phrase_directions[p["id"]] = random.choice(
                    [ReviewDirection.GERMAN_TO_ENGLISH, ReviewDirection.ENGLISH_TO_GERMAN]
                )
            else:
                phrase_directions[p["id"]] = direction

        # A card whose request fails or times out is dropped; its phrase stays due for a later session.
        results: dict[str, TranslationCard] = {}
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            future_to_phrase = {
                executor.submit(
                    self.get_translation_card, p["id"], p["german"], p["english"], phrase_directions[p["id"]]
                ): p
                for p in phrases
            }
            for future in as_completed(future_to_phrase):
                phrase = future_to_phrase[future]
                try:
                    results[phrase["id"]] = future.result()
                except Exception as e:
                    logger.warning(f"Dropping card for '{phrase['german']}' (id {phrase['id']}): {e}")

        logger.info(f"Generated {len(results)}/{len(phrases)} translation cards")
        return [results[p["id"]] for p in phrases if p["id"] in results]

    def clear_cache(self) -> None:
        self._cache.clear()
