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

Without `-Dcb.flow=1` nothing is registered and the output is the stock
output (the build lane proves this with a second game: zero `Flow:` lines).

No AI behaviour is changed by this series. See
`docs/forge-ai-populate-halo-fountain.md` for what the AI does with the
two mechanics that were investigated and why no AI patch ships.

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
export COMMANDER_BUILDER_KEEP_GAME_LOGS=1   # keep the raw logs
# ... run sims as usual, then:
commander-flow <game logs...> --deck-file "<deck>.dck" --forge-res vendor/forge-patched/res
```

Decks must be in `vendor/forge-patched/userdata/decks/commander/`, because
the jar's directory becomes Forge's working directory.

## Moving to a newer upstream tag

Change `UPSTREAM_TAG`, push, and read the `forge-build` lane. `0001` adds a
new file and cannot conflict; `0002` touches two small hunks of
`SimulateMatch.simulateSingleMatch`. If it stops applying, re-make the two
insertions by hand and regenerate the diff with `git diff`.
