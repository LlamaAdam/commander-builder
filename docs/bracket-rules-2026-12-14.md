# Commander bracket rules as of 2026-12-14 — and what an old tag means now

Written 2026-12-19. Source: WotC's *Commander Brackets Beta Update –
December 14, 2026*
(<https://magic.wizards.com/en/news/announcements/commander-brackets-beta-update-december-14-2026>)
and the maintained format page (<https://magic.wizards.com/en/formats/commander>).
Both are pinned by verbatim captures under `tests/fixtures/`
(`wotc_brackets_announcement_2026-12-14.txt`,
`wotc_commander_page_2026-12-19.txt`). The one encoding of these rules in
code is `src/commander_builder/bracket_rules.py`; everything else reads it.

## The table

| B | Name (before 2026-12-14) | Turns | Game Changers | Two-card combos | Extra turns | Mass land denial |
|---|--------------------------|-------|---------------|-----------------|-------------|------------------|
| 1 | Exhibition (Exhibition)  | ~9 | none | no | 0–1 intended | no |
| 2 | Battlecruiser (Core)     | ~8 | none | no | 0–1 intended | no |
| 3 | Clash (Upgraded)         | ~7 | up to 3, **none** from Permanent Fast Mana | no — the "before turn six" allowance is gone | 0–1 intended | no |
| 4 | High-Power (Optimized)   | ~5 | up to 6, at most 3 from Permanent Fast Mana | allowed | allowed | no |
| 5 | Unlimited (cEDH)         | any | no restrictions | allowed | allowed | allowed |

"Unless agreed upon": WotC stresses these are expectations for a pregame
conversation, not law. The repo encodes only the countable parts.

**Game Changers** — 59 cards, each in exactly one of five categories:
Disruption (17), Tutors (15), Resource Advantage (11), Permanent Fast Mana
(12), Combo Pieces (4). Added: Griselbrand, Sylvan Primordial (both
unbanned the same day), Entomb, Demonic Consultation, Tainted Pact,
Displacer Kitten, Mana Drain, Mox Opal, Mox Amber, Gemstone Caverns.
Removed: Biorhythm, Coalition Victory, Consecrated Sphinx, Panoptic Mirror.

**Permanent Fast Mana** (the only category with a rule): Ancient Tomb,
Chrome Mox, Gaea's Cradle, Gemstone Caverns, Grim Monolith, Lion's Eye
Diamond, Mana Vault, Mishra's Workshop, Mox Amber, Mox Diamond, Mox Opal,
Serra's Sanctum. **Sol Ring is not on the list** and is not counted.

**Two-card combos** are about intent ("the implication there is that you
intended for those combos to happen"). A decklist cannot show intent, so a
detected game-ending two-card combo is treated as intended and floors the
deck at Bracket 4, at any speed.

**Extra turns**: "Do you intend to take more than one additional turn?"
WotC's own heuristic is "no more than one extra-turn card per deck". The
estimator floors at Bracket 4 on two or more extra-turn cards, or on one
plus a repeatable rebuy/copy engine.

## How the repo applies it

| Deck holds | Floor |
|------------|-------|
| any Game Changer | B3 |
| any Permanent Fast Mana Game Changer, or 4–6 Game Changers | B4 |
| 7+ Game Changers, or 4+ Permanent Fast Mana | B5 |
| a game-ending two-card combo | B4 |
| a game-ending 3+-card combo | B3 — **repo heuristic, not a WotC rule**; the announcement bars only two-card combos and says nothing about longer lines, so the floor used since the 2025-10-21 rules is kept unchanged |
| 2+ extra-turn cards, or 1 + a repeatable engine | B4 |
| mass land denial | B5 (it was B4: the new Bracket 4 keeps "no mass land denial") |

A `[B3]` deck holding fast mana is flagged by name wherever a deck is
audited — "Gaea's Cradle is Permanent Fast Mana — not allowed in Bracket 3
since 2026-12-14" — in `/api/deck_audit`, the dashboard legality banner and
the Game Changers modal (which also shows each card's category).

## What a stored `[B4]` or `[B5]` tag means now

**Nothing was renamed or rewritten.** Deck files keep the `[Bn]` tag their
owner declared, and knowledge-log rows keep the `bracket` integer they were
written with. What changed is the reading of the number:

- **`[B1]`, `[B2]`** — same tier, `[B2]` is now called Battlecruiser. A
  single extra-turn card is now within the rules at both.
- **`[B3]`** — still the three-Game-Changer tier, but a deck tagged `[B3]`
  before 2026-12-14 may now break it without having changed: any
  Permanent Fast Mana Game Changer, any two-card combo (including the
  late-game pairs the old rules allowed, e.g. Exquisite Blood + Sanguine
  Bond), two extra-turn cards, or one of the ten newly listed Game
  Changers pushing the count past three. The estimator and the audit
  report this; they never retag.
- **`[B4]`** — was "Optimized: no restrictions short of the cEDH
  metagame". It is now "High-Power", **with** limits (six Game Changers,
  three fast mana, no mass land denial). An old `[B4]` deck that exceeds
  them is, by the new table, a Bracket 5 deck. Expect the estimator to say
  B5 for such decks while the tag says B4 — that is the tag being read
  under the new rules, not a mislabel by its owner.
- **`[B5]`** — was "cEDH only". It is now "Unlimited": cEDH **plus**
  everything from the old Bracket 4 that exceeds the new Bracket 4. The
  edhtop16 tournament source (FP-017) still describes Bracket 5 decks, but
  it no longer describes *all* of Bracket 5.

Rows and pools written before 2026-12-14 therefore mix two meanings of
"4" and "5". The owner decided on 2026-12-20 how to keep them apart; the
three tools below are the result (decisions BR-D1, BR-D2, BR-D3 in
`docs/future-plans.md`).

## Telling old rows from new: the rules stamp (added 2026-12-20)

Every knowledge-log row written from now on carries
`bracket_rules_as_of = "2026-12-14"` (the constant is
`bracket_rules.RULES_AS_OF`). Rows that were already in the log keep NULL,
which reads **"before the update, or unknown"**. They are never rewritten
and there is no backfill: the log cannot tell which meaning of "Bracket 4"
an old row's writer had in mind. This is a stamp, not a measurement era —
wins and verdicts are computed the same way on both sides.

A second stamp, `sim_pilot`, records which Forge build piloted the games:
`stock` (the default jar), `patched` (`COMMANDER_BUILDER_FORGE_JAR` set)
or `patched+ai` (`COMMANDER_BUILDER_FORGE_AI=1` as well). NULL means stock,
from before pilots were recorded.

No existing figure changed. Each pooled surface now also says when it
mixes stamps:

- `commander-status` prints one line per stamp (`bracket rules: 2026-12-14
  12, unstamped 340`, `sim pilot: patched+ai 4, stock 8, unstamped 340`)
  and a `NOTE:` when Bracket 3–5 rows mix rules or more than one pilot is
  present. Brackets 1 and 2 never count as mixed; their meaning did not
  change.
- `stats_summary()["stamps"]`, `fp013_gate_progress()["stamps"]` and
  `/api/verdict_breakdown` (`stamps`) carry the counts, the per-bracket
  split and the notes.
- `commander-history` adds a note under the verdict tally.
- `scripts/judge_agreement.py` adds the note and a per-pilot table;
  `scripts/margin_analysis.py` adds the note (soak rows are stamped too,
  and the fold into the log carries a row's own stamps).

## Which decks does the update contradict: `commander-bracket-audit`

```
commander-bracket-audit                      # the Forge deck directory
commander-bracket-audit --deck-dir sims/miku # any folder of .dck files
commander bracket-audit --json
```

Read-only. It lists every deck whose `[B<n>]` tag a countable rule
contradicts, with the reason in plain words — "Gaea's Cradle is Permanent
Fast Mana — not allowed in Bracket 3", "two-card combo Exquisite Blood +
Sanguine Bond floors at 4", "8 Game Changers exceeds Bracket 4's six",
"2 extra-turn cards (…) — Bracket 3 expects at most one" — plus the
estimated bracket and the estimator's confidence (or "insufficient
signal"). A deck whose weighted estimate merely differs from its tag is
counted, not listed: that is an opinion, not a broken rule. It never
writes, renames or retags a file. Offline by default (local caches only);
it says what it could not check. `--online` allows lookups.

### Second opinion: `--spellbook` (2026-12-26)

```
commander-bracket-audit --spellbook                       # the Forge deck directory
commander-bracket-audit --deck-dir sims/miku --spellbook  # any folder of .dck files
commander-bracket-audit --spellbook --json                # every flagged card and combo
commander-bracket-audit --spellbook-refresh               # ignore cached answers, ask again
```

Opt-in, and the only part of the audit that needs the network. For each
deck it sends the card list to Commander Spellbook's bracket estimator
(`POST https://backend.commanderspellbook.com/estimate-bracket`, no
account or key) and prints a separate section at the end:

- Spellbook's tag (R Ruthless, S Spicy, P Powerful, O Oddball, C Core,
  E Exhibition, B Banned) and the bracket `swap_process.yaml` maps it to
  (`brackets.spellbook.tag_to_bracket`; edit the file to change the map).
- Whether that agrees with the `[B<n>]` tag, and whether it is higher or
  lower than the tool's own floor and estimate. An untagged deck is
  compared with the tool's estimate. Spellbook's top tag R maps to 4 and
  it has nothing above it, so R is not counted as disagreeing with a
  `[B5]` tag.
- "Spellbook only": what Spellbook flagged and the tool did not: banned
  cards (the audit itself does not check the ban list), Game Changers,
  mass land denial, extra turns, lock / skip-turns / control-opponents
  combos, and combos Spellbook calls two-card. "tool only": the reverse.
- "not understood": any tag or field the parser has no reading for.

It is labelled "unofficial; may lag the rules of 2026-12-14" (the owner's
`status: unofficial_may_lag_rules`) and it is a flag to look at only: the
floor, the listed decks and the reasons are identical with and without it.

Politeness: one request per deck, 1.5 s apart (Spellbook's guideline is
at most 80 a minute), answers cached for 7 days under
`data/spellbook_bracket/` keyed by the deck's card set, so a second run
sends nothing for unchanged decks. On HTTP 429, or when the first request
gets no answer at all, the run stops asking, says
so, and the decks already answered stay cached. With no network every
deck reads "Spellbook: not checked (...)" and the rest of the audit is
unaffected.

What the capture did not show (2026-12-26, fourteen real decks, API 7.7.3):
no reply carried the deck tags O or C, no combo had skipTurns,
controlAllOpponents, controlSomeOpponents, massLandDenial or extraTurn
set, and every card name sent was recognised. Those paths are handled by
field name only and are not pinned by a real example.

## Re-curating the pools: `scripts/recurate_bracket_pools.py`

```
python scripts/recurate_bracket_pools.py            # dry-run
python scripts/recurate_bracket_pools.py --apply    # on the PC with the pools
```

Checks every deck in `_pools/B<n>.json` against its pool's bracket and
proposes a move to the pool of its rule floor (an old Bracket 4 deck over
the new limits goes to the Bracket 5 pool), with the reason per deck.
`[REF]` / `[CONTROL]` / `[PREMADE]` decks are reported only. `--apply`
changes pool membership and nothing else: each changed JSON is first
copied beside itself (`B4.json.bak-<timestamp>`), then replaced
atomically; deck files are never renamed; `scores` stay as measured. A
target pool that does not exist is not created — the deck only leaves its
old pool and the report says to run `commander-curate` for that bracket,
as it does when a pool is left with fewer than three decks.
