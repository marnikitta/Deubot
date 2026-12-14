# Scheduling: why Deubot uses FSRS and separate review queues

Companion to [srs.md](srs.md), which covers card *content*. This document covers *when* a card is shown and *which* cards go into a session.

## The problem we had (Dec 2026)

Data from 14 months of use (chat export plus DB snapshot):

- 2,292 phrases, of which 1,849 had never been reviewed. Only 55 had been reviewed successfully three or more times.
- Of 577 distinct cards ever reviewed, 398 were shown exactly once.
- The median session was about 8 cards, though 50 were generated each time.
- Words arrived in bursts. In March 2026, 625 words came in from photo imports.

Root causes in the old SM-2 code:

1. **New words were due the moment they were saved.** Due cards totalled 1,407, and 964 of them had never been seen.
2. **One shuffled pool.** New and review cards were shuffled together and 50 were sampled. A card rated "Good" yesterday competed with about 1,400 others, so its chance of coming back in the next 8-card session was about 0.6%.
3. **No daily new-card limit.** One import buried everything already learned.
4. **SM-2 with 4 buttons on a formula meant for a 0–5 scale.** "Good" (3) lowered ease by 0.14 and "Hard" by 0.32, while "Easy" left it unchanged. That is the classic "ease hell".
5. **"Again" sent a card to tomorrow** and never brought it back in the same session.
6. **No review history**, so there were no stats and nothing to tune.
7. **Off-schedule practice was scored as an on-time review**, which inflated intervals for topic sessions.

## A short history of spacing algorithms

| Year | Method | Idea |
|---|---|---|
| 1885 | Ebbinghaus | Forgetting curve: memory decays exponentially, and each repetition slows the decay |
| 1967 | Pimsleur | Graduated intervals (5 s, 25 s, 2 min, 10 min, 1 h, 5 h, 1 d, …) |
| 1972 | Leitner | Physical boxes: a correct card moves up a box (reviewed less often), a wrong card goes back to box 1 |
| 1987 | SuperMemo SM-2 | Per-card ease factor; interval × ease. Basis of Anki, Mnemosyne and old Deubot |
| 2000s–2016 | SM-17/18 | Two-component memory model: *stability* (how slowly the card is forgotten) and *retrievability* (chance of recall right now) |
| 2016 | Duolingo HLR | Half-life regression: predict each word's recall half-life from features; practice what is most likely forgotten |
| 2022–24 | **FSRS** (Jarrett Ye) | Three variables per card (difficulty, stability, retrievability) and 21 parameters fitted on hundreds of millions of Anki reviews. Anki's default since 23.10. Reaches the same retention with 20–30% fewer reviews than SM-2 |

## Principles adopted

- **Schedule by predicted recall.** A card is due when its retrievability falls to the desired retention (0.9). The interval comes from the forgetting curve, not from a multiplier.
- **Time-aware updates.** FSRS uses the real time since the last review. Reviewing early, when recall is still high, adds little stability; recalling a card when it was close to being forgotten adds a lot. This makes topic, random and "weakest" practice safe: those sessions can record ordinary reviews without corrupting the schedule.
- **Separate queues and a new-card budget.** Reviews come first, plus up to `NEW_CARDS_PER_DAY` (default 15) new words. In steady state the daily review load is about 7× the new-card rate. A quarter of each session is kept free for new words, so a backlog never blocks new material completely.
- **Most forgotten first.** Due cards are ordered by lowest retrievability, which works like Anki's "relative overdueness" for clearing backlogs.
- **Easy words first.** Each phrase has a CEFR level (A1–C2) assigned by the light model when it is saved. New words are introduced A1 first, then by age, so C1 words from an import wait until the A1/A2 gaps are learned. Nothing is filtered out, and due cards ignore the level: dropping a card already being learned would waste that effort. Phrases without a level count as B1.
- **Relearning in the same session.** "Again" puts the card back about 3 positions later, at most twice. A same-day review uses FSRS's short-term stability formula.
- **Keep similar cards apart.** Cards next to each other must not be near-duplicates (Arzt / Ärztin). This reduces the cross-association interference described in srs.md.
- **Leeches.** Cards with 5 or more lapses are listed in `get_review_stats` so they can be reworded or removed.

## How other tools do it

- **Anki**: separate new/learning/review queues, daily limits, learning steps, filtered decks ("Custom Study") for cramming by tag, search or random selection, FSRS optimizer that uses the review log.
- **WaniKani**: fixed SRS stages (Apprentice → Burned) and a lesson queue with a cap.
- **Duolingo**: half-life regression; lessons focus on the words most likely to have been forgotten.
- **Memrise / Quizlet**: "difficult words" and "learn ahead" modes.

The common pattern is one memory model and several selection modes that all record into it. Deubot follows it:

| Mode | Pool | Order |
|---|---|---|
| `scheduled` | due cards plus new cards within the daily budget | lowest recall first, new words (easiest level first) interleaved |
| `weakest` | studied cards, or `phrase_ids` including unseen ones | unseen first (easiest level first), then lowest recall |
| `random` | whole vocabulary or `phrase_ids` | random |
| `new` | never-reviewed cards | easiest level first, then oldest; no daily limit |

Topic and level practice is chosen by the LLM: it reads `get_vocabulary` (German, English, CEFR level, status), passes every matching ID, and the backend orders them and caps the session. Because recall depends on time, the words just practised drop to the back, so repeated topic sessions rotate through the set.

## Storage

One file, `phrases.json.gz`, with one JSON line per phrase:

- content: `id` (also the order of addition), `german`, `english`, `level` (null until assigned)
- `schedule`: FSRS state (`stability`, `difficulty`, `due`, `last_review`, `reps`, `lapses`), null while the phrase is new
- `reviews`: full history (timestamp, rating, mode, direction, elapsed days, recall before the review). It drives the daily new-card budget and stats, and later it can be used to fit personal FSRS parameters
- `card`: the stored translation card (`text`, `key`, `generated_at`)

`get_review_stats` reports saved, studied and known (memory of a week or more) counts per level, which shows the gaps.

The old SM-2 records were converted once (Dec 2026): never-reviewed cards became new; for the rest, stability = interval, difficulty mapped from ease (2.5 → 5, 1.3 → 9), last review = next review − interval.

## Possible next steps

- Fit FSRS parameters on the stored review history once there are 1,000+ reviews.
- Suspend leeches automatically, or rewrite them with the LLM.
- Cloze cards from example sentences for mature words (see srs.md, phase 2).
