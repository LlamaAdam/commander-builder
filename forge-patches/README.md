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
  both next to the jar).

## Why

Stock Forge's headless `sim` log already carries land plays, casts,
activations, combat and life changes. It does not carry what the deck's
hand looked like, how much mana went unused, which lands were held, or
when a card was drawn. Those are what "where does the deck stall" needs.

## The series

| Patch | Touches | What it does |
|---|---|---|
| `0001-sim-flow-logger.patch` | new `forge-gui-desktop/.../forge/view/FlowLogger.java` | Event-bus subscriber that builds one `Flow: {json}` record per turn for the turn's owner. Reads game state only; never changes it. |
| `0002-sim-attach-flow-logger.patch` | `forge-gui-desktop/.../forge/view/SimulateMatch.java` (8 added lines) | Attaches the logger to each simulated game when `-Dcb.flow=1` is set and prints its lines after the game log, before `Game Result:`. |
| `0003-ai-decision-log-and-fix-switch.patch` | new `forge-ai/.../forge/ai/CbAi.java`, one line in `AiController`, four in `SimulateMatch` | With `-Dcb.flow=1`: one `AiDecision: {json}` line for every verdict the AI gives on a considered play. Also holds the switch (`-Dcb.ai`) the later patches ask. Changes no decision. |
| `0004-ai-cast-doublers-first.patch` | `CbAi`, `ComputerUtilAbility.SortKey`, `ComputerUtil.castPermanentInMain1` | Fix `engines`: token / counter / life / mana doublers are cast before other spells and in the first main phase. |
| `0005-ai-cast-commander-first.patch` | `CbAi`, `ComputerUtilAbility.SortKey`, `ComputerUtil.castPermanentInMain1` | Fix `commander`: the commander, cast from the command zone, goes before other spells of up to three more mana and may be cast in the first main phase. |
| `0006-ai-token-abilities-in-main2.patch` | `TokenAi.checkPhaseRestrictions` | Fix `main2token`: token-making activated abilities may be used in the AI's own second main phase. |
| `0007-ai-pay-life-on-entry.patch` | `CbAi`, `AiCostDecision`, `AiController`, `ComputerUtilAbility.SortKey` | Fix `paylife`: "as this enters, pay any amount of life" gets an amount, and such cards are no longer skipped as unplayable. |

Without `-Dcb.flow=1` nothing is registered and the output is the stock
output (the build lane proves this with a second game: zero `Flow:` lines).
Without `-Dcb.ai` every AI decision is the stock decision: each changed
line asks `CbAi.fix("<name>", player)` first.

## The AI fixes (0004-0007), and how to switch them

Off by default. They are separate from the logging flag so that ONE jar
can play "logging only" (the baseline) and "logging plus fixes": that is
what makes a before/after honest.

| Setting | Effect |
|---|---|
| `-Dcb.ai=1` / `COMMANDER_BUILDER_FORGE_AI=1` | all fixes on |
| `-Dcb.ai=engines,commander` / `COMMANDER_BUILDER_FORGE_AI=engines,commander` | only the named fixes (`engines`, `commander`, `main2token`, `paylife`) |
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
| Halo Fountain | Cast: outranked as a three-drop. Used: `TokenAi.checkPhaseRestrictions` refuses a token ability without haste for the AI's whole own turn. | use: `main2token`; cast: not addressed |
| Phyrexian Processor | Script flag `AI:RemoveDeck:All`: `AiController.getSpellAbilityToPlay` drops the card from the candidates. The flag exists because `AiCostDecision.visit(CostPayLife)` pays X = 0 life, which makes 0/0 tokens. | `paylife` (+ `main2token` to use it) |
| Second Harvest | Not held by mistake. `CopyPermanentAi` (`AILogic$ DuplicatePerms`) answers `MissingNeededCards` until the AI controls two tokens, then casts it at the first chance, in any phase. | nothing to fix |
| Seedborn Muse, Angelic Accord | No refusal. Five and four mana in a hand that usually holds something dearer; the mana was spent on other spells (about 0.8 mana per turn goes unused on turns 4-6). | not addressed; see "Tried and dropped" |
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

### `main2token` (0006)

Stock keeps an instant-speed token ability for an opponent's combat (a
surprise blocker). In practice the AI has tapped out by then, so a
"{4}, {T}: create a token" artifact is cast and then almost never used.
With the fix the ability may be activated in the AI's own second main
phase, where it competes with the spells in hand for the mana like any
other play. Forge's 80% roll per consideration
(`TOKEN_GENERATION_ABILITY_CHANCE`) still applies.

### `paylife` (0007)

For a card whose "as this enters" replacement has the cost `PayLife<X>`
(Phyrexian Processor, Minion of the Wastes) the AI pays a third of its
life, never going below 10 life, and the card is exempt from the
`AI:RemoveDeck:All` filter while the fix is on. The card script is not
changed, so with the fix off the stock behaviour (never cast) is intact.
This one is specific to a card pattern by nature: two cards in the whole
card pool use it (a third, Nameless Race, caps the amount and is left to
the stock AI).

### Proof: before / after from real games

