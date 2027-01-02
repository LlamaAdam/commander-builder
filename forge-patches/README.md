# Patched Forge (opt-in)

A small patch series applied to upstream Forge source at build time. There
is no fork repository: the diffs here plus the pinned tag in `UPSTREAM_TAG`
are the whole thing. Stock Forge stays the default everywhere; the patched
jar is used only when a caller asks for it.

- Upstream: <https://github.com/Card-Forge/forge>, tag in `UPSTREAM_TAG`
  (currently `forge-2.0.16`).
- Licence: Forge is GPL-3.0. The patches are derivative work of Forge and
  are offered under the same licence; a built jar must be distributed with
  the upstream `LICENSE` and with these patches (the build action copies
  `LICENSE`, this README and the patch files with `UPSTREAM_TAG` next to
  the jar, the patches under `forge-patches/`).

## Why

Stock Forge's headless `sim` log already carries land plays, casts,
activations, combat and life changes. It does not carry what the deck's
hand looked like, how much mana went unused, which lands were held, or
when a card was drawn. Those are what "where does the deck stall" needs.

## The series

| Patch | Touches | What it does |
|---|---|---|
| `0001-sim-flow-logger.patch` | new `forge-gui-desktop/.../forge/view/FlowLogger.java` | Event-bus subscriber that builds one `Flow: {json}` record per turn for the turn's owner. It changes no card, zone, life total or decision (the mana estimate it calls at cleanup is Forge's own AI helper, which marks mana abilities with the player it is asked about). A card played under another face (the land side of a modal double-faced card, an adventure) also carries its front name. |
| `0002-sim-attach-flow-logger.patch` | `forge-gui-desktop/.../forge/view/SimulateMatch.java` (8 added lines) | Attaches the logger to each simulated game when `-Dcb.flow=1` is set and prints its lines after the game log, before `Game Result:`. |
| `0003-ai-decision-log-and-fix-switch.patch` | new `forge-ai/.../forge/ai/CbAi.java`, one line in `AiController`, four in `SimulateMatch` | With `-Dcb.flow=1`: one `AiDecision: {json}` line for every verdict the AI gives on a considered play, kept per game so a stopped game's late lines are dropped instead of printed with the next game. Also holds the switch (`-Dcb.ai`) the later patches ask. Changes no decision. |
| `0004-ai-cast-doublers-first.patch` | `CbAi`, `ComputerUtilAbility.SortKey`, `ComputerUtil.castPermanentInMain1` | Fix `engines`: token / counter / life / mana doublers are cast before other spells and in the first main phase. |
| `0005-ai-cast-commander-first.patch` | `CbAi`, `ComputerUtilAbility.SortKey`, `ComputerUtil.castPermanentInMain1` | Fix `commander`: the commander, cast from the command zone, goes before other spells of up to three more mana and may be cast in the first main phase. |
| `0006-ai-pay-life-on-entry.patch` | `CbAi`, `AiCostDecision`, `AiController`, `ComputerUtilAbility.SortKey`, `TokenAi.checkPhaseRestrictions` | Fix `paylife`: "as this enters, pay any amount of life" gets an amount, such cards are no longer skipped as unplayable, and their token ability is used in the AI's own second main phase. |
| `0007-ai-plan-the-turn.patch` | `CbAi`, `AiController.chooseSpellAbilitiesToPlayFromList`, `ComputerUtil.castPermanentInMain1`, `ComputerUtilAbility` | Fix `plan` (EXPERIMENTAL, off unless named; `1` does not include it): in its own main phases the AI picks a set of plays for the mana it has instead of the first play it approves of; the set must be payable with its real sources, colours included, or the stock choice stands. Measured in `sim-ai.yml` run 8 and not adopted; see "`plan` (0007)" below. |
| `0008-ai-combo-pieces.patch` | `CbAi`, `AiController.getSpellAbilityToPlay` and `canPlaySa`, `ComputerUtil`, `ComputerUtilAbility` | Fix `combo` (EXPERIMENTAL, off unless named; `1` does not include it): the AI may cast own-library tutors, draw-then-discard spells and sacrifice-outlet creatures that Forge marks `AI:RemoveDeck:All`, and uses a "sacrifice a creature:" outlet in its own main phase when a drain payoff or a draw makes the sacrifice pay, within limits set by its library and its life. Not adopted; see "`combo` (0008)" below. |

