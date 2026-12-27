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

Which cards are "extra-turn cards" is read from oracle text
(`bracket_card_rules.extra_turn`, 2026-12-26): any card that gives its
controller an extra turn, including one that then loses the game (Final
Fortune) and one with a condition (Seedtime). Two cases are shown but not
counted: a planeswalker whose only extra turn is a loyalty ability costing
six or more (WotC's own example is Ral Zarek, "quite unlikely he'll ever
ultimate"), and an extra turn handed to an opponent (Emrakul, the Promised
End). 51 cards count as of the 2026-12-26 capture; the hand list before
held 13.

**Mass land denial** is defined only in WotC's first brackets article
(pinned by `tests/fixtures/wotc_mass_land_denial_definition_2026-12-26.txt`):
"These cards regularly destroy, exile, and bounce other lands, keep lands
tapped, or change what mana is produced by four or more lands per player
without replacing them. Examples in this category are Armageddon,
Ruination, Sunder, Winter Orb, and Blood Moon."
`bracket_card_rules.mass_land_denial` reads that from oracle text in six
named shapes; the audit line says which one fired for each card:

| Shape | Examples |
|-------|----------|
| destroys, exiles, bounces or takes all lands | Armageddon, Ruination, Sunder, Jokulhaups, Worldfire |
| destroys or bounces every land of one basic type | Boil, Flashfires, Raiding Party |
| makes players lose four or more lands, or all but a few | Wildfire, Cataclysm, Pox, Death Cloud |
| takes a land from players turn after turn | Mana Vortex, Destructive Flow, Stoneshaker Shaman, Burning Sands |
| keeps lands tapped | Winter Orb, Static Orb, Stasis, Back to Basics |
| changes what mana lands produce | Blood Moon, Contamination, Ritual of Subdual |

Not counted, on purpose: one land at a time by target (Strip Mine, a
repeatable "destroy target land"); Vorinclex, Voice of Hunger (WotC: it
"doesn't fully fit our description given"; it is a Game Changer instead);
a choice that need not be a land ("sacrifices a creature or land",
"sacrifices half the permanents they control"); effects on your own lands;
lands that are replaced with basics; a planeswalker's last loyalty ability
(shown, not counted); Planetary Annihilation, which leaves every player
six lands and is printed in a preconstructed deck. 95 cards count as of
the 2026-12-26 capture; the hand list before held 16, all "destroy all
lands" style. Scryfall's community tag `mass-land-denial` (117 cards) and
Commander Spellbook's flags are wider: the 25 tagged cards the rule does
not count are listed with a reason each in
`tests/test_bracket_gaps.py::TAG_ONLY`.