Instrument: `commander-flow` on seeded games. 48 games per arm, the
owner's Batch 1 deck against the three filler seats `sim-flow.yml` uses,
same jar and same six seeds in every arm; the arms differ only in
`-Dcb.ai`. "Held" is turns a card sat in hand while Forge's mana estimate
said it was affordable (the estimate over-counts some producers, so it
errs high in every arm alike). Per-card rows rest on 5-15 sightings and
are noisy; the pooled rows are the ones to read.

Run 1 (CI run `50581209708`, commit `e84ccd7`, fixes on all four seats):

| Arm (Batch 1 deck) | The three 4-mana doublers: cast / seen, held per sighting | All seven doublers: cast / seen | Commander: games cast, avg first turn | Protection spells: cast / seen | Wins |
|---|---|---|---|---|---|
| off (stock decisions) | 13 / 26 (50%), 2.5 | 43 / 63 (68%) | 34 of 48, T5.76 | 16 / 31 | 27 |
| `engines` alone | 27 / 30 (90%), 0.6 | 56 / 68 (82%) | 28 of 48, T5.96 | 18 / 37 | 27 |
| `commander` alone | 12 / 35 (34%), 3.1 | 36 / 73 (49%) | 39 of 48, T5.18 | 16 / 30 | 20 |

The same on the owner's Current deck, all fixes of run 1 against off:
doublers 31 / 32 cast (97%) against 10 / 21 (48%); commander cast in 39
of 48 games against 27.

RUN2-PLACEHOLDER

### Tried and dropped

Measured in CI run `50581209708` (48 games per arm, Batch 1 deck), each as
a single-fix arm against the same jar and seeds:

- **"A copy ability waits for the second main phase"** (Trostani's
  populate was seen taking the mana of held permanents). It did what it
  said -- spells cast per turn on turns 6-8 rose from 1.10 / 1.09 / 1.13 to
  1.27 / 1.36 / 1.38 -- but the commander's populate activations fell
  from 53 to 11 in 48 games: with the ability asked after the spells, the
  mana was rarely left. Populate is this deck's engine, so the patch made
  the sim test the deck worse. Dropped; `engines` already puts the
  doublers ahead of the populate activation.
- **"Lasting artifacts and enchantments earlier"** (+2 in the play order
  for non-creature permanents with an ability). Alone it shortened the
  holding of those cards (2.2 to 1.3 affordable turns per sighting) but
  did not raise how often they were cast (63% to 62% of the games they
  were seen in), and together with the other fixes it moved neither
  (59%, 2.1). Dropped.
- **Halo Fountain's token mode only** (untap-cost abilities in the second
  main phase). In a two-deck test with twelve Halo Fountains (20 games per
  arm, same seed) the number of token activations did not change (22
  against 20): the fix only moved them from the opponent's combat to the
  AI's own turn. It was replaced by the general `main2token` rule, which
  does change a number (see the table).

What the fixes do not do: plan toward Halo Fountain's win mode (it fired
by accident in 2 of 20 two-deck games), hold populate for an end step, or
make the AI cast more cards than its mana allows. A cheap card in a hand
full of dearer ones is still cast late.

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
| `casts` | Spells cast on the player's own turn: `name`, `id`, `mv`, `paid` (mana actually paid), `commander` |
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
git clone --depth 1 --branch "$(cat forge-patches/UPSTREAM_TAG)" https://github.com/Card-Forge/forge forge-src
for p in forge-patches/*.patch; do git -C forge-src apply "$PWD/$p"; done
(cd forge-src && mvn -B -ntp -pl forge-gui-desktop -am package -DskipTests)
mkdir -p vendor/forge-patched
cp forge-src/forge-gui-desktop/target/forge-gui-desktop-*-jar-with-dependencies.jar vendor/forge-patched/
cp -r forge-src/forge-gui/res vendor/forge-patched/res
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
override gets a link to the override's `res/`; one that already has a
different `res/` is refused rather than run with mismatched scripts.

### Measuring an AI change

`.github/workflows/sim-ai.yml` plays 48 seeded games per arm with
`.github/actions/patched-forge/flow_arm.py`: same jar, deck, filler seats
and seeds, the arms differing only in `COMMANDER_BUILDER_FORGE_AI`. Each
job prints the flow report and one `ARM-SUMMARY {json}` line. A new AI
patch belongs in that matrix as a single-fix arm before it ships.

## Moving to a newer upstream tag

Change `UPSTREAM_TAG`, push, and read the `forge-build` lane. `0001` and
the new file of `0003` cannot conflict. `0002`-`0007` touch small hunks of
`SimulateMatch.simulateSingleMatch`, `AiController` (the candidate loop and
the `AI:RemoveDeck` filter), `ComputerUtilAbility.SortKey`,
`ComputerUtil.castPermanentInMain1`, `TokenAi.checkPhaseRestrictions` and
`AiCostDecision.visit(CostPayLife)`. If one stops applying, re-make its
insertion by hand on the new tag and regenerate that diff with `git diff`;
then re-run `sim-ai.yml`, because an upstream AI change can make a fix
unnecessary or wrong.