Without `-Dcb.flow=1` nothing is registered and the output is the stock
output (the build lane proves this with a second game: zero `Flow:` lines).
Without `-Dcb.ai` every AI decision is the stock decision: each changed
line asks `CbAi.fix("<name>", player)` first (`CbAi.plansTurn(player)`
for `plan`, `CbAi.combo(player)` for `combo`).

## The AI fixes (0004-0006), and how to switch them

Off by default. They are separate from the logging flag so that ONE jar
can play "logging only" (the baseline) and "logging plus fixes": that is
what makes a before/after honest.

| Setting | Effect |
|---|---|
| `-Dcb.ai=1` / `COMMANDER_BUILDER_FORGE_AI=1` | the three adopted fixes on (`engines`, `commander`, `paylife`); the experimental `plan` and `combo` stay off |
| `-Dcb.ai=engines,commander` / `COMMANDER_BUILDER_FORGE_AI=engines,commander` | only the named fixes (`engines`, `commander`, `paylife`, and the experimental `plan` and `combo`). The jar does not check the names: a name it does not know switches nothing on |
| unset, or `0` | stock decisions |
| `-Dcb.ai.only=[USER]` / `COMMANDER_BUILDER_FORGE_AI_ONLY=[USER]` | the fixes apply only to players whose name contains the text; the other seats keep stock decisions |

The fixes never read hidden information and never add mana. They change
the order in which the AI spends the mana it has, when it may use an
ability, and one number it used to leave at zero.

### What was wrong (diagnosed from the decision log, not guessed)

The flow reports of 2026-12-19 showed the Trostani deck's doublers held
for 25+ "affordable" turns and its four-mana commander cast on turn 6.
The decision log shows the AI never refused those cards. Per turn it
answered:

- first main phase: `CantPlayAi` -- `PermanentAi.checkPhaseRestrictions`
  holds every permanent without a reason to hurry for the second main
  phase;
- second main phase: `CantAfford` -- by then the mana was gone.

It was gone because `ComputerUtilAbility.SortKey` orders candidate plays
by **mana cost, highest first** (creatures +1) and
`AiController.chooseSpellAbilitiesToPlayFromList` approves them one at a
time. Any five-drop in hand is approved before a four-mana doubler or the
commander, and first-main-phase plays (removal, ramp, activated
abilities) take their mana before the held permanents are asked at all.
In one real game the commander was answered `CantPlayAi` five times and
`CantAfford` four times before its one cast (that game is the test
fixture `tests/fixtures/forge_ai_decisions_game_2026-12-20.txt`).

Per card of the original list:

| Card | Why the stock AI did not cast or use it | Addressed by |
|---|---|---|
| Anointed Procession, Parallel Lives (and Doubling Season, Mondrak, Exalted Sunborn, Cleric Class, Elspeth) | Outranked by every dearer spell; held for the second main phase and then `CantAfford`. | `engines` |
| Trostani, Selesnya's Voice (commander) | Same: cost 4 (+1 as a creature) loses to every spell of five or more. | `commander` |
| Halo Fountain | Cast: outranked as a three-drop. Used: `TokenAi.checkPhaseRestrictions` refuses a token ability without haste for the AI's whole own turn, so the token mode fires in an opponent's combat when a white mana is left; the draw mode is used after the AI's own attack. | not addressed; see "Tried and dropped" |
| Phyrexian Processor | Script flag `AI:RemoveDeck:All`: `AiController.getSpellAbilityToPlay` drops the card from the candidates. The flag exists because `AiCostDecision.visit(CostPayLife)` pays X = 0 life, which makes 0/0 tokens. | `paylife` |
| Second Harvest | Not held by mistake. `CopyPermanentAi` (`AILogic$ DuplicatePerms`) answers `MissingNeededCards` until the AI controls two tokens, then casts it at the first chance, in any phase. | nothing to fix |
| Seedborn Muse, Angelic Accord | No refusal. Five and four mana in a hand that usually holds something dearer; the mana was spent on other spells (under one mana per turn goes unused on turns 4-6). | not addressed; see "Tried and dropped" |
| Heroic Intervention, Rootborn Defenses, Grand Crescendo | Held on purpose (protection). | left alone, and checked that it stays that way |

### `engines` (0004)

