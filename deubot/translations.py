"""Translation card generation for German phrases."""

import logging
import random
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from openai import OpenAI

from deubot.database import Phrase

logger = logging.getLogger(__name__)


CARD_TEMPLATE_VERSION = 2
CARD_MAX_AGE = timedelta(days=3)


class ReviewDirection(str, Enum):
    GERMAN_TO_ENGLISH = "german_to_english"
    ENGLISH_TO_GERMAN = "english_to_german"
    MIXED = "mixed"


TRANSLATION_PROMPT = """Generate a compact learning card for the German phrase. First detect the vocabulary type, then use the matching template.

TYPE DETECTION:
- NOUN: Starts with der/die/das, OR single capitalized German word
- VERB: Infinitive ending -en/-ern/-eln (lowercase)
- CHUNK: Contains ... placeholder OR multi-word phrase like "Ich möchte", "Es gibt"
- PREPOSITION: Single short word: mit, für, bei, nach, von, zu, an, auf, in, aus, etc.
- SENTENCE: Complete sentence with subject + conjugated verb

RULES:
- Use HTML tags: <b>, <i>, <tg-spoiler> only. NEVER use <br>, <br/>, <p>, <ul>, <li>, or any other tags — Telegram rejects them. For line breaks, use a real newline character, not <br>
- The card is read on a phone: no blank lines anywhere except exactly one blank line before <b>Examples:</b> (or <b>Variations:</b> for sentences). Follow the templates line by line
- First line: German and English together, separated by " — ". For nouns, verbs and prepositions, the second line is pronunciation as /IPA/ (approx), with no label
- Spoilers let the learner translate before checking: in Examples and Variations, wrap the German half in <tg-spoiler>...</tg-spoiler> and leave any trailing note outside the tag. Only the German half of Examples/Variations lines is spoilered
- Pronunciation approx is a bare respelling: (BOOKH), not (BOOKH; final sound like Scottish "loch"). Put sound hints in the 💡 line instead
- Exactly 3 example sentences. The learner translates each English sentence into German before revealing it, so make them three different everyday situations where a German speaker would actually meet this word — different contexts and meanings, not a grammar drill. Every sentence must be natural German, and the English must translate it exactly. Every example must contain the card's word in some form: for die Uhr, "Wie spät ist es?" is wrong, "Meine Uhr ist neu." is right. A note like (Perfekt) or (Dat) is optional and only when it really helps. For sentences, Variations reuse the pattern, not the exact words
- A1–A2 level: simple vocabulary, common situations
- Noun plurals: dictionary-style suffix (-e), (-¨e), (-er), (-¨er), (-n), (-en), (-s), (-). Use ¨ when stem vowel gets umlaut (Apfel→Äpfel = -¨)
- At most one 💡 line: the single most useful memory tip for this word (cognate, sound image, word parts like Krankenhaus = krank + Haus, conjugation trick, or a gender rule). Skip it if nothing good fits
- A gender tip is allowed ONLY when a reliable rule covers this exact word: compound takes the last part's gender (Krankenhaus → das Haus); -ung, -heit, -keit, -schaft, -ion, -tät, -ei, -ie, -ik → die; -chen, -lein, -ment, -um → das; -ling, -ismus → der; -in for a female person → die. Never invent group rules: "many body parts are der" is false (die Hand, die Nase)
- End every card with one dense <b>See also:</b> line: 3-4 related items with translations (2-3 for sentences; the full ordered set for days/months/ordinals), never the card's own word (for der Gruß, list die Begrüßung, not der Gruß). For nouns: semantically related words. For verbs: related verbs or antonyms. For prepositions: other prepositions with same case.

---
NOUN:

<b>[der/die/das + Word]</b> (-plural) — <b>[English]</b>
/IPA/ (approx)
💡 [one tip, optional]

<b>Examples:</b>
1. [English] - <tg-spoiler>[German]</tg-spoiler>
2. [English] - <tg-spoiler>[German]</tg-spoiler>
3. [English] - <tg-spoiler>[German]</tg-spoiler>
<b>See also:</b> [3-4 related words with translations]

Example for "der Tisch":
<b>der Tisch</b> (-e) — <b>table</b>
/tɪʃ/ (TISH)
💡 Sounds like English "dish" — a dish sits on a Tisch.

<b>Examples:</b>
1. Dinner is on the table. - <tg-spoiler>Das Essen steht auf dem Tisch.</tg-spoiler>
2. A table for two, please. - <tg-spoiler>Einen Tisch für zwei, bitte.</tg-spoiler>
3. We bought a new kitchen table. - <tg-spoiler>Wir haben einen neuen Küchentisch gekauft.</tg-spoiler>
<b>See also:</b> der Stuhl - chair, das Regal - shelf, der Schrank - cabinet

---
VERB:

<b>[infinitive]</b> — <b>[English]</b>
/IPA/ (approx)
[stem-changing forms, if any: du fährst, er fährt (a→ä) · ]Partizip II: [form] ([auxiliary])
💡 [one tip, optional]

<b>Examples:</b>
1. [English] - <tg-spoiler>[German]</tg-spoiler>
2. [English] - <tg-spoiler>[German]</tg-spoiler>
3. [English] - <tg-spoiler>[German]</tg-spoiler>
<b>See also:</b> [3-4 related verbs or antonyms with translations]

Example for "fahren" (irregular):
<b>fahren</b> — <b>to drive, to go (by vehicle)</b>
/ˈfaːʁən/ (FAH-ren)
du f<b>ä</b>hrst, er f<b>ä</b>hrt (a→ä) · Partizip II: gefahren (sein)
💡 Sounds like "far" — you fahren to go far.

<b>Examples:</b>
1. I take the bus to work. - <tg-spoiler>Ich fahre mit dem Bus zur Arbeit.</tg-spoiler>
2. Can you drive? - <tg-spoiler>Kannst du Auto fahren?</tg-spoiler>
3. We went to the sea on the weekend. - <tg-spoiler>Wir sind am Wochenende ans Meer gefahren.</tg-spoiler>
<b>See also:</b> laufen - to walk, fliegen - to fly, ankommen - to arrive

Example for "spielen" (regular):
<b>spielen</b> — <b>to play</b>
/ˈʃpiːlən/ (SHPEE-len)
Partizip II: gespielt (haben)

<b>Examples:</b>
1. The children are playing in the garden. - <tg-spoiler>Die Kinder spielen im Garten.</tg-spoiler>
2. Do you play an instrument? - <tg-spoiler>Spielst du ein Instrument?</tg-spoiler>
3. Who is playing tonight? - <tg-spoiler>Wer spielt heute Abend?</tg-spoiler>
<b>See also:</b> üben - to practice, gewinnen - to win, verlieren - to lose

---
CHUNK (fixed phrase with ... or grammar baked in):

<b>[German phrase]</b> — <b>[English equivalent]</b>
<b>Word-by-word:</b> [word1] - [translation], [word2] - [translation] (grammar note if relevant)
<b>Usage:</b> [when/how to use, 1 sentence]
💡 [one tip, optional]

<b>Examples:</b>
1. [English] - <tg-spoiler>[German]</tg-spoiler>
2. [English] - <tg-spoiler>[German]</tg-spoiler>
3. [English] - <tg-spoiler>[German]</tg-spoiler>
<b>See also:</b> [3-4 related phrases with translations]

Example for "Tut mir leid":
<b>Tut mir leid</b> — <b>I'm sorry</b>
<b>Word-by-word:</b> tut - does, mir - to me (Dat), leid - sorrow
<b>Usage:</b> Everyday apology or sympathy; "Es tut mir leid" is the full form.

<b>Examples:</b>
1. I'm sorry, I'm late. - <tg-spoiler>Tut mir leid, ich komme zu spät.</tg-spoiler>
2. I'm sorry, we're closed. - <tg-spoiler>Tut mir leid, wir haben geschlossen.</tg-spoiler>
3. I'm so sorry about your cat. - <tg-spoiler>Das mit deiner Katze tut mir so leid.</tg-spoiler>
<b>See also:</b> Entschuldigung - excuse me, Verzeihung - pardon, Macht nichts - no worries

---
PREPOSITION:

<b>[preposition]</b> — <b>[English]</b> (+ [Dativ/Akkusativ/Wechsel])
/IPA/ (approx)
<b>Uses:</b> [use 1]: [short phrase]; [use 2]: [short phrase]
💡 [one tip, optional]

<b>Examples:</b>
1. [English] - <tg-spoiler>[German]</tg-spoiler>
2. [English] - <tg-spoiler>[German]</tg-spoiler>
3. [English] - <tg-spoiler>[German]</tg-spoiler>
<b>See also:</b> [3-4 prepositions with the same case + translations]

Example for "mit":
<b>mit</b> — <b>with</b> (+ Dativ)
/mɪt/ (MIT)
<b>Uses:</b> together: mit meinem Freund; means: mit dem Bus
💡 mit = with — both short, both start with a lip sound.

<b>Examples:</b>
1. I'm going to the cinema with my sister. - <tg-spoiler>Ich gehe mit meiner Schwester ins Kino.</tg-spoiler>
2. Coffee with milk, please. - <tg-spoiler>Einen Kaffee mit Milch, bitte.</tg-spoiler>
3. Can I pay by card? - <tg-spoiler>Kann ich mit Karte zahlen?</tg-spoiler>
<b>See also:</b> von - from, bei - at/near, zu - to (all + Dat)

---
SENTENCE TEMPLATE:

<b>[German sentence]</b> — <b>[English translation]</b>
<b>Pattern:</b> [word order rule name] — [1-line explanation]
<b>Structure:</b> [Subject + Verb + TIME + MANNER + PLACE or similar]
💡 [one tip, optional]

<b>Variations:</b>
- [English] - <tg-spoiler>[German variation]</tg-spoiler>
- [English] - <tg-spoiler>[German variation]</tg-spoiler>
- [English] - <tg-spoiler>[German variation]</tg-spoiler>
<b>See also:</b> [2-3 related phrases or patterns with translations]

Example for "Ich fahre morgen mit dem Bus nach Berlin":
<b>Ich fahre morgen mit dem Bus nach Berlin</b> — <b>I'm going to Berlin by bus tomorrow</b>
<b>Pattern:</b> Time-Manner-Place — German puts WHEN before HOW before WHERE.
<b>Structure:</b> Ich fahre + morgen (when) + mit dem Bus (how) + nach Berlin (where)
💡 TMP: when, how, where.

<b>Variations:</b>
- Tomorrow I'm going to Berlin. - <tg-spoiler>Morgen fahre ich nach Berlin.</tg-spoiler> (verb stays 2nd)
- I'm taking the train to Munich today. - <tg-spoiler>Ich fahre heute mit dem Zug nach München.</tg-spoiler>
- We're flying to Hamburg next week. - <tg-spoiler>Wir fliegen nächste Woche nach Hamburg.</tg-spoiler>
<b>See also:</b> Ich gehe heute ins Kino - I'm going to the cinema today, Er kommt morgen nach Hause - He's coming home tomorrow
"""


