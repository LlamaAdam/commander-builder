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
"4" and "5". Whether to split them is an owner decision — see
`docs/future-plans.md`, "Commander Brackets update of 2026-12-14 —
deferred".