A card counts when one of its replacement effects is on token creation,
counter placement, life gain or mana production and benefits its
controller. That is read from the card script, so it covers Anointed
Procession, Parallel Lives, Doubling Season, Mondrak, Exalted Sunborn,
Cleric Class and Elspeth, Storm Slayer in the owner's list without naming
any of them. Such a spell gets +3 in the play order and may be cast in the
first main phase (before the turn's tokens are made, and before
first-main-phase abilities spend the mana).

### `commander` (0005)

A commander cast from the command zone gets +3 in the play order and may
be cast in the first main phase. The second half matters as much as the
first: with the order bonus alone the commander was still held for the
second main phase, and in 83 of 93 such turns of a 24-game local run the
mana had been spent by then on first-main-phase plays (a ramp spell,
removal, a land's activated ability). The order bonus alone moved the
average first cast from turn 5.76 to 5.18 (run 1); both halves are what
the table below measures.

### `paylife` (0006)

For a card whose "as this enters" replacement has the cost `PayLife<X>`
(Phyrexian Processor, Minion of the Wastes) the AI pays a third of its
life, never going below 10 life, and the card is exempt from the
`AI:RemoveDeck:All` filter while the fix is on. The card script is not
changed, so with the fix off the stock behaviour (never cast) is intact.
The permanent's token ability may then be used in the AI's own second
main phase. Stock keeps a token ability for an opponent's combat, when
the AI has usually tapped out: with the amount fixed but the timing left
alone, Phyrexian Processor was cast 23 times in 192 games and activated
5 times (CI run `50594370415`), which is life paid for nothing.
This one is specific to a card pattern by nature: two cards in the whole
card pool use it (a third, Nameless Race, caps the amount and is left to
the stock AI).

### Proof: before / after from real games

Instrument: `commander-flow` on seeded games (`sim-ai.yml`). 48 games per
arm, one deck against the three filler seats `sim-flow.yml` uses (two real
fixture lists, not a curated bracket pool), the same jar and the same six
seeds in every arm; the arms differ only in `-Dcb.ai`. The pairing is
weaker than "same seeds" sounds: Forge applies a seed once per start,
and each start plays a batch of eight games. Only the FIRST game of a
batch opens with the same shuffle in both arms (6 of the 48); games two
to eight continue the random stream from wherever the games before left
it, which depends on every decision made so far. Even a first game
diverges with the first different decision, and the AI thinks against a
wall clock, so no game is reproducible move for move. Read the tables as
two samples of 48 games from the same deck, seats and jar, not as 48
matched pairs.

How to read the columns: "held per sighting" is the number of turns a card
sat in hand while Forge's own mana estimate said it was affordable, per
game it was seen in (the estimate over-counts some producers, so it errs
high in every arm alike). "Protection" is Heroic Intervention, Rootborn
Defenses and Grand Crescendo: holding them is correct, so that column
should NOT rise. "Stopped" are games Forge's sim ended at its 120-second
limit; Forge logs every player as the winner of such a game, so they are
counted as neither win nor loss.

Sources: the off, `engines` and `commander` rows are CI run `50590393583`
(commit `c2a61ad`); the `paylife` and "all three" rows are CI run
`50598643645` (commit `e3fe382`, the series as shipped). The three earlier
rows were not repeated because nothing they exercise changed in between.

The owner's Batch 1 deck:

| Arm | 4-mana doublers: cast / seen, held per sighting | All 7 doublers: cast / seen | Commander: games cast, avg first turn, cast by turn 5 | Phyrexian Processor: cast / seen, activations | Protection: cast / seen | Won - lost - stopped |
|---|---|---|---|---|---|---|
| off (stock decisions) | 13 / 27 (48%), 2.9 | 49 / 67 (73%) | 33 of 48, T6.24, 13 | 0 / 10, 0 | 11 / 28 (39%) | 19 - 19 - 7 |
| `engines` alone | 23 / 25 (92%), 0.6 | 54 / 62 (87%) | 31 of 48, T6.29, 15 | 0 / 5, 0 | 14 / 32 (44%) | 17 - 28 - 3 |
| `commander` alone | 10 / 23 (43%), 3.2 | 28 / 48 (58%) | 42 of 48, T4.64, 30 | 0 / 12, 0 | 18 / 30 (60%) | 19 - 21 - 3 |
| `paylife` alone | 9 / 21 (43%), 2.3 | 50 / 66 (76%) | 34 of 48, T6.32, 14 | 3 / 8, 0 | 17 / 28 (61%) | 23 - 19 - 5 |
| all three, every seat | 22 / 23 (96%), 0.7 | 53 / 56 (95%) | 44 of 48, T4.5, 35 | 4 / 7, 6 | 14 / 31 (45%) | 21 - 21 - 4 |
| all three, this deck only | 22 / 27 (81%), 0.9 | 60 / 69 (87%) | 42 of 48, T4.6, 33 | 5 / 8, 3 | 18 / 35 (51%) | 25 - 20 - 2 |

The owner's Current deck:

| Arm | 4-mana doublers: cast / seen, held per sighting | All 7 doublers: cast / seen | Commander: games cast, avg first turn, cast by turn 5 | Phyrexian Processor: cast / seen, activations | Protection: cast / seen | Won - lost - stopped |
|---|---|---|---|---|---|---|
| off (stock decisions) | 12 / 22 (55%), 2.6 | 30 / 48 (62%) | 29 of 48, T5.59, 16 | 0 / 4, 0 | 15 / 22 (68%) | 17 - 28 - 1 |
| `paylife` alone | 16 / 25 (64%), 2.7 | 39 / 55 (71%) | 31 of 48, T6.32, 16 | 3 / 9, 2 | 16 / 32 (50%) | 15 - 26 - 5 |
| all three, every seat | 28 / 33 (85%), 0.5 | 54 / 62 (87%) | 42 of 48, T5.33, 26 | 3 / 9, 2 | 14 / 36 (39%) | 17 - 22 - 4 |
| all three, this deck only | 16 / 19 (84%), 1.1 | 33 / 39 (85%) | 44 of 48, T4.73, 35 | 8 / 12, 10 | 10 / 26 (38%) | 18 - 25 - 4 |

What the tables say:

- **`engines` moves its number.** The three four-mana doublers are cast in
  92% of the games they are seen in, against 48%, and sit affordable in
  hand for 0.6 turns per sighting instead of 2.9. With all three fixes:
  96% and 81% (Batch 1), 85% and 84% (Current, against 55%).
- **`commander` moves its number.** Alone: cast in 42 of 48 games against
  33, on turn 4.64 on average against 6.24, by turn 5 in 30 games against
  13. With all three fixes: 44 and 42 of 48 games, turn 4.5 and 4.6, by
  turn 5 in 35 and 33 games. On its own it takes the doublers' mana (43%
  cast); together with `engines` both hold.