Also not land denial (2026-12-26, after the owner's first run floored
Eldrazi decks at Bracket 5): "all permanents" narrowed to permanents a
land is not. All Is Dust ("that are one or more colors"; lands are
colourless), Ravnica at War ("multicolored"), Season of Gathering ("of the
chosen type", artifact or enchantment), Cataclysmic Gearhulk and Ajani,
Nacatl Avenger ("from among the nonland permanents"). Mystic Sanctuary
beside one extra-turn card is a one-shot rebuy (one card back when the
land enters), not a repeatable engine.

**Two-card combos: "a loop, lock, or win"** (2026-12-26). The rule's full
sentence is "No two-card combos that create a loop, lock, or win". A
two-card combo whose Spellbook result is a Lock (Glacial Chasm + Icetill
Explorer) now floors at Bracket 4 like a loop or a win; before, only
"infinite" and "win" wording counted. A lock of three or more cards floors
nothing. "Target opponent loses the game" is read as a win (the old token
"lose the game" did not match Spellbook's "loses the game", which left
Kaalia of the Vast + Master of Cruelties and thirteen other pairs
uncounted). The combo list itself grew: `data/combos_two_card_supplement.json`
holds the 1,011 two-card loop / lock / win combos of Spellbook's top 5,000
that the top-1,500 file lacks. Pairs below rank 5,000 are still unknown to
the tool; `--spellbook` is the check for those.

**A combo that needs a third card is not a two-card combo** (2026-12-27,
tool reading that follows the owner's stated view; not yet confirmed by him). Commander Spellbook lists some combos by two names plus a
required extra card, described by a template: Hullbreaker Horror + Sol Ring
needs a "Permanent Castable for {C}" (in the owner's Hash decks, The
Underworld Cookbook). The audit printed "3 pieces" for it and floored the
deck at Bracket 4 as a "two-card combo" all the same. It no longer does.

- **The count.** A combo's pieces are its named cards plus the quantity of
  every required card (`combo_detection.combo_piece_count`). Only a combo
  of two pieces in all is a "two-card combo".
- **What counts as a piece.** A Spellbook `requires` row: a template for a
  card the deck must hold ("Persist Creature", "Card That Gives
  Indestructible", "Creature with MV=0 and toughness=0" x2). All 363
  two-name combos that carry one, in the two shipped lists, describe a
  kind of card.
- **What does not.** Spellbook's `prerequisites` text: a state of the game
  (mana available, a permanent already in play, the commander on the
  battlefield). 248 two-card combos carry only that and still floor at
  Bracket 4.
- **A required card that could not be checked** (Spellbook gives no query
  for "Haste Enabler", or a deck card is not in the local oracle cache)
  still counts as a piece. Either the deck holds it and the combo is three
  cards, or it does not and there is no combo. Before, such a pair floored
  at Bracket 4 as the cautious reading; now it is flagged, not floored.
- **A required card the deck verifiably lacks**: as before, the combo is
  not in the deck at all ("Combos not counted").
- **What a three-card combo does.** No Bracket 4 floor. If it is
  game-ending it takes the repo's own floor of 3 for 3+ card lines (a
  heuristic, see the table below), so it still lists a deck tagged B1 or
  B2. The swap process guards follow the same count: cutting a piece of it
  is not a "bracket forced" cut (the engine rule applies again), and
  adding its last piece is not refused as a new two-card combo.
- **It is still said.** The audit prints it under "Rule zero flags":
  `three-card loop, not counted as a two-card combo: Hullbreaker Horror +
  Sol Ring with The Underworld Cookbook (loop, does not win alone)`.
- **A three-card combo that wins by itself** (Mikaeus, the Unhallowed +
  Goblin Bombardment with a persist creature) is treated the same, because
  the WotC sentence says "two-card" and gives no rule for a longer line.
  Its flag is louder: `THREE-CARD WIN, not counted as a two-card combo:
  ... (wins by itself; the rule names two-card combos only, tell the
  table)`. This is the repo's reading, labelled `common_reading`, not
  official text.

Counts: 130 of the 1,500 combos in `data/combos_top1500.json` and 233 of
the 1,011 in `data/combos_two_card_supplement.json` move from floor 4 to
floor 3 (270 loops that do not win alone, 93 that win, no lock). 1,383
two-card combos still floor at 4.

**The estimate line** (2026-12-27). "estimates B5 (high confidence)" could
be printed for a deck that breaks no rule. The estimate is a weighted
heuristic on top of the rules floor; "high" was given whenever any rule
set a floor (one Game Changer is enough), whatever lifted the estimate
above it. Now a fired rule gives "high" only when the estimate IS the
floor; above the floor it takes three agreeing heuristics, and the line
names the three largest: `estimates B5 (high confidence; heuristic, above
the rules floor on +1.2 3 Game Changer(s); +1.0 4 tutors; +1.0 combo
archetype)`. None of these is a bracket rule. Bracket 5 as an estimate
means "plays like the top of the range", not "breaks a Bracket 4 rule".

**Banned cards** (2026-12-26). `commander-bracket-audit` now checks every
deck against the Commander ban list and prints the hits under their own
heading, with the list's date. A banned card does not move the bracket
floor and does not put a deck among the bracket contradictions: a ban is
not a bracket rule, and a deck holding one is not a legal Commander deck at
any bracket. The answer comes from the local oracle snapshot of the card
when that is newer than the bundled list, else from
`src/commander_builder/data/commander_banned.json` (81 cards Scryfall
marked banned on 2026-12-26; its 40 named cards match WotC's Banned and
Restricted page of the same day, pinned by
`tests/fixtures/wotc_banned_restricted_commander_2026-12-26.txt`). Past 45
days the report says the list may have missed an announcement.

## How the repo applies it

| Deck holds | Floor |
|------------|-------|
| any Game Changer | B3 |
| any Permanent Fast Mana Game Changer, or 4–6 Game Changers | B4 |
| 7+ Game Changers, or 4+ Permanent Fast Mana | B5 |
| a game-ending two-card combo, or a two-card lock (two cards in all: no required third card) | B4 |
| a game-ending 3+-card combo (named cards plus required cards) | B3 — **repo heuristic, not a WotC rule**; the announcement bars only two-card combos and says nothing about longer lines, so the floor used since the 2025-10-21 rules is kept unchanged |
| 2+ extra-turn cards, or 1 + a repeatable engine | B4 |
| mass land denial | B5 (it was B4: the new Bracket 4 keeps "no mass land denial") |
| a banned card | no floor: listed on its own ("Banned in Commander") |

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
commander-bracket-audit --mine               # only "[USER] ..." decks, no __tier3_ variants
commander-bracket-audit --step10             # print every swap-process step-10 line
commander-bracket-audit --shape              # build shape lines for every deck, not only the listed ones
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

### Build shape lines (2026-12-26, report only)

Under its own heading the audit prints four lines for each deck it lists
(`--shape`: for every deck scanned; `--json`: always, as `build_shape` on
each finding):

```
  [USER] Miku Current [B3].dck
      - lands: 35 (comparison 37-38, 36 fine)
      - draw: 9 (none are looting)
      - mana value 6 or more (nonland, [Main]): 9, above the comparison's 3 to 4
      - win routes: 1 clears its bar (go-wide combat), 1 thin (alternate win card). Single win-condition cards: not counted (the comparison's 3 to 4 counts cards; this tool finds kinds of win)
```

They block no swap, are not guards and move no floor. The comparison
numbers are not the owner's rules (`data/swap_process.yaml` is untouched):
they come from guuse/claude-mtg-skills mtg-edh-build
`references/methodology.md` and `rating.md` (MIT), commit e85412a, read
2026-12-26, and the EDHREC 2022 card-frequency mean land count of 35.9.

- **lands**: the health grade's counter (front face decides). Noted at 34
  or fewer. A spell-front MDFC land is not counted and the line says how
  many there are; a list that is not 100 cards says so.
- **draw**: the swap process draw tag, which counts looting (Faithless
  Looting, Careful Study, Cathartic Reunion, Thrill of Possibility). The
  line says how many are looting and gives the net; the floors still count
  all of them.
- **mana value 6 or more**: nonland cards of `[Main]`. Noted above 4.
- **win routes**: how many routes clear their bar and how many are thin
  (`win_routes`). Not compared with the "3 to 4": that number counts
  single cards and the tool finds kinds of win.

A card missing from the local oracle cache gives `at least N` or
`not checked: <why>`, never a guess.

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
  cards (compared with the audit's own ban check), Game Changers,
  mass land denial, extra turns, lock / skip-turns / control-opponents
  combos, and combos Spellbook calls two-card. "tool only": the reverse.
- "not understood": any tag or field the parser has no reading for.

It is labelled "unofficial; may lag the rules of 2026-12-14" (the owner's
`status: unofficial_may_lag_rules`) and it is a flag to look at only: the
floor, the listed decks and the reasons are identical with and without it.

Politeness: one request per deck, 3 s apart (Spellbook's guideline is
at most 80 a minute), answers cached for 7 days under
`data/spellbook_bracket/` keyed by the deck's card set, so a second run
sends nothing for unchanged decks. On HTTP 429 the run waits (the reply's
`Retry-After` time when it gives one, otherwise 60 s), says so in one line
on stderr and asks about the same deck again; only after three 429s in a
row does it stop asking, and the decks already answered stay cached. When
a request gets no answer at all (no network) it stops asking at once. One
progress line goes to stderr every 25 decks. (Changed 2026-12-26: the
owner's first run over 511 decks got a 429 after about 190 requests at
1.5 s and lost its last 280 decks, because the first 429 ended the run.) With no network every
deck reads "Spellbook: not checked (...)" and the rest of the audit is
unaffected.

What the capture did not show (2026-12-26, fourteen real decks, API 7.7.3):
no reply carried the deck tags O or C, no combo had skipTurns,
controlAllOpponents, controlSomeOpponents, massLandDenial or extraTurn
set, and every card name sent was recognised. Those paths are handled by
field name only and are not pinned by a real example.

### What the comparison showed, and what changed (2026-12-26)

On the fourteen captured decks, the tool's own checks against Spellbook's
flags, before and after the fixes described above:

| What Spellbook flagged | Spellbook | Tool before | Tool after |
|------------------------|-----------|-------------|------------|
| extra-turn cards | 5 | 2 | 5 |
| mass-land-denial cards | 12 | 0 | 7 counted, 1 shown and not counted |
| banned cards | 2 | no check | 2 |
| lock combos (1 with two cards, 8 with three) | 9 | 7 known, none floored | the two-card one floors at 4; 2 three-card ones still unknown (no floor either way) |
| combos Spellbook calls two-card that the tool did not know | 6 | 0 of 6 | 2 of 6 |

The four land-denial cards the tool still does not flag (Liliana,
Dreadhorde General; Nature's Wrath; Rakdos the Defiler; Tainted Aether) and
the one it shows without counting (Liliana of the Veil) are where
Spellbook, which follows Scryfall's community tag, is wider than WotC's
definition: none of them names lands, or the loss is a choice, or it is a
planeswalker's last ability. The four combos still unknown: two are pairs
with popularity 141 and 40 (far below rank 5,000), one has three cards and
one five. Two decks' floors moved: a list with seven land-denial cards from
3 to 5, and a list holding Vraska, Betrayal's Sting + Vorinclex, Monstrous
Raider ("Target opponent loses the game") from 3 to 4. No deck in this
repository changed.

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