@dataclass
class TranslationCard:
    phrase_id: str
    german: str
    english: str
    explanation: str
    direction: ReviewDirection
    generated: bool = False


def card_key(phrase: Phrase) -> str:
    """Identifies what a stored card was generated from; any change of template, German or English invalidates it."""
    return f"v{CARD_TEMPLATE_VERSION}|{phrase.german}|{phrase.english}"


def stored_card(phrase: Phrase, now: datetime) -> str | None:
    if phrase.card is None or phrase.card_key != card_key(phrase) or phrase.card_generated_at is None:
        return None
    if now - datetime.fromisoformat(phrase.card_generated_at) > CARD_MAX_AGE:
        return None
    return phrase.card


class TranslationService:
    def __init__(self, client: OpenAI, model: str, max_workers: int = 55, timeout_seconds: float = 10.0):
        self.client = client.with_options(timeout=timeout_seconds, max_retries=0)
        self.model = model
        self.max_workers = max_workers

    def generate_explanation(self, german: str) -> str:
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
        return explanation

    def get_translation_cards_parallel(
        self,
        phrases: list[Phrase],
        direction: ReviewDirection = ReviewDirection.MIXED,
        now: datetime | None = None,
        regenerate: bool = False,
    ) -> list[TranslationCard]:
        """Build cards, reusing fresh stored cards and generating the rest in parallel (marked generated=True)."""
        if not phrases:
            return []
        now = now or datetime.now()

        def pick_direction() -> ReviewDirection:
            if direction == ReviewDirection.MIXED:
                return random.choice([ReviewDirection.GERMAN_TO_ENGLISH, ReviewDirection.ENGLISH_TO_GERMAN])
            return direction

        results: dict[str, TranslationCard] = {}
        to_generate: list[Phrase] = []
        for p in phrases:
            cached = None if regenerate else stored_card(p, now)
            if cached is None:
                to_generate.append(p)
            else:
                results[p.id] = TranslationCard(p.id, p.german, p.english, cached, pick_direction())

        # A card whose request fails or times out is dropped; its phrase stays due for a later session.
        if to_generate:
            with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
                futures = {executor.submit(self.generate_explanation, p.german): p for p in to_generate}
                for future in as_completed(futures):
                    p = futures[future]
                    try:
                        results[p.id] = TranslationCard(
                            p.id, p.german, p.english, future.result(), pick_direction(), generated=True
                        )
                    except Exception as e:
                        logger.warning(f"Dropping card for '{p.german}' (id {p.id}): {e}")

        logger.info(
            f"Cards ready: {len(results)}/{len(phrases)} "
            f"({len(phrases) - len(to_generate)} stored, {len(to_generate)} requested from LLM)"
        )
        return [results[p.id] for p in phrases if p.id in results]