- **`paylife` moves its number, from nothing to something.** With stock
  decisions Phyrexian Processor was never cast (0 of 14 sightings in the
  two off arms). In the six arms with the fix on it was cast in 26 of 53
  sightings and activated 23 times. It is a four-mana artifact in the
  same queue as everything else, so it is still held half the time.
- **Protection is still held.** Cast in 26 of 50 sightings (52%) in the
  two off arms and in 56 of 128 (44%) in the four "all three" arms; the
  AI did not start throwing it away.
- **Win rate, as a sanity check only.** Batch 1: 19 won - 19 lost with
  stock decisions, 21 - 21 with the fixes on every seat, 25 - 20 with the
  fixes on this deck only. Current: 17 - 28, then 17 - 22 and 18 - 25.
  Nothing regressed; the differences are inside what 48 games can show
  (near-identical arms in consecutive runs differed by up to 5 wins).
- Mana left unused per turn does not change (between 0.4 and 1.1 on turns
  4-6 in every arm): the fixes re-order spending, they do not find more
  mana.

A/B demonstration on the improved AI (`sim-compare`, the owner's pair,
two pods of 40 games, fixes on every seat; CI run `50598643695`, commit
`e3fe382`): **Current 24 - 32 Batch 1** over 73 games. The two flow
reports beside it: Current -- 24 won, 37 lost, 10 stopped by the time
limit, commander first cast on turn 4.25 in 63 of 73 games; Batch 1 -- 26
won, 36 lost, 10 stopped, commander on turn 4.66 in 67 of 73 games.
`commander-compare` credits a stopped game by its existing policy, which
is why its totals are higher than the flow reports' won counts. The same
pair on stock Forge the same day (run `50586756376`): Current 25 - 24
Batch 1 over 79 games. Read neither as a verdict: three earlier compares
of this pair on earlier versions of the fixes gave 27 - 26, 27 - 23 and
31 - 18 for Current. A margin of that size, in either direction, is what
this pair produces from one run to the next.

### `combo` (0008): experimental, not adopted

Written 2026-12-28 for two combo decks (Green Gobby, Chatterfang). The
decision log showed their key cards were never cast: some are marked
`AI:RemoveDeck:All` in Forge's card scripts and are filtered out before
the AI is asked, others (sacrifice outlets) are refused by the AI's "a
sacrifice is a loss" rule.

With `-Dcb.ai=combo` (`COMMANDER_BUILDER_FORGE_AI=combo`, or added to a
list such as `engines,commander,paylife,combo`):

- Three kinds of `AI:RemoveDeck:All` card stay among the candidate plays:
  an own-library tutor with no target, a draw-then-discard spell, a
  creature with a "sacrifice a creature:" ability.
- A "sacrifice a creature:" outlet is used in the AI's own main phase
  when the tokens alone are lethal through a drain payoff, as a trial
  once a turn with three or more tokens, once a turn when the creature
  given up would come back as a token, or when the sacrifice draws or
  tutors (an ability once a turn).
- A further sacrifice in the same turn needs proof: the number of tokens
  must not have dropped after the one before. A real loop (Pitiless
  Plunderer next to Chatterfang) keeps that number and runs on; a "dies:
  create a token" engine that is no loop costs one sacrifice a turn and
  stops. (Before 2027-01-01 any such trigger was read as a loop and the
  board was sacrificed.)
- What counts is read from the game, not from the words alone. A payoff
  counts only when it would trigger for the very card given up and does
  not leave tokens out ("whenever a nontoken creature you control dies"
  is protected as a payoff but no token is sacrificed for it). A refill
  counts only when its trigger takes every creature of the AI: a limit
  such as nontoken, non-Spirit, black or Human means the new token would
  not trigger it again.
- A token is sacrificed first; never the commander, a payoff, an outlet,
  a "dies: create a token" creature, or a permanent whose replacement
  effect multiplies tokens, counters, life or mana (Chatterfang in the
  99). When only such pieces are left the fix has no opinion.
- Limits, checked on every call. No opinion (the effect's own stock rule
  decides) when paying life would leave less than 10; when the cards the
  sacrifice makes the AI draw (the ability's own draw and the draws of
  its "dies" triggers) would leave fewer than 10 in the library; when
  the draw depends on the creature given up (Shadowheart, Felothar),
  because the fix gives up the least valuable one. A loop that costs
  cards or life is run only when library and life last until the last
  opponent is dead (life the drain gives back is counted); otherwise it
  is not started. At most 300 sacrifices a turn.

The rules added on 2027-01-01 were compiled and read against the card
scripts; no game has been played with them. The measurement below is of
the version before them.

Measured locally, 8 games per arm, same seeds: the AI cast and used the
cards (Faithless Looting 3 of 4 seen against 0 of 2; in a test list
stacked with the pieces Viscera Seer 3 of 3 cast and 11 activations
against none), no exception in any log, and neither deck won more. Eight
games cannot show a win-rate change in either direction, the drain
payoffs themselves are still held in hand, and the altars (mana
abilities) are not used for loops. Not part of `1` until a larger run
shows a gain.


### `plan` (0007): experimental, not adopted

The stock AI takes the first play it approves of, in "highest cost
first" order. `plan` lets it choose a set of plays for the turn's mana in
its own main phases (same candidates, same verdicts, no extra mana). It
was built to get Halo Fountain, Seedborn Muse and Angelic Accord cast,
which the three adopted fixes do not.

Since 2027-01-01 a set is accepted only when the AI's sources can pay
for all of its members together, colours included (the members' costs
are added and put to Forge's payment code as one cost); the best four
sets by value are tried and after that the stock choice stands. Before,
a set only had to fit one number of mana, so two green spells could
displace a white one on two Forests and two Plains and strand the mana.
A stock choice that is not a permanent (removal before combat, a pump)
is now part of every set; only a permanent may be put off. The
measurement below is of the version before this change; the change was
compiled, not played.

Measured in `sim-ai.yml` run 8 (`50681966268`, 2026-12-20, game clock
300 s): same jar, deck, filler seats and seeds; 48 games per arm.
Doublers are Anointed Procession, Parallel Lives and Doubling Season;
"held" is turns held while affordable.

| Batch 1 | stock | three fixes | `plan` alone | three + `plan` |
|---|---|---|---|---|
| Won - lost - stopped | 22-18-8 | 25-18-5 | 22-25-1 | 24-18-6 |
| Commander cast (games of 48), avg first turn | 36, 5.89 | 43, 4.60 | 29, 6.90 | 43, 4.72 |
| Doublers cast / seen, held | 14/23, 57 | 25/29, 35 | 22/30, 58 | 23/29, 22 |
| Halo Fountain cast / seen, held | 10/14, 32 | 8/11, 17 | 6/7, 5 | 6/9, 6 |
| Seedborn Muse cast / seen, held | 6/7, 19 | 5/10, 33 | 3/4, 5 | 7/11, 24 |
| Angelic Accord cast / seen, held | 2/7, 21 | 3/12, 42 | 13/14, 20 | 2/6, 22 |
| Unused mana, turns 4-6 | 0.90 | 0.65 | 0.78 | 0.53 |
| Trostani activations | 76 | 102 | 41 | 101 |

| Current | stock | three fixes | `plan` alone | three + `plan` |
|---|---|---|---|---|
| Won - lost - stopped | 13-34-1 | 16-29-3 | 26-22-0 | 20-26-2 |
| Commander cast (games of 48), avg first turn | 28, 5.68 | 41, 4.85 | 28, 5.96 | 42, 4.60 |
| Doublers cast / seen, held | 10/22, 83 | 27/32, 32 | 16/21, 25 | 20/23, 9 |
| Halo Fountain cast / seen, held | 5/10, 15 | 5/10, 29 | 10/12, 21 | 6/11, 18 |
| Seedborn Muse cast / seen, held | 5/12, 48 | 2/11, 27 | 3/8, 23 | 3/8, 29 |
| Unused mana, turns 4-6 | 0.83 | 0.80 | 0.97 | 0.95 |
| Trostani activations | 51 | 89 | 61 | 51 |

(Current does not run Angelic Accord.)

Reading, with single-card rows resting on 4-14 sightings:

- **Alone, `plan` does what it was built for and costs the commander.**
  Angelic Accord went from 2 of 7 cast to 13 of 14, and the three target
  cards were held far less. But Trostani was cast in 29 games instead of
  36 and two turns later, and on Batch 1 its activations fell from 76 to
  41: the planner spends the mana on a set of cheaper spells.
- **With the three fixes it adds little.** The three target cards pooled
  over both decks: 23 of 54 sightings cast with the three fixes, 24 of 45
  with all four; turns held per sighting 2.7 against 2.2. Unused mana
  fell on Batch 1 (0.65 to 0.53) and rose on Current (0.80 to 0.95).
  Trostani activations on Current fell from 89 to 51.
- **Win rate:** nothing 48 games can show.

That is not a gain without a regression, so `plan` is not part of `1`
and the A/B lanes do not use it. It stays in the jar, off unless named
(`COMMANDER_BUILDER_FORGE_AI=engines,commander,paylife,plan`), because
it is the only change so far that gets Angelic Accord cast. A version
that never displaces the commander or the mana for its activation is
the obvious next attempt; it has not been built.

### Tried and dropped

Each of these was built, measured as its own arm and removed.

- **"A copy ability waits for the second main phase"** (Trostani's
  populate was seen taking the mana of held permanents; CI run
  `50581209708`). It did what it said -- spells cast per turn on turns
  6-8 rose from 1.10 / 1.09 / 1.13 to 1.27 / 1.36 / 1.38 -- but the
  commander's populate activations fell from 53 to 11 in 48 games: with
  the ability asked after the spells, the mana was rarely left. Populate
  is this deck's engine, so the patch made the sim test the deck worse.
- **"Lasting artifacts and enchantments earlier"** (+2 in the play order
  for non-creature permanents with an ability; same run). Alone it
  shortened the holding of those cards (2.2 to 1.3 affordable turns per
  sighting) but did not raise how often they were cast (63% to 62% of
  the games they were seen in), and together with the other fixes it
  moved neither (59%, 2.1).
- **"Token abilities in the AI's own second main phase"**, first for
  untap costs only (Halo Fountain), then for every token-making activated
  ability (CI runs `50586756481`, `50590393583`). Stock keeps such an
  ability for an opponent's combat. For Halo Fountain the rule bought
  nothing: 11 and 12 activations in 48 games with stock decisions (two
  runs), 11 with the rule, and over the four combined arms 18 with the rule against
  36 and 35 without it (the mana went elsewhere); a two-deck test with
  twelve Halo Fountains agreed (22 token activations against 18, 70
  draws against 53, 20 games per arm). For Phyrexian Processor it
  mattered: one activation per cast with the rule against one in five
  without. So the general rule was dropped and the part that earned its
  place lives in `paylife`, limited to permanents the AI paid life for.

What the fixes do not do: make the AI cast a cheap card while it holds a
dearer one it can afford (Halo Fountain, Angelic Accord and Seedborn Muse
are still cast late), plan toward Halo Fountain's win mode, hold populate
for an end step, or find more mana.

## The `AiDecision:` line (schema `v` = 1)

One line per game turn, phase, play and verdict, for every AI player
(on other players' turns: one per turn, play and verdict).

| Field | Meaning |
|---|---|
| `turn`, `phase`, `own_turn` | Forge's global turn counter, the phase, and whether it was the player's own turn |
| `player` | `Ai(N)-<deck>` |
| `card`, `id` | The play's host card |
| `kind`, `api` | `spell` or `ability`, and Forge's effect type (`PermanentNoncreature`, `Token`, ...) |
| `verdict` | Forge's `AiPlayDecision`: `WillPlay`, or the reason not (`CantAfford`, `CantPlayAi`, `WaitForMain2`, `MissingNeededCards`, ...) |

When a game produced more than 20,000 lines the rest are dropped and the
game's block ends with `AiDecision: {"v":1,"truncated":true,"kept":20000}`
(no `player` field; `commander-flow` skips it).

A card with no line on a turn was not reached: a play earlier in the
order was approved first. `commander-flow` prints the verdict counts for
the cards it lists as held.

## The `Flow:` line (schema `v` = 1)

One line per turn, for the player whose turn it was:

| Field | Meaning |
|---|---|
| `game`, `turn`, `player` | Game index in the run, Forge's global turn counter, `Ai(N)-<deck>` |
| `end` | `turn_end`, `game_over` (game stopped mid-turn) or `next_turn` (turn cut short) |
| `land_played`, `lands_played` | First land played this turn (or `null`), and how many |
| `land_id`, `land_front` | With a land played: its card id, and, only when it was played under another face (the land side of a modal double-faced card), the front name it has in the hand and in the decklist |
| `casts` | Spells cast on the player's own turn: `name`, `id`, `mv`, `paid` (mana actually paid), `commander`, and `front` only when the spell was cast under another face than the one in the decklist (a back face, an adventure, one half of a split card) |
| `abilities` | Activated abilities that used the stack on the own turn: `name`, `paid`. Mana abilities are not included |
| `mana_spent` | Mana paid for spells and abilities on the own turn |
| `off_turn_casts`, `off_turn_mana` | The same for other players' turns since this player's previous line |
| `to_hand` | Cards that reached the hand since the previous line (`name`, `id`, `from` zone). The first line of a game includes every hand dealt, mulligans too |
| `hand`, `hand_cards`, `lands_in_hand` | Hand at the start of cleanup, before the discard: size, each card's `name`/`id`/`mv`/`land`, and the land count |
| `hand_end` | Hand size after cleanup |
| `drawn` | Cards drawn this turn (Forge's own counter) |
| `lands`, `untapped_lands` | Lands on the battlefield at cleanup, and how many were untapped |
| `mana_available` | Forge AI's estimate of everything the player's permanents could produce, tapped or not. It over-counts conditional producers (a creature that makes 4 mana only under a condition counts as 4) |
| `mana_unused` | The same estimate restricted to sources still usable at cleanup: mana left on the table |
| `permanents`, `creatures`, `library`, `life` | Board and resources at cleanup |
| `commanders` | Each commander's `name`, times cast (`casts`) and current `zone` |

## Building

CI: `.github/workflows/forge-build.yml` calls the composite action
`.github/actions/patched-forge`, which clones the tag, applies
`*.patch` in name order with `git apply`, builds only the desktop jar
(`mvn -pl forge-gui-desktop -am package -DskipTests`; no mobile, android,
ios or installer modules) and caches the result keyed on the tag plus the
hash of the patch files. A cold build takes about two minutes on a GitHub
runner; a cache hit skips the clone and the build.

By hand (JDK 17+, Maven 3.8.1+, about 3 minutes after dependencies are
downloaded):

```
git clone --depth 1 --branch "$(tr -d '[:space:]' < forge-patches/UPSTREAM_TAG)" https://github.com/Card-Forge/forge forge-src
for p in forge-patches/*.patch; do git -C forge-src apply "$PWD/$p"; done
(cd forge-src && mvn -B -ntp -pl forge-gui-desktop -am package -DskipTests)
mkdir -p vendor/forge-patched
cp forge-src/forge-gui-desktop/target/forge-gui-desktop-*-jar-with-dependencies.jar vendor/forge-patched/
cp -r forge-src/forge-gui/res vendor/forge-patched/res
cp forge-src/LICENSE vendor/forge-patched/LICENSE
cp forge-patches/README.md vendor/forge-patched/PATCHED-FORGE-README.md
mkdir -p vendor/forge-patched/forge-patches
cp forge-patches/*.patch forge-patches/UPSTREAM_TAG vendor/forge-patched/forge-patches/
```

The jar must sit beside the `res/` of the same tag: Forge loads card
scripts from its working directory.

## Using it

```
export COMMANDER_BUILDER_FORGE_JAR=vendor/forge-patched/forge-gui-desktop-2.0.16-jar-with-dependencies.jar
export COMMANDER_BUILDER_FORGE_FLOW=1
export COMMANDER_BUILDER_FORGE_AI=1        # optional: the AI fixes
export COMMANDER_BUILDER_KEEP_GAME_LOGS=1   # keep the raw logs
# ... run sims as usual, then:
commander-flow <game logs...> --deck-file "<deck>.dck" --forge-res vendor/forge-patched/res
```

Decks must be in `vendor/forge-patched/userdata/decks/commander/`, because
the jar's directory becomes Forge's working directory.

### A/B compares on the patched build

`commander-compare` keeps the pair, the filler pool and its report under
`vendor/forge/userdata`, so for a compare the patched build has to BE
`vendor/forge` (copy the jar and `res/` there, or build into it); a jar
override that points elsewhere is refused with that explanation. Then:

```
export COMMANDER_BUILDER_FORGE_JAR=vendor/forge/forge-gui-desktop-2.0.16-jar-with-dependencies.jar
export COMMANDER_BUILDER_FORGE_FLOW=1
export COMMANDER_BUILDER_FORGE_AI=1
commander-compare --old "<old>.dck" --new "<new>.dck" --bracket 3 --games 40
```

The first line changes nothing about which jar runs (it is the one in
`vendor/forge` either way); it is what tells the knowledge log that these
games were piloted by the patched build, so they are stamped
`patched+ai` and stay apart from stock results.

With flow logging on, the per-game logs are kept (as with `--keep-logs`)
and a `commander-flow` report for each version is printed after the A/B
summary. In CI, an entry of `sims/requests.json` with `"forge": "patched"`
(and `"ai": "1"`) makes `sim-compare.yml` do exactly this; entries without
it run on stock Forge as before.

A concurrent profile directory (`vendor/forge2`...) used with a jar
override and no `res/` of its own gets a link to the override's `res/`.
One that has its own keeps it, with one warning: the patches change Java
only, so the scripts of the same Forge version are the same files.

### Measuring an AI change

`.github/workflows/sim-ai.yml` plays 48 seeded games per arm with
`.github/actions/patched-forge/flow_arm.py`: same jar, deck, filler seats
and seeds, the arms differing only in `COMMANDER_BUILDER_FORGE_AI`. Each
job prints the flow report and one `ARM-SUMMARY {json}` line. A new AI
patch belongs in that matrix as a single-fix arm before it ships.

## Moving to a newer upstream tag

Change `UPSTREAM_TAG`, push, and read the `forge-build` lane. `0001` and
the new file of `0003` cannot conflict. `0002`-`0006` touch small hunks of
`SimulateMatch.simulateSingleMatch`, `AiController` (the candidate loop and
the `AI:RemoveDeck` filter), `ComputerUtilAbility.SortKey`,
`ComputerUtil.castPermanentInMain1`, `TokenAi.checkPhaseRestrictions` and
`AiCostDecision.visit(CostPayLife)`. If one stops applying, re-make its
insertion by hand on the new tag and regenerate that diff with `git diff`;
then re-run `sim-ai.yml`, because an upstream AI change can make a fix
unnecessary or wrong.
