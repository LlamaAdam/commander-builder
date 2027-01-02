# Changelog

All notable changes to this project will be documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) loosely; semver
applies once we tag a 1.0.

## [Unreleased]

### 2027-01-01 - round 5: whole-codebase review and the owner's rulings

A nine-area review of everything at `fbde8e1` (sim pipeline, advisor,
propose loop, rules, data clients, web backend, web page, deck builder
and maths, Forge patches and scripts) found 3 critical, 53 high, 83
medium and 72 low issues. This round fixes them. Sim results recorded
before it should not be compared with results after it: see "era 6".

Sims (the three critical ones first)

- Forge prints "An unsupported card was requested" on stderr; only
  stdout was scanned, so `unsupported_cards` was always empty. It is
  read now, and a refused card in a deck under test fails the run.
- A deck file whose name starts with `-` was read by Forge as an option
  and dropped, with every deck after it. It is passed as `./-name.dck`.
- Wins were matched on a deck's `Name=` line. Where that differs from
  the file name a winner could be recorded with 0 wins. Results are
  mapped by seat position.
- A run in which Forge loaded no deck fails with Forge's own message
  (was "done", 0 games). A game that crashed inside Forge is a draw with
  no credit (was a win). True draws are counted. When the clock stops a
  game, a player still at 40 life is no longer ignored.
- Forge is told where the decks are (`-D`), so the desktop app and a
  custom deck folder can run sims. A lock left by a killed process is
  taken over at once. Soak waits for its workers before it exits, and
  soak rows get the same significance test as every other verdict.
- `COMMANDER_BUILDER_FORGE_AI` is checked against the real fix names,
  and the pilot stamp records what the launched jar is.

Era 6

- Rows created from 2027-01-01 are measurement era 6, and only era 6
  verdicts are comparable. The training floor follows the comparable
  era. Runs scored in a credit mode are stamped era 4.

The owner's rulings (2027-01-01)

- Never cut: Sol Ring, Arcane Signet, Command Tower. Nothing else is
  protected by name. Lands are never cut candidates.
- Targets ramp 10, draw 12, removal 10, wipes 3, graveyard hate 1,
  lands 37; floors 8, 10, 8, 2, 1, 35. One table in `staples.py`; the
  builder, the advisor, the health grade and the swap guards read it. A
  cut is blocked at the floor, not the target.
- Draw is real card advantage: not looting, not scry, not cycling, not
  card selection (Impulse, Tainted Pact). Mind Stone, Commander's Sphere
  and Hedron Archive are ramp only.
- A card in 60%+ of a commander's decks is listed and recommended on
  every source and in every mode, and goes before manabase lands.
- An add that cannot be verified as a real, legal, on-colour card is
  refused.
- Moxfield paste text holds the commander and main deck only.
- On the page the bracket Override wins over the file-name tag; the
  unused "Moxfield user" setting is gone.
- The hook installer refuses to replace a different pre-commit hook
  unless `--force`.

Rules and card sorting

- One reader for a card's rules text (`card_text.py`): all faces,
  reminder text removed. Ward is not a counterspell, connive is not
  draw, extort is not a finisher; two-faced, adventure and split cards
  are sorted by what they say. 1,833 of 32,649 commander-legal cards
  change primary role.
- Pacifying Auras, bounce and tucks are removal; flicker is not.
  One-sided wipes are wipes; land destruction and Opposition Agent are
  not. Grist, the Hunger Tide is a legal commander.
- A card on the bundled ban list is banned even when its snapshot is
  older and says legal.

Advisor, proposer, revert

- Every path that writes a deck refuses a banned, off-colour or
  unresolvable add, and matches names by front face, apostrophe and
  accent. Model replies are validated; a cut-off reply falls back with a
  reason. Refusals are shown ("Refused by the deck rules").
- `commander-revert` never writes a file without `.dck` and never puts a
  rejected candidate over the live deck. `--version 0` is the original;
  `--undo-iteration N` restores the deck as it stood before N.
- A missing `--protect-from` file is an error on every strategy.

Deck builder and maths

- The builder counts lands by copies, trims by inclusion (was
  alphabetical), fills role quotas on the fallback path, keeps a
  colourless commander's utility lands and never swaps a spell for a
  land.
- Hybrid mana is payable by either colour; adventure and two-faced cards
  use the front cost; the goldfish shuffles after a land search; the
  consistency headline assumes a first-turn draw. A card-data outage
  grades N/A, never F.
- The statistics scripts join on both decks, use real t critical values
  and count finished games only.

Web app

- With `--host 0.0.0.0` only this PC is served unless `--allow-lan` is
  given; deck ids are checked before any file call. Closing the app
  stops Forge. Re-importing a deck is skipped unless refresh is asked
  for, and a refresh keeps a backup. The editor warns when the deck
  changed on disk.
- The page shows failed and timed-out pods, keeps a sim result when the
  dialog closes, keeps an audit when something is saved, says that
  "Kept" only writes the log, and offers "Save list to deck". Page text
  is plain ASCII.

Data, scripts, Forge patches, CI

- The card refresh tells a failed request from a 404, compares every
  face and legality, and walks the files it read. The secret scan reads
  the staged blob and renamed files. Deck writers are atomic and keep a
  backup. The combo data ships inside the package.
- Forge AI `combo` approves a loop only while it proves itself and stops
  before it decks or kills itself; `plan` checks its plays can be paid.
  Both stay experimental and off; no game has been played with the new
  logic and the patched jar is not rebuilt here.
- A pull request that changes `forge-patches/` applies and compiles the
  series. Scripts that write decks default to a dry run.

Checked with real Forge 2.0.16 (patched jar) on 2027-01-01: the
dash-named deck is seated and plays, a refused card is reported, and a
4-game comparison completes. Not exercised: a deck folder outside
Forge's own, a crashed game, a true draw, the browser specs.

### 2026-12-29 - popular cards missing from the deck

Owner rule: a card that 60% or more of the decks for a commander run
should be highly considered, and at least mentioned when the deck lacks
it.

- New `popular_missing.py`. Every audit now carries `popular_missing`:
  each card at 60%+ inclusion on the EDHREC commander page that is not in
  the deck, most played first, with its share, role, a Game Changer flag
  and whether the advisor also recommends it (with the reason when it
  does not: role already full, not owned). Basic lands
  are left out.
  Nothing shortens the list: not the add limit, the role-saturation
  guard, the universal-staple skip (a deck without Sol Ring is told so)
  or owned-only mode. It is filled for every advice source.
- Shown in the `commander-advise` text report ("Popular cards missing"),
  in its JSON (`popular_missing`, additive) and in the web audit panel.
- The EDHREC heuristic now reads the page's per-type sections (Creatures,
  Enchantments, ...) for 60%+ cards; before, only the short Top Cards
  list fed its adds. It lists 60%+ cards first, marks them `popular` in
  the evidence, and the add limit no longer trims them.
  They are extra to the limit, so synergy and trending picks keep their
  slots.

Follow-up the same day (owner: Arcane Signet at 80% going unrecommended
is a grading error). A 60%+ card is now always RECOMMENDED, not only
listed:

- the universal-staple skip no longer applies to a 60%+ card;
- the role-saturation guard no longer drops one;
- every advice source (heuristic, Claude, bracket peers) gets the 60%+
  cards it left out, placed first. Owned-only mode and the colour
  identity check still apply.

### 2026-12-28 - double-faced cards were missing from every sim

Sims run before this date played WITHOUT the double-faced cards of the
decks in them. Deck files named such a card `Front // Back`
(`1 Valakut Awakening // Valakut Stoneforge|ZNR|174`). Forge 2.0.12 and
2.0.16 know it by the front face only, log `An unsupported card was
requested: "Valakut Awakening // Valakut Stoneforge" from "ZNR".` and
load the deck without the card. Nothing read that line. 368 of the
owner's 506 deck files hold at least one such line (1,019 lines in all;
18 more files hold ` // ` only in real split cards or metadata, which
is fine).

What this means for stored results

- Every compare, match, A/B, improve, meta-test and soak result for a
  deck that held such a card is suspect: the deck that played was not the
  deck on disk. Modal lands (Valakut Awakening, Witch Enchanter, the
  Pathways), transform cards, adventure cards (Virtue of Courage) and
  flip cards were all left out; the deck drew from a shorter library.
- Green Gobby (`[USER] Green Gobby [B4].dck` and its v2) played with NO
  commander: its commander line was
  `1 Norman Osborn // Green Goblin|SPM|39`. It also lost Birgi, God of
  Storytelling. Its sim results say nothing about the deck.
- A swap that brought in a double-faced card was scored without that
  card ever being in the deck. "Not tested" rows for such a card are
  explained by this, not by the card.
- Filler seats were affected the same way, so pod results for decks with
  no double-faced card of their own were also played against thinner
  opponents.
- Results are not re-labelled automatically. Re-run what matters after
  the repair below.

Fixed

- New module `forge_names`: `forge_card_name(name, lookup)` gives the
  name Forge accepts. A `Front // Back` name whose Scryfall layout is
  not `split` becomes the front face (transform, modal double-faced,
  adventure, flip, prepare); a `split` card (Fire // Ice, aftermath,
  Rooms) keeps both halves, as Forge's own scripts do. With no card data
  the name is left as written and reported as unresolved, never guessed.
  Checked against the owner's library: all 237 distinct two-part names
  resolve, and "layout split" equals "Forge AlternateMode:Split" for
  every one of them.
- Every deck writer emits Forge names for all card sections: the
  Moxfield importers (`moxfield_import.card_line` / `to_dck`, which
  also carry the premade, EDHREC average-deck, pool, bulk, reference and
  popular-deck writers), `premade_import.repair_premade_text`,
  `archidekt_client._entry_name` (adventure, flip and other two-part
  names now go by card data), `import_formats.arena_to_dck`, the web
  paste box (`_normalize_pasted_deck`), `deck_builder._render_dck`,
  `_apply_swaps_to_dck` (so the proposer, improve, search probes,
  mint-v2 and the web swap flow), `iteration_loop`, `revert_to`, the web
  sim staging and `scripts/apply_bracket_swaps.py` (prints each
  `Forge name:` line it changes). A swapped deck also gets the lines it
  already held fixed.
- The web editor save (`PUT /api/deck_text`) writes Forge names and adds
  `forge_names: {changed: [{old, new}], unresolved: [...]}` to its
  response. A save that only renames such lines is not a mainboard
  change for the bracket-tag marker.
- Readers treat both forms as one card: deck differences
  (`compare_versions.diff_decks` / `diff_deck_text`,
  `knowledge_log.audit_card_diff`, the judge prompt's `changed_cards`),
  `sim_card_use.added_cards`, and `added_card_use`, which now also finds
  a card Forge logged under its other face (a modal land played as a
  land). `game_changers.is_game_changer` matches a `Front // Back` name
  by its front face. Legality, colour identity, bracket estimate, build
  shape, deck health and combos were run on 94 of the owner's decks
  (every `[USER]` deck that needs the repair and one in seven of the
  rest) in both forms and already gave the same answer.
- `commander-repair-forge-names` (also
  `python scripts/repair_dck_forge_names.py`): dry run by default, lists
  file, old line and new line; `--apply` rewrites only those lines, byte
  for byte otherwise (line endings, `|SET|num`, foil marker, quantities,
  comments, metadata), and keeps the original as `<file>.bak`
  (`<file>.bak.<UTC time>` when a `.bak` exists; the convention of
  `apply_bracket_swaps.py`, now `dck_utils.backup_path`). Takes a deck
  folder (default: the Forge deck folder); `--recursive` includes
  subfolders such as `_padded_v2`. Skips `TMP-PROBE` decks, backups and
  files that are not UTF-8; lists unresolved names; exits 1 when any
  remain. The `_pools` JSON files hold deck file names, not card names,
  and need no repair.
- Guard before a sim: `compare()`, `run_matchup()`, `run_ab_simulation()`
  and `run_gauntlet_simulation()` refuse to start when a compared deck
  holds a line Forge would drop, and name the repair command
  (`ForgeNameError` from the first two, a `failed` result with the
  message from the other two). A filler deck with such a line is warned
  about and the run goes on. Without card data for a name the run goes
  on with a warning.
  `commander-compare`, `commander-match` and `commander-iterate` print
  the message and exit 2; `commander-iterate --auto-propose` checks the
  baseline deck before the proposal is asked for and before the new
  deck file is written.
- After a sim: `An unsupported card was requested` is no longer ignored.
  `ComparisonReport.unsupported_cards` and `ABResult.unsupported_cards`
  (additive) list each refused card with the decks that hold it and
  whether one of them is a compared deck; `MatchupReport` gains
  `unsupported_detail` beside its raw `unsupported_cards`. A refused
  card of a compared deck prints a warning that the result is suspect;
  filler decks get a note. `ComparisonReport.forge_name_check` and
  `MatchupReport.forge_name_check` (additive) hold the pre-run findings.

Not done

- Forge's card scripts are not used as a second source for the layout;
  a two-part name with no local card data stays unresolved.
- Stored results are not marked. The knowledge log keeps its rows.
- The Moxfield push list now carries front-face names
  (`1 Norman Osborn (SPM) 39`); not tried against the site.

### 2026-12-28 - third fix round: card cache and Moxfield lookup

- `find_top_liked_deck_for_commander` (behind commander-meta-test) never
  found a deck: live Moxfield search rows carry no commander names and the
  lookup required one. It now checks the fetched deck's commanders board.
  The hand-written search rows in the tests are replaced by a replay of a
  captured search (`moxfield_top_liked_hakbal_2026-12-28.json.gz`).
- `commander-oracle-refresh` replaces a short card record (the old
  seven-field shape with no layout, legalities or power) with the full
  card. 26,024 of 33,971 files in the shared cache were short; the cache
  was refreshed from the bulk file on 2026-12-28.

### 2026-12-28 - third fix round: compare pods, flicker, meta-test output

- `compare()` never runs two Forge processes in one profile. With one
  Forge profile on the host, or a caller-configured runner, a
  `parallel=True` run used to start all its pods at once inside that
  profile; they now run one after another under the profile lock and
  stop early like the sequential path. Each pod keeps its own
  `forge.log` tail (the "tail unavailable" marker is gone). Hosts with
  a profile per worker run their pods at the same time, as before.
- `classify_role` no longer calls a flicker removal: an exile that
  returns the same card to the battlefield, in the same sentence
  (Eldrazi Displacer) or the next one (Flickerwisp, Phelia, The Eternal
  Wanderer, Disorder in the Court), answers nothing. This matches the
  interaction rows. Still removal: a return on a leaves-the-battlefield
  trigger (Oblivion Ring, Fiend Hunter, Journey to Nowhere), "until
  this leaves the battlefield" (Banishing Light, Grasp of Fate) and a
  return that depends on a condition (Parting Gust). Of Scryfall's
  removal pool the tag now reads 421 of 684 (423 before: Eldrazi
  Confluence and The Eternal Wanderer were counted for their flicker).
- `commander-meta-test` with more than one worker prints each
  comparison's console output in one piece when that comparison ends;
  the lines of comparisons running at the same time used to come out
  mixed. New module `task_output` (a per-thread stdout router; stderr
  is not held back).

### 2026-12-28 - second fix round (everything outside the sim runner)

Owner decisions (2026-12-28)

- Measurement era 5 (finished games only) is the comparable era:
  `MIN_COMPARABLE_VERDICT_ERA = 5`. Older verdicts stay stored and leave
  the comparable figure until the deck is re-run.
- A mana artifact that draws without being sacrificed is draw (The Great
  Henge, Coveted Jewel, Dragon's Hoard). A rock cashed in once for a card
  (Mind Stone, Commander's Sphere, Hedron Archive) stays ramp.
- The twelve snapshots in the shared card cache that held a token were
  re-fetched. `commander-oracle-refresh` now replaces a stored token even
  when its text matches the card (Ornithopter, Kobolds of Kher Keep).

Rules and categories

- A legendary Vehicle or Spacecraft with power and toughness can be a
  commander; a short snapshot reads as unverified.
- The goldfish casts both commanders of a pair; decks with one commander
  give the same output as before.
- "Exile another / up to N target ..." removal (Oblivion Ring, Grasp of
  Fate, Skyclave Apparition) is counted in the interaction rows; flicker
  effects are kept out.

Deck writing and lists

- Temporary probe decks are hidden from every deck list through one
  helper, and leftovers older than six hours are swept.
- A basic land is never written in place of a card that is not a land
  (swap writer, audit preview, `apply_bracket_swaps.py`). The detune
  experiment stamps `BasicsPadded=` and never writes over a v2: it is the
  likely source of the padded v2 lists.
- The soak locks the Forge profiles it uses.

Speed (same results, measured): category memo, `SpecChecker` tags, YAML
parse memo, combo index by card name, knowledge-log setup on the caller's
connection, lighter imports, opening-hand simulation, cut candidates.

Windows: the seven tests that failed only on Windows pass. Two were real
bugs (the instance lock hid its own pid; the bracket audit listed decks in
a different order than on Linux). `.gitattributes` pins the swap ledger
fixture to LF.

Output: printed, written and returned text is plain ASCII, enforced by
`tests/test_ascii_output.py` with an allow-list for card data and parsing.
`JUDGE_PROMPT_VERSION` moved to `2026-12-28.r4-ascii` because the prompt
bytes changed.

### 2026-12-28 - sims: second review round (correctness and speed)

Scoring is unchanged throughout: finished games only, a game Forge's
clock stopped is a draw with no credit, a crashed Forge call is never
salvaged. JSON changes are additive.

**Correctness**

- A salvaged pod (timeout, intra-pod abort) counts its games for every
  deck seated in it. The rebuilt Match Result line names only the seats
  that won, so `compare()` gave a compared deck with no win a game count
  of 0 and `run_match` left winless opponents out of the per-opponent
  record.
- `compare()` holds the Forge profile lock on its sequential and
  shared-profile paths too (only the isolated parallel path did). A busy
  profile raises `ProfileLockError`; with no runner injected the run
  moves to a free profile.
- Printed strings of `compare_versions`, `run_match`, `meta_test` and
  `pool_curator` are plain ASCII (18 held an em dash); a test pins it
  for the six sim modules.

**Speed**

- `run_ab_simulation` with no runner (commander-improve, the proposer,
  the bandit, the calibration script) splits its games over the free
  Forge profiles through `run_ab_parallel`, one locked profile per
  worker. With one free profile, one game, `parallel=False` or
  `COMMANDER_BUILDER_AB_SERIAL=1` the games run one after another in one
  locked free profile; with every profile busy the result is `failed`
  ("all locked") instead of a run in a busy profile. An explicit runner
  (the soak) is untouched.
- Stall watchdog: a streamed sim of several games that prints nothing
  for one game's budget (Forge clock + 60 s) is killed and treated as a
  timeout, instead of holding its profile for games * 360 s.
  `COMMANDER_BUILDER_FORGE_STALL` sets the seconds, 0 switches it off.
- A compare pod goes on after a game that timed out: the hung game is
  dropped, the remaining games run in a new Forge call, three timeouts
  in a row stop the pod. Pod dicts gain `games_requested`, `timeouts`,
  `stopped_on_timeouts`, `forge_calls`, `continuation_error`.
- `run_match` (pods), `pool_curator` (smoke and qualifier pods) and
  `commander-meta-test` (one comparison per reference; `--workers 1`
  for the old order) use the free profiles, one locked profile per
  worker. Reports are built in the planned order.

**Not done**

- Fixed-size game chunks inside a healthy pod, and running one pod's
  games on several profiles at once (audit P5): the intra-pod abort and
  the cross-pod lead assume one pod plays its games in order.
- `scripts/soak_pool.py` still takes no profile locks, so a runner-less
  A/B, a compare or a meta-test started during a soak sees the soak's
  profiles as free.
- `compare()`'s shared-profile parallel fallback (one profile on the
  host, or a caller-configured runner) still runs its pods at once in
  that one profile, as before. (Fixed in the third round, above.)
- `sim_outcomes.pod_outcome_line` (not a sim-lane file) still prints an
  em dash.

### 2026-12-28 — correctness review of the changes since July: fixes

A review of everything changed since `5dbb1f9` (six areas, read in
full) found the problems below. Each fix has a test; card data in the
new tests is copied whole from the local Scryfall cache or an existing
capture, never written by hand.

**Could lose data**

- Card data: the bulk snapshot writer stored tokens and art cards under
  real card names (wrong text, type and legality; 54 names in the
  2026-12-22 bulk file, Tarmogoyf among them). Non-playable layouts are
  skipped and a real card always wins. `commander-oracle-refresh
  --list-nonplayable` lists snapshots that are already wrong; it changes
  nothing.
- `commander-improve`, auto-curate, search and bandit wrote to the next
  version file name without checking it existed and could overwrite a
  hand-edited `v2`. They now take the first unused version; probes use a
  temporary file.
- `scripts/apply_bracket_swaps.py`: cutting a card with more than one
  copy removed the whole stack (36 Forest became one card), and every
  `--apply` overwrote the only `.bak`. One copy is cut, a changed card
  count is refused, and an existing backup is kept (later ones are
  `.bak.<UTC stamp>`). It also now honours `Protect=`, refuses an
  incoming card that is banned, off colour or unknown, reads a CSV saved
  with a byte order mark, and stops on a row with a blank field.
- Web: saving an iteration of an imported or versioned deck stored no
  deck snapshot, so there was nothing to revert to.

**Gave a wrong answer**

- The owner's guards now run on the bandit, search and iteration-loop
  write paths (a Game Changer could be added to a Bracket 2 deck), the
  bandit strategy honours the protect list, and Sol Ring is never cut in
  a deck of any colour count.
- Two-faced cards: combos naming "A // B" are found when the deck uses
  the front name (120 combos), guards read roles from the card faces,
  spell-front lands written "Front // Back" count as lands, and the
  advisor no longer suggests adding and cutting the same card.
- Category counts: your own flicker and graveyard exile are not
  removal, damage at a player is not removal, a rock that taps for mana
  is ramp even if it can draw, lands that fetch a basic are a source of
  every colour they can find, and partner decks use both commanders'
  colours. Goldfish reads every mana ability and its cost (Signets,
  Talismans), gives Mana Vault its mana once, and does not count looting
  as draw.
- Brackets: a combo's required third card is checked, a snapshot with
  no keyword or power data leaves a requirement unchecked instead of
  dropping the combo, a failed bracket check reads "not checked" instead
  of "ok", partner variants pair correctly, and the dashboard's banned
  card check works (it read a name that did not exist).
- Sims: games on the AI fixes are always stamped `patched+ai`; margin
  analysis scores played games only and counts timeouts before its
  minimum-games filter; the early abort inside a pod ignores
  clock-stopped winners and waits for games unplayed in other pods; a
  filler whose name matches a scored deck is kept out of the pod; one
  timed-out game no longer ends an A/B batch (it stops after three in a
  row); a second sim job takes free Forge profiles instead of sharing a
  busy one.
- Importers: the top-liked search sorts by likes, accented commander
  names get the right EDHREC slug, one deck file in another encoding no
  longer stops every import, and a deck with no bracket is written as
  `[B0]` (the old `[B?]` is not a legal Windows file name).

**Security**

- `/api/sim_job/<id>` accepted a backslash path on Windows and could
  return files outside the job folder, including the config holding the
  API key. Job ids must now be 32 hex characters.
- A credentials line with no `KEY=` was printed in full in a warning;
  only its line number is printed now.

**Windows**

- Primer sidecars are read with plain line ends. They are written in
  text mode, so on Windows they hold CRLF and the source and card-link
  blocks were never recognised.
- The tests no longer read the developer's real card cache; 26 tests
  failed on a PC with a populated cards folder and passed on CI.

Not changed here: the measurement era for played-only scoring (it
needs a decision on what the dashboard treats as comparable), legendary
Vehicles as commanders (no rule in the repo's docs), and the larger
speed changes proposed in the same review.

### 2026-12-28 — third swap list; a deck can be retagged by its swaps

`scripts/bracket_downswaps_2026-12-28.csv` (115 rows, 9 decks) brings the
owner's Bracket 4 decks inside Bracket 4 (six Game Changers, three
Permanent Fast Mana) and Dog Moves to Bracket 2, as he asked. The swap
script reads an optional `target_bracket` column: the swaps are judged
against that bracket and `--apply` writes the deck under the retagged
file name, keeping the old file as `<old name>.bak`.

### 2026-12-28 — the Game Changers refresh command saves its result

`python -m commander_builder.game_changers --refresh` fetched the list
but never wrote the cache (a forced refresh passed `use_cache=False`,
which also skipped the write), so the audit warning that names this
command stayed after the owner ran it. A forced refresh now saves a
trusted fetch and prints `refresh ok` or `refresh FAILED` on stderr.

### 2026-12-27 — padding never falls back to Wastes silently

The owner's Wyrm Sovereign v2 (a five-colour deck) and MorphoTribal v2
were each filled with 12 Wastes: a list with no basic land makes the
padder fall back to Wastes. `basic_padding.check_write` now refuses a
Wastes-only fill at any size (same overrides as the size limit).

### 2026-12-27 - Decks padded with basics are flagged

One of the owner's decks exists twice on his PC: `[USER] Hakbal of the
Surging Soul [B3].dck` (18 basics, 33 lands) and `[USER] Hakbal of the
Surging Soul v2 [B3].dck` (30 basics, 49 lands, 50 nonland cards). Both
are 100 cards, so nothing said the second is half lands. Four more of his
`v2` decks show the same sign.

- **What the tool's own padding can and cannot do** (read from the code
  and its history; the owner's decks and knowledge log were not
  available). `web/deck_text_ops._pad_main_to_target` fills a short
  [Main] with basics so Forge loads the deck. A swap pair lands whole or
  is dropped whole and the final size is checked, so a full 100-card
  source is never padded: padding means the source was short. The padder
  appends bare `<n> <basic>` lines and leaves the list's own basic line
  alone. The Hakbal v2 file has one `15 Forest|J25|95` line, its extra
  cards sit among the others rather than at the end of [Main], and its
  `Name=` is the Moxfield name (the write path stamps the file name since
  2026-07-19). That is the shape of a Moxfield pull copied under a `v2`
  name, not of the padder's output; the 2026-12-22 printing-tail fix does
  not explain it either (a card saved with a tail in its name still
  counts as a card, so no basics are added for it). `snapshot_deck`
  documents that workflow (an audit session edits the deck on Moxfield,
  the deck is pulled again, the pull is copied as `v2`) and copied
  `Name=` unchanged until 2026-07-19. Why that pull held 30 basics
  cannot be read from here.
- **Write time is no longer silent.** `proposer.apply_proposal_to_deck`
  refuses (`BasicPaddingRefused`, in a dry run too) when more than two
  basics would be added. Override: `allow_basic_padding=True`,
  `commander-auto-curate --allow-basic-padding`, or
  `COMMANDER_BUILDER_ALLOW_BASIC_PADDING=1` (for `commander-improve`,
  the premade mint and the other callers, which report the refusal as a
  skipped deck). The test suite sets the variable for its short test
  decks.
- **The file records it.** Any padding that is written adds
  `BasicsPadded=12 (Forest 6, Island 6)` to the deck's `[metadata]`
  (the write path, the web audit preview text and the deck builder's
  backstop). Forge ignores metadata keys it does not know, as it does
  `Moxfield=`, `Protect=` and `BracketUnverified=`.
- **`commander-bracket-audit`: "possible basic padding".** A fifth build
  shape line, report only (`basic_padding`, new module). In order: the
  file's `BasicsPadded=` record; more than two basics on lines with no
  printing in a list whose other lines have one (how to tell a file
  padded before the record existed); a file beside it whose name differs
  only by the ` v<N>` token before `[B<n>]`, with at least 4 fewer basics
  and more nonland cards; else 44 lands or more, or basics making up half
  a list with two or more basic land types. For the Hakbal pair:
  `possible basic padding: 30 basics and 49 lands here, 18 basics and 33
  lands in "[USER] Hakbal of the Surging Soul [B3].dck"; this copy may
  have been written from a short list`. A deck carrying the line is shown
  in the section without `--shape`; the section ends with
  `possible basic padding: 1 of 2 deck(s): <names>`; `--json` has
  `possible_basic_padding` and each finding's
  `build_shape.basic_padding`. `--mine` applies as before.
- **Tests.** `tests/test_basic_padding.py`: the two Hakbal lists
  (`fixtures/hakbal_v2_2026-12-27.dck` as pasted,
  `hakbal_original_2026-12-27.dck` put back together from the pasted
  diff) against real card rows
  (`fixtures/oracle_hakbal_pair_2026-12-27.json`, 96 cards through the
  capture lane). `tests/test_owner_decisions.py` now also checks
  `scripts/bracket_downswaps_2026-12-27.csv` for the floor category each
  swap gives up (ramp in three rows, nothing else).

### 2026-12-27 - Three-card loops are not two-card combos; second swap list

The owner's audit run floored `[USER] Hash [B3]` at Bracket 4 for the
"two-card combo Hullbreaker Horror + Sol Ring (with The Underworld
Cookbook)" while its own step 10 line said "3 pieces" and "loop_no_win".
His decision: a combo that needs a third card from the deck is a
three-card combo.

- **The rule.** `combo_detection.combo_piece_count` counts the named cards
  plus every required card (Spellbook `requires`). Only two pieces in all
  is a "two-card combo" (`is_two_card_combo`); `combo_bracket_floor` reads
  that count. A game state (`prerequisites`: mana, a permanent in play) is
  not a piece. A required card that could not be checked still counts.
  Written up, with the boundary, in `docs/bracket-rules-2026-12-14.md`.
- **What changes.** 130 of the top 1,500 combos and 233 of the 1,011
  supplement combos go from floor 4 to floor 3 (the repo's heuristic for
  3+ card game-ending lines): 270 loops that do not win alone, 93 that
  win. 1,383 two-card combos still floor at 4 (Gravecrawler + Phyrexian
  Altar, Bloodchief Ascension + Mindcrank, Old Gnawbone + Hellkite
  Charger).
- **Still said.** The audit lists such a combo under "Rule zero flags":
  `three-card loop, not counted as a two-card combo: Hullbreaker Horror +
  Sol Ring with The Underworld Cookbook (loop, does not win alone)`. One
  that wins by itself reads `THREE-CARD WIN, not counted as a two-card
  combo: ... (wins by itself; the rule names two-card combos only, tell
  the table)`. `scripts/apply_bracket_swaps.py` prints the flags after a
  swap as `rule zero: ...`. Each step 10 row carries `not_two_card` and
  `flag` in `--json`.
- **Guards.** `swap_process_guards` (the bracket-forced exemption),
  `user_guards` (the new-combo refusal) and the swap ledger's combo cell
  use the same count: no forced cut and no refusal for a three-card
  combo. Sol Ring is still never suggested as a cut.
- **The estimate line.** "fits B3 (estimates B5 (high confidence))": the
  estimate is a weighted heuristic above the rules floor, and "high" was
  printed whenever any rule set a floor. Now a rule gives "high" only when
  the estimate is the floor; above it, three agreeing heuristics are
  needed, and the line names the three largest (`heuristic, above the
  rules floor on +1.2 3 Game Changer(s); +1.0 4 tutors; +1.0 combo
  archetype`). `estimate_bracket` returns them as `above_floor`; the audit
  finding as `estimate_why`. No weight and no estimate changed.
- **Second swap list.** `scripts/bracket_downswaps_2026-12-27.csv`: 11
  swaps in 8 sibling decks of the first list. Checked against real card
  rows: every card coming in is Commander-legal, not banned, not a Game
  Changer, and inside the colour identity of the commander the file name
  points at. NOT checked against the owner's lists (they are on his PC):
  the dry run refuses a row whose card out is missing or whose card in is
  already there, and re-audits each deck. Fraying Sanity (in for
  Bloodchief Ascension) is itself half of eight two-card mill combos in
  the shipped lists (Traumatize, Maddening Cacophony, Fleet Swallower,
  ...); the dry run says "still above B3" if the deck holds one.
- Card data: `tests/fixtures/oracle_three_card_2026-12-27.json`, 32 cards
  through the capture lane. Tests: `tests/test_three_card_combos.py`.

### 2026-12-26 - Owner decisions: looting, wider ramp and removal, land floor of 35

The owner answered four questions about his swap process. Each is noted
as an owner edit in the header of `data/swap_process.yaml`. The first
three change what the step 3 tags count; they are ONE definition, in the
shared `staples` role table, so the swap process floors, `classify_role`,
the deck role counts, the dashboard and `interaction`'s board wipe row
all move together.

- **1. Looting is not draw.** Only a card that nets at least one extra
  card counts toward the draw floor (10) and target (12). The looting
  reading moved from `build_shape` to the new `looting` module and the
  card-draw patterns are skipped for a card it reads as looting:
  Faithless Looting, Frantic Search, Careful Study, Thrill of
  Possibility, Merfolk Looter, Tolarian Winds. Closed with the move: a
  discard said of the player who draws ("Target player draws two cards,
  then discards two cards": Dack Fayden, Prismari Command; "Each player
  draws three cards, then discards three cards at random": Burning
  Inquiry) and Anvil of Bogardan ("draw step" was counted as a draw it
  could not read). Still draw, on purpose: Brainstorm (a put-back),
  Thirst for Knowledge and Compulsive Research (discard "unless"),
  Wheel of Fortune (a stated seven), "draw that many cards plus one"
  (Chandra, Flamecaller), a discard you may decline (Ill-Timed
  Explosion). A looting card keeps its other roles: Prismari Command is
  removal, Big Score (discard one, draw two, two Treasures) is ramp.
  The build shape line now reads `draw: 11 (7 looting cards not counted:
  ...)`; its first number is the floor's own count.
- **2. Ramp** also counts extra land drops ("play an additional land",
  "two additional lands", "any number of lands": Exploration, Azusa,
  Oracle of Mul Daya, Fastbond), mana doublers the table missed
  ("produces twice / three times as much": Mana Reflection, Nyxbloom
  Ancient; Doubling Cube; Gauntlet of Power) and untappers of your
  lands, of all your permanents, or of a land or permanent you choose
  (Seedborn Muse, Wilderness Reclamation, Dramatic Reversal, Kiora's
  Follower, Voyaging Satyr, Arbor Elf, Garruk Wildspeaker).
- **3. Removal** also counts bounce of a permanent that may be an
  opponent's (Chain of Vapor, Reflector Mage, Venser), library tucks
  (Condemn, Oust, Unexpectedly Absent; Chaos Warp and Oblation), -1/-1
  counters on a creature you choose (Skinrender, Contagion Clasp) and
  pacifying Auras (Pacifism, Arrest, Darksteel Mutation, Imprisoned in
  the Moon, Kenrith's Transformation, Song of the Dryads). **Board
  wipes** also count the one-sided shrink of -2/-2 or more (Massacre
  Wurm, Elesh Norn, Grand Cenobite), one-sided mass bounce and exile
  (River's Rebuke, Aetherize, Settle the Wreckage), -1/-1 counters on
  each creature (Black Sun's Zenith, Carnifex Demon), mass removal of
  artifacts and enchantments (Bane of Progress, Shatterstorm,
  Tranquility) and Terminus / Hallowed Burial. "Destroy all lands"
  (Armageddon) is never a wipe.
- **4. Land floor of 35 (target 37).** `lands` is a category of step 4
  like the others (`category_floor`): a swap is refused when the card
  out is a land, the card in is not, and the deck would hold fewer than
  35 lands. Lands are counted as the health grade and the build shape
  line count them: by front face, one per copy (`user_guards` now hands
  the checks one entry per copy; it handed one per line, which read
  "7 Forest" as one land). A deck already under 35 may still swap land
  for land and may not get worse, as with every other floor. The older
  `no_land_for_spell` guard stays and answers first when every guard is
  on; the floor is the second line (that guard switched off, or a land
  it cannot read).
- **Deliberately not counted** (each pinned by a test on the real card).
  Ramp: "untap all creatures you control" and extra-combat untaps
  (Aggravated Assault, Hellkite Charger), "untap all artifacts you
  control" (Unwinding Clock), "untap target artifact" (Voltaic Key),
  "untap enchanted creature" (Pemmin's Aura, Freed from the Real), "you
  may tap or untap target permanent" (Pestermite, Derevi), "Untap up to
  three lands" with no target (Frantic Search, Turnabout), every
  "doesn't untap". Removal: a target "you control" (Rescue), a spell
  alone (Reprieve), a land alone (Aven Fogbringer, Uproot), a graveyard
  card (Noxious Revival), "can't attack" without "or block" (Vow of
  Duty), "doesn't untap" Auras (Claustrophobia), and "loses all
  abilities" off an Aura (Oko, Thief of Crowns; Humility). Wipes:
  one-sided -1/-1 (Cower in Fear, Ethereal Absolution), any -N/-0, "Tap
  all creatures" (Sleep), "sacrifices the rest" (Cataclysmic Gearhulk).
- **Measured on the 58 primer decks** (floor count, before -> after).
  Draw: 20 decks count fewer, mean 11.3 -> 10.6, under the floor of 10:
  22 -> 23 (Fire Lord Azula 12 -> 7 crosses downward). Ramp: 23 decks
  count more, mean 15.8 -> 16.6, under 8: 5 -> 5. Removal: 35 decks
  count more, mean 10.2 -> 11.4, under 8: 17 -> 12 (five cross upward).
  Wipes: 6 decks count more, mean 2.1 -> 2.3, under 2: 22 -> 21 (one
  crosses upward). Lands cannot be measured there: that fixture lists
  each card once, basics included. The five Miku lists: 38, 38, 35, 35
  and 33 lands; ramp +1 each (Seedborn Muse, or Garruk, Curse Breaker
  in the target list); draw, removal and wipes unchanged.
- **The 11 shipped bracket swaps** (`scripts/bracket_downswaps_2026-12-22.csv`).
  The decks are on the owner's PC, so the counts were not run. What a
  floor can refuse is a swap that gives a category up: two do, both
  ramp, exactly as before (Mana Drain -> Counterspell, Phyrexian Altar ->
  Woe Strider); ramp counts only went up, so neither is newly at risk.
  None gives up draw, removal, a wipe or a land; the three land swaps
  are land for land.
- **Checked against** the new fixture
  `tests/fixtures/scryfall_owner_decision_pools_2026-12-26.json.gz`
  (1251 real cards: 20 Scryfall oracle-text searches and 121 named
  cards, capture lane). Against Scryfall's own tags (the earlier pool):
  ramp 524 -> 566 of 661, removal 387 -> 426 of 684, wipe 226 -> 254 of
  347; draw 922 -> 840 of 970 (82 looting cards left out).
- Tests: `tests/test_owner_decisions.py`.

### 2026-12-26 - Draw tag: count the card draw it was missing

- **What was wrong.** The draw tag the swap process floors count
  (`swap_process_guards.role_tags`, which reads the `staples` role
  table) read "draw a card", "two cards", "three cards", one digit, "x
  cards" and "cards equal", and nothing else. Goblin Lore ("Draw four
  cards"), Sign in Blood ("Target player draws two cards"), Compulsive
  Research, Wheel of Fortune and Windfall ("Each player discards their
  hand, then draws ...") were not draw, so decks read low against the
  draw floor of 10 and target of 12.
- **Counted now.** Number words up to ten and any digits; "that many
  cards", "half X cards", "up to four cards"; "target player draws ..."
  and "each player ... draws ..." in one sentence with no "opponent"
  between (you may be the target, you are one of each); "each player may
  draw"; and every player's step ("At the beginning of each player's
  draw step, ... that player draws an additional card": Howling Mine,
  Font of Mythos, Seizan, Fevered Visions).
- **No longer counted (it never gave you a card).** "If you would draw a
  card, ..." (Laboratory Maniac, Possessed Portal, the dredge reminder on
  Golgari Thug and Life from the Loam), "Whenever you draw a card, ..."
  (Psychosis Crawler, Sheoldred, the Apocalypse), the gift reminder's
  "they draw a card" (Dawn's Truce), and another player's "may draw"
  ("target opponent may draw a card", Phelddagrif; "defending player may
  draw a card"). A card with a real draw clause beside one of these
  (Niv-Mizzet, Parun; Teferi's Ageless Insight; Notion Thief) is still
  draw.
- **Deliberately not counted.** "each opponent draws", "target opponent
  draws", "each other player draws"; "its controller draws" (the
  drawback on Ertai Resurrected and Ob Nixilis, the Hate-Twisted); a bare
  "that player draws" and "they draw" (Horn of Greed, Breena: whose card
  it is depends on the trigger); "each player who ..." (Shatter the Sky,
  Wheel of Misfortune: a condition you may not meet); "can't draw", "skip
  your draw step", "when you draw it" (miracle), "after your draw step"
  (sagas). Not read at all: becoming the monarch, cards put into your
  hand without the word draw (Coiling Oracle, Scroll Rack), "draws 2^X
  cards" (Mathemagics), "You draw cards and lose life equal to"
  (Eventide's Shadow).
- **One decision left as it was.** "its controller may draw a card" stays
  counted: on Selvala, Heart of the Wilds, Edric and Fecundity the
  controller is you whenever the creature is yours. The price is Vex
  ("That spell's controller may draw a card"), still counted.
- **Looting is unchanged.** Looting, rummaging and discard-your-hand
  draws stay in the floor count (the owner's decision); the build shape
  line still reports them separately, and now reads "draws" and the
  numbers eight to ten, so Goblin Lore reads `draws 4, discards 3, and
  the spell itself is a card`. Wheels are not read as looting.
- **Checked against Scryfall's own tags** (new fixture
  `tests/fixtures/scryfall_role_tag_pools_2026-12-26.json.gz`, 3027 real
  cards from the capture lane, top cards by EDHREC rank per tag). Of the
  970 nonland cards under Scryfall's draw tag the tag reads 922 (814
  before); of the 139 under its wheel tag, 126 (43 before); of the 202
  cards that say "draw" and carry neither its draw nor its card-advantage
  tag, 7 (61 before).
- **Effect on real decks.** The 58 primer decks: 29 count more draw, 10
  count less, 19 are unchanged; total 611 to 657. Under the floor of 10:
  25 before, 22 after. Three crossed it upward (Gobs of Goblins 7 to 10,
  Upping the Average Wilhelt 9 to 10, the Rograkh Silas storm list 6 to
  10); none crossed downward. The owner's Miku lists do not move (Miku
  Current 9, Batch1 8, the Trostani reference 6).
- **The other tags, same class of miss, fixed.** Ramp: "add an additional
  {B}" (Crypt Ghast), "Add an amount of {G} equal to" (Karametra's
  Acolyte, Mana Drain), "add that much {R}", "is tapped for mana, its
  controller adds" (Wild Growth, Utopia Sprawl) and "that player adds"
  (Mana Flare), "Target player searches their library for a basic land
  card" (Fertilid). Removal: a number or "another" before "target"
  ("Destroy up to two target", "exile up to one target", "Exile X target
  creatures", not a flicker of your own card and not a card in a
  graveyard), "deals X damage to any target", "Target creature gets
  -X/-X", and edicts with a number, a qualifier or "each other player"
  (Liliana, Dreadhorde General; Accursed Marauder; Grave Pact). Wipe:
  "each creature gets -X/-X" (The Meathook Massacre), "each other
  creature", "all other / all non-Zombie creatures get", "deals N damage
  to each other / each non-Dragon creature". Graveyard hate
  (`interaction.py`): "target opponent's graveyard", "each opponent's
  graveyard" (Ashiok, Dream Render), "from a single graveyard"
  (Unlicensed Hearse), "from an opponent's graveyard", "exiles their
  graveyard", "into an opponent's graveyard ... exile it instead"
  (Leyline of the Void, Dauthi Voidwalker), "in graveyards and libraries
  can't" (Grafdigger's Cage). Pools, before to after: ramp 501 to 524 of
  661, removal 334 to 387 of 684, wipe 212 to 226 of 347, graveyard hate
  173 to 230 of 344. On the 58 decks nothing loses a ramp, wipe or
  graveyard hate count; five decks cross the removal floor of 8 upward.
- **The other tags, larger and NOT fixed (for the owner to decide).**
  Ramp: extra land drops (Exploration, Azusa), lands off the top (Risen
  Reef, Coiling Oracle), untappers (Arbor Elf), mana doublers, and
  Treasure makers whose first role is something else (the Treasure
  patterns score 40, under the 50 a second tag needs). Removal: bounce
  with any qualifier ("Return target nonland permanent you don't control
  to its owner's hand"), "damage divided as you choose", "deals damage
  equal to its power to any target", library tucks (Chaos Warp), -1/-1
  counters, pacifying Auras. Wipe: one-sided shrinks and damage ("creatures
  your opponents control get -2/-2"), -1/-1 counters on each creature,
  "sacrifices the rest" (Cataclysmic Gearhulk), "destroy all artifacts and
  enchantments", "destroy all lands". Graveyard hate: "If a creature an
  opponent controls would die, exile it instead" (Kalitas), shuffling a
  graveyard into a library (Endurance), "can't cast spells from
  graveyards". Also seen: a card whose FIRST role is a weak pattern (score
  under 50, "scry 2" as draw, "create a Treasure token" as ramp) keeps
  that tag only while nothing stronger matches, so three cards of the
  6500 checked lose a tag to a new first role (Vilis loses removal to
  draw; Fable of the Mirror-Breaker and Rose Room Treasurer lose ramp).
- **Reach.** The table is shared: `staples.classify_role`, the deck role
  counts and the dashboard categories read the same patterns and move
  with the tags. `data/swap_process.yaml` and its loader are untouched;
  no floor or target changed.
- Tests: `tests/test_role_tag_shapes.py` (every newly read and every
  refused shape against the card's real text, the Scryfall pool counts,
  the 58 decks); three pinned numbers updated in `test_build_shape.py`
  and one in `test_swap_process_guards.py`.

### 2026-12-26 - Build shape lines in the audit (report only)

- **Four lines per deck in `commander-bracket-audit`** (new module
  `build_shape.py`): land count, draw with the looting counted out,
  nonland cards of mana value 6 or more, and win routes. Example, the
  owner's `[USER] Miku Current [B3]`: `lands: 35 (comparison 37-38, 36
  fine)`, `draw: 9 (none are looting)`, `mana value 6 or more (nonland,
  [Main]): 9, above the comparison's 3 to 4`, `win routes: 1 clears its
  bar (go-wide combat), 1 thin (alternate win card). Single win-condition
  cards: not counted (...)`.
- **Report only.** The lines refuse no swap, are not guards, move no
  bracket floor and change no category count. `data/swap_process.yaml`
  (the owner's rules) is untouched. The comparison numbers are somebody
  else's: guuse/claude-mtg-skills mtg-edh-build `references/methodology.md`
  and `rating.md` (MIT), commit e85412a, read 2026-12-26, plus the EDHREC
  2022 card-frequency mean land count of 35.9. They live as constants in
  `build_shape.py`.
- **No second classifier.** Lands come from the health grade's counter
  (`deck_health._mana_health_signal`, which now takes an optional
  `lookup`; front face decides, a spell-front MDFC is not a land and the
  line says how many the deck has). Draw is the swap process tag
  (`swap_process_guards.role_tags`). Routes are `win_routes`.
- **Looting was being counted as draw, and still is.** The draw tag
  matches "draw two cards" whatever follows, so Faithless Looting, Careful
  Study, Cathartic Reunion, Thrill of Possibility and Frantic Search count
  toward the draw floor. That is left alone; the line reports it, for
  example `draw: 14 (5 are looting, net 9: ...)`. In the 58 primer decks
  of the win-routes corpus, 20 decks hold at least one such card (37 in
  all, at most 5 in one deck). `build_shape.filtering_draw` reads the
  oracle text: an instant or sorcery whose draws minus discards minus the
  spell itself gain no card, or a permanent whose every draw comes with a
  discard of as many cards. Put-back (Brainstorm), "discard unless", "or
  discard" and other players' discards are not counted as looting.
- **Win routes are counted, not compared.** The comparison's "3 to 4"
  counts single win-condition cards; `win_routes` finds kinds of win. On
  the 58 primer decks 47 have fewer than three routes that clear their
  bar, so a "fewer than 3" note would fire on four in five of them. The
  line prints the route count and says the cards are not counted.
- **Missing data is said, not guessed**: `at least N` with the number of
  cards not in the local oracle cache, or `not checked: <why>` when more
  than half are missing. A list that is not 100 cards says so beside its
  land count.
- Shown for the decks the report already lists; `--shape` prints every
  scanned deck; `--mine` applies as before; `--json` carries
  `build_shape` on every finding and `build_shape_source` on the report.
- New fixture `tests/fixtures/oracle_looting_2026-12-26.json` (30 cards,
  Scryfall bulk oracle data through the capture lane).

### 2026-12-26 - Fixes from the owner's first real audit run (511 decks)

- **A land never fills "Permanent Castable for {C}".** `combo_requires`
  read a card with no mana cost as cost {0}, so an Island, Command Tower,
  Urza's Saga or Godless Shrine completed Hullbreaker Horror + Sol Ring.
  `mana=` now matches a printed cost only.
- **"All permanents" is not always land denial.** All Is Dust, Ravnica at
  War, Season of Gathering, Cataclysmic Gearhulk and Ajani, Nacatl Pariah
  were read as mass land denial and floored decks at Bracket 5. The shape
  now needs the object list to take in lands; a colour, "nonland", a
  chosen type, a name or a mana value narrows it away. A second real pool
  (89 cards) pins it. The bundled lists (95 land denial, 51 extra turn)
  were re-read card by card and are unchanged.
- **A cut that breaks a forbidden two-card combo passes the engine rule.**
  `swap_process_guards` exempts it from fixing_rock / multi_role_cut /
  engine_cut, as it already did for a Game Changer cut. Category floors
  still apply; the note names the combo and the other piece.
- **`--spellbook` waits out a rate limit** (Retry-After or 60 s, same deck
  again, gives up after three in a row), pauses 3 s between requests and
  prints progress to stderr every 25 decks.
- **Audit text**: `--mine` (only `[USER]` decks, no `__tier3_` variants),
  step-10 lines only when they add to the reasons (`--step10` prints all),
  card lists joined with `; `, plain punctuation, and the bundled Game
  Changers warning names the command to run
  (`python -m commander_builder.game_changers --refresh`).
- **Mystic Sanctuary is a one-shot rebuy**, not a repeatable engine: one
  extra-turn card beside it no longer floors a deck at Bracket 4.
- A combo Spellbook lists twice is one row; a piece count says what the
  pieces beyond the named cards are.

### 2026-12-26 — Sim reporting gaps closed (no-result games, weak evidence, never-played cards)

The three sim-accuracy changes of this date each listed what they left
out. This closes those.

- **A card put into play without being cast now counts as used**, when
  the log shows it. Forge prints no line for a card entering the
  battlefield, but stock output does name the controlling player when one
  of the card's abilities triggers (`Add To Stack: <player> triggered
  <card>`) and when the card attacks or blocks (`Combat: <player>
  assigned <card> (id) ...`). `flow_report` reads both (new `in_play`
  block; `in_play_never_cast` with a decklist) and `sim_card_use` counts
  such a card as `used_not_cast`. Real examples in the fixtures: Regal
  Force fetched by Natural Order, Goblins put in by Warren Instigator.
  A card put into play that then does none of those (a static
  enchantment) still reads as not cast; the note says so. **Fewer swaps
  are marked "not tested" than before for this reason.**
- **Search pulls on a never-played card give no reward update.** In
  `commander-improve --strategy bandit` and `--search-budget`, a pull
  whose added card was never played and whose own verdict is not `kept`
  used to be scored on its margin, so the search could drop a swap it
  never tried. It is now treated as missing: the bandit records a
  transient skip (`added_card_not_tested`; the arm stays in play), the
  budgeted search retires the arm for the round as it does for every
  other no-signal pull. A `kept` pull still counts. The pull still
  spends its games. `COMMANDER_BUILDER_NOT_TESTED_PULLS=score` restores
  the old behaviour. **This changes which swaps a search tries and
  applies.**
- **Bandit-pull rows carry `evidence_caution`** (the writer did not name
  the two lists to the shared helper, so the field was never attached).
- **`commander-match` and `commander-meta-test` print the clock-draw and
  timed-out-pod rates**: `Stopped by Forge's clock: N of M games (x%) —
  counted as draws, not wins; timed-out pods: T of P (y%) cut short, F
  failed and excluded`. They run several games per Forge process, so a
  timeout is per pod. New additive report keys: `clock_draws`,
  `clock_draw_rate`, `timed_out_pod_rate` (match report);
  `clock_draws`, `timed_out_pods`, `failed_pods`, `pods` in the
  meta-test `user_record`.
- **Gauntlet runs track which cards the test deck played**
  (`GauntletResult.card_use`), and soak rows say so: a gauntlet `v2` row
  and an A/B row carry `added_card_use` when the base list is on disk
  and a game left a log (otherwise null: not tracked). A/B soak rows
  also carry the timeout / clock-draw counters gauntlet rows already had.
- **`scripts/merge_soak.py` prints a no-result table** for gauntlet rows
  (per source: timeouts, hung games no seat could be credited for, clock
  draws, rates) and how many v2 rows were not tested. Rows from before
  the counters are counted as "not recorded", not as zero.
- **`scripts/margin_analysis.py --mode gauntlet` and the
  `merge_soak --to-knowledge-log` fold score finished games only**,
  following `COMMANDER_BUILDER_NO_RESULT_SCORING` (default
  `played_only`) like every other verdict path; the gauntlet report
  gains a `no_result_games` block when a row carries the counters.
  Only rows written since 2026-12-26 can score differently; older rows
  record no credits and score as stored. A folded A/B row whose added
  card was never played stores `inconclusive` in place of `reverted` /
  `neutral`. **Margins and verdicts over new soak rows can differ from
  before; `=credit` restores the old scoring.**
- **Dashboard.** The A/B result panel showed the clock-draw row, the
  caution and the NOT TESTED text already. It now also lists the added
  cards that were played, says "not tracked" when a result carries no
  card-use block, and says when the caution could not be checked for
  lack of card text. The NOT TESTED text names a long list of cards
  once. New web smoke `tests/e2e/sim-notes.spec.js`: the real sim
  routes and the real compare run over replayed real Forge output, and
  the page is checked for all three notes.
- Not covered by a real example: the owner's own seat putting a card
  into play without casting it (the real cases are on filler seats); a
  card cycled or channelled from hand; a real soak JSONL file (rows in
  the tests come from the real recorder over real harness results).

### 2026-12-26 — Never-cast added cards: the swap is marked "not tested"

Owner decision: "a swap whose new card was drawn but never cast gets
marked 'not tested'". Forge's AI plays some cards badly or never casts
them, so a swap could look worse or no different only because the new
card was never played.

- **New module `sim_card_use`.** For each card a swap adds, it records
  how many logged games the new list drew it and cast it. The numbers
  come from `flow_report` (no second log parser), run on the game output
  the A/B harness already holds: `run_ab_simulation` /
  `run_ab_parallel` tally the new list's seat (`ABResult.card_use_b`,
  working data, not serialised) and `commander-compare` does the same per
  pod.
- **The rule.** An added non-land card that was cast in no logged game
  and never had an ability activated makes the evidence `not_tested`.
  States per card: `cast`, `used_not_cast` (an ability was activated:
  cycling, channel, anything from hand), `land` (exempt: lands are played,
  not cast; a played land counts as used), `drawn_never_cast`,
  `not_drawn`, and `never_cast` (stock Forge does not log draws, so it is
  one of the previous two; only the patched Flow build can tell them
  apart). A game killed by the wall timeout prints no log and is not a
  logged game.
- **Verdict.** Wins, win rates, margins and the significance test are
  unchanged. A `reverted` or `neutral` verdict on not-tested evidence is
  reported as "not tested"; `kept` stays, with the note. The knowledge
  log's `verdict` column only accepts its five existing labels, so such
  a row stores `inconclusive` (which every kept / reverted / neutral
  tally already skips) and keeps the label the maths gave in
  `sim_report.added_card_use.verdict_before`. **Verdicts on new runs can
  differ from before for this reason.**
- **Where it shows.** `sim_report.added_card_use` (additive JSON; rows
  without it read as "not tracked"), the auto-curate CLI summary and
  `[sim]` stderr lines, the row's `verdict_notes`, `commander-improve`
  search and replication rows, `commander-iterate` (analyst reasoning;
  lessons dropped), the `commander-compare` summary and report JSON, the
  web compare payload (`added_card_use`, and `suggested_verdict` turns
  reverted / neutral into inconclusive with the reason), and the swap
  ledger (`sim_verdict` = `not_tested` on the rows whose own `card_in`
  was never played, reason in `sim_source`).
- **Not covered.** A card put into play without being cast and never
  activated reads as not cast (the log has no line for it); the note
  says so. Bandit pull rewards still use the raw margin. Gauntlet runs
  are not tracked. A never-seen card whose type is not in the local card
  cache cannot be recognised as a land; the note says so. (The first
  three were closed the same day: see "Sim reporting gaps closed".)

### 2026-12-26 - Spellbook second opinion on brackets (`commander-bracket-audit --spellbook`)

- **New opt-in flag.** `commander-bracket-audit --spellbook` (function
  argument: `audit_dir(..., spellbook=True)` / `audit_deck(...,
  spellbook=True)`) asks Commander Spellbook's bracket estimator about
  each deck and adds a section: Spellbook's tag, the bracket
  `swap_process.yaml` maps it to, whether that agrees with the `[B<n>]`
  tag and the tool's floor and estimate, and what each side flagged that
  the other did not (banned cards, Game Changers, mass land denial, extra
  turns, lock / skip-turns / control-opponents combos, two-card combos).
  Labelled "unofficial; may lag the rules of 2026-12-14". It changes no
  floor, verdict or reason; without the flag the audit is unchanged and
  still offline.
- **What the live endpoint returned** (2026-12-26, fourteen repo decks via
  the capture lane): `POST https://backend.commanderspellbook.com/estimate-bracket`
  answers 200 with no authentication, JSON `{bracketTag, cards[],
  combos[]}`, API version 7.7.3. Beyond the fields expected, each combo
  also carries `relevant`, `borderlineRelevant`, `arguablyTwoCard` and
  `definitelyTwoCard`. No rate-limit headers; Spellbook's own guideline
  is at most 80 requests a minute.
- **Polite by construction.** One request per deck, 1.5 s apart, a 7-day
  disk cache under `data/spellbook_bracket/` keyed by the card set, and
  one HTTP 429 stops the run's requests with a plain message.
  `--spellbook-refresh` ignores the cache.
- **Nothing is dropped silently.** A tag the owner's map lacks, a field
  the parser does not know, or a card missing from the reply is printed
  as "not understood" / "not in Spellbook's reply". No network gives
  "Spellbook: not checked (...)", never an exception.
- **Capture lane: `estimate-bracket:` form** (the lane's first POST). It
  runs the shipped request code in the runner and saves the reply bytes
  plus a sidecar; a refusal is captured the same way.
- Not covered by a real example: deck tags O and C, the combo flags
  skipTurns / controlAllOpponents / controlSomeOpponents /
  massLandDenial / extraTurn (none was set in any captured reply), an
  unrecognised card name, and a real 429.

New module: `spellbook_bracket.py`. Fixtures:
`tests/fixtures/spellbook_bracket_2026-12-26.json` (nine replies,
mechanically trimmed) and `spellbook_bracket_miku_current_2026-12-26.body`
(one reply byte for byte). Data from Commander Spellbook
(https://commanderspellbook.com). Details in
`docs/bracket-rules-2026-12-14.md`.

### 2026-12-26 — Owner decisions: finished games only, ramp floor 8, ramp exempt from the quadrant flag

- **A/B verdicts score finished games only by default.** The owner
  decided that a timed-out game gives nobody a win and a clock-stopped
  game is neither a win nor a loss. `COMMANDER_BUILDER_NO_RESULT_SCORING`
  now defaults to `played_only`; `credit` restores the 2026-05 policy.
  Verdicts on runs with timeouts or clock draws can differ from before.
- **`data/swap_process.yaml`: ramp floor 7 -> 8.** EDHREC's 2022
  card-frequency data puts the median deck at 12 ramp cards and the
  25th-percentile deck at 9.
- **`data/swap_process.yaml`: `flag_exempt_tags: [ramp, fixing]` in
  step 8.** The quadrant "<= 1 of 4" flag is not raised for ramp and
  fixing cards, which are rarely good outside the developing stage.
  Advisor and judge text only (step 8 is not code-enforced).

### 2026-12-26 — Sim accuracy: timeouts and clock draws counted, weak-evidence caution, exact mana stats

- **Timed-out games and Forge clock draws are their own outcome.**
  `ABResult` / `GauntletResult` gain additive counters (`timeouts`,
  `timeout_wins_a/b`, `clock_draws`, `clock_draw_wins_a/b`; gauntlet:
  `timeout_wins/losses`, `timeouts_excluded`, `clock_draw_wins/losses`)
  and `ABResult.to_dict()` an `outcomes` block with the rates and the
  wins that were actually played out. They ride in the knowledge-log
  `sim_report` JSON (no schema change), soak rows, and the CLI summaries
  (`timeouts: N of M games (x%); Forge clock draws: ...`).
- **Scoring is unchanged by default.** The operator verdict-scoring
  policy (timeout → active seat, clock draw → life leader) still
  produces `wins_a` / `wins_b`. `COMMANDER_BUILDER_NO_RESULT_SCORING`
  (`credit` default, `no_timeout_wins`, `played_only`) switches what the
  verdict, margin, win rates and bandit rewards count; every stored
  `sim_report` also records `verdict_if_played_only` and
  `verdict_depends_on_no_result_credit`. New module `sim_outcomes`.
- **Fix: a game Forge's clock stopped is a draw, not a win.** Forge
  2.0.16 prints "Stopping slow match as draw" BEFORE the stopped game's
  log, then names one player the winner and adds it to the Match Result
  (real output: `tests/fixtures/forge_cut_off_game_2026-12-20.txt`).
  `game_analyzer` dropped the early line and `log_parser` trusted the
  tally, so the A/B harness and `commander-compare` scored the game as a
  win for the named seat. `log_parser` now takes that win back out
  (`clock_draws`, `clock_draw_named_wins`), `game_analyzer` reports the
  game as a draw (`clock_named_winner_seat` keeps Forge's name), and
  `commander-compare` prints "Stopped by Forge's clock: N of M games"
  (`clock_draws`, `clock_draw_rate` in the report, web payload and
  dashboard). This DOES change numbers for runs with clock-stopped games.
- **Weak-evidence caution for combo and control** (`sim_evidence`). When
  either list's primary win route is combo, or it passes `archetype`'s
  control / stax test, or the swap touches a piece of a game-ending
  combo, a counterspell or a board wipe, the A/B result carries
  `evidence_caution` (reasons, flagged cards, the rule, plain text) —
  Forge's AI plays those poorly, so the delta is not proof. Printed by
  `commander-compare` and auto-curate, stored in `sim_report`, shown on
  the dashboard. Advisory only: no win/loss maths reads it.
- **`commander-goldfish` prints exact mana probabilities** (`mana_stats`,
  hypergeometric, not simulated): land distribution and mean of the
  7-card opener, P(2 to 4 lands), P(every land drop through turns 1-4)
  with and without the free mulligan, expected lands in play, and the
  share of nonland cards castable on curve. Text and `--json`.
### 2026-12-26 - The owner's swap process (swap_process.yaml) built in

- **His file, verbatim.** `data/swap_process.yaml` is the owner's 12-step
  swap evaluation process (2026-12-25, "Lessons from the decks I built")
  below a provenance header. `swap_process.py` loads it and fails loudly
  on an unknown key, a missing or misordered step, a floor above its
  target, or a brackets table that disagrees with `bracket_rules.BRACKETS`
  (the error names both values). Override: `COMMANDER_BUILDER_SWAP_PROCESS`.
- **Prompts.** The Claude advisor's system prompt gains the process (all
  twelve steps, floors and targets, hard protections, known cases, process
  rules) after the user-rules block; the deck judge's system prompt gains
  the same as its construction standard (blinding unchanged; reports are
  stamped `...+swap-process-2026-12-25`). Without the block, both prompts
  are byte-identical to before (pinned).
- **Refused in code, before any sim** (`swap_process_guards`, in
  `user_guards`' pipeline at propose time): a cut that drops ramp / draw /
  removal / wipes / graveyard hate below its floor; a mana rock of mana
  value 2 or less cut in a 3+ colour deck for non-ramp or with ramp left
  under 10 (Sol Ring and Arcane Signet count, so "cut Sol Ring in a
  3-colour deck" is refused); a 2+ role card cut for a 1-role card; an
  engine card cut; an add that copies a creature and stays legendary under
  a legendary creature commander. A card the local oracle cache cannot
  read gives a "not checked" note (`Proposal.guard_not_checked`), never a
  guess. A cut that brings a deck within its Game Changer limits is not
  blocked by the card-protection rules.
- **Step 10 in the bracket audit.** Each combo gets piece count, outcome
  alone (wins / locks / loop_no_win), a dated bracket verdict and a label
  (official_text / common_reading / gray_area); commander + 1 card is
  common_reading per his file. The Gitrog Monster + Dakmor Salvage is
  flagged gray_area for rule zero, with any becomes-a-win card the deck
  holds; Homer, the Hermit + Hedge Shredder (not in Spellbook's top 1,500)
  floors a deck at Bracket 4 as he wrote. Plain ASCII lines (his style rule).
- Code-enforced vs advisor-only: `swap_process.SPEC_COVERAGE`.

### 2026-12-22 — Two-card combos need their required piece; swap script

- **A combo that needs an extra piece the deck lacks no longer counts.**
  Commander Spellbook lists many pairs with a required third piece
  (Hullbreaker Horror + Sol Ring needs a permanent castable for {C};
  Inexorable Tide + Evolution Witness needs two 0-mana-value, 0-toughness
  creatures). The repo kept only the named cards, so every such pair
  floored a deck at Bracket 4. `combo_requires` now evaluates Spellbook's
  template query against the deck's other cards: met → counted; missing →
  not counted, and the bracket audit says so; a term it cannot evaluate
  (`otag:`, regexes) or a card not in the oracle cache → counted and
  marked "not checked". 149 of the shipped 1,500 combos carry `requires`,
  added from a fresh capture without changing any entry's cards.
- **`scripts/apply_bracket_swaps.py`** applies a deck,card_out,card_in
  CSV, refuses a swap whose out-card is missing or in-card already
  present, re-runs the bracket audit on the result before writing, and
  keeps a `.bak`. `scripts/bracket_downswaps_2026-12-22.csv` holds the
  owner's agreed swaps (Hash and Tidus POP dropped: their pairs lack the
  required piece).

### 2026-12-22 — Moxfield printing tails no longer end up in card names

- The paste importer did not know Moxfield's finish markers (`*F*` foil,
  `*E*` etched), so `1 Sol Ring (SOC) 427 *F*` was saved with the whole
  tail as the card name; a plain paste with only a few tailed lines kept
  them verbatim too. Forge leaves such a card out of the deck it plays,
  and the offline tools skip it. The owner's oracle refresh of 2026-12-22
  listed 100 such names. Both paths now save `1 Sol Ring`.
- `scripts/repair_dck_printings.py` fixes decks already saved that way:
  dry run by default, `--apply` writes and keeps a `.bak` beside each
  changed deck.

### 2026-12-22 — EDHREC bracket pages: new `bracket-<n>` slugs (BR-D4)

- EDHREC moved its bracket pages to `/bracket-<n>` after the 2026-12-14
  bracket update. The old `/exhibition` … `/cedh` pages still load but are
  frozen: for Trostani `/upgraded` counts 1,187 decks, `/bracket-3` 4,244.
  Average-deck requests now use the new slugs, so bracket-specific EDHREC
  signal reflects post-update decks again. Cached average decks fetched
  under the old slugs are not reused (the cache key follows the URL).
  Old slugs are still recognised when read back (`bracket_from_slug`,
  the dashboard preview).

### 2026-12-20 — Forge AI: turn planner measured, kept experimental

- **`plan` (patch 0007) is in the jar but off unless named.** It lets the
  AI choose a set of plays for the turn's mana instead of the first play
  it approves of. In `sim-ai.yml` run 8 it got Angelic Accord cast (13 of
  14 sightings alone, against 2 of 7 stock) but, alone, delayed Trostani
  by two turns and cut its activations on Batch 1 from 76 to 41; added to
  the three adopted fixes it moved the target cards little (23 of 54
  sightings cast against 24 of 45). `COMMANDER_BUILDER_FORGE_AI=1` does
  not include it. Full tables in `forge-patches/README.md`.
- **`sim-flow.yml` can run with the AI fixes on** (`AI`, default `1`, and
  `AI_ONLY`; manual inputs `ai` / `ai_only`), and prints the setting above
  each report.

### 2026-12-20 — `commander-goldfish`: the deck's opening turns, offline

Blind-spots survey gap 2 (owner-approved 2026-12-20). "The deck doesn't
flow" was visible only in Forge flow reports; `consistency` models lands
alone and feeds nothing.

- **New core module `goldfish`, CLI `commander-goldfish <deck.dck>`.**
  It plays the list by itself over 2,000 seeded shuffles (about 0.2 s)
  and reports per turn: lands on the battlefield, land drops made, mana
  available / spent / unused, cards in hand, commander cast; plus the
  odds of a ramp piece by turn 2 and 3, a spell by turn 3, and the
  commander on curve with a follow-up. `--compare other.dck` prints a
  before/after table; `--turns` (default 6, max 10), `--trials`,
  `--seed`, `--ramp-before-commander`, `--json`, `--oracle-json FILE`.
- **Ramp is read from oracle text:** land ramp (tapped or untapped,
  Cultivate's second land to hand, Terramorph's rebound), mana rocks,
  mana creatures, land auras, land-mana doublers. Removal, wipes and
  protection instants and sorceries are held, never cast. Every run
  lists what it recognised, what it held and which cards have effects
  it does not model.
- **Checked against the Forge flow run of 2026-12-19** (24 games per
  list). Lands on the battlefield, model / Forge, at turn 5: Current
  4.73 / 4.67, Batch 1 4.73 / 4.79, Target 5.19 / 6.00. The owner's two
  lists match within 0.16 of a land on every turn 1-6; the target list
  is under-predicted by 0.6 to 0.9 of a land on turns 4-6. Commander
  first cast: model 4.09 / 4.09 / 3.97, Forge 5.95 / 6.22 / 5.00 — the
  lists can cast it on turn 4, Forge's stock pilot did not. Cards in
  hand and unused mana at turn 9 match for Current and Target and not
  for Batch 1. The full table and the open gaps are in
  `docs/future-plans.md`; the tests pin both the agreements and the gaps.
- **A goldfish, not a game.** No opponents; repeatable card draw,
  one-shot mana, alternative costs and conditional tapped lands are not
  modelled.
- **No existing output changes.** With `COMMANDER_BUILDER_GOLDFISH=1`
  the Claude advisor request gains a `goldfish` key and the deck-judge
  prompt gains a per-deck block; unset, both are byte-identical to
  before. No health grade or score reads it.


### 2026-12-20 — `commander-reading`: what the commander does, and how the 99 meets it

Blind-spots survey gap 1 (owner-approved 2026-12-20). The tool read a
commander's oracle text only for a creature type, so every card was
graded on generic signals.

- **New core module `commander_reading`, CLI `commander-reading
  <deck.dck>`.** It reads the commander's text into triggers, products,
  needs and named types, then reads each card against that and reports
  relations (`enabler`, `multiplier`, `fuel`, `payoff`, `copy`, `type`,
  `trap`) with the clause of the card each came from, and a tier per
  card: `trap`, `engine`, `feeder`, `synergy`, `body`, `none`. `--card
  NAME` reads a candidate that is not in the deck; `--json`;
  `--oracle-json FILE` reads card text from a capture file.
- **On the owner's Batch 1 Trostani list:** 10 engine pieces (the five
  token doublers and Ojer Taq, Elspeth, Cleric Class, Seedborn Muse,
  Halo Fountain), 15 feeders, 19 other synergy cards, 8 bodies, 32 with
  no interaction read. Of the four batch-1 cuts it tiers Boon Reflection
  `engine` (it doubles the life Trostani gains), Lathiel and Black
  Panther `synergy`, Omnipresence `none`.
- **The rule file's own examples read correctly:** Roaming Throne with
  Zada and Helm of the Host with Yennett are `engine`; Chandra's Ignition
  with Zada is `trap`; Expedite with Zada is an enabler; Kiki-Jiki is not
  a copy effect for a legendary commander.
- **It says what it cannot read.** A fixed pattern vocabulary. Commander
  lines with no pattern are listed as not read; a commander it cannot
  read at all tiers every card `unknown`, never `none`.
- **No existing output changes.** With
  `COMMANDER_BUILDER_COMMANDER_READING=1` the Claude advisor request
  gains a `commander_interaction` key, the deck-judge prompt gains a
  block reading each changed card against the commander, and the
  heuristic advisor stops offering engine pieces and feeders as
  "off-theme" cuts (unset, it offers Anointed Procession as a cut from
  the owner's deck). Unset, all three are byte-identical to before.
- New `oracle_file` module: loads capture-lane oracle JSON as an offline
  card lookup. New fixtures: real oracle text for the three Miku lists
  (123 cards) and 26 cards for the other commanders.

### 2026-12-20 — `commander recs`: deck-conditional recommendations (FP-021 phase 1)

- **`commander recs <deck.dck>`** (`build_assist.py`): for every nonland
  card in the deck, reads its EDHREC card page and reports, per candidate,
  `fit` (mean share of those cards' decks that also run it), `x base` (fit
  over what general popularity alone would give), and the commander page's
  inclusion and lift. Adds and cuts. `--sort specific` ranks by `x base`.
- **Fetch budget:** one page per card through `edhrec_client`
  (`fetch_card_page`: 0.5 s apart, 24 h cache under `.cache/edhrec/cards/`),
  at most 40 cold fetches a run, with the counts printed.
- **`--g1`** measures the FP-021 gate; **`--pages <bundle>`** runs offline
  on captured pages. Result and caveats: `docs/future-plans.md`, FP-021.
  `fit` does not feed the advisor.
- The capture lane now waits 0.5 s between `url:` fetches.

### 2026-12-20 — Owner decisions: 300 s game clock, opt-in primer-link protection

- **Forge's game clock is 300 s, not 120 s.** Forge calls a sim game a
  draw at its clock and then logs every player as the winner; at 120 s
  that was 10 to 19 of about 75 compare games on the patched build.
  `forge_runner` passes `-c 300` (`COMMANDER_BUILDER_FORGE_CLOCK`
  overrides) and the per-game process budgets are 360 s, above the clock.
  Sims take longer; results before and after this change differ in how
  many games finish.
- **`commander adopt` no longer locks primer-linked cards by default
  (R3-D1).** A card-link is a reference. `--trust-primer-links` restores
  the lock; without it the report lists the cards the flag would protect.
  `Protect=` lines work as before.

### 2026-12-20 — Forge AI fixes, proven by flow data

The flow reports of 2026-12-19 showed Forge's AI sitting on the Trostani
deck's doublers and casting its four-mana commander on turn 6, so sims
understated the deck. This change finds out why, fixes what games could
prove, and lets the A/B sims run on the result. Everything is opt-in;
stock Forge and stock decisions stay the default.

- **Diagnosis from the AI's own verdicts.** Patch `0003` logs what the AI
  answers each time it considers a play (`AiDecision:` lines, with
  `-Dcb.flow=1`). The AI was not refusing the cards. It orders plays by
  mana cost, highest first, approves one at a time, and holds permanents
  for the second main phase; a cheaper doubler or the commander was
  answered `CantAfford` after something dearer, or a first-main-phase
  play, took the mana. `commander-flow` now prints these verdicts for the
  cards it lists as held.
- **Three AI fixes**, one patch each, each behind `-Dcb.ai` /
  `COMMANDER_BUILDER_FORGE_AI` (`1` = all, or a list of names):
  `engines` (token / counter / life / mana doublers are cast first and in
  the first main phase), `commander` (the commander is cast first and in
  the first main phase), `paylife` (Phyrexian Processor and its like get a
  life amount, are no longer skipped as unplayable, and are used in the
  AI's own second main phase).
  `COMMANDER_BUILDER_FORGE_AI_ONLY=[USER]` limits them to the deck under
  test. No hidden information, no extra mana.
- **Before / after, same jar, decks and seeds** (`sim-ai.yml`, 48 games
  per arm, CI runs `50590393583` and `50598643645`; full table in
  `forge-patches/README.md`):
  on the owner's Batch 1 deck the three four-mana doublers are cast in 92%
  of the games they are seen in (stock: 48%) and sit affordable in hand
  0.6 turns per sighting (2.9); the commander is cast in 42 of 48 games
  (33), on turn 4.64 on average (6.24), by turn 5 in 30 games (13);
  Phyrexian Processor goes from never cast (0 of 14 sightings) to cast in
  26 of 53 and activated 23 times. Protection spells are still held (cast
  in 44% of sightings, stock 52%). Won - lost with all three fixes on the
  deck's own seat: 25 - 20 (stock 19 - 19) for Batch 1 and 18 - 25
  (17 - 28) for Current: no regression, no difference 48 games can show.
- **Tried and dropped**, because the games said so: holding populate for
  the second main phase (it cut Trostani's populate activations from 53 to
  11 in 48 games), ranking lasting artifacts and enchantments above
  bodies (cast rate unchanged), and letting every token ability fire in
  the AI's own second main phase (nothing gained for Halo Fountain; the
  part that helped Phyrexian Processor was kept inside `paylife`).
- **A/B sims on the patched build.** A `sims/requests.json` entry with
  `"forge": "patched"` and `"ai": "1"` makes `sim-compare.yml` run the
  pair on the patched jar with flow logging and the fixes; with flow
  logging on, `commander-compare` keeps the per-game logs and prints a
  `commander-flow` report for both versions after the A/B summary
  (`--flow-cards`). Flow reports follow a deck across seats
  (`flow_report.unify_seat`), which seat alternation needs. A jar override
  that points outside `vendor/forge` is refused by `commander-compare`
  with the reason; a concurrent profile directory without `res/` gets the
  override's linked in.
- **The owner's pair on the improved AI** (`sim-compare` run
  `50598643695`, 73 games, fixes on every seat): Current 24 - 32 Batch 1,
  with commander first cast on turn 4.25 and 4.66. On stock Forge the same
  day (run `50586756376`, 79 games): 25 - 24. Three earlier compares of
  the same pair on earlier versions of the fixes gave 27 - 26, 27 - 23 and
  31 - 18 for Current, so a margin of this size is run-to-run noise for
  this pair, not a verdict. In the final compare 10 of 73 games were
  stopped by Forge's 120-second limit.
- **The AI-struggle counter counts again.** On Forge 2.0.16 the marker
  reads "default (ie. inherited from base class) implementation of
  confirmAction is used by X for <class>" and goes to stderr, so the count
  had been zero. `log_parser` (and `game_analyzer`, which now shares the
  pattern) match both wordings; `forge_runner` copies the stderr markers
  into the stdout it returns, under a header, before the last
  `Game Result:` line, so every existing parser and the saved game logs
  see them. They are counted but not attributed to a deck: stderr carries
  no turn order.
- **A game Forge stops at its time limit is not a win.** Forge's sim ends
  a game after 120 seconds and then logs every player as the winner.
  `commander-flow` counted those lines; it now reports such games apart
  ("stopped by Forge's time limit"), as neither win nor loss.
- **`ForgeRunner.run(seed=...)`** passes Forge's `-s` seed, for paired
  before/after runs.
- New: `forge-patches/0003`-`0006`, `.github/workflows/sim-ai.yml`,
  `.github/actions/patched-forge/flow_arm.py`,
  `tests/test_forge_ai_fixes.py` with two real-game fixtures. Details and
  limits: `forge-patches/README.md`,
  `docs/forge-ai-populate-halo-fountain.md`.

### 2026-12-20 — bracket update follow-ups (owner decisions BR-D1/D2/D3/D5)

The owner answered four of the five questions the 2026-12-14 bracket
update left open. Three are built, one is recorded as "do nothing yet".

- **BR-D1 — a rules stamp, not a new measurement era.** Knowledge-log
  schema v5 adds `bracket_rules_as_of`. Every writer stamps new rows with
  the rules in force (`bracket_rules.RULES_AS_OF`, "2026-12-14"). Rows
  already in the log keep NULL — "before the update or unknown" — and are
  never rewritten; the migration only adds columns and there is no
  backfill. An imported row keeps the stamps of the log it came from.
- **A second stamp: which Forge piloted the games.** `sim_pilot` is
  `stock`, `patched` (`COMMANDER_BUILDER_FORGE_JAR` set) or `patched+ai`
  (`COMMANDER_BUILDER_FORGE_AI=1` as well); NULL means stock, from before
  the stamp. Sims run before the AI fixes stay in the log and stay
  distinguishable from sims run after them. Soak rows carry both stamps.
- **Aggregates say when they mix.** No existing number changed.
  `commander-status` prints the counts by rules stamp and by pilot and a
  note when Bracket 3–5 rows mix rules or pilots differ; the same summary
  rides along in `stats_summary`, `fp013_gate_progress`,
  `/api/verdict_breakdown`, `commander-history`,
  `scripts/judge_agreement.py` (which also gives a per-pilot table) and
  `scripts/margin_analysis.py`.
- **BR-D2 — `commander-bracket-audit`** (`commander bracket-audit`): a
  read-only list of every deck whose `[B<n>]` tag the new rules
  contradict, with the reason in plain words, the estimated bracket and
  the estimator's confidence. Offline by default; `--deck-dir`, `--json`.
  It never writes, renames or retags.
- **BR-D3 — `scripts/recurate_bracket_pools.py`**: checks the curated
  pools against the new limits and proposes moves (old Bracket 4 decks
  over the new Bracket 4 limits go to the Bracket 5 pool). Dry-run by
  default; `--apply` rewrites pool JSON membership only, with a backup
  beside each file, and is meant to be run on the owner's PC.
- **BR-D5 — wait for data.** No heuristic was changed.
- **BR-D4 is still open**: EDHREC's bracket slugs and Moxfield's
  `autoBracket` need a capture before any change. Not touched.

New modules: `knowledge_stamps.py`, `bracket_audit.py`. Details in
`docs/bracket-rules-2026-12-14.md`.

### 2026-12-19 — user rules + swap ledger (handoff tasks 1–2)

The deck owner's handoff asked for two things the repo did not have: his
own deck-building rules, machine-readable and enforced; and a
human-readable ledger with one row per swap that shows *why* it was made
next to *what the sim said*.

- **His rules are a file the tool reads** — `data/user_rules.yaml`, his
  text verbatim (guards / signals / process), loaded and validated by
  `user_rules.py`. An unknown `kind`, a duplicate id or a missing `text`
  is a loud error naming the rule. `COMMANDER_BUILDER_USER_RULES` points
  at a personal copy.
- **PyYAML is now a core dependency** (the first one). The rules arrived
  as YAML and are meant to be hand-edited, and both the advisor and the
  guards read them. The desktop spec names `yaml` as a hidden import and
  already bundles the whole package `data/` directory; `package-data`
  gained `*.yaml`.
- **The advisor is given the rules.** `advisor_system_prompt()` appends a
  "User rules" block (every guard and signal, from the loader — not a
  hardcoded copy) to the base prompt. The JSON contract is unchanged; an
  OPTIONAL `swaps` list carries a per-swap `checklist` (quadrants in/out,
  role for role, dead in hand, oracle vs commander, known gaps,
  confidence). It is parsed tolerantly: absent or malformed means no
  checklist, never a failed audit.
- **Four guards are enforced in code** (`user_guards.py`, called from
  `auto_propose` and again when the deck file is written):
  `bracket_legal` (delegates to `bracket_rules`), `no_land_for_spell`
  (land for land is allowed; a land cut with no land in exchange is
  refused), `protected_cards` (the existing `Protect=` /
  `--protect-from` list, `match_key` on both sides) and `combo_check`
  (the full post-swap deck, commander included; a new game-ending
  two-card combo is refused in brackets 1–3). Refusals land in
  `dropped_for_bracket`, `dropped_for_protection`, and a new
  `dropped_for_user_guard` (`{guard, add, cut, reason}`) for the two
  guards that had no bucket. `no_sidegrades`, `engine_pieces` and
  `no_gift_removal` need a reading of the cards and reach the advisor as
  text only. No guard takes a simulation result: a sim gain cannot
  override one.
- **The swap ledger** — `commander-ledger` / `commander ledger`
  (`swap_ledger.py`). One CSV row per swap with the owner's 33 columns
  exactly and in order (a file with only those round-trips byte for
  byte), plus six appended columns: `exp_lift_in`, `exp_lift_out`,
  `reg_lift_in`, `reg_lift_out`, `signal_conflict`, `sim_source`.
  - Synergy and lift come from EDHREC's regular page **and its expensive
    page** (`fetch_commander_page(..., budget="expensive")`, same
    JSON-first path and cache); ownership from a ManaBox CSV or the
    registered collection; price from the Scryfall snapshot (unpriced
    stays blank, never 0); Game Changers and combos from `bracket_rules`
    and `combo_detection`; judgement cells from the advisor's checklist
    when blank.
  - `signal_conflict` is computed: verdict ADD while the card going out
    has the higher expensive-page synergy (regular page when that is
    missing). On his batch 1 it flags the Angelic Accord / Lathiel row
    and nothing else.
  - Sim cells come from the knowledge-log iteration that contains the
    swap, or from a `commander-compare` report (`--sim-report`). When one
    run covers several swaps every row gets the same numbers and
    `sim_source` says "batch of N — not per-swap". Zero decisive games is
    a blank margin, as in the log.
  - `probation_status` and `games_played_since` are his, edited by hand;
    no refresh writes them. Other filled cells are kept unless
    `--refresh-computed` is given, and judgement cells are never replaced.
  - XLSX output needs the optional `ledger` extra (`openpyxl`); without it
    `.xlsx` fails with one line naming the extra. CSV always works.
  - Stored as `swap_ledger.csv` beside the knowledge log (gitignored;
    `COMMANDER_BUILDER_LEDGER` overrides).

### 2026-12-19 — patched Forge: per-turn flow logging

Answers "where is the deck having issues during play". Stock Forge stays
the default everywhere; everything below is opt-in.

- **`commander-flow` / `commander flow`** (`flow_report.py`): reads game
  logs for one deck and reports missed land drops by turn, games stuck on
  few lands, dead turns, clogged hands, mana left unused, the first turn
  each mana value was cast, commander timing, mulligans, how it lost, and
  a per-card table (games seen / cast, turn seen, turn cast, turns held,
  turns held while affordable, activations, AI flags), plus "drawn but
  never cast" and "in the list but never cast" with `--deck-file`. Works
  on the STOCK log for everything that only needs land plays and casts;
  the hand, mana and held-card columns need `Flow:` lines and say so when
  they are missing.
- **Patch series** in `forge-patches/` against upstream `forge-2.0.16`
  (GPL-3.0): one new class and eight added lines in `SimulateMatch`. With
  `-Dcb.flow=1` the headless sim prints one `Flow: {json}` line per turn
  (schema in `forge-patches/README.md`); without it the output is stock.
- **Build lane** `.github/workflows/forge-build.yml` + composite action
  `.github/actions/patched-forge`: clone the tag, `git apply`, build the
  desktop jar only, cache on tag + patch hash, then one game with the flag
  and one without as proof.
- **Runner switch**: `COMMANDER_BUILDER_FORGE_JAR` (use that jar and its
  directory) and `COMMANDER_BUILDER_FORGE_FLOW=1` (pass the flag).
- **AI findings, no AI change** (`docs/forge-ai-populate-halo-fountain.md`):
  the AI does activate Trostani's populate and copies its best token; it
  uses Halo Fountain mostly for the draw mode after attacking and almost
  never for tokens. Also found: the `confirmAction` struggle marker is
  written to stderr and reworded in Forge 2.0.16, so the existing
  `log_parser` count has been reading zero.

### 2026-12-19 — Commander Brackets update of 2026-12-14

WotC's *Commander Brackets Beta Update – December 14, 2026* renamed the
brackets, re-ruled 3 and 4, merged the old 4 and 5 into a new 5, changed
the Game Changers list and sorted it into categories. The rules now live
in ONE table (`bracket_rules.py`) that every consumer reads; the reading
of old `[Bn]` tags is in `docs/bracket-rules-2026-12-14.md`.

- **The scraper was rejecting the live page.** The maintained format page
  changed shape with the update: five *category* entries ("Game Changer
  Wiki Permanent Fast Mana", …) instead of seven colour entries, so the
  colour-only completeness gate rejected it and every process served the
  stale 53-card bundled list. `game_changers` now parses both shapes
  (category first), keeps the all-entries completeness gate for whichever
  shape the payload is in (loud, by name, nothing cached), and matches
  `<auto-card …>` with attributes — the live page writes Mox Amber with a
  `face` attribute, which a bare-tag match dropped silently. Pinned
  against `tests/fixtures/wotc_commander_page_2026-12-19.txt` (verbatim
  cut of the 2026-12-19 capture); the 2026-09-09 fixture stays as the
  legacy shape.
- **Bundled list → 59 cards**, keyed by category, pinned name-for-name
  against both captures (the announcement article is
  `tests/fixtures/wotc_brackets_announcement_2026-12-14.txt`). Added:
  Griselbrand, Sylvan Primordial, Entomb, Demonic Consultation, Tainted
  Pact, Displacer Kitten, Mana Drain, Mox Opal, Mox Amber, Gemstone
  Caverns. Removed (no longer counted anywhere): Biorhythm, Coalition
  Victory, Consecrated Sphinx, Panoptic Mirror. New accessors
  `game_changer_categories()` / `permanent_fast_mana()` (never fetch).
  Cache file bumped to `game_changers.v3.json`: the old list still clears
  the 80 % trust bar against the new one, so a v2 cache would have been
  served as trusted.
- **New rules, everywhere they are encoded** — names (Exhibition /
  Battlecruiser / Clash / High-Power / Unlimited); B3 = up to 3 Game
  Changers and none from Permanent Fast Mana; B4 = up to 6, at most 3
  Permanent Fast Mana; B5 unlimited:
  - `bracket_estimator`: any Permanent Fast Mana Game Changer floors at
    B4 (named in the reason); 7+ Game Changers or 4+ fast mana floor at
    B5; mass land denial floors at **B5** (was B4 — the new Bracket 4
    keeps "no mass land denial"); extra turns floor at B4 on 2+ cards, or
    1 card plus a repeatable engine (was: 3+ cards, or 2 plus an engine).
    Mox Opal / Mox Amber left the non-Game-Changer fast-mana list.
  - `combo_detection.combo_bracket_floor`: a game-ending two-card combo
    floors at B4 **regardless of speed** — the late-game B3 allowance
    ("before turn six") is gone. 3+-card combos keep the B3 heuristic
    floor (the announcement bars only two-card combos). The mana-value
    machinery remains as the descriptive `is_late_game_combo`.
  - `card_score`: the `bracket_cap` gate enforces B4's six and the
    fast-mana caps; mass land denial is charged through B4; the first
    extra-turn card is free at B1–B3, a second is charged.
  - `_proposer_filters.enforce_bracket_caps`: B4 cap 6 (was 3), fast
    mana always dropped at B3 and capped at 3 at B4
    (`count_fast_mana_in_deck`); `deck_builder_personalize.steer_bracket`
    holds the same caps.
  - `deck_dashboard` / `web/routes_decks`: names from the table; the
    heuristic guess follows it (three Game Changers is a legal B3).
- **Audit / dashboard**: a `[B3]` deck holding a Permanent Fast Mana Game
  Changer is flagged by name — "Gaea's Cradle is Permanent Fast Mana — not
  allowed in Bracket 3 since 2026-12-14" — in `/api/deck_audit`
  (`bracket_warnings`, and in `warnings`), the dashboard legality banner
  and the Game Changers modal, which now shows each card's category and
  groups the full list by category (`web/static/bracket_rules_ui.js`).
  The audit's old "Bracket ≤ 3 expects 0 Game Changers" line was wrong for
  B3 and is gone. New `GET /api/rules/brackets`; `/api/game_changers` and
  `/api/rules/game_changers` carry `categories`.
- **Pins moved, each with a dated WHY** (none skipped or deleted): the
  late-game two-card-combo floors (3 → 4) in `test_combo_detection` and
  `test_bracket_estimator`; MLD floors (4 → 5); the extra-turn pins (two
  cards now floor; the one-shot-rebuy pins re-anchored on one card); the
  B4 proposer cap; bracket names in the dashboard payload pins; the
  2026-09-09 fixture pins (no longer equal to the bundled list — now
  pinned as "differs by exactly the announced changes"); the cache
  filename. New: `tests/test_bracket_rules.py`, the category-shape block
  in `tests/test_game_changers.py`, and a Playwright smoke
  (`tests/e2e/bracket-rules.spec.js`). The smoke server now fails the
  WotC fetch itself instead of relying on the socket guard.
- **Not changed, on purpose**: no deck file was renamed and no
  knowledge-log row rewritten; measurement eras are untouched. Deferred
  items are listed in `docs/future-plans.md`.

### 2026-10-02 — round-4 follow-up batch

The 11 FOLLOW-UP items of negative-mode round 4 (`NEGATIVE_MODE_ROUND4.md`
§4) plus the two sweeps the FIX-NOW batch left out. Each carries a pin
that fails without it.

- **A-04** — `backfill_web_margins --era-boundary-report` selects the
  boundary day on each row's UTC instant (`_row_instant_utc(...).date()`)
  instead of the raw `created_at` prefix, and prints the instant (with
  the stored stamp beside it when they differ). `measurement_era_for` is
  untouched.
- **A-08** — `analyst.analyze` returns the heuristic's `inconclusive`
  without escalating when decisive games are below the floor, so no LLM
  rung can render a verdict on a sub-floor sim; the LLM verdict rung treats
  a missing or unknown label as a parse failure (`LLMJsonError`, the loud
  degrade path) instead of coercing it to `neutral`. Four analyst pins
  moved from 5-6/11 (sub-floor) to 10-11/21 (noise band above the floor).
- **A-11** — dashboard price tile: subtitle reads "N priced non-land
  cards"; a land whose snapshot has no `prices` block now counts as
  unpriced (named, `price_partial: True`) instead of being skipped before
  the price step. Priced lands stay out of the tile's math.
- **A-12** — `backfill_web_margins` lists and (with `--apply`) NULLs the
  legacy era-4 shape `margin = 0 AND win_rate_old IS NULL AND
  win_rate_new IS NULL` on AB-shaped rows above the fence; a measured tie
  (margin 0 with win rates) is untouched.
- **A-13** — an explicit `--sim-fillers` list that seats a `[REF]` /
  `[CONTROL]` / `[PREMADE]` / `[USER]` deck prints one `NOTE:` line naming
  the prefixes seated and stamps `sim_report["fillers_overridden"] = True`
  on the auto-curate row and the bandit row; the confirm sim prints the
  note. Helpers in `filler_policy` (`filler_override_note`,
  `mark_fillers_overridden`, `print_filler_override_note`).
- **B-05** — `judge_agreement.analyze` carries `per_version`
  (`{prompt_version: gates over that version's rows}`) and
  `pooled_informational`; the render prints a per-version G1/G2/G3 block
  and marks the pooled gates informational when versions are mixed.
- **B-06** — negation window: `drop*` / `skip*` / `nothing` dropped as
  PRE cues, `against` dropped as a POST cue (kept as PRE); `but` / `only` /
  `except` break the window's scope. `nothing` survives only as the
  mention's direct object ("sacrifice nothing"). Six affirmative sentences
  pinned, and the three PRIMER_CORPUS appendices are now fixtures
  (`tests/fixtures/primer_corpus_appendix_*.txt`) with their slug lists
  pinned — the trim moves none of them.
- **B-07** — a win "heading" is a bare whole-line title (`fullmatch`, at
  most four words) or a markdown-marked line (`## …`, `**…**`); "Combo
  pieces I cut" no longer makes the cut list under it "how it wins".
- **B-10** — the WotC payload is trusted only when all seven
  `Game Changer Wiki <colour>` entries matched with at least one name;
  a missing entry is rejected by name on stderr before the 80 % gate and
  nothing is cached. The "Game Changers Info" entry is never harvested.
- **B-11** — `atomic_write_text` resolves `os.path.realpath` first, so a
  symlinked `config.json` / deck is written through (the link survives);
  the docstring records that an existing parent's mode is never narrowed.
- **B-18** — the proposer's two cut guards (`auto_propose`,
  `apply_proposal_to_deck`) key `Protect=` with `collection.match_key`
  instead of `lower()`, so a curly-apostrophe or accented `Protect=`
  holds on `commander improve` / auto-curate.
- **B-02 sweep** — the remaining strict CLI deck readers migrated to
  `dck_utils.read_deck_text`: `archetype` (its decode failure used to be
  swallowed into a silent "midrange"), `_proposer_cli`, `improve_search`,
  `meta_test`, `compare_versions`, `combo_detection`, `deck_identity`,
  `lift_analysis` (deck and corpus reads), `oracle_store`,
  `moxfield_push`, `improvement_advisor` (CLI reads).
- **B-14 diacritics** — `collection.match_key` folds diacritics (NFKD,
  combining marks dropped, ligatures spelled in ASCII) on top of the R3
  apostrophe fold: `Lim-Dûl's` = `Lim-Dul's`, `Æther` = `Aether`.
  `name_key` is deliberately unchanged (the collection and lift matrix
  store unfolded keys). New `collection.fold_diacritics`.
- **Tests** — new `tests/test_atomic_io.py`; the
  `test_build_deck_defaults_bracket_to_3` flake noted in the backlog was
  not reproduced in three full-suite runs and repeated random-order runs
  of `tests/test_web_app.py`; the backlog note stays.
- **forge-canary actions.** The run annotations flagged `setup-java@v4` as deprecated and `setup-python@v5` / `upload-artifact@v4` as Node 20 builds; aligned on `setup-java@v5`, `setup-python@v6`, `upload-artifact@v5` (the versions the other workflows already use). `actions/cache@v4` kept: its warning is non-fatal and a newer major was not verified.
- **Web import lane reads Archidekt URLs.** The desktop "Import" box handed any URL to the Moxfield id parser, so `https://archidekt.com/decks/60036` became Moxfield id `60036` (a 502, or a silently different deck). Found by the full-walkthrough e2e lane on its first live import. `web/_helpers.fetch_deck_from_url` dispatches by host like the CLI importer, stamps `Archidekt=`/`Source=archidekt` and keys the primer sidecar on `archidekt:<id>`; UI copy says Moxfield or Archidekt; pinned on the real Archidekt capture fixture.
- **Two UI bugs found by the full two-deck walkthrough (CI runs 37047209262 / 37051424339).** (1) The cheaper-printings disclosure under the price tile appended to a variable from the function it was extracted from (`tl`), a ReferenceError the moment live pricing reported any cheaper printing; the error also aborted the compare result's rendering, so the save-iteration block never appeared after a real Forge compare. Renders into its own slot now. (2) Opening Settings refreshes the collection state asynchronously and that refresh blanked the textarea, so a list pasted before the GET returned was wiped and Save imported nothing while saying "saved". The textarea is cleared only after a successful import or clear; Playwright smoke `settings-collection.spec.js` forces the race.
- **Walkthrough lane.** `tests/e2e/full-walkthrough.spec.js` + `.github/workflows/e2e-full.yml` (dispatch or push on the lane's files): two real decks, 75 rows across every route, page and action, live EDHREC/Scryfall, one real Forge compare, per-page screenshots and a PASS/FAIL checklist printed into the job log. `scripts/walkthrough_local.cmd` runs the same lane in the owner's installed Chrome against the running app and pushes the results.

### 2026-10-02 — canary profile; EDHREC inclusion drift

- **forge-canary, second cause.** With the bundle fix in, the canary ran a
  4-game pod to completion with 0 wins on both sides. A freshly extracted
  bundle ships only `forge.profile.properties.example`, and with its keys
  empty Forge reads decks from `~/.forge` on Linux (pinned from the real
  example file, `tests/fixtures/forge_profile_properties_example_2026-10-02.txt`),
  so nothing the workflow seeded into `vendor/forge/userdata` existed where
  Forge looked. New `bootstrap.ensure_forge_profile` writes `userDir=./userdata`
  (never over an existing profile); `download_forge` calls it after a bundle
  extraction and the canary calls it before seeding. On red the workflow now
  prints where Forge actually put things and uploads `~/.forge` logs too.
- **EDHREC inclusion was 0 for every card.** Live `json.edhrec.com`
  cardviews carry `num_decks`, `potential_decks`, `synergy`, `lift` and
  `trend_zscore` and no `inclusion` key (0 of 221 on the captured Krenko
  page, `tests/fixtures/edhrec_commander_page_krenko_2026-10-02.json`); the
  parser read `inclusion` and produced `inclusion_pct == 0.0` throughout,
  which silently emptied the heuristic advisor's inclusion gates. One
  `_entry_from_cardview` builder now derives inclusion as
  `num_decks / potential_decks` (EDHREC's own displayed number), honours an
  explicit `inclusion` first, and carries EDHREC's `lift` on `CardEntry`.
- **Lane.** `url:` captures every url line in a request; one failing URL no
  longer aborts the rest.

### 2026-09-28 — forge-canary: Forge releases ship a bundle, not a fat jar

- **Bug.** `forge-canary.yml` was red on every weekly run since it was
  written (5/5, 2026-08-31 to 09-28): `bootstrap.download_forge` looked
  for a `forge-gui-desktop-<ver>-jar-with-dependencies.jar` release
  asset. The real release (captured through the lane, pinned in
  `tests/fixtures/forge_release_latest_2026-09-28.json`) ships
  `forge-installer-<ver>.jar` (IzPack) and `forge-installer-<ver>.tar.bz2`;
  no release since 2.0.08 (2026-01-01) has carried a standalone fat jar,
  so the canary never had a release it could download. The picker's
  test fixture had been a guess at the shape.
- **Fix.** `_pick_forge_asset` prefers a standalone fat jar if one ever
  returns and otherwise takes the bundle; `download_forge` verifies the
  GitHub-published sha256, extracts the bundle flat into `vendor/forge`
  (the jar sits at the archive root next to `res/`, pinned by
  `tests/fixtures/forge_bundle_2.0.14_listing.json` — a listing made in
  the runner, the 302 MB asset itself never committed) with the same
  zip-slip guards as the JRE path, and deletes the archive. The error
  for a release with neither shape now names the assets it saw.
- **Lane.** New `probe: <url>` request form: download an asset in the
  runner, print size + sha256, commit only its member listing.

### 2026-09-16 — negative-mode round 4, FIX-NOW batch

The 18 FIX-NOW items of the fourth negative-mode round
(`docs/ollama-analysis/NEGATIVE_MODE_ROUND4.md` §2/§4), as adjudicated by
the cross-examiner; every item carries a regression test. The 11
FOLLOW-UP items are listed in `docs/future-plans.md` ("Round-4
follow-ups"). No knowledge-log row is rewritten.

#### Fixed

- **B-15** — `fetch-archidekt-capture.yml` gains `workflow_dispatch:`
  (with a `request` input) beside the push trigger, so the capture lane
  registers on master at merge (the R3 F-17 ask).
- **A-01** — `collect_deck_status` on a MISSING deck raised `ValueError`
  (the C-08 routing passed a None fallback); it falls back to the
  version-stripped stem again, per its own docstring.
- **A-02** — `/api/verdict_breakdown` and `/api/pricing_series` merge rows
  under the posted stem AND the stable id (new
  `deck_identity.candidate_deck_ids`, shared with `/api/iterations`), so
  the pills and the sparkline survive `backfill_deck_ids.py --apply`.
- **A-03** — the web `save_iteration` writer stores the stable deck id
  (provenance id, else version-stripped stem) for filename-shaped ids;
  `deck_identity`'s "every writer" claim is now true. Landed after A-02.
- **A-07** — `classify_swap_direction` gains the `intent_ward` mirror of
  the C-12 `staple_ward` branch (intent-only + `both`, no staple-only).
- **A-09** — `stats_summary` counts `inconclusive`; `commander-status`
  prints it.
- **A-10** — `POST /api/save_iteration` keeps `price_partial` on a
  caller-supplied `pricing` block (400 when that block is not an object).
- **A-05 / A-06** — Games radios: badge rule is `decisive > floor`, the
  tooltip says "expected to reach" (never "cleared"), 1v1 mode uses one
  pair (no pods, no filler fraction), the run-status line prints the run's
  total, and labels recompute on a mode change.
- **B-01** — primer sidecar readers decode tolerantly (`errors="replace"`
  + one WARN naming the sidecar) and catch `(OSError, ValueError)`;
  `sidecar_identity_warning` reads the deck through `read_deck_text`;
  `judge`/`improve` keep `--preferences` on a bare `Intent` when
  `learn_intent` fails (`intent.learn_intent_keeping_preferences`).
- **B-02** — `improvement_advisor.advise` reads the deck through
  `dck_utils.read_deck_text` at both sites; `/api/audit?source=heuristic`
  no longer 503s on a cp1252 deck (W-04 completed for the advisor).
- **B-03** — `--strategy bandit` threads the learned intent into
  `advise()` (`intent_themes` / `free_text_themes`), so `--preferences`
  steers the bandit's arms.
- **B-04** — free-text fence: docstring no longer claims the fence cannot
  be forged; in-band lines starting with `<<<FREE-TEXT` / `>>>END-FREE-TEXT`
  are prefixed so no line inside the fence is fence-shaped
  (`primer.fence_free_text`, moved beside `clip_for_prompt`).
- **B-08** — header-less (pre-R3) sidecar on re-pull: text equal to or
  starting with the new render keeps the old text (hand notes) under a
  fresh header (`unchanged`, reason "identity header added"); differing
  text is `replaced_headerless` and the import says so — never
  "upstream changed".
- **B-09** — `PUT /api/deck_source` keeps the deck's line ending
  (`dck_meta.line_ending`) and uses `[^\r\n]` in every `Moxfield=` regex;
  the GET also sees the line on a CRLF deck now.
- **B-12** — `/api/import_deck` (UI/desktop lane) writes the primer sidecar
  after the exclusive create and reports it in a `primer` reply field.
- **B-13** — `parse_primer` strips C0/C1 controls and DEL on both branches
  (tabs and newlines kept); the sidecar is the sanitised render.
- **B-14** — adopt keys BOTH DFC faces (`_face_keys`) for `Protect=`,
  auto-protection and the linked-present check, so a back-face
  `Protect=` protects the card.

### 2026-09-09 — the three "Open bugs from the audit"

All three items carried under "Open bugs from the audit" in
`docs/future-plans.md` since 2026-07-25.

#### Fixed

- **Bug 1 — the Game Changers scraper reads the current WotC page.**
  Since the site refresh the list is not in the HTML body but inside a
  JavaScript payload as escaped strings, grouped under eight "Game
  Changer Wiki <color>" entries as `<auto-card>` items; the `<li>` scan
  saw only chrome (five names, zero overlap), the trust gate rejected
  every fetch, and every process served the bundled fallback. A
  payload parser now runs first (the legacy scan stays as the fallback
  shape), pinned against a VERBATIM capture of the live page fetched
  through the CI lane's new `url:` form
  (`tests/fixtures/wotc_commander_page_2026-09-09.txt`): 53 names,
  identical to the bundled list, trusted. The capture was consumed and
  deleted per the lane discipline.
- **Bug 3 — the test suite now ENFORCES offline.** `tests/conftest.py`
  gains an autouse `network_block` fixture: every non-loopback socket
  connect (and the `getaddrinfo` step before it) raises
  `NetworkBlockedError` naming the test and the host; a blocked attempt
  that a degrade guard swallows fails the test at teardown instead.
  Loopback / AF_UNIX stay open (Flask test client, desktop tests'
  127.0.0.1 servers) and the loopback egress proxy some sandboxes set
  (`HTTPS_PROXY=http://127.0.0.1:…`) is stripped so it cannot tunnel
  through that allowance. The error is deliberately not an `OSError`,
  so urllib does not wrap it and the retry helpers do not back off on
  it. `live` marker + `--run-live` registered (text identical to PR #85's
  hunks) for the explicit-consent lane. Three shared opt-in seams
  (`offline_scryfall`, `offline_edhrec`, `offline_game_changers`) make
  the upstreams miss instantly for pipeline-level test families.
  Measured: the three `test_deck_builder` cases that reached WotC and
  Scryfall behind degrade guards went from 44 s / 35 s / 34 s to under
  10 ms each; the whole file from 57 s to 0.6 s. Pinned by
  `tests/test_network_block.py`.
- **Bug 2 — an unpriced card is counted and named, never dropped.**
  The oracle snapshot dir is shared with `forge_py`, whose trimmed
  writer stores no `prices` block; `deck_pricing` and the dashboard
  tile silently skipped such cards, so a deck total could be quietly
  short. New core `price_status` module (shared by both readers)
  classifies every card as priced or unpriced-with-reason
  (`no snapshot` / `snapshot has no prices block` / `no usd price`);
  `deck_pricing.price_deck_text` returns the total plus
  `n_unpriced` / `unpriced[]` / `partial`, the audit payload carries
  `unpriced_cards_original|proposed` and `price_partial`, the dashboard
  tile carries `n_unpriced_cards` / `unpriced_cards` / `price_partial`,
  and the trimmed-schema case prints one loud `[pricing]` stderr line
  pointing at `commander-oracle-refresh`. The UI labels a short total
  "≥ $X · N unpriced (partial)" with the names; `save_iteration` accepts
  a `price_partial` bool that lands as `pricing.partial` on the row, and
  `commander-status` renders "(partial)" next to that row's Δ. Every
  writer in this repo (`lookup_card`, `refresh_card`,
  `write_snapshots_from_bulk`) already persisted the full object — the
  trimmed writer is the sibling project's — so the writer-side fix is a
  pin (`tests/test_snapshot_writers_keep_prices.py`) that this repo
  never becomes a second source of price-less snapshots. Reader
  regression: `tests/test_deck_pricing.py` drives the real reader over
  a mixed-schema temp dir. The dashboard's full-payload pin
  (`_PIN_EXPECTED`) gained the three new keys deliberately.

### 2026-09-03 — round-3 fixes (core)

The statistics / simulation findings of the third negative-mode round
(`NEGATIVE_MODE_ROUND3.md` §2, C-01…C-14 and S-1…S-4), as adjudicated
by the cross-examiner. Every fix carries a regression test that fails
without it; no knowledge-log row is rewritten by library code — the two
backfills are dry-run-by-default scripts.

#### Fixed

- **C-08 — one `deck_id` per deck, across versions.** New
  `deck_identity` module: `resolve_deck_id` reads `Moxfield=` (bare
  publicId, unchanged), then `Archidekt=` (namespaced
  `archidekt:<id>` — the C3 lane was stem-keyed before), then the
  VERSION-STRIPPED filename stem via the proposer's own version regexes.
  The two unattended writers (`_log_auto_curate_iteration`,
  `_log_bandit_pull`) and `iteration_loop` pass `stable_deck_stem`
  instead of the raw stem, so a hand-built deck's v2/v3/v4 rows are one
  deck again and the auto-curate writer threads `parent_id` (it looked
  up "prior iterations" by the just-bumped stem and found none).
  `status` reads through the same function. Existing rows: new
  `scripts/backfill_deck_ids.py` (dry-run by default, `--apply`), which
  re-keys only filename-shaped ids and never touches `parent_id` or a
  measurement column.
- **C-03 — decision C1 on every filler path.** New `filler_policy`
  module owns the `[USER]`/`[CONTROL]`/`[PREMADE]`/`[REF]` exclusion;
  `compare_versions._pick_filler_pairs` (web A/B, `commander-compare`,
  `commander-iterate`, `meta_test`) now filters the curated pool through
  it — the pool is a *candidate* list and legitimately carries `[REF]`
  decks, which were being seated as fillers — and
  `run_match._fallback_opponents` applies the same list (it skipped only
  `[USER]`/`[PREMADE]`). Exclusions are printed; a pool that cannot seat
  a pod after them raises naming the counts by prefix.
- **C-01 — sub-floor sims are `inconclusive`, not `neutral`.**
  `analyst.heuristic_verdict`'s decisive-floor branch now returns the
  schema's own label for "measured, not decided"; `iteration_loop` maps
  it to `stop`; the LLM rung's schema and accepted labels include it.
  Default `commander-iterate` runs (20 pod games) no longer land in
  per-deck tallies as trustworthy near-ties, and sub-floor ≥40-game runs
  no longer count toward the FP-013 gate. Four pinned tests re-pinned
  deliberately.
- **C-02 — a confirm sim that runs and FAILS is `inconclusive`.** Both
  replication sites (`_default_replicate_fn`, the bandit evaluator) test
  one predicate, `_confirm_sim_completed` (`status == 'done'`), instead
  of `ab is None`; a crashed-JVM/skipped confirm no longer rewrites the
  completed row to `pending` beside a `replication` record of fabricated
  zeros — counts are `None`, `ran: False`, error carried.
- **C-05 / C-07 — the era-boundary instructions work.**
  `backfill_web_margins.py --era-boundary-report --apply-era-shift`
  relabels the boundary day's stored stamps (the write that survives
  `init_db`; NULLing by hand was re-stamped era 4, moving the constant
  alone touched nothing) and the report prints both steps. Row times
  and `--commit-time` are compared in UTC, the zone `created_at` is
  written in; the flag accepts the offset `git log --date=iso-strict`
  prints, a bare time is UTC and the header says so.
- **C-06 — `measurement_era_for` fails closed.** A non-ISO stamp
  (`garbage`, `2026-8-14`, `08/14/2026`) is treated like a missing one
  (era 1 by id only, else NULL) instead of sorting lexically into era 4.
- **C-09 — verdict provenance on the last two writers.**
  `improve_search`'s round and `iteration_loop`'s analyst writer stamp
  `verdict_params`; the `_proposer_sim` comment claiming it was the last
  writer without it is corrected.
- **C-10 — web provenance is server-computed.** `save_iteration` always
  recomputes `suggested_verdict` from the row's own split; a client copy
  that differs is kept under `client_suggested_verdict` and never read.
- **C-11 — "40" is 40 per pod, and the page says so.** New
  `GET /api/sim_settings` reports this host's pod count and the decisive
  constants; `app.js` rewrites each Games option's label and tooltip
  with the real total, expected decisive count and binomial noise
  (40×4 = 160 games, ~80 decisive, ±0.06 — not the 40-total ~20 / ±0.11
  the static tooltip quoted).
- **C-12 — all-staple swaps with some intent fits are `staple_ward`.**
  With at least one generic-only staple and no intent-only card,
  `both` cards count toward staple dominance; any remaining swap with a
  `both` card that reaches no dominance is `mixed`, never `neither`.
- **C-13 — `inconclusive == inconclusive` is not agreement.**
  `judge_agreement` computes the agreement rate over pairings both
  instruments decided and reports undecided / both-inconclusive counts
  separately.
- **C-14 — one `margin` convention.** New `knowledge_log.
  decisive_margin` (NULL when no game was decisive) is the helper every
  writer and the margin backfill route through; `_ab_to_iteration_fields`
  and `iteration_loop` no longer store `0` where the web writer stored
  NULL. Readers migrated, history untouched.
- **C-04 — sim-time guard on the `Name=`/stem invariant.** `compare()`
  preflights both decks through `dck_meta.check_compare_name_alignment`:
  a `Name=` that does not normalize to its own stem (a hand-copied
  pair) or two stems that normalize alike are refused with the
  `rewrite_name_to_stem` remedy before a game is spent; a nameless deck
  only warns.
- **S-1 / S-2 / S-3 / S-4.** Tribal intent match is whole-word
  (`Elf` no longer matches `yourself`); the punisher-tax comment no
  longer names a card the pattern does not cover; `init_db` refuses a
  hand-edited two-row `schema_version` with the remedy instead of a bare
  UNIQUE traceback; judge dimension scores must be integers (`1.5` is
  discarded, `2.0` accepted).

### 2026-09-03 — round-3 fixes (FP-018 + web)

The FP-018 and web/CLI findings of the third negative-mode round
(`NEGATIVE_MODE_ROUND3.md` §3–§4, F-01…F-18 and W-01…W-10, W-12, W-13),
as adjudicated by the cross-examiner. Every fix carries a regression
test that fails without it. Two FP-018 sentences in the 2026-08-27
block below were proved false by the review and are corrected here
rather than rewritten in place: "the adopt flow routinely builds
free-text-only intents" (nothing in production built an `Intent` with
free text — see F-01) and "Imports write a `<deckstem>.primer.md`
sidecar (never empty, refuse-clobber semantics)" (Archidekt lane only,
and "refuse-clobber" meant stem-following naming, not overwrite
protection — see F-06/F-07/F-08).

#### Fixed

- **F-01 — free-text intent has a production writer.** `learn_intent`
  reads the deck's `<stem>.primer.md` into `Intent.stated` (refusing a
  sidecar whose header names another deck) and takes
  `pilot_preferences` from the caller; `commander judge` and `commander
  improve` gain `--preferences` / `--preferences-file` (one reader,
  `intent.resolve_preferences`, shared with `adopt`). 018.2's judge
  block and advisor bias are reachable from production for the first
  time.
- **F-03 — the free-text bias is additive.** Free-text slugs travel on
  a new `--free-text-themes` flag (`improve` → `_proposer_cli` →
  `advise(free_text_themes=)`), capped at 2, fetched IN ADDITION to the
  advisor's 4 derived pages and marked `CommanderPage.soft_bias` so they
  rank adds but never join the cut-protection known-set. The tribe page
  is no longer evicted.
- **F-05 — free text is fenced data.** The judge's intent block wraps
  each quote in `<<<FREE-TEXT id=<hash> chars=N` … `>>>END-FREE-TEXT
  id=<hash>` (the id is a hash of the text, so a payload cannot close
  its own fence); the system prompt says only fenced text is quoted
  data. `JudgeReport.prompt_version` (`2026-09-03.r3-fence`) is stamped
  on every report and `judge_agreement` tallies rows per version so a
  prompt change is never read as a change in the decks.
- **F-04 — negation-aware, word-bounded preference matching.**
  `free_text_theme_slugs` uses word-bounded patterns and drops a mention
  inside a negation window ("no tokens", "not a lifegain deck", "afraid
  of lifegain players", the real "Lifegain is brutal against this
  deck"); a bare singular "artifact"/"enchantment" is a card
  description, not a theme. `--preferences` help says preferences are
  read as affirmative keywords.
- **F-02 / F-10 / F-16 — one front-face key.** New
  `collection.match_key` (case-folded front face + apostrophe fold +
  whitespace collapse) on both sides of adopt's card-link cross-check,
  the protection union, `Protect=` matching and `prose_mentions` (now
  word-bounded). DFC embeds (`Front // Back`) match the `.dck`'s front
  face and are auto-protected; a curly-apostrophe `Protect=` pins the
  card; `Opt` no longer matches `option`.
- **F-06 — the Moxfield lane writes the sidecar too** (plain text per
  the corpus study, Appendix C pinned); the false "no capture in this
  repo" comment is gone.
- **F-07 / F-08 — sidecar identity and honest overwrite.** The sidecar
  carries a `primer-source` header (source id + description hash).
  `store_primer_sidecar` reports written / refreshed / unchanged /
  refused: same source with changed words refreshes, same words leaves
  the file (hand edits survive), another source's sidecar is never
  overwritten (loud WARN). Readers (`adopt`, `learn_intent`) refuse a
  header that does not match the deck's `Moxfield=`/`Archidekt=` id;
  the web DELETE route removes the sidecar with the deck;
  `snapshot_deck` copies it; a re-pull whose upstream dropped its
  description removes the deck's own stale sidecar.
- **F-09 — unresolved cards are never proposed as cuts**; past 25%
  unresolved the suggestion pass is refused naming the remedy; the
  "never touch … lands" sentence is printed only when every card
  resolved; `commander-init`'s decline text no longer promises an
  on-demand prime the cache-only commands cannot do.
- **F-11** unrecognized card-links are reported separately from
  oracle-resolved drift; **F-12** `quoted_win_lines` is word-bounded
  and heading-aware (the paragraph under a "Win Conditions" heading is
  quoted; no exclusion word list); **F-13** the two "rebuild
  unreachable" pins are load-bearing (8-swap corpus, AST subscript
  check); **F-14** non-Delta JSON is refused as a primer and card-link
  lines are JSON-encoded; **F-15** `offline_game_changers` warns once on
  stderr, sets `_FALLBACK_USED`, and `swap_label` records
  `staple_list_source`; **F-18** `main_count` counts cards.
- **W-01** `PUT /api/deck_source` accepts only a Moxfield URL / id and
  writes atomically; **W-02** the request gate refuses any `/api/`
  request whose `Sec-Fetch-Site` is neither `same-origin` nor `none`
  (side-effecting GETs were outside the CSRF gate); **W-03** a UTF-8
  BOM no longer disables the `[metadata]` parsers (`dck_utils.strip_bom`
  at the three sites); **W-04** one `.dck` reader
  (`dck_utils.read_deck_text`: BOM-stripped, non-UTF-8 decoded with
  replacement + a loud per-file warning) replaces the strict reads in
  the web routes and the intent/adopt/judge readers; out-of-dir symlinks
  are not listed; **W-05** the web import uses the CLI's
  `safe_filename`, NUL / over-long names are 400s, NUL in a deck id is
  a 404, `MAX_CONTENT_LENGTH` is 8 MB; **W-06** `parse_deck_id` (both
  lanes) raises on anything but a deck URL / id, `fetch_deck` validates
  and URL-quotes, `verify_against_source` refuses a non-id `Moxfield=`
  line; **W-07** `deck_dir` must be an absolute, NUL-free, existing
  directory; **W-08** `save_config` writes atomically at 0o600 (parent
  0o700); **W-09** new core `atomic_io.atomic_write_text` (re-exported
  by `web._helpers`) backs the build worker, `deck_source`,
  `rewrite_name_to_stem`, and the import route creates exclusively;
  **W-10** `rewrite_name` / `set_bracket_unverified` keep a CRLF deck's
  line endings and the atomic writer writes bytes verbatim, so an
  unchanged GET→PUT is byte-identical; **W-12** the desktop launch test
  injects the instance lock and every desktop test runs under a
  per-test `COMMANDER_BUILDER_LOCK_DIR`; **W-13** a Playwright spec
  drives `/api/audit/stream` through the real SSE client against a
  stubbed stream.

### 2026-08-27 — FP-018 "Adopt a deck" (slices 018.1–018.3)

#### Added

- **`primer` module (018.1).** Deck primers become first-class:
  `parse_primer` branches on provenance — Archidekt descriptions are
  Quill Delta JSON (string ops render verbatim, `card-link` embeds
  render as the card name, image embeds as nothing), Moxfield/plain
  text passes through untouched — pinned by two real captures (the
  single-op hazel primer and deck 86888's 59-op formatted Delta, new
  fixture `archidekt_primer_delta_86888.json`). Imports write a
  `<deckstem>.primer.md` sidecar (never empty, refuse-clobber
  semantics) with the card-links block preserved; `.dck` format
  untouched. *(Corrected 2026-09-03, R3 F-06/F-07/F-08: this was the
  Archidekt lane only, and "refuse-clobber" meant stem-following naming
  — the file was overwritten on every re-pull. Both lanes write it now,
  with an identity header and honest overwrite rules; see the round-3
  block above.)* Prompt use goes through `clip_for_prompt` — explicit
  truncation marker, never silent.
- **Free-text intent (018.2).** `Intent` gains `stated` (the deck's
  own primer) and `pilot_preferences` (the adopter's words). Both flow
  into the judge's intent block, clearly labeled, and soft-bias the
  advisor via `free_text_theme_slugs` — a keyword→slug map bounded to
  `staples`' existing theme vocabulary, so free text can steer
  attention but cannot invent themes the app doesn't recognize.
  **Free text never drives G3 swap labeling**: an intent carrying only
  free text labels `unknown` exactly like `intent=None`
  (`classify_swap_direction` now guards on structured signals — the
  adopt flow routinely builds free-text-only intents, and without the
  guard those pairings would enter G3's population with a fabricated
  `staple_ward` direction). The two judge boundary tests moved with
  the boundary, deliberately. *(Corrected 2026-09-03, R3 F-01: no
  production code built an `Intent` with free text at the time — the
  guard was right, its stated rationale was not; `learn_intent` and the
  `--preferences` flags are the writers, see the round-3 block above.)*
- **`commander adopt` (018.3).** Deterministic, offline, read-only:
  (1) a grounded explanation — the primer's plan cross-checked against
  the actual list (cards it names that are/aren't present, packages by
  role/theme, the author's win-line paragraphs quoted verbatim, never
  paraphrased); (2) small preference-steered suggestions reusing
  `deck_builder_personalize`'s like-for-like passes, clamped to the
  polish tier's budget by constant — no mode parameter, no
  `resolve_tier`, no rebuild env var read: **the rebuild tier is
  structurally unreachable**, not defaulted off. Primer card-link
  names are auto-Protected; prose-only primers get an explanation
  without auto-protection and the output says so (harvest evidence:
  exact names exist only as Archidekt embeds). "No primer" — the
  common case, ~75% of even top-ranked decks — degrades to a
  list-grounded explanation, stated as absent, never an error.

### 2026-08-27 — DFC import fix, dead-backend retirement, G3 computable

#### Fixed

- **DFC/MDFC deck lines now emit the FRONT FACE.** Archidekt names
  double-faced cards `Front // Back` with a 2-element `faces` array;
  the adapter passed the joined name through verbatim, so an
  MDFC-heavy import produced 47/100 lines (including the
  `[Commander]`) that Forge's loader could only rescue via its
  front-face fallback index — and `deck_health`'s `_MDFC_LANDS`
  matched 0 of 14 Pathways. `_entry_name` now returns `faces[0]`'s
  name for `transform` / `modal_dfc` layouts only (split, adventure,
  and EDHREC partner-pair names keep their `//` — the separator is
  overloaded, so layout gates the cut, never string matching). Pinned
  by `archidekt_deck_mdfc_shape.json`, a live capture of an
  Esika-commander deck (MDFC commander, Pathways, transform cards);
  the previously open, test-asserted MDFC name-shape gap is closed.
- **`analyst.ollama_verdict` retired** (same dead-code shape as
  `proposer.ollama_propose`, retired 2026-08-17): nothing in the repo
  could ever set `AnalystConfig.use_ollama`, so the backend had zero
  production callers. Loud `NotImplementedError` stub + retirement
  note; the `analyze()` router rung makes NO call and prints the note
  instead — raising inside the quiet `except NotImplementedError`
  fall-through ladder would have been silently swallowed (pinned by a
  zero-calls spy test).
- **`commander-doctor`'s local-model check tells the truth.** It
  delegated to a hand-rolled `/api/tags` probe that said OK when the
  daemon was up but the configured model was never pulled. It now
  delegates to `local_model.LocalModelClient.preflight` (one source of
  truth for the `ollama pull <model>` remedy); flag off → GREEN with
  no socket opened.

#### Added

- **Deck-judge kill criterion G3 is computable** (it was pre-registered
  prose with no measurement). Each judged swap is labeled
  `staple_ward | intent_ward | mixed | neither | unknown` from its
  added cards (staple = `UNIVERSAL_STAPLES_LC` ∪ offline Game
  Changers; intent = theme slugs / tribal / key wincons via new
  `staples.card_theme_slugs`, which `detect_themes` now sums so the
  two can't drift; `game_changers.offline_game_changers()` keeps the
  judge cache-only). `judge_agreement` reads the arms with
  pre-registered numbers (2026-08-27, before any data):
  P(kept | staple-ward) − P(kept | intent-ward) > 0.20, each arm
  ≥ 10 labeled pairings; thin arms print NOT COMPUTED naming the
  short arm, never "passing". `intent=None` labels `unknown`, never
  `staple_ward`. The judge is never shown the label (pinned).
- **CI capture lane accepts commander searches.** `request.txt` in
  `tests/fixtures/_captures/` now also takes `commander:<name>` lines
  (Archidekt v3 search, most-viewed public hit, every line tried in
  order) alongside numeric deck ids — the mechanism that found the
  MDFC capture deck, and the lane FP-018.4's primer-corpus harvesting
  will reuse.
- **FP-018 "Adopt a deck" scoped** in `docs/future-plans.md`: primer
  parsing (Quill Delta → text sidecar), free-text intent
  (`stated` / `pilot_preferences`) flowing into judge + advisor, and a
  `commander adopt` flow — grounded explanation plus polish-tier-capped,
  preference-steered small modifications (primer-named cards
  auto-Protected; the rebuild tier structurally unreachable).

### 2026-08-20 — three defects the new Playwright smokes found

#### Fixed

- **The unverified bracket tag now survives the next click.** The
  deck-editor PUT's `bracket_tag_unverified` flag was derived per
  request from "did THIS save change the mainboard?", so clicking
  "Save changes" a second time without touching anything compared the
  just-written text against itself, answered false, and closed the modal
  with the warning gone — the [B3]-filename-over-a-B4-list pool-poisoning
  path reopened by the most natural next click. The state now lives in
  the deck's own `[metadata]` block as `BracketUnverified=<n>` (new
  helpers in `dck_meta`, following the `Protect=` / `PoliticsGuard=`
  precedent Forge ignores), is reported by every `deck_text` GET and PUT,
  and is retired only where a bracket is genuinely recomputed: the
  dashboard's `bracket_estimate` agreeing with the filename tag. Storing
  the DIGIT is what makes a retag self-clearing — rename the file to
  `[B4]` and a `=3` marker stops describing anything.
  `moxfield_import._merge_local_metadata` carries the marker across
  same-id re-imports alongside `Protect=` / `PoliticsGuard=`: a re-import
  rewrites the mainboard, so it must never be the thing that retires it.
- **The bracket warning looks like a warning.** It rendered in `.muted`,
  the same grey as the "Saving…"/"Saved." chatter it replaced. New
  `.status-warn` class (`--warn` token, same bordered idiom as
  `.replay-truncated-banner`); `.muted` is now routine status only, and
  every writer to the save-status line goes through one helper so a warn
  class cannot linger on the next message.
- **A soft dashboard refresh no longer blanks the sidebar selection.**
  `highlight(null)` cleared `.active` / `aria-current` from every deck
  row before checking whether it had a row to select; it now resolves the
  row by deck id and, failing that, keeps the current selection.

### 2026-08-17 — owner-decision batch 1: honesty, scope, and provenance

Follows the 2026-08-17 review of the sixteen open product decisions
raised by three AI review rounds plus a negative-mode critique.

#### Added

- **LLM deck judge, Phase 1** (`deck_judge.py`, FP-016 — observe-only,
  off by default behind `COMMANDER_BUILDER_DECK_JUDGE`). A blinded
  panel of six judgments (three per presentation order, agreement
  counted on the deck so position bias is a detector, 5-of-panel
  supermajority else `inconclusive`) answers the question the sim
  cannot: is the candidate better built for its intent at a real
  table. Stored as schema-v4 `judge_verdict`/`judge_report` beside —
  never instead of — the sim verdict; it cannot advance a deck or gate
  anything, and `scripts/judge_agreement.py` tracks the pre-registered
  kill criteria that decide whether it ever becomes more. Blinding is
  enforced structurally (the prompt builder can only see card names —
  deck files' `Name=` lines carry v1/v2 and would leak the answer).
- **Round-2 decisions implemented (R2-D1..D6, owner review 2026-08-20).**
  `--strategy bandit` finally writes history: one knowledge-log row per
  ACCEPTED pull (manifest = the single swap, snapshot = the candidate,
  provenance-stamped sim report, parent-chained) — restoring revert,
  lineage and FP-013 counting for the one strategy that had none; only
  accepting pulls log, since a pull is an iteration exactly when it
  changes the deck. A confirmation that could not RUN now labels its
  row `inconclusive` instead of the self-contradictory `pending`.
  Skip-retirement splits structural (retires immediately) from
  transient (never retires) with every reason explicitly classified —
  and fixing that exposed two cold-start bugs the decision alone would
  have shipped (a flaky arm could starve siblings of their first pull,
  then monopolize the remaining rounds; `_cold_start_order` now
  interleaves by skip count). The unattended loop is repositioned in
  copy as a false-positive-proof screen whose expected overnight
  outcome is "nothing advanced", with the corrected throughput numbers
  (0.13%/round, ~1.3% per 10-round run) printed beside the 1-in-1,600
  figure. `backfill_web_margins.py --era-boundary-report` lists the
  2026-08-14 rows for the owner's era-boundary call, zero writes.
- **Archidekt adapter pinned against the real API** (R2-P18, from a
  live CI capture of an owner-provided deck). The documented
  `includedInDeck` invariant was FALSE against real data (a Sideboard
  can be `true` — the flag is per-deck user state, not a category-name
  property); `fetch_deck` now raises when the API omits card data
  (`intentionallySkippedCardData`), closing a path that wrote a 0-card
  deck and printed success. Nine card entries kept byte-for-byte
  verbatim with provenance; the MDFC name shape remains an open,
  test-asserted gap.
- **`commander` umbrella CLI + guided `commander-init`** (decisions B1
  and B2). One front door aliases all 28 hyphenated scripts 1:1 with
  grouped help; a tripwire test fails when a script is added without a
  subcommand. `commander-init` sequences dependency check → oracle
  prime → deck acquisition → pool curation with measured cost warnings
  before anything expensive, `--yes`/`--dry-run`, and resumability by
  probing real artifacts (jar present, cache count, candidates, pool
  JSON) instead of a state file.
- **Playwright web smokes** (decision B3) — the 4,300-line `app.js`'s
  first automated tests: twelve hermetic smokes (verdict-radio
  discipline with production's own p-values, `Name=` restamp, error
  paths, era sub-lines), mutation-checked before landing, plus a
  path-filtered `web smokes` CI job. They immediately found the
  dismissable bracket warning (fixed same day — see below).
- **Weekly real-Forge canary** (decision B4) — one 4-game pod against
  the LATEST Forge release every Monday, reusing
  `calibration_check.py`'s good-deck-vs-do-nothing-controls contract;
  raw Forge logs upload on failure.
- **Local-model tier for narrow tagging** (`local_model.py`, decision
  A4 — the question this review started from). Local models stop doing
  proposal/verdict work and start doing tasks where the evidence is
  *supplied* and the answer comes from a closed list: `role_tag` and
  `archetype_tag`, each degrading to the existing deterministic
  classifier on any failure. Preflight checks the daemon *and* that the
  model is pulled, naming the exact `ollama pull` command. Taxonomies
  are imported from `staples`/`archetype` rather than copied, so they
  cannot drift. Ships with an agreement harness that measures the tier
  against the deterministic classifier — reporting agreement, expressly
  not accuracy — because whether this tier earns production use is a
  question for data. Off by default behind
  `COMMANDER_BUILDER_LOCAL_MODEL`; no production call site is wired to
  it yet, deliberately.
- **Politics guard (on by default).** Forge's AI does not negotiate,
  pick an archenemy, or model an opponent's incentive to pay a tax, so
  goad / monarch / vote / tempting-offer / Rhystic-tax / pillow-fort
  cards read to the sim as no-ops — and a loop that cuts what doesn't
  move the margin will "empirically" cut exactly the cards that define
  multiplayer Commander. `staples` now tags them from oracle text (six
  tags, with guards so cumulative-upkeep "unless you pay" and soft-
  counter "unless its controller pays" don't match), and the advisor's
  cut paths exempt them: the heuristic loop, `card_score`'s ranking,
  and the orchestrator (the only path Claude's and bracket-peers' cuts
  traverse). Skips are disclosed as `AdviceReport.skipped_for_politics`.
  *Correction 2026-08-20 (round-2 review R2-P09/P10): the original
  entry claimed "all three cut paths" as if that were every cut path in
  the program — `auto_propose`'s curation stage was NOT covered (its
  candidate pool was filtered, but its post-response net enforced only
  `Protect=`, so a curator deviation could still cut politics cards),
  and the tax pattern missed the punisher template ("that player may
  pay... If the player doesn't"), i.e. Smothering Tithe — the card the
  pattern's own comment named. Both fixed in the round-2 batch.*
  Per-deck opt-out: `[metadata] PoliticsGuard=off`, carried across
  re-imports, failing safe to ON on any unrecognized value.
- **Archidekt is a real single-deck import lane** (`import_deck(source=)`
  / `--archidekt`). Acquisition previously rode Moxfield's undocumented
  private API alone, so one ToS or CDN change stranded imports,
  harvest, bracket peers and meta-test references simultaneously.
  Fallback fires on 5xx/403/URLError/parse failures but NOT on 404 — a
  working API saying "no such deck" must not silently import a
  different one — and no id translation is attempted. Moxfield-only
  capabilities (bulk bracket harvest, top-likes search) now name the
  working alternative when they fail.
- **`measurement_era` on every knowledge-log row** (schema v3). The log
  spans four incompatible measurement regimes — pre-seat-attribution,
  mixed win-rate denominators, head-to-head margin verdicts, and
  significance-based verdicts — and nothing marked which row belonged
  to which, so any pooled analysis silently mixed them. Date decides
  the era and id only breaks ties; rows whose era can't be established
  stay NULL rather than guessed. Supersedes the `--min-id 314`
  heuristic in STATUS.
- **`COMMANDER_BUILDER_REBUILD_TIER`** — auto-mode may now select the
  30+30 rebuild tier only when this is set. That tier is a ~6x cost
  multiplier gated on the deck-health score, which has never been
  validated (the same epistemic class as CardScore, which failed three
  pre-registered gates). `--mode rebuild` is unaffected.

#### Changed

- **The bracket-unverified warning survives no-op saves** (found by the
  new smokes on their first day): the state moved into a
  `BracketUnverified=<n>` `[metadata]` directive — read from disk so a
  textarea edit can't dismiss it, storing the bracket digit so a
  retag self-invalidates, cleared only where a bracket is actually
  computed (the dashboard estimator, matching the declared tag; a
  `?bracket=` override can never clear it), and carried across
  re-imports. It also gets warning styling instead of the muted
  routine-status class.
- **`proposer.ollama_propose` retired.** It fed all 706 lines of the
  browser audit prompt — which opens "STEP 0 — ASK ME FIRST" — to
  `llama3.2:3b` and waited 600 seconds for a complete swap manifest. A
  tool-less 3B model could only fail to parse or fabricate, and nothing
  in `src/` ever enabled the path anyway. It is now a loud
  `NotImplementedError` pointing at `local_model` (deleting it would
  turn imports into an `ImportError` that explains nothing), and
  `propose()` no longer calls it at all — a raise inside the router
  ladder would have been swallowed by the quiet fall-through contract,
  recreating the silent degrade this fixes.
- **`--sim-games` defaults to the verdict floor** (40 pod games, from
  `min_sim_games_for_verdict()`) instead of 5. At 5 games `--run-sim`
  could only ever record `inconclusive`, so the flagship
  close-the-loop flag structurally could not close the loop. A cost
  line prints before the spend, and `--smoke` restores the 5-game
  sanity check while saying plainly it will record inconclusive.
- **Unattended improve runs replicate before advancing.** A candidate
  now needs a SECOND independent A/B in the same direction before it
  becomes the base deck. Greedy round-chaining defaults ON (a false
  `kept` otherwise becomes the baseline every later round is measured
  against); the interactive bandit explorer defaults OFF, since UCB1
  already re-pulls arms. `--replicate` / `--no-replicate` override.
  A failed replication invents no new verdict label: the row takes the
  second run's verdict plus a `replication_failed:` note, with run 1's
  sim report intact. Confirmed swaps cost 2x sim time.
- **Host-header validation on the web server.** The `before_request`
  hook now rejects any request whose Host isn't loopback
  (`127.0.0.1` / `localhost` / `::1`, optional port), closing the
  DNS-rebinding path by which a malicious page could become
  same-origin with the local UI and read decks or `PUT /api/config`.
  Serving with `--host 0.0.0.0` now 403s LAN Host headers — the
  intended trade for a personal localhost tool.
- **`[REF]` decks no longer fill sim filler seats.** They were
  popularity-selected (Moxfield top-likes) exactly like `[PREMADE]`
  decks, which are excluded for that reason; `[REF]` remains a pool
  *candidate*, since a ranked seat and an unranked filler seat are
  different jobs.
- **README states the bot-meta caveat** where it makes the
  ground-truth claim: a `kept` verdict certifies "better against
  Forge's AI" — an AI that misplays whole card classes and loops ~25%
  of soak games — not "better at your table."


### 2026-08-14 — AI-review roadmap: five correctness/currency fixes

Implements the joint top-5 roadmap from the 2026-08-13 two-AI review
(code reviewer + MTG domain analyst; findings and cross-examination
recorded in the mtga-advisor repo, `docs/ollama-analysis/`).

#### Fixed

- **Auto-propose now applies the proposal to disk** before simming
  (`iteration_loop.propose_then_iterate`): it proposes against the OLD
  deck, materializes `--new` via `apply_proposal_to_deck`, records the
  APPLIED adds/cuts as the manifest (LLM intent kept under
  `requested_*`), and fails fast if `--new` already exists. Previously
  the recorded manifest and the simmed diff were unrelated, poisoning
  the knowledge log.
- **Web `save_iteration` stores the signed margin** (`new_wins -
  old_wins`), ignoring the absolute `ComparisonReport.margin` the
  propose_swap payload carries. Web-saved regressions no longer read as
  improvements in pooled analysis.
- **Commander's free first mulligan is modelled** (`consistency.py`,
  CR 103.5c) — the module previously claimed the rule doesn't exist
  while `deck_builder_manabase` depended on it; every keep/on-curve
  stat was systematically pessimistic.
- **Land-band contradiction resolved**: `deck_health` imports the
  builder's `LAND_COUNT_BAND` (33-40) instead of a hand-kept (33,38),
  so the grader stops docking the app's own 39-40-land builds.

#### Changed

- **A/B verdicts are significance-based** (`analyst.heuristic_verdict`,
  `_proposer_sim._verdict_from_ab`): decisive = head-to-head wins only
  (filler-won pod games no longer count), and kept/reverted requires an
  exact two-sided binomial test vs p=0.5 at alpha 0.05 (>= 15-5 at 20
  decisive) instead of a game-count-invariant |margin| >= 4 — which
  labeled ~half of neutral swaps confidently. LLM-facing sim summaries
  now carry `signed_margin`, `winner`, `draws`, `h2h_decisive`.
- **Bracket estimator re-based on the 2025-10-21 / 2026-02-09 official
  bracket rules**: two-card-combo floor defers to `combo_detection`'s
  speed rule (late pairs are B3-legal), the repealed 4+-tutor auto-bump
  is demoted to a labeled power heuristic, and the extra-turn B4 floor
  keys on chainability (3+ cards, or 2 + a recursion/copy enabler)
  instead of bare count >= 2.
- **EDHREC ingestion is JSON-first**: commander/tag/salt/average-deck
  fetchers try `json.edhrec.com` before falling back to the
  `__NEXT_DATA__` HTML scrape.
- **Manabase tiers modernized**: the 10 triomes (3+ color identities)
  and the 10 MKM surveil duals (top budget-tier two-color duals) join
  the essentials tiers; `target_land_count` learns optional MDFC
  spell-front discounting.

#### Added

- **Extra-turn and MLD card lists are regenerable from oracle
  snapshots** (`scripts/refresh_card_lists.py --only extra-turns|mld`,
  diff-and-review like the MDFC flow) and both hardcoded fallbacks
  gained their well-known misses (+7 extra-turn, +8 MLD names). Tutors
  stay curated — oracle text can't separate tutors from fetches/ramp.
- **Legality staleness surfacing**: `LegalityReport` carries
  `data_age_days` + `data_warning` when backing oracle snapshots are
  older than 45 days (WotC now runs seven B&R windows a year), and
  `commander-doctor` gained an oracle-snapshot freshness check.
- **Sim-coverage warning on the dashboard**: deck names are
  preflight-checked against the vendored Forge card-script corpus;
  cards Forge can't simulate surface as a warning pill + detail modal
  instead of silently-partial sim data.

### 2026-08-05 — FP-010: desktop EXE rebuilt against current master

#### Changed

- **Desktop EXE refreshed** (`python scripts/build_desktop.py`) against
  `master` @ `d084ddf`. The previous freeze (2026-07-29) had pinned the
  packaged app at roughly PR #53; the rebuild picks up ~25 PRs' worth of
  surface — FP-016 replay-lite (`web/routes_replays.py`,
  `static/replays.js`, Replays nav), the consistency deck-health tile,
  the adaptive change budget (`change_budget.py` + the audit Mode
  select), the progressive-dashboard/sidebar-filter web UX batch
  (`/api/dashboard/core`, `/api/dashboard/section/<name>`), FP-017
  (`edhtop16_client.py`), and the dashboard outage guard.
- **`packaging/commander-builder.spec` needed no changes** — this is a
  docs-only commit. The 2026-07-29 collect-everything strategy
  (`collect_submodules("commander_builder")` + whole-dir `datas` for
  `web/static`, `web/templates`, `data/`) absorbed every new module and
  asset automatically. Confirmed rather than assumed: 102 of 102
  first-party modules are present in the frozen PYZ, all 9 static assets
  ship, and the served `app.js` / `replays.js` / `nav.js` /
  `deck_health_ui.js` / `app.css` are SHA-256 identical to the repo
  files (no stale bundle). No new package-data files landed, and the
  documented repo-root `data/` exclusion still holds.
- **Live-probe verified** against the frozen server: `/` serves the
  current shell (sidebar deck-filter markup + Replays section),
  `/api/health` ok on the `Documents\CommanderBuilder\decks` library,
  `/api/decks` 258 user+premade (`?all=1` → all 492 `.dck`),
  **`/api/replays` → 200** (the old EXE 404'd it), and
  `/api/dashboard/core` → 200 with both deferred sections fetching
  `status: ok`.

### 2026-08-05 — FP-017: cEDH tournament results as a fourth corpus source

#### Added

- **`edhtop16_client.py`** — importer for edhtop16.com's public,
  unauthenticated **GraphQL** API (`/api/graphql`; probed live
  2026-08-05, no HTML scraping). Pulls top-performing commanders with
  their tournament statistics (`count`, `conversionRate`, `winRate`,
  `topCuts`, `metaShare`), their top-finishing entries with full
  maindecks and standings, and derives per-card presence across those
  winning lists (`card_presence`). One POST carries a commander's
  stats *and* ~20 complete decklists, so this source costs 1 request
  per commander rather than Archidekt's ~26.
  House client conventions throughout: injectable
  `fetch_json(url, payload)` seam, `.cache/edhtop16/` at a 24h TTL,
  **no-cache-on-empty** (the site is Cloudflare-fronted and answers an
  unknown commander with HTTP 200 + GraphQL `errors`, so a 200 is not
  proof of data), 429/5xx retry with `Retry-After` honored and clamped,
  deterministic 4xx never retried, loud degrade to empty on failure.
  Per-card presence is withheld below 8 entries — "we don't know" must
  never render as "nobody plays it".
- **Fourth reference-corpus source, gated to bracket 5.**
  `build_reference_corpus` gains a `fetch_tournament_lists` seam,
  consulted **only** when `bracket == 5` (`bracket=None` is refused
  too). The gate is enforced in the client as well, so no consumer can
  route around it. Honors the PR #40 partial-source rule: asked and got
  nothing marks `edhtop16` partial and takes the 1h TTL; gated off is
  NOT partial (nothing failed — we chose not to ask). New
  `ReferenceCorpus.tournament_decks` counts merged tournament lists, so
  a B2-B4 corpus is assertably clean of cEDH data.
- **`scripts/margin_analysis.py --features tournament`** — exploratory
  regressor lane over FP-017 card statistics
  (`tt_coverage`, `tt_mean_presence`, `tt_staple_share`,
  `tt_fringe_share`, `tt_mean_card_winrate`), following the PR #58
  `card_score` pattern with the same multiple-testing honesty output.
  Cache-only (no network inside a regression loop) and bracket-5-gated;
  a sample with no B5 decks reports every feature unavailable and says
  why, instead of looking broken.
- **`commander-tournament`** CLI (leaderboard mode / per-commander
  mode). Every output path prints the scope note.

#### Notes

- **Scope and honesty (docs/future-plans.md FP-017):** bracket-5
  humans only; **no claim that any of it transfers to casual
  brackets**; **exploratory data source, NOT a predictor** — nothing
  here has passed a gate, presence rates are sampled
  best-finish-first and are soaked in selection bias. The reason for
  the caution is on the record: FP-015 whole-ordering failed its gate
  twice, FP-015 per-swap failed with a *negative* rho, and FP-002
  closed REFUTED at n=93 after an n=66 false positive. Wiring this
  into recommendations without its own pre-registered gate is
  explicitly not planned.

### 2026-08-05 — Adaptive change budget (`--mode auto`)

#### Added

- **Adaptive change budget** (`change_budget.py`): the deck-level
  0-100 health score now decides HOW MUCH to change; the empirical
  Forge A/B verdict still decides what stays (the FP-002/FP-015
  honest division of labor — the score carries no win-rate claim).
  `resolve_tier`: >=75 → keep (0-2), 55-74 → polish (5+5), 35-54 →
  overhaul (15+15), <35 → NEW `rebuild` tier (30+30); score
  unavailable → polish fallback with a printed note.
- `--mode auto` on `commander-advise`, `commander-auto-curate`, and
  `commander-improve`: resolves the tier from the deck's health score
  at run time and prints e.g. `auto mode: overhaul (health 42/100)`.
  Opt-in, NOT the default (budget escalation multiplies curator +
  Forge cost); explicit modes and default runs are unchanged.
- `rebuild` tier: 30+30 through the existing proposer/curator
  plumbing, plus a manabase-rebuild step (default on for rebuild
  only; `--no-manabase-rebuild` opts out) that recomputes the land
  mix via the FP-014 Karsten per-CMC model and stages balanced,
  land-count-neutral swaps through the same legality path and A/B
  verdict machinery as every other change.
- Web audit: `suggested_mode` payload field (rendered as "suggested
  mode: <tier> (health N/100)" in the health-grade header) and a
  Mode select in the audit controls with an "Auto" option
  (`?mode=polish|overhaul|free|rebuild|auto`; absent = no capping,
  previous behavior).

### 2026-08-05 — Dry-run arm guard + FP-015 record correction

#### Added

- **`guard(validation)`: dry-run result files are now
  self-identifying, and the pooled analysis refuses them.** Incident
  (2026-08-05): a collaborating machine's
  `validate_card_score_perswap.py --dry-run` output, written to a
  shared `--out` path, was byte-shape-indistinguishable from a
  completed arm's result file; `pool_perswap_results.py` accepted it
  (contributing 0 measured / 30 skipped swaps) and a pre-registered
  unblinding fired on the false premise that both arms were complete.
  Two gaps closed: (1) the per-swap harness's `--out` JSON gains a
  top-level `dry_run: true/false` field (true iff `--dry-run`;
  absence means unknown/legacy) and the human summary line calls out
  a dry run loudly; (2) the pooled script REFUSES any input whose
  top-level `dry_run` is true (loud error naming the file, exit 2, no
  override), and refuses any input contributing zero measured swaps
  unless `--allow-empty-arm` is passed — the error names both
  possibilities (unlabeled legacy dry-run vs genuinely empty arm) and
  the override; when the override admits an empty arm, a prominent
  caveat line is printed (stderr + human output) and recorded as
  `empty_arm_caveat` in the pooled JSON.

#### Changed

- `docs/future-plans.md` (FP-015 FINAL, 2026-08-05): record
  corrected — box2b's file was later identified as dry-run output,
  not a completed arm; the registered pooled run therefore
  mechanically evaluated box1's arm alone (n = 36 measured swaps).
  The gate verdict (FAIL; negative rho) stands as box1's registered
  result; box2b's arm, if recovered or re-run, will be analyzed
  independently as a replication.

### 2026-08-05 — FP-015 pooled per-swap analysis, committed BLIND

#### Added

- **`feat(validation)`: `scripts/pool_perswap_results.py` — the
  two-box pooling step of the FP-015 per-swap pre-registration,
  COMMITTED BLIND: written, tested and merged BEFORE any real per-swap
  result file was read (pre-unblinding), so the pooled analysis cannot
  be shaped by the data.** Takes two or more
  `validate_card_score_perswap.py --out` summaries (one per arm),
  extracts each arm's measured swaps with the harness's own
  `_measured` predicate (skipped swaps and failed decks excluded
  exactly as the single-run summary excludes them), tags each swap
  with its `source_file`, and applies the pre-registered 2026-08-01
  gate to the POOLED swaps. All statistics are IMPORTED from the
  single-run harness, never reimplemented — tie-correct Spearman
  (`spearman_test`, seeded one-sided permutation p at 10,000
  shuffles), Welch top-vs-bottom contrast (`group_contrast`), and the
  verbatim verdict strings (`gate_verdict`, newly extracted from
  `build_summary` as a pure move so both scripts share one gate) —
  because drift between single-run and pooled math would invalidate
  the pre-registration. Prints per-arm counts, pooled n, pooled
  rho/p, the group contrast with its Welch interval, the gate verdict
  verbatim, and the multiple-testing honesty line (one pre-registered
  conjunction; per-arm breakdowns exploratory). Tests are synthetic
  hand-computed fixtures only (ties in both scores and margins, a
  skipped swap, a failed deck, N=3 arms, malformed-file errors).

#### Changed

- `docs/loop-rate-investigation-2026-08.md`: one clarifying line at
  the era-split rates naming the denominator convention (May box2b
  17.2% is per-ROW, 31/180; the share tool's comparison instruction
  is per-SIM, 31/165 = 18.8%; folded identically per box, so no
  conclusion changes — but the two must not be mixed).

### 2026-08-03 — Consistency signal wired into deck health + audit panel

#### Added

- **`feat(consistency)`: wire the orphaned `consistency.py` (built
  2026-07-25 per REVIEW-2026-07-24 §2.1, previously zero importers)
  into its intended consumers.** New
  `deck_health.consistency_signal(deck_text)` — a compact projection of
  `consistency.opening_hand_stats` (keepable-opener %, mulligan rate,
  avg lands in 7, 3-by-t3 / 5-by-t5 land drops, commander-on-curve,
  color screw; quoted on the play) at 2,000 trials / seed 0 so the
  audit stays fast and deterministic; card data rides the same
  disk-cached `_lookup_card_safe` path and the same majority-failure
  outage contract (unavailable ⇒ `None`, never a fabricated 0.0) as
  the other Scryfall-typed signals. Surfaced as a new `consistency` key
  in `compute_deck_health` → the `/api/audit` `deck_health` payload →
  a new "Consistency" tile in the deck-health panel (same tile markup +
  sr-only state-text a11y conventions; explicit "unavailable" tile on
  `None`, same as mana sinks). **ADDITIVE ONLY, by decision:** the
  signal is reported alongside the existing ones and deliberately NOT
  folded into `compute_health_grade` — a new grade component would
  silently re-grade every deck; existing signals, scores, and grades
  are byte-unchanged (pinned by test), and the payload change is
  schema-additive per the FP-015 precedent (new key, existing keys
  untouched). `consistency.py` moves from unwired to wired in
  `docs/architecture.md`'s module table.

### 2026-08-01 — FP-015 per-swap validation harness (run pending)

#### Added

- **`feat(validation)`: `scripts/validate_card_score_perswap.py` — the
  per-swap A/B harness the 2026-07-31 tier-3 conclusion named as
  FP-015's only reopening path.** Measures individual swaps instead of
  whole-ordering bundles: per deck, run the advisor's candidate-add
  generation once, score every candidate with CardScore via the
  flag-independent internals (`card_score.deck_context` + `score_card`;
  `COMMANDER_BUILDER_CARD_SCORE` is never flipped), record the full
  ranked list, select top-K/bottom-K (default 3/3), stage each as a
  single-swap deck (the add + the advisor's top matchable cut, held
  fixed per deck so margin differences are attributable to the add)
  through the shared `_apply_swaps_to_dck` legality path, and A/B sim
  each vs the unmodified base. Reuses the tier-3 harness machinery
  (compare seam, in-deck-dir staging, `Name=` restamping, try/finally
  staged-deck cleanup, staged-text degeneracy skips, per-deck failure
  containment with partial-result summaries, `--null-replicates`).
  Summary carries pure-stdlib Spearman (tied ranks mid-ranked, seeded
  one-sided permutation p), a Welch t-based top-vs-bottom interval, a
  multiple-testing honesty note, and the **pre-registered gate**:
  predictive iff rho > 0 with p < .05 AND top-group mean margin >
  bottom-group mean margin. 31 offline tests via injected
  advise/score/compare fns. No sims run yet — the gated verdict awaits
  the real 6-deck run.

### 2026-07-30 — Replay-lite: turn-by-turn game replays (FP-016)

#### Added

- **`feat(replays)`: opt-in game-log persistence + web replay viewer.**
  Three slices, all from Forge's OWN sim stdout (no forge_py, no engine
  changes): (1) `replay_store.py` — with
  `COMMANDER_BUILDER_KEEP_GAME_LOGS=1` (or `--keep-logs` on
  `run_match` / `compare_versions`) every sim's stdout is split per game
  and written to `~/.commander-builder/replays/<run>/game_<n>.log` +
  `index.json` (decks, winner + eliminations via the existing parser
  attribution, duration, truncated marker), recorded at the single
  `ForgeRunner.run` seam so every harness is covered; thread-safe under
  the parallel pod dispatcher (locked game-number allocation, atomic
  index writes); **total store bounded** (~500MB default,
  `COMMANDER_BUILDER_REPLAY_CAP_MB`) with oldest-run eviction at write
  time and a sticky `cap_reached` stop for the in-flight run —
  unbounded log growth is forbidden (39GB-incident insurance). Flag off
  ⇒ byte-identical sim behavior, pinned by test. (2)
  `replay_timeline.py` — pure log→timeline parser (turns + active
  player, life events + per-turn totals, eliminations with Forge's loss
  reasons, best-effort casts/attacks, game result) reusing the
  log_parser/game_analyzer regex vocabulary; truncated/aborted logs
  yield partial timelines with an honest `truncated` marker. (3)
  "Replays" left-rail section — `GET /api/replays` + `GET
  /api/replay/<run>/<game>` (validated ids, resolved-path containment,
  clean JSON 404s) and a keyboard-accessible run → game → collapsible
  per-turn viewer (`replays.js`, native `<details>`, PR #36 a11y
  conventions). Log-replay is deliberately COARSER than forge_py
  state-level replay — FP-007 slice 5 stays parked for that.

### 2026-07-29 — Desktop EXE refresh (FP-010)

#### Changed

- **`chore(desktop)`: PyInstaller spec refreshed and EXE rebuilt** against
  everything shipped since the first FP-010 freeze (mobile-responsive
  layout, accessibility overhaul PR #36, Build-from-scratch tab + async
  build/sim job endpoints, premade deck `type`, FP-007
  card-reference/rules/library nav). `packaging/commander-builder.spec`
  now bundles the whole `src/commander_builder/data/` package dir
  (`oracle_diff_buckets.json` was previously missing from the bundle)
  and collects all of `commander_builder` as hidden imports so route
  handlers' lazy in-function imports survive freezing. Repo-root
  `data/` derived artifacts (combos, corpus norms) remain deliberately
  unbundled — all readers fall back gracefully. Live-launch verified:
  shell + nav render, deck list (with `type`), dashboard, library
  search, and offline game-changers fallback all serve from the frozen
  app.

### 2026-07-29 — Bulk path: live-API jsonl drift + Forge deck-dir default

#### Fixed

- **`fix(oracle_store)`: `--from-bulk` works against the LIVE Scryfall
  index again.** Scryfall's `/bulk-data` entries no longer carry
  `download_uri`; the export is published as gzip-compressed JSONL
  under `jsonl_download_uri` (one card object per line). That's now
  the primary format — saved as `bulk/oracle-cards-YYYYMMDD.jsonl.gz`
  (kept compressed on disk), stream-decompressed and parsed per line —
  with plain-JSON `download_uri` retained as a fallback and legacy
  `.json` local copies still honored by the freshness check. Verified
  against the live index: 9,277 snapshots written from the real
  ~24MB export.
- **`fix(oracle_store)`: `--from-bulk --all` defaults to the FORGE deck
  dir** (`run_match.DECK_DIR`, `vendor/forge/userdata/decks/commander`)
  like the rest of the CLI tooling (soak, curator, corpus_themes) —
  not the desktop app's `~/Documents/CommanderBuilder/decks`, which
  sent dev-box operators straight to "deck dir not found".
  `--deck-dir` still overrides.
- **`fix(oracle_store)`: bulk name index folds diacritics.** Deck files
  say `Lim-Dul's Vault`; Scryfall's canonical name has the `û`. The
  exact-named API matches diacritic-insensitively, so the bulk index
  now does too (caught by the live verification run).

### 2026-07-29 — Scryfall bulk-data snapshot path + per-card 429 backoff

#### Added

- **`feat(oracle_store)`: `--from-bulk` populates oracle snapshots from
  Scryfall's `oracle_cards` bulk export.** One ~150MB rate-limit-exempt
  GET (dated `bulk/oracle-cards-YYYYMMDD.json` beside the snapshot dir;
  a <7-day-old local copy is reused, `--force-bulk` re-downloads)
  replaces one request per card for cold-store population — the 2026-07
  corpus-mining run found 11,721 cards with no snapshot, and the
  per-card path died mid-run on an unhandled HTTP 429. Target selection
  reuses the existing machinery: `--deck PATH` / `--name CARD`; under
  `--from-bulk`, `--all` means every card named in the deck dir
  (`--deck-dir` overrides the configured one) so only needed snapshots
  are written; `--everything` writes all ~35k. Snapshots are the full
  Scryfall card object — byte-format-identical to what `lookup_card`
  caches from `/cards/named` — and multi-face cards are indexed by face
  name (plus written under their front-face slug in `--everything`
  mode), so DFC/split front-face lookups hit.

#### Fixed

- **`fix(oracle_store)`: per-card refresh path now backs off on 429/5xx
  instead of dying.** `bulk_refresh` wraps `check_errata` /
  `refresh_card` in the house retry pattern (PRs #40/#41: Retry-After
  honored and clamped, else exponential backoff, one stderr line per
  retry, bounded budget). A persistent 429 degrades loudly
  (`status="http_error"` + stderr line) and the run continues with the
  next card.
- **`fix(scryfall_client)`: loud cards-dir fallback.** When
  `C:\dev\mtg_cards` is absent and `MTG_CARDS_DIR` unset, resolution
  logs one stderr line saying snapshots live under the repo-local
  `.cache/scryfall` — operators were surprised to find a populated
  `.cache/` and no `mtg_cards`.

### 2026-07-28 — [PREMADE] deck role + popularity importers

#### Added

- **`feat(premade)`: `[PREMADE]` deck role + Moxfield/EDHREC popularity
  importers (`commander-import --premade`).** New `premade_import` module
  pulls the top public Moxfield Commander decks by likes (`Source=moxfield`,
  `Likes=<n>` recorded in `[metadata]`) and the EDHREC average decks of the
  most popular commanders (`Source=edhrec`, `Salt=<x.xx>` — the commander's
  score from the `/top/salt` list) as `[PREMADE] <name> [B<n>].dck` files.
  Per-source counts via `--premade-moxfield N` / `--premade-edhrec N`
  (default 10 each; either flag implies `--premade`). Commander diversity:
  candidates whose commander is already represented — on disk in ANY role or
  earlier in the same pull — are skipped and backfilled from further down the
  popularity ranking, so N decks means N distinct new commanders. Bracket
  tags come from Moxfield's declared bracket when present, else the offline
  `bracket_estimator`. A summary table (name, source, likes/salt, bracket)
  prints after the pull. New `edhrec_client.fetch_top_commanders` reads
  `json.edhrec.com/pages/commanders/<window>.json` with the same
  no-cache-on-empty convention as the other EDHREC fetchers.
- **`[PREMADE]` is a third role beside `[USER]` and the pool.** Premades
  appear in the web deck list (`_list_decks` / `GET /api/decks` rows now
  carry a `type` field: `"user"` / `"premade"` / `"pool"`) but are excluded
  from opponent/filler selection (`run_match._fallback_opponents`,
  `pool_curator._list_bracket_candidates`, `_proposer_sim` fillers) —
  popularity-ranked decks would skew pod opposition strength. `[USER]`-keyed
  scanners (soak pairing, status listing) never match them by construction.
  Same-id role scoping: `_existing_moxfield_ids(is_user=False)` now means
  POOL files only (premade copies no longer read as "already harvested"),
  via the new `moxfield_import._deck_role` helper.

### 2026-07-27 — FP-015 boundary semantics: measured-zero vs unavailable, flag isolation

#### Fixed

- **`fix(card-score)`: a measured 0.0% EDHREC synergy is scored, not
  renormalized away.** `_f_synergy` used truthiness (`if synergy_pct`), so a
  real measurement of 0.0 was treated as "unavailable" and its weight shifted
  onto the card's other components — letting a 0%-synergy card outrank a
  0.1%-synergy card on the synergy component itself, violating the module's
  "unavailable != bad" contract. Now `is not None`. `_f_consensus` keeps its
  `0.0 <` fallthrough **deliberately** (opposite choice, documented in-code):
  a literal 0.0 inclusion is overwhelmingly the EDHREC client's missing-data
  sentinel (`CardEntry` defaults + `or 0` coercions), and falling through
  swaps that ambiguous sentinel for `edhrec_rank`, a real measurement.
- **`fix(tests)`: autouse `COMMANDER_BUILDER_CARD_SCORE` isolation.** The
  conftest isolated the collection path and knowledge log but not the FP-015
  flag, so an operator shell with the flag exported (the tier-3 workflow does
  exactly this) ran the whole suite down the flag-on path. New autouse
  `delenv` fixture; tests that opt in still `setenv` inside the test body,
  which runs after fixture setup (pinned by test).
- **`fix(bubble)`: `_component_reference_alignment` now uses the front-face
  land rule** (`card_score._is_land_card`) like the rest of the FP-015 slice,
  so "Sorcery // Land" MDFC spell-fronts participate in the alignment mean
  instead of being silently excluded. The replacement-pool land filter keeps
  its whole-type-line match on purpose (any land face disqualifies a
  replacement) — documented at the site.

#### Docs

- **Flag-off schema invariant restated honestly: behaviorally gated, schema
  additive.** `AdviceReport.to_dict()`, the web audit payload, and
  `auto-curate --json` always carry `deck_score` (null) / `bubble_cards`
  ([]) even with the flag off. Keys are kept rather than stripped — the
  additive shape already shipped, and removing keys would change the schema a
  second time for existing consumers.
- Recorded the verdict presentation quirks where users meet them: "overhaul"
  prints "propose 0-0 changes" above a deliberately untrimmed recommendation
  list (the recs ARE the structure fixes), and the change budget counts
  swaps — "keep (0-2)" trims adds and cuts to 2 **each**, i.e. up to 4
  changed card lines.

### 2026-07-24 — FP-012 full slice: budget-bounded UCB1 swap search in the improve loop

#### Added

- **`feat(fp-012)`: `commander-improve --search-budget N`** (+
  `--search-min-pulls`). New `improve_search.py`: each improve round runs a
  UCB1 bandit over single-swap arms drawn from the advisor's OFFLINE
  candidate pool (heuristic / bracket_peers; `--source claude` is coerced —
  the curator stays out of the search inner loop). One pull = one A/B sim of
  one swap; reward = decisive-share win rate `wins_new/decisive` (the [0,1]
  affine map of the decisive margin); zero-decisive pulls mark the arm dead
  with no reward update. After the budget, arms with ≥ min-pulls evidence and
  mean strictly above break-even (max 3) form the round's proposal, applied
  through the shared legality-guard path, and the UNCHANGED keep-if-better
  verdict machinery decides advancement. `--search-budget 0` (default) is
  byte-identical greedy, pinned by a never-constructed spy test. Honest cost
  in `--help`: ≈ `(N+1) × sim-games` pod games per round. 27 new
  deterministic tests (injected sims; hand-computed UCB1 sequence pin).
  **Empirical Forge shakedown deferred post-soak** — see FP-012 in
  [future-plans.md](future-plans.md).

### 2026-07-21 — FP-014 build-from-scratch, first cut (4 commits, UNMERGED)

Lives on `feature/fp014-build-from-scratch`, pending PR. The first vertical
slice of build-from-scratch deck assembly: commander + bracket → a legal
exactly-99. Coherence is borrowed from EDHREC's average-deck aggregate (not
from-atoms synthesis) and the improve loop is the intended quality path — see
FP-014 in [future-plans.md](future-plans.md) for the honest limitations. One
bullet per commit, oldest first. Fast lane after this branch: 2155 passed /
155 skipped.

#### Added

- **`feat(build)`** (`76f1ca7`): core assembler + `commander-build` CLI. New
  `deck_builder.py` orchestrator — seeds a legal 99 from
  `edhrec_client.fetch_average_deck` (or a role-target-filled shell from the
  commander page when no average deck exists), enforces
  commander/singleton/exactly-99/color-identity, and renders the `.dck`.
  `commander-build --commander "<name>" --bracket <n>` console script.
- **`feat(build)`** (`d02fc62`): color-source manabase (the "hard 20%"). New
  `deck_builder_manabase.py` replaces the FP-014.1 basics-only placeholder —
  keeps the seed's tuned duals/fetches, tops up fixing from the advisor's
  land tiers, and sizes basics to a per-color source target from a
  simplified Karsten-anchored pip model; land count from the curve. Degrades
  to basics-only when card/land data can't be resolved.
- **`feat(build)`** (`dd818b1`): personalization stages. New
  `deck_builder_personalize.py` — three net-zero like-for-like passes over
  the nonland spells (lift co-occurrence picks, bracket-steer toward the
  target, owned-collection bias), each preserving exactly-99 / singleton /
  color-identity. Lift stage skips without a harvested corpus (≥10 decks).
- **`feat(build)`** (`545b2db`): web build-from-scratch flow + improve
  hand-off. Async `POST /api/build_deck` → `GET /api/build_job/<id>` job
  endpoints, a "Build from scratch" tab in the web UI, and
  `commander-build --improve N` handing the assembled deck to the existing
  `commander-improve` empirical loop.

### 2026-07-21 — ManaFoundry-parity features (6 commits, UNMERGED)

Lives on `feature/manafoundry-parity`, pending merge. Six user-facing
features that close the gap with from-scratch builders like ManaFoundry.gg
(the assembly angle itself is planned as FP-014). One bullet per commit,
oldest first. Fast lane after this branch: 2089 passed / 155 skipped.

#### Added

- **`feat(pricing)`** (`9d16fb2`): cheaper-printing savings. `/api/dashboard`
  attaches a `printing_savings` block and the Est. price tile grows a "Save
  up to $X with cheaper printings (N cards)" list. New
  `scryfall_client.lookup_card_prints` (lazily-cached `/cards/search?unique=prints`
  walk) + `deck_pricing.printing_savings_for_deck_text`; legality-filtered,
  qty-aware, biggest-saving-first.
- **`feat(bracket)`** (`6b00ef5`): explainable bracket estimator. New core
  `bracket_estimator.py` estimates a deck's Commander bracket (1–5) from its
  list using the repo's existing rule encodings (Game-Changer / combo / MLD
  floors + weighted signals) and reports estimate/floor/confidence/reasons;
  `|est−declared| ≥ 1` soft-flags, `≥ 2` hard-flags a mismatch. Surfaced in
  the dashboard payload.
- **`feat(import)`** (`c110041`): MTGA + CSV paste import. New core
  `import_formats.py` (`arena_to_dck`, `csv_to_lines`, conservative
  `detect_paste_format`) lets the single paste textarea accept MTG Arena
  exports and CSV card lists on top of `.dck` / Moxfield-bulk paste;
  ambiguity always falls back to plain, malformed lines in a positively
  detected format raise a named error.
- **`feat(health)`** (`194dba1`): at-a-glance letter grade.
  `deck_health.compute_health_grade` aggregates the existing health signals
  into one A–F grade (0–100 score + worst-first reasons) via one documented
  weight dict; unavailable signals renormalize out, all-unavailable grades
  N/A. Rendered as the deck-health panel header + shipped in `/api/audit`.
- **`feat(collection)`** (`95a6ee7`): owned-card registry. New
  `collection.py` reads `~/.commander-builder/collection.txt` (plain or CSV,
  reusing `import_formats.csv_to_lines`); `commander-advise` /
  `commander-auto-curate` gain `--collection PATH` + `--owned-only` to
  exclude or flag unowned adds through the advisor's disclosure contract.
- **`feat(lift)`** (`e51f9cf`): co-occurrence lift analysis. New stdlib-only
  `lift_analysis.py` computes pairwise lift over the harvested deck corpus
  (support-floored, band sub-matrices, sha256-keyed cache) and surfaces
  "pairs well with your deck" candidate adds — as a dashboard "Lift picks"
  panel, `source='lift'` advisor evidence, and `commander-advise --show-lift`.

### 2026-07-20 — adversarial-review round 3 (5 commits, UNMERGED)

Third pass: an audit of round 2's own commits plus a completeness check
that no finding from either round was dropped (none was). Fast lane
after this round: 1838 passed / 147 skipped. One bullet per commit,
oldest first.

#### Fixed

- **`fix(import)`** (`10ece14`): same-id matching respects the
  `[USER]`/pool role boundary — a deck harvested into the opponent pool
  no longer blocks importing a `[USER]` copy; bracket drift renames the
  file (with `Name=` restamp) so `_bracket_from_filename` stays truthful.
- **`fix(verdict)`** (`69ab9a5`): sim warnings speak decisive-vs-total
  units (fillers win ~half of 4-player pod games); `commander-improve`
  default sim-games 25 → 45 so the 20-decisive verdict gate is actually
  reachable; post-sim note reports actual decisive shortfalls.
- **`fix(stats)`** (`bd63da8`): win-rate columns are head-to-head
  decisive in all four writers, for real this time; schema docstring
  carries a dated three-era convention history; cross-writer identity
  test now includes filler wins (fails against the old code).
- **`fix(misc)`** (`11001dc`): absorbed-pod seat-balance telemetry +
  note; meta-test aggregate seat line instead of per-reference spam;
  FP2 v2-rename fallback restamps `Name=`; `[CONTROL]` calibration
  leftovers excluded from pool-curation candidates; real-log evidence
  recorded that Forge cap-stops never mark survivors "has lost".
- **`docs`** (`23b7ea8`): round-2 catalog (listed here for completeness).

### 2026-07-20 — adversarial-review round 2 (14 commits, UNMERGED)

Second review pass over the same branch: an audit of round 1's own
16 commits plus deeper sweeps of previously light areas. Same branch/
worktree as below. Fast lane after this round: 1814 passed / 146
skipped (~95s). One bullet per commit, oldest first.

#### Fixed

- **`fix(revert)`** (`e0708cf`): restamp `Name=` when revert restores a
  historical snapshot — closes a regression round 1's own `f74913a` made
  deterministic; dck_meta empty-`Name=` and `DisplayName=` re-import
  hardening.
- **`fix(verdict)`** (`1cec8d4`): `save_iteration` accepts
  `inconclusive` (the web UI's default below 20 decisive games no longer
  400s); `commander-improve` default sim-games 5 → 25 so it can actually
  advance; loud sub-threshold warnings; JS margin/verdict rendering.
- **`fix(sim)`** (`e2e5b87`): compare pods alternate head-to-head seat
  order by pod index (meta-test alternates per reference) — removes the
  systematic seat-1 first-player bias toward the old deck.
- **`fix(curator)`** (`bf700ba`): preflight blame isolation (rotated
  fillers + one-retry exoneration — one bad deck can no longer zero the
  candidate pool); per-deck confirm-action accounting; typed
  `InsufficientSurvivorsError` instead of an uncaught traceback.
- **`fix(analyzer)`** (`d356132`): parse Forge's `Game Outcome: ... has
  lost <reason>` lines — commander-damage/poison/mill eliminations at
  positive life are now excluded from turn-cap draw resolution; run_match
  draws no longer inflate `avg_turns_when_lost`.
- **`fix(stats)`** (`611feff`): one win-rate convention (wins/decisive)
  across all four knowledge_log writers; meta-test totals include
  filler wins; `run_ab_parallel` turn averages weighted by real sample
  counts; every report shape carries a `draw_policy` label.
- **`fix(import)`** (`fc54986`): same-id re-import matching scans
  uniquified siblings — re-pulls of collision-renamed decks overwrite in
  place instead of minting duplicates.
- **`fix(web)`** (`c5e7af6`): JSON content-type gate on all mutating
  endpoints (closes the no-preflight cross-origin/DNS-rebinding vector);
  bracket validation everywhere; game-changer case-fold consistency;
  5 MB error-log cap; image-cache slug hashing.
- **`fix(ui)`** (`13f16de`): stale-response guards in `selectDeck` and
  the bracket-override handler; deck-size pill copy for >100-card decks;
  iteration-graph forked chains stack instead of overlapping.
- **`fix(soak)`** (`6d1c3cb`): `merge_soak --to-knowledge-log` is
  idempotent (content-identity dedupe) and skips gauntlet-schema rows
  instead of folding them as bogus 0-0 iterations.
- **`fix(degrade)`** (`6f89c6c`): `http.client.HTTPException` joins the
  EDHREC retry/degrade path; deck-health signals return None (rendered
  "unavailable") on Scryfall outage instead of misleading zeros.
- **`fix(parallel)`** (`bac47c1`): early-stop keeps draining in-flight
  pods so paid-for games are absorbed; `forge_log_tail` replaced with an
  honest marker under shared-profile parallel dispatch.
- **`fix(misc)`** (`6689566`): nine low-severity fixes — null-rationale
  render crash, draw saturation-vs-target invariant, Skyclave Cleric
  MDFC, evidence-score clamping, filler-pair duplication warning,
  `_is_decisive` docstring, soak_throughput div-zero/`--force`, batch
  SystemExit(0) status, honest name-based archetype classification.
- **`fix(guards)`** (`5a3266f`): dry-run honors the 99-card guard;
  Moxfield drift check detects commander swaps.

### 2026-07-19 — adversarial-review fix branch (16 commits, UNMERGED)

Lives on `fix/adversarial-review-2026-07-19` (worktree
`C:\dev\cb-review-fixes`), pending merge to `feature`. One bullet per
commit, oldest first. Fast lane: 1719 passed / 146 skipped (~90s).

#### Fixed

- **`fix(sim)`** (`f74913a`): rewrite `Name=` to the filename stem in the
  snapshot / proposer-apply / meta-test deck writers — new `dck_meta.py`
  holds the filename↔`Name=` win-attribution invariant; original name
  preserved as `DisplayName=`.
- **`fix(sim)`** (`1ae44f9`): surface pod failures in
  compare/run_match/iteration_loop instead of silently diluting stats.
- **`fix(tests)`** (`4dc4f2e`): knowledge_log DB path resolves at call
  time so the test isolation fixture actually isolates.
- **`fix(proposer)`** (`8d5f5e0`): validate cuts/adds against the real
  decklist (singleton + exactly-99 mainboard invariant); never write an
  illegal deck.
- **`fix(llm)`** (`543bc2f`): shared robust JSON extractor
  (`_llm_json.py`); garbage/truncated LLM replies raise loud
  `LLMJsonError`s instead of misleading fallbacks.
- **`fix(secrets)`** (`3fcde0a`): thread the BYO key explicitly; scrub
  `ANTHROPIC_API_KEY` from subprocess env.
- **`fix(security)`** (`b617678`): token-level placeholder check in the
  secret scanner; space-safe pre-commit hook; scanner runs in CI.
- **`fix(cli)`** (`304e4c8`): flag-aware batch argv rewriting (safe with
  `.dck` flag values); `SystemExit` no longer aborts the batch.
- **`fix(edhrec)`** (`5c7b3d6`): never cache empty parses; warn loudly on
  challenge pages.
- **`fix(import)`** (`6ccf3f0`): same-id re-import overwrites in place;
  name collisions uniquify inside the bracket tag.
- **`fix(revert)`** (`a3660fb`): back up the live deck (and print the
  backup path) before overwriting it.
- **`fix(export)`** (`99e8b53`): content-identity dedupe on
  knowledge-log import; no silent export truncation (10k cap removed).
- **`fix(web)`** (`7693136`): uid-suffix staged sim filenames to prevent
  same-second clobber races.
- **`fix(subprocess)`** (`a465d4e`): UTF-8 decoding everywhere
  Forge/CLI output is read.
- **`fix(misc)`** (`45d1d36`): None-safe ML features; deterministic
  cuts; URLError degradation; case-folded game-changer lookup.
- **`fix(import)`** (`4c79068`): stamp `Name=` from the final filename
  stem; drop the dead A/B name matcher.

### 2026-05-27 — FP-002/007/008-009/010 slices landed (4 review branches merged)

Built in parallel isolated worktrees, reviewed (green fast lane + scope audit +
a line-by-line correctness pass), and merged to `feature` (`--no-ff` each):
- **FP-002**: `scripts/build_fp002_deckset.py` — acquire top-liked Moxfield base
  + Claude-curated v2 for ~30 commanders toward the 80-deck margin-regression
  goal (resumable; smoke-tested live).
- **FP-007**: unified nav shell (Decks/Cards/Rules left-rail), `/api/library`
  cross-deck card search (backed by `decks_containing_card`), and
  `/api/rules/combo` + `/api/rules/game_changers`.
- **FP-008/009**: `image_url` added to the `/api/oracle` projection (rest of the
  oracle/card surface was already shipped).
- **FP-010**: first-run downloader + JRE extraction (`extract_jre`/`ensure_jre`)
  + deck-dir picker + window chrome (icon/single-instance/graceful shutdown) + a
  Windows CI build job. Review caught + fixed a latent crash — the app icon is a
  `webview.start()` kwarg, not a `create_window()` param (tests had masked it).
Fast lane: 1548 passed / 141 skipped on merged `feature`. (Installer slice for
FP-010 deferred — needs Inno Setup/NSIS tooling.)

### 2026-05-27 — orchestrator worklist landed (4 items, reviewed + folded)

The autonomous commander-orchestrator cleared the `orch/worklist` queue;
each fix was reviewed against its pinned contract and the worklist tests
were folded into permanent per-module homes (coverage now rides with the
code on `feature`, not the disposable branch). Full `--run-slow` suite green
(1618 passed).

#### Added

- **`feat(fp-002)`: `margin_analysis.single_feature_ols(samples, feature)`** —
  pure-stdlib single-feature OLS (slope/intercept/r²) plus a leave-one-out
  cross-validated RMSE (the honest out-of-sample error for the
  analysis→predictor step); constant-feature safe (slope 0.0, no ZeroDiv).
- **`feat(fp-010)`: `bootstrap._pick_jre_asset(release, system, machine)`** —
  picks the Temurin/Adoptium JRE archive for the caller's OS+arch from a
  GitHub release payload (mirrors `_pick_forge_jar_asset`); `None` when no
  asset matches. Enables first-run JRE auto-fetch.
- **`feat(fp-007)`: `web/_helpers.decks_containing_card(deck_dir, card_name)`** —
  cross-deck library search ("which of my decks run this card?"): sorted deck
  IDs whose `[Commander]`/`[Main]` runs the card, case-insensitive, leading
  quantity and `|SET|CN` edition tail stripped.

#### Fixed

- **`fix(game_changers)`: don't cache a failed/empty scrape.**
  `fetch_game_changers` now persists `.cache/game_changers.json` only when the
  WotC scrape actually produced names; a failed/empty scrape degrades to the
  bundled fallback *without* writing the cache, so it no longer masquerades as
  "fresh" for the full TTL and blocks a retry.

### 2026-05-26 — FP-002 reopened + cross-validated, FP-007/FP-010 started, deep audit + fixes

#### Added

- **`feat(fp-002)`: margin-regression analysis on the 40-game soak rows.**
  `scripts/margin_analysis.py` (pure stdlib — sklearn/numpy/scipy absent)
  regresses curator win-rate margin on pre-sim deck-health features in two
  designs: `--mode ab` (v1-vs-v2 in-pod) and `--mode gauntlet` (each deck vs a
  fixed gauntlet, unconfounded). **Finding (robust across both): curation is
  empirically ~neutral** (mean margin +0.0009 A/B, −0.0108 gauntlet); the one
  A/B "significant" feature (`wincon_protection`) did NOT replicate in the
  cleaner design → confound artifact. Only `deficit_total`/`under_built_roles`
  agree across designs (curation adds least to structurally-deficient decks).
  18 tests; `docs/future-plans.md` + deck-gen plan
  (`docs/future-plans.md`).
- **`feat(combo)`: infinite-combo → bracket enforcement.**
  `combo_detection.assess_deck_brackets()` maps each detected combo to its WotC
  bracket floor (two-card infinite/win → B4, 3+-card → B3), flags combos
  exceeding the declared bracket, recommends the bracket the deck actually
  plays at. Surfaced in `/api/audit` (+ stream) as `combo_assessment` and
  rendered as a bracket-pressure banner / collapsed panel.
- **`feat(advisor)`: EDHREC `/top` trending as a recency boost.** The heuristic
  recommender takes a `trending` set from `fetch_top_cards("month")`; trending
  candidates float up (secondary to diagnosis priority) and are annotated.
  Re-rank only — never introduces off-archetype/off-color cards.
- **`feat(web)`: role-targets deck-health tile** (under-built-role deficits) +
  `combo_assessment` in the audit payload.
- **`feat(fp-007)`: card-reference panel (slice 1).** `GET /api/card/<name>`
  (identity / commander-legality / price / printing over the cached
  `scryfall_client`) + a topbar "Cards" search + reference overlay. FP-007
  flipped PARKED → STARTED (`docs/future-plans.md`); the FP-006 gate is met.
- **`feat(fp-010)`: desktop EXE (started).** `commander_builder/desktop.py`
  (Flask on a daemon thread + native pywebview window), `packaging/`
  PyInstaller spec + `scripts/build_desktop.py` (verified: builds
  `dist/CommanderBuilder/CommanderBuilder.exe` with Flask assets bundled),
  `[desktop]` extra. `bootstrap.py` first-run dependency detection +
  Forge-jar downloader (`commander-builder-bootstrap`). `docs/future-plans.md`.
- **`feat(forge)`: `run_ab_parallel`** — split one A/B matchup's games into even
  chunks across cwd-isolated Forge profiles, run concurrently (capped at
  physical cores via `psutil`), and aggregate per-seat wins into one ABResult.

#### Changed

- **`feat(sim)`: A/B sim game-count options `5/10/20` → `10/40/100`** (default
  40, the soak high-confidence standard) with a live per-bracket time-hint next
  to the selector. 5-game sims are below the noise floor.
- **`feat(sim)`: low-N verdict gating.** Below 20 decisive games an A/B result
  records as a new `inconclusive` verdict (distinct from a genuine `neutral`
  tie) rather than a confident kept/reverted that a single-game flip could
  invert. Wired through `_proposer_sim`, `knowledge_log`, the dashboard
  PATCH allow-list, and the web save-verdict radios.

#### Fixed

- **`fix(web)`: security batch** — `_resolve_deck_path` `?path=` now `.dck`-locked
  (no clobbering non-deck files); image cache validates image magic before
  caching (no HTML-error-body served as `.jpg`) + TOCTOU-guarded read; BYO
  Anthropic key staged into `os.environ` under a serializing lock that always
  restores (sync + SSE paths); 3 unguarded route reads → clean 500s.
- **`fix`: 7 correctness bugs from a deep subsystem audit** — advisor default
  path dropped `diagnosis=`; `classify_role_extended` misclassified lands;
  subscription-CLI env scrub widened to all `ANTHROPIC_*` + bedrock/vertex
  toggles; `fetch_commander_page` Optional + guarded `__main__`;
  `_resolve_life_leader` no longer crowns an eliminated seat; `forge_runner`
  timeout-salvage preserves `avg_turns`; `analyst` tolerates fenced/prose LLM
  output + non-numeric confidence (degrades to heuristic).
- **`fix`: ResourceWarning leaks** — file/socket handles closed in
  `margin_analysis`, `combo_detection.refresh_combos`, `game_analyzer`.

### 2026-05-22 — FP promotions: A2 commander-improve (FP-012 slice 1), A1 web config (FP-011), A3 FP-001 spike memo

#### Added — bandit swap-selection strategy (FP-012 slice 2)

- **`feat(improve)`: `commander-improve --strategy bandit`.** The next
  slice past A2's fixed-N greedy loop: instead of accepting whatever the
  curator proposes, treat individual candidate swaps as multi-armed-bandit
  arms and learn — across A/B sims — which ones actually move the win
  rate. New `bandit.py` is the pure core: an `Arm` model, two policies
  (`EpsilonGreedy` + `UCB1`), and a `run_bandit` loop driven by an
  injected evaluator (no Forge/Anthropic/disk — fully unit-tested). The
  CLI builds arms from the advisor's candidate `(add, cut)` swaps; each
  pull applies one swap to the current best deck, A/B-sims it
  (seat-attributed), and rewards the win margin, advancing the base deck
  on improvement. New flags `--strategy {greedy,bandit}` (default greedy,
  so A2 behavior is unchanged), `--bandit-policy {epsilon_greedy,ucb1}`,
  `--epsilon`, `--ucb-c`. The full FP-012 agent (intent-learning,
  Bayesian opt, multi-deck orchestration) stays parked. 21 new tests
  (15 core + 6 integration).

#### Changed — unified the two Anthropic-key entry points (FP-011)

- **`feat(web)`: config.json is now the single source of truth for the
  BYO Anthropic key.** Previously there were two disconnected stores: the
  audit panel's "Set API key" wrote the key to browser `localStorage`
  (sent as the `X-Anthropic-API-Key` header), while the new Settings
  panel wrote it server-side to `config.json` — but nothing read the
  latter for audits. Now:
  - **Server:** `routes_audit._resolve_byo_key()` resolves the audit key
    in precedence `header → config.json → env`, so the key saved in
    Settings actually drives Claude audits. The "no key" fallback warning
    now points to Settings.
  - **Client:** the audit panel's key button is relabeled "Set API key…"
    and **opens the Settings dialog** instead of a `window.prompt`; once a
    key is configured it reads "API key ✓ (Settings)". The browser no
    longer stores the raw key — `loadAdvise` dropped the prompt/localStorage
    path, and any legacy `cb.audit.anthropic_key` is cleared on load.
  4 new/updated tests (config-key fallback + header-override-config +
  shared web `client` fixture isolates `COMMANDER_BUILDER_CONFIG`).
  Verified end-to-end in Chrome.

#### Docs — FP-008 confirmed already shipped (stale backlog entry)

- **`docs`: mark FP-008 (card-image lazy fetcher) done in STATUS.** No
  code change — the feature was already fully implemented: `app.js`
  `renderAddRow` renders lazy/async thumbnails through `cardImageUrl()` →
  the local `/api/card_image/<size>/<name>` route, with a click-to-expand
  overlay (`openCardImageOverlay`); the route disk-caches Scryfall bytes
  (`web/_image_cache.py`, with quota eviction + transient retry) and
  serves immutable `Cache-Control`. Covered by `test_image_cache.py`. The
  STATUS Tier-2 entry had simply never been struck through.

#### Added — iteration-graph milestone glyph (#012 UI remainder)

- **`feat(web)`: ⚑ milestone flag on iteration-graph nodes.** Finishes
  the one deferred piece of #012 (milestone backend shipped earlier in
  `c5ab6bd`). `iteration_graph_for_deck` now includes `milestone` on each
  node; `iteration_graph.js` renders a ⚑ glyph at the node's top-center
  when set and adds the label to the hover tooltip. 1 new test
  (`test_node_carries_milestone_when_set`); JS `node --check` clean.

#### Added — oracle-text card-reference store (FP-009, backlog #014)

- **`feat(oracle_store)`: `commander-oracle-refresh` + errata-drift
  detection.** New `oracle_store.py` is a thin surface over the existing
  `scryfall_client` snapshot cache (`mtg_cards/oracle_snapshots/`) — no
  second datastore (the #014 architectural call). Adds the three pieces
  FP-009 was missing: `card_reference()` (stable presentation alias for
  `format_card_for_display`), `check_errata(name)` (compares the cached
  snapshot's oracle text against a fresh, non-caching Scryfall fetch to
  detect WotC re-wordings), and `bulk_refresh()` driving the
  `commander-oracle-refresh` CLI (`--deck` / `--name` / `--all`,
  `--stale-days`, `--write`, `--json`). Read-only by default; only
  `--write` rewrites drifted snapshots. New console entry point. 17 tests
  (network stubbed via `CACHE_DIR` redirect + monkeypatched client).

#### Added — Pearson r for the forge_py correlation harness

- **`feat(correlation)`: `pearson_r()` + `correlation_summary` reports
  `pearson_r`/`pearson_n`.** New pure (numpy-free) Pearson helper; the
  summary now correlates the two engines' per-row win margins
  (`new_wins - old_wins`) and reports r against the 2026-04-28 "flip
  default only when r ≥ 0.90 across ≥30 paired rows" rule (the CLI prints
  a ✓/below-gate marker). `None` when undefined (<2 rows / flat series).
  The A3 spike's one noted scaffolding gap. 9 new tests.

#### Docs — FP-001 LLM-pilot feasibility spike (go/no-go memo)

- **`docs(fp001)`: LLM-piloted Forge AI spike → NO-GO (as scoped) /
  redirected + gated.** New `docs/fp001-llm-pilot-spike.md` records the
  A3 spike result: you cannot pilot Forge 2.0.12's AI with an LLM — it's
  a vendored compiled JAR run as a fire-and-forget `java -jar … sim`
  subprocess with no decision-injection seam (only `on_line` /
  `abort_check` = read-stdout / kill-process) and no Forge source to
  patch. The real seam is `forge_py`'s Python decision points, but that
  engine is absent here and not yet mature. The ≥30-paired-game,
  Pearson-r ≥ 0.90 experiment is fully designed and the scaffolding
  (`analyst.py` LLM client, `run_ab_simulation`/`run_ab_batch`,
  `forge_py_correlation` log) is ready, but there's no pilotable player
  to run it against today. FP-001 stays parked with a precise unblock
  condition. A valuable negative result that avoids a 2–4 wk dead-end.
  (No code change; one optional follow-up noted: a Pearson-r helper
  beside `correlation_summary`.)

#### Added — web config GET/PUT + Settings panel (FP-011 finished)

- **`feat(web)`: `GET`/`PUT /api/config` + per-user config store.** New
  `config_store.py` reads/writes a per-user `config.json`
  (`%LOCALAPPDATA%\commander-builder\config.json` on Windows,
  `~/.commander-builder/config.json` elsewhere; `COMMANDER_BUILDER_CONFIG`
  overrides). New `web/routes_config.py` blueprint:
  - `GET /api/config` returns the config with secrets **redacted** — an
    `anthropic_api_key_set` boolean + last-4 `anthropic_api_key_hint`; the
    raw token is never serialized, so a GET→render→PUT round trip can't
    leak or re-submit it.
  - `PUT /api/config` validates a sparse update (token shape mirrors the
    `scripts/scan_secrets.py` anthropic pattern; unknown keys, malformed
    tokens, out-of-range brackets → 400 with **nothing persisted**),
    merges into the stored config, and writes the file owner-only
    (0o600). The app binds 127.0.0.1, so the PUT surface is local-only.
  - Minimal Settings panel: a native `<dialog>` + `static/settings.js`
    wired to a topbar **Settings** button. The token field starts blank
    and shows a "(set · …last4)" hint; leaving it blank keeps the
    existing key.
  This was the last open piece of FP-011 (the pre-commit secret scanner
  shipped earlier in `803debe`). 32 tests (`test_config_store.py` +
  `test_routes_config.py`, endpoints via Flask test client).

#### Added — `commander-improve` greedy single-deck improve loop

- **`feat(improve)`: `commander-improve --deck <id> --rounds N`** — the
  bounded first slice of FP-012 (the autonomous deck-improvement agent).
  New `commander_builder/improve.py` runs the existing
  `commander-auto-curate --run-sim` pipeline for N rounds on ONE deck and
  advances **greedily**: a round's proposed deck becomes the next round's
  base only when the seat-attributed A/B verdict is `kept`;
  `reverted`/`neutral`/`pending` rounds keep the current base. Stops early
  on a no-op round (curator proposed no changes → converged) or an errored
  round. Bracket is inferred from the `[B<n>]` filename suffix when
  `--bracket` is omitted; `--deck <id>` resolves against the Commander
  deck dir (or pass a `.dck` path positionally). Pass-through curation/sim
  flags mirror auto-curate (`--mode`, `--sim-games`, `--sim-margin`,
  `--sim-fillers`, `--model`, `--source`, `--protect*`, `--db-path`).
  Composes the auto-curate machinery rather than reimplementing it, so
  every round inherits seat attribution, color-identity filtering,
  protected-card handling, and knowledge_log rows. The full multi-arm
  bandit / Bayesian agent stays parked. New `commander-improve` console
  entry point. 15 tests (loop logic driven by an injected `round_fn` —
  no Forge/Anthropic in the suite).

### 2026-05-21/22 — FP-003 shipped, A/B win-attribution fix, FP-002 concluded, FP-002 data-gen substrate

Commits `33536d7`…`7cef5a7` on `feature/2026-04-28-session`. Two future
plans moved off "parked": **FP-003 shipped**, **FP-002 concluded NOT
VIABLE** via this pipeline. A correctness fix to A/B win attribution
invalidated the prior FP-002 training labels.

#### Fixed — A/B sim win attribution (the bug that mattered)

- **`fix(forge)`: attribute A/B sim wins by SEAT, not deck name.**
  `run_ab_simulation` credited wins by deck *name*, but deck A and deck B
  routinely share the same internal `Name=` (a curated deck keeps its
  parent's; a detuned deck keeps the original's) → Forge emitted identical
  seat tokens → wins funnelled to one side. Now attributed by seat.
  **Consequence:** the prior `knowledge_log` FP-002 labels (78 kept / 153
  reverted) are **measurement artifacts** — train only on post-fix rows
  with `--min-id 314`. Pre-fix rows are kept in the DB as archive, never
  deleted. (`e8777b6`)

#### Added — concurrent Forge sims (FP-003 SHIPPED)

- **`feat(forge)`: concurrent A/B sims via cwd-isolated profile pool.**
  New `forge_runner.run_ab_batch(jobs, runners)` runs A/B sims across
  cwd-isolated Forge profiles in parallel (≈2× throughput). Second profile
  lives at `vendor/forge2`, recreatable via
  `scripts/setup_forge_profile.py`. Resolves the FP-003 feasibility spike:
  separate `cwd`-isolated profiles do avoid file-locking races. (`0f8f945`)
- **`feat(curator)`: hint `--parallelism` when batch + `--run-sim` default
  to 1.** (`33536d7`)

#### Concluded — FP-002 Phase-3 ML predictor: NOT VIABLE via this pipeline

- With correct (post-`e8777b6`) attribution, the curator's swaps almost
  never make a deck *worse* than its input — verified across detune depths
  0–10 → **11 kept / 3 neutral / 0 reverted**. The kept-vs-reverted
  classifier therefore has no negative class to learn. A future FP-002
  would need a different framing (e.g. regress on improvement margin), not
  more sim hours.
- Supporting data-gen substrate that led to the conclusion:
  - **`feat`: `scripts/detune_deck.py`** positive-example generator +
    `9a22240` unit tests. (the orchestrator holds the generators +
    `train_fp002.py`.)
  - **`ml_dataset`: pre-sim deck-composition features + regression tests**
    (`114122e`); **fix `extract_features` reading stale sim schema; add
    detuner** (`6822352`).

#### Added — subscription-CLI curator routing + secret scanner (FP-011 piece)

- **`feat`: route curator through the subscription `claude` CLI when no
  API key is present** (`12d7f2c`); `1682ada` unit-tests the adapter;
  `d38bb4c` documents why `claude_propose` stays SDK-only. Never inherit
  `ANTHROPIC_API_KEY` when invoking `claude`.
- **`feat(security)`: pre-commit secret scanner** — scans staged diffs for
  key prefixes (FP-011 piece; web config GET/PUT still TODO). (`803debe`)
- **`docs`: action plans for actionable future plans** (FP-003/011/001/010)
  at `docs/future-plans-action.md` (`af83510`); **`HANDOFF.md`** added as
  orientation + FP snapshot, split from the orchestrator (`8ed4cc1`,
  `7cef5a7`); `0bb2aa3` unbreaks `python -m commander_builder.proposer`.

### 2026-05-19 — post-PR-#3 work: CI fix, image cache, Forge slug fix, app.js splits, knowledge_log milestones, secret-scan hook

14 commits landed on `feature/2026-04-28-session` after PR #3 merged.
Tests: 1194 → 1256 fast lane (additionally exercised at 1366 with
`--run-slow`).

#### Fixed — master CI red badge

- **`fix(advisor)`: disambiguate unresolvable vs colorless commander
  in CI filter.** PR #3 introduced an autouse fixture that masked a
  latent bug — `_advise_steps` treated test stubs (dicts without a
  `color_identity` key) as a colorless commander and rejected every
  colored add. Adds `_safe_ci_lookup` that requires
  `"color_identity" in card` before considering the commander
  resolved; mirrors the pattern already in `proposer.auto_propose`.
  Cleared master's red CI badge. (`0eae7ae`)

#### Added — image cache reliability (FP-008 follow-through)

- **`feat(web)`: image cache retries once on transient Scryfall
  failure (#003).** Wraps `_default_http_get` with one retry on
  `URLError` / 5xx; explicitly skips 404 to avoid wasted round-trips.
  500ms backoff between attempts; single retry only (this is
  interactive user traffic, not a batch job). (`1f255b2`)
- **`feat(web)`: disk-quota eviction policy for image cache (#002).**
  `MTG_IMAGE_CACHE_QUOTA_BYTES` env override (default 500 MB) +
  LRU-by-mtime eviction triggered after each `fetch_and_cache` write.
  Stat-and-bail when under quota keeps the hot path cheap. (`7df7510`)

#### Added — Forge corpus integration (FP-001 slices 1-3)

- **`feat(forge)`: read-only Forge card-script parser (#017).** New
  `forge_script_parser.py` turns one Forge `.txt` card script into a
  structured `CardScript` AST (`name`, `mana_cost`, `types`, `pt`,
  `loyalty`, `keywords`, `abilities`, `svars`, `oracle`, plus DFC
  via `faces`). Parses 129 distinct `AB$` effect kinds across 32,626
  Forge cards. Read-only by design — interpretation is the future
  engine's job; the parser is the cheapest first slice of FP-001
  that's useful by itself. 8 byte-exact fixtures pin the contract;
  17 tests across vanilla creatures, lands with mana abilities,
  sorceries with chained sub-abilities, planeswalker loyalty,
  battle defense, channel-ability legendary lands, DFC handling,
  malformed input tolerance. (`c99cf59`)
- **`feat(forge)`: deck-library static-analysis CLI (#018).** Dual-mode
  `forge_cards_loader.py` (auto-detects unzipped letter-tree vs the
  canonical `cardsfolder.zip`), plus `deck_library_analyzer.py` that
  walks `.dck` files, parses each card's script, and folds into a
  `LibraryReport` (effect-kind histogram, ability-category histogram,
  keyword histogram, SVar reference counts, DeckHints frequency,
  unresolved-cards list). CLI at `scripts/analyze_deck_library.py`
  with `--json` / `--max-decks` / `--top` / `--per-deck` flags. Smoke
  run on 50 of 345 real decks: confirmed `Mana` / `ChangesZone` /
  `Continuous` are the first primitives a Python engine would need.
  (`3dba38b`)
- **`feat(forge)`: oracle-text drift detector + DFC loader fix (#019).**
  New `oracle_diff.py` cross-references Forge's `Oracle:` field
  against Scryfall's `oracle_text` per card and surfaces mismatches
  for human review. `normalize_oracle` handles Forge's literal `\\n`,
  `CARDNAME`/`NICKNAME` placeholders, Unicode minus signs, and
  planeswalker `[-N]` loyalty brackets. DFC support via per-face
  oracle concatenation. CLI at `scripts/oracle_diff_report.py` with
  `--by-pattern` triage that buckets diffs into the known errata
  patterns. Smoke run on 10 decks: WotC did a massive `X` → `this
  <type>` errata sweep Forge is uniformly stale on; ~200 cards in
  just 10 decks lean on the stale text. (`9257ae5`)
- **`feat(oracle_diff)`: data-driven bucket rules (#020).** Bucket
  rules moved from hardcoded lambdas in the CLI into
  `data/oracle_diff_buckets.json`. Maintainers can add new
  errata-pattern buckets without touching code; next WotC errata
  sweep just gets a new row in the JSON. (`dc219c6`)
- **`fix(forge)`: slug rule + `upcoming/` fallback — 88% → 99.82%
  resolve.** Forge stores card scripts by a slug derived from the
  card name. Two corpus quirks were under-resolving the deck-library
  analyzer: (1) apostrophes are removed not underscore-converted
  (Geist's Dominion → `geists_dominion.txt`); (2) diacritics are
  NFKD-normalized to ASCII (Lim-Dûl's Vault → `lim_duls_vault.txt`);
  (3) the active Forge install ships preview cards in `upcoming/`
  that the loader didn't search. All three fixed; deck-library
  resolve rate jumped from 88% to 99.82% on the real 345-deck
  library. (`7acf2c4`)

#### Added — Tier-3 app.js refactor (slices 2, 3, 4)

- **`refactor(web)`: extract `audit_streaming.js` out of app.js
  (#007).** Pulled the SSE streaming cluster (`streamAuditEvents`,
  `_parseSseFrame`, `updateAuditProgress`, `renderManabasePreview`)
  into its own 226-line module. (`764b5cd`)
- **`refactor(web)`: extract `deck_health_ui.js` +
  `avg_deck_preview.js` (#008 + #009).** Pulled the deck-health tile
  cluster (`renderDeckHealthTiles`, `renderHealthTile`,
  `renderSaltWarningBanner`) into a 216-line module and the average
  deck preview cluster (`renderAverageDeckPreview`,
  `bracketSlugToInt`, `buildAverageDeckBody`, `renderAverageDeckCard`)
  into a 142-line module. **Cumulative app.js: 3738 → 2829 lines
  (-909).** (`c203464`)

#### Added — knowledge_log milestone tagging (#012, backend only)

- **`feat(knowledge_log)`: milestone column + PATCH endpoint.** Schema
  v1 → v2 migration adds `milestone TEXT` to `iterations` with a
  partial index; migration runs unconditionally on every `init_db`
  and is idempotent. New `set_milestone(iteration_id, label,
  db_path)` truncates to 64 chars and treats empty/None as clear.
  `PATCH /api/iterations/<id>/milestone` accepts `{"milestone": str
  | null}`. `Iteration.milestone` dataclass field is defensively
  read for legacy DBs. UI flag glyph in the iteration-graph node
  deferred — needs a browser smoke test that the autonomous run
  can't reliably validate. 16 new tests (9 knowledge_log + 6 web +
  1 migration test). (`c5ab6bd`)

#### Added — refresh_card_lists self-mill auto-suggest (#010)

- **`feat(scripts)`: auto-suggest self-mill candidates via Scryfall.**
  `parse_self_mill_from_response` + `fetch_self_mill_candidates` in
  `_card_list_refresh.py`. CLI `--only self-mill` now hits Scryfall
  instead of printing the manual-only stub. Filters: requires
  movement involving "your library" + "your graveyard" OR the bare
  `\bmill\b` keyword; excludes "target opponent/player" and "each
  opponent/player mill" so opponent-mill cards (e.g. Glimpse the
  Unthinkable) don't slip in as self-mill. (`b50142c`)

#### Added — pre-commit secret scan hook (#006)

- **`feat(security)`: pure-stdlib pre-commit secret scanner.** Catches
  Anthropic / OpenAI / GitHub PAT / AWS / Bearer / PEM private-key
  shapes in staged files and aborts `git commit` if any fire. Pure
  stdlib chosen over `detect-secrets` / `gitleaks` so the hook works
  the moment a contributor runs the installer — zero install friction
  blocking the first commit. Two install paths:
  `python scripts/install_git_hooks.py` writes a no-deps
  `.git/hooks/pre-commit` shim; `pre-commit install` via the shipped
  `.pre-commit-config.yaml` wires the same scanner as a `local` hook.
  Three opt-out layers: placeholder filter (`...`, `YOUR_`,
  `<token>`), inline `# pragma: secret-scan-allow`, and
  `.secrets-baseline` fingerprints. 25 tests. (`342e1b5`)

#### Process

- **`docs(status)`: prune stale per-commit blocks; point to CHANGELOG
  (#004).** STATUS.md 411 → 390 lines; replaced verbose 2026-05-14/15
  + 2026-05-13/14 commit listings with one-paragraph pointers to
  this CHANGELOG. (`521f1ae`)
- **`ci`: opt into Node 24 runtime to clear deprecation warnings.**
  Added `FORCE_JAVASCRIPT_ACTIONS_TO_NODE24: "true"` env block to
  `.github/workflows/test.yml` ahead of the September 2026 Node 20
  cutoff. (`58ef9b3`)

---

### 2026-05-15/16 — auto-curate pipeline + audit polish + Tier-3 refactor

29 commits landed on `feature/2026-04-28-session`. Tests: 875 → 1194.

#### Added — `commander-auto-curate` end-to-end loop

- **`feat(curator)`: `commander-auto-curate` — advisor + Claude curator
  + apply.** New CLI that runs the improvement advisor on a deck, hands
  the AdviceReport to a Claude curator, and writes a versioned `.dck`
  with the proposed swaps. Replaces the manual prompt-paste workflow
  for unattended overnight runs. (`b859463`)
- **`feat(curator)`: `--run-sim` closes the loop with Forge A/B verdict.**
  After the proposal lands, runs a head-to-head Forge A/B sim between
  the old and new decks (default 5 games). The empirical verdict
  (`kept` / `reverted` / `neutral`) plus full `ABResult` metrics
  populate the knowledge_log row that previously stayed at
  `verdict='pending'` forever. (`023134e`)
- **`feat(curator)`: `--mode` preset (polish / overhaul / free).**
  `polish` = 5 adds + 5 cuts (safe overnight default), `overhaul` =
  15 + 15 (deliberate revision), `free` = unbounded. Per-CLI
  `--max-adds` / `--max-cuts` override the preset. (`a080901`)
- **`feat(curator)`: protect pet cards from being proposed for cuts.**
  `[metadata] Protect=` in the `.dck` plus `--protect` CLI flags
  defines a pet-card list. The curator strips matching cuts pre-prompt
  and post-response so user favorites survive every iteration. (`fe54c4b`)
- **`feat(curator)`: bracket-aware filler picking for `--run-sim`.**
  Filler decks for the 4-player A/B pod are picked by bracket distance
  to the user's deck, defeating the noise-dominated verdicts a B4 deck
  got when matched against B5 cEDH + B2 casual fillers. (`8e84962`)
- **`fix(curator)`: post-filter Claude's off-color adds via Scryfall
  CI check.** Defensive filter rejects any add whose Scryfall
  `color_identity` isn't a subset of the commander's CI. Hybrid mana
  is required to fit fully. None CI = couldn't resolve commander →
  skip filter (test fixtures, custom commanders). (`962776a`)
- **`feat(curator)`: writes a pending iteration row.** Each
  auto-curate run lands a row in the knowledge_log with
  `verdict='pending'` so the iteration chain stays threaded even
  before `--run-sim` fills in the empirical result. (`f0e06a0`)

#### Added — audit panel signals

- **`feat(audit)`: deck-health tile row — 5 construction-quality
  signals.** MDFC count, spell density, mana sinks, wincon
  protection, self-mill enablement. Surfaces shape problems the
  advisor's narrative diagnosis doesn't. (`68a420c`)
- **`feat(audit)`: detect activated-ability mana sinks (Tier-2.1).**
  `count_mana_sinks` now picks up `{R}: ...`-style pure-mana
  activations (Spikeshot Goblin, Inkmoth Nexus) and self-untap loops
  (Staff of Domination), in addition to the existing `{X}`-cost
  spell heuristic. (`a06e5dc`)
- **`feat(audit)`: back-fill EDHREC categories from Scryfall
  type_line (Tier-2.2).** Roughly 21% of average-deck preview cards
  weren't bucketed by EDHREC and fell into the UI's catch-all
  'Other' pile. The advisor now back-fills via Scryfall `type_line`
  with priority-ordered mapping (Artifact Creature → Creatures,
  Legendary Planeswalker → Planeswalkers, etc.). (`7c72993`)
- **`feat(ui)`: EDHREC average-deck preview `<details>` in audit
  panel.** Collapsible section ranking what a typical deck for this
  commander+bracket includes; cards in the user's deck are
  highlighted, missing categories surface holes. (`a061d10`)
- **`feat(ui)`: salt-warning banner above audit at B1-B3.** Aggregate
  EDHREC salt-score signal flagged at the top of the panel for casual
  brackets so the user can swap out hostile cards before play. (`dc3b5ee`)
- **`feat(ui)`: iteration-graph SVG view in dashboard history panel.**
  Nodes (iterations) + edges (swap rationales) projected as an SVG
  graph from the knowledge_log; verdict tinting at a glance. (`51c7b04`)
- **`feat(web)`: manual verdict UI for pending iterations
  (Tier-1.3).** New `PATCH /api/iterations/<id>/verdict` endpoint plus
  Kept/Reverted/Neutral buttons in the iteration-graph view. Manual
  web iterations no longer stay at `verdict='pending'` forever. (`be6a659`)
- **`fix(audit)`: quantity-aware cuts in `_apply_swaps_to_dck`.**
  Cutting Mountain twice from a 27-Mountain stack now decrements to
  25 instead of dropping the whole line. (`fb628eb`)
- **`fix(audit)`: quantity-aware adds in `_apply_swaps_to_dck`
  (Tier-1.1).** Symmetric to the cut fix — adds for cards already in
  the deck increment the existing line (preserving the `|SET|CN`
  edition tail) instead of appending a duplicate `1 <Name>` line.
  Duplicate add entries collapse to one summed line. (`6e0836f`)

#### Added — secrets + bulk import

- **`feat(secrets)`: external credentials file outside the repo.**
  `~/.commander-builder/credentials` loaded by every commander-* CLI
  entry; keeps `ANTHROPIC_API_KEY` out of repo + dotfiles. (`41e1b3d`)
- **`feat(import)`: bulk Moxfield import — CLI + API + UI tab.**
  Paste 50 Moxfield URLs, import them all to `vendor/forge/userdata/
  decks/commander/` in one go. (`36f08b0`)

#### Added — tooling

- **`feat(scripts)`: `refresh_card_lists` for hardcoded `deck_health`
  staleness checks (Tier-2.3).** New CLI diffs `_MDFC_LANDS` against
  current Scryfall (`layout:modal_dfc` + at-least-one-Land filter)
  and prints stale + candidate reports. `_WINCON_PROTECTION` and
  `_SELF_MILL_ENABLERS` get manual-curation reminders. Pure helpers
  in `_card_list_refresh.py` with 15 tests. (`4b57e79`)
- **`tool`: `scripts/compare_curator_modes` — A/B verification for
  `--mode`.** Same deck through polish / overhaul / free with
  side-by-side curator output. (`62e3e41`)

#### Added — refactor

- **`refactor(proposer)`: split into filters / sim / cli modules
  (Tier-3).** `proposer.py` 1766 → 944 lines. New private modules:
  `_proposer_filters.py` (post-response filters), `_proposer_sim.py`
  (A/B sim helpers + knowledge_log writer), `_proposer_cli.py`
  (`auto_curate_main` + argparse). All public symbols re-exported
  from `proposer.py`; zero behavior change. (`8ba5b0a`)

#### Fixed — live-auto-curate smoke bugs

- **`fix(curator)`: four bugs from live auto-curate smoke.** Cp1252
  encoding handling for `.dck` reads, deck-path doubling on Windows,
  empty-env-var-shadow over the credentials file, JSON extraction
  for prose-prefixed Claude responses. (`82b3dd0`)
- **`fix(curator)`: balance + pad to produce legal decks.** Curator
  output is balanced via `min(adds, cuts)` and padded to 99 main
  with basic lands. Forge would refuse short decks; now every
  auto-curate output is legal. (`5b2e52b`)
- **`fix(audit)`: `main_count` counts proposed_text directly (was
  inflated).** UI badge now matches the actual deck size after
  swaps. (`03dc8c8`)
- **`fix(ui)`: audit button passed PointerEvent as source — Audit
  failed 400.** Defensive arrow-function wrap; pinned with backend
  validation. (`5c96e3d`, `bbdd327`)

#### Process

- **`prompt(curator)`: caps are ceilings, not targets.** System
  prompt explicitly tells Claude not to fill `--max-adds` just
  because it can — quality beats quantity. (`fb07599`)
- **`test(isolation)`: autouse fixture redirects `DEFAULT_DB_PATH` to
  `tmp_path`.** Prevents test runs from polluting the real
  knowledge_log. (`4e77154`)


### 2026-05-13 — doc consolidation + EDHREC retry polish

#### Added
- **`feat(edhrec)`: honor `Retry-After` header + log each retry.** RFC 7231
  parsing for both `delta-seconds` and HTTP-date forms; falls back to exp
  backoff on malformed input. `MAX_RETRY_AFTER_SEC=30` caps the honored
  delay so a CDN incident sending "wait 5 min" can't pin the audit. Each
  retry emits a `[edhrec] retry N/3 after HTTP 503 — sleeping 1.0s` line;
  happy path stays quiet. 6 new tests cover seconds form, HTTP-date,
  capping, malformed fallback, log emission, no-log-on-success.

#### Project management
- **Docs consolidated from 15 files to 4.** README + STATUS + CHANGELOG
  (this file) + `docs/architecture.md`. Removed: `PROJECT.md`,
  `BACKLOG.md`, `FUTURE_PLANS.md`, `CONTRIBUTING.md`,
  `docs/audit_workflow.md`, `docs/SPEEDUP_TRACK_1.md`,
  `docs/HANDOFF_2026-05-06.md`. Content was synthesized into the
  surviving four rather than concatenated. Earlier session snapshots
  (`HANDOFF_2026-04-26`, `HANDOFF_2026-04-27_afk`,
  `docs/session_state_2026-04-28`, `docs/evaluation_retrospective_2026-04-28`)
  were deleted as superseded in a separate commit.

### 2026-05-12/13 — Track 1 speedup + LLM analyst + Track 2 prep + audit polish

8 commits landed on `feature/2026-04-28-session`. Tests: 559 → 674.

#### Added — Track 1 (A/B sim wall-time)
- **`feat(speedup)`: parallel pods + adaptive early-stop + intra-pod abort.**
  `compare_versions.compare()` now dispatches pods through
  `ThreadPoolExecutor` (workers = `min(len(pods), cpu_count())`);
  `parallel=False` preserves sequential behavior for tests. Adaptive
  early-stop cancels queued pod futures when `|margin| > games_remaining`;
  `report.stopped_early` + `pods_planned` reflect what actually ran.
  Sprint 1C (originally "JVM persistence") **reframed to per-pod
  intra-pod abort** — `forge_runner._run_streaming` gained an
  `abort_check(line) -> bool` callback that parses `Game Result:` lines
  and kills the JVM as soon as the in-pod margin exceeds games-left.
  `_synthesize_match_result(state)` builds a `Match Result:` summary so
  `log_parser` sees a complete record. Pod result dict gains
  `intra_pod_aborted` + `games_actually_played`. Auto-scaled
  `auto_filler_pairs()` returns `min(4, max(2, cpu_count() or 2))`.

  **Measured impact** (theoretical on 4-core box, decisive matchup):

  | Mode | Sequential | After 1A only | After 1A+1B+1C |
  |---|---|---|---|
  | 1v1 5g (decisive) | 30 s | 30 s | ~18 s (kill at game 3) |
  | Pod 5g (2 pairs, decisive) | ~7 min | ~3.5 min | ~2 min |
  | Pod 20g (2 pairs, decisive) | ~28 min | ~14 min | ~5 min |
  | Pod 5g (2 pairs, close) | ~7 min | ~3.5 min | ~3.5 min (no abort) |

  Close matches don't speed up — abort only fires when the verdict is
  uncatchable. Sprint 1D (result cache) skipped as low-leverage; real-use
  cache hits are rare (each propose-swap stages a fresh proposed file).

#### Added — LLM analyst + BYO key
- **`feat(web)`: `/api/audit?llm=claude` with BYO key.** Key arrives via
  `X-Anthropic-API-Key` header, injected into env for the call's lifetime,
  restored in `finally` so it never leaks across requests. Per
  FP-011-shaped plan.
- **Claude model dropdown** (Haiku 4.5 / Sonnet 4.5 / Opus 4.5) stored in
  `localStorage`. Default Sonnet. `advise(claude_model=...)` plumbs to
  the Anthropic SDK call.
- **`AdviceReport.fallback_reason`** threads the actual exception cause
  through. UI now surfaces e.g. *"Reason: claude advisor failed
  (BadRequestError: Error code: 400 - credit balance too low)"* instead
  of a generic "unavailable" string.
- **`feat(audit)`: card-name validator flags Claude hallucinations.** New
  `_validate_card_names(recs)` cross-checks every recommended card
  against the Scryfall cache. `SwapRecommendation.name_known` is
  `True` (Scryfall returned a card), `False` (404 — fake), or `None`
  (lookup raised; never accuse a real card on transient failure).
  `/api/audit` surfaces `name_known` per add/remove entry plus
  `unknown_card_count`. UI renders a `⚠ not in Scryfall` pill inline +
  a summary near the headline.

#### Added — knowledge log
- **`feat(klog)`: POST `/api/save_iteration`** persists audit_manifest +
  sim_report + verdict to `knowledge_log.sqlite`. Verdict dropdown
  (kept/reverted/neutral/pending) under propose-swap result; "Save
  audit (no sim)" button on the audit panel persists pending rows for
  Phase 3 ML data even without a sim.
- **`feat(klog)`: pricing snapshot in iteration manifest.** Optional
  top-level `total_price_usd` in payload → merged as
  `audit_manifest.pricing = {total_price_usd, captured_at}`. Caller-
  supplied pricing wins; zero is legal; non-numeric and bool both 400.
  UI captures `stat_tiles.est_price_usd` in `renderDashboard` and forwards
  via both save payloads.

#### Added — Track 2 prep (forge_py multi-deck sim)
- **`feat(track2)`: forge_py correlation harness (opt-in).** New module
  `forge_py_correlation` runs `forge_py.combat.run_multiplayer_game`
  alongside Forge for paired-verdict logging.
  `run_forge_py_ab(old, new, games, mode)` returns `ForgePyABResult`.
  `log_correlation_row(...)` appends CSV.
  `correlation_summary(log_path)` reports `{rows, agree, disagree,
  agreement_rate, errors}`. CLI: `python -m
  commander_builder.forge_py_correlation` + `--json` flag. Endpoint:
  `/api/correlation_summary`. Topbar surface in `loadHealth()` shows
  `forge_py 75% agree (12)` when rows exist. Opt-in via
  `COMMANDER_BUILDER_CORRELATE_FORGE_PY=1`. `forge_py` imported
  lazily — missing install returns `ForgePyABResult(error="forge_py not
  importable")`.

#### Added — forge_runner + edhrec_client robustness
- **`feat(forge)`: detect bundled jar version + warn when stale.** New
  `detect_forge_version(forge_dir)` parses the version out of the jar
  filename and reads `vendor/forge/build.txt` for the build timestamp.
  Returns `ForgeVersionInfo(version, build_date, age_days, is_stale)`;
  `is_stale=True` only when age > 90 d AND build_date is known.
  `create_app` prints `[startup] Forge jar 2.0.12 (19d old)` or
  `[startup] WARN: Forge jar 2.0.12 is 134d old — consider updating
  from github.com/Card-Forge/forge/releases`. New `/api/forge_version`
  endpoint.
- **`feat(edhrec)`: retry transient HTTP failures with exponential
  backoff.** New `_http_get_text_with_retry` retries 5xx, 429,
  URLError, TimeoutError with `base_delay * 2 ** attempt` (1s/2s/4s);
  skips 404 + other 4xx (deterministic). Plumbed into both
  `fetch_commander_page` and `fetch_average_deck`. Sephiroth's 503
  from 2026-05-06 now self-heals instead of falling through to None.

#### Added — UX polish
- **`feat(ux)`: bracket auto-inference + modal scroll fix.** Dashboard
  emits `inferred_bracket` alongside declared `bracket`. UI warns when
  heuristic suggests higher than declared. `.modal { overflow-y: auto }`
  + sticky header keeps close button reachable on tall content.
- **Soft refresh.** New `selectDeck(deckId, li, { soft: true })` keeps
  prior dashboard rendered while next data fetches. Used by Edit-deck
  save and Attach-Moxfield. Avoids 5+s "Loading…" blank on Scryfall
  lookups for new cards.
- **Sub-100 source padding.** `_pad_main_to_99()` tops up short decks
  (e.g. Goblin at 71 main) with basic lands matching the deck's
  existing color distribution. Audit response includes `basics_padded`
  + `basics_padded_breakdown`.
- **Stale-file cleanup at boot.** `_cleanup_stale_staged_files()`
  sweeps interrupted `*_proposed_<ts>.dck` / `*_converted_<ts>.dck`
  files older than 60 s. Runs in `create_app`.
- **JS error collector.** New `/api/log_error` endpoint + browser
  bootstrap on `window.error` / `unhandledrejection`. Appends to
  `vendor/_js_errors.log`; returns a ref token (`20260429023316-a1b2`)
  the user can paste into chat.

#### Fixed
- **`fix(moxfield)`: convert pipe-delimited lines to parens format.**
  Moxfield rejects Forge's `1 Arcane Signet|MIC|157` format. New
  `to_moxfield_line()` helper converts to `1 Arcane Signet (MIC) 157`.
  `dck_to_textarea` runs every emitted line through it.
- **TDZ ReferenceError on `runProposeSwap`** — `mode` was read before
  declaration; now hoisted.

### Earlier 2026-04-28 — project-manager session

- New web app: Flask scaffold + 7-panel dashboard. Routes:
  `/api/health`, `/api/decks`, `/api/dashboard?deck=<id>`,
  `/api/iterations[?deck=<id>]`. Path-traversal guard validates deck
  inputs against `deck_dir`. `pyproject.toml` adds `[web]` extra
  (`flask>=3.0`). 21 tests cover route shapes + traversal guard.
- Knowledge-log demo seeder writes a 4-iteration arc
  (pending → kept → reverted → neutral) for a fictional Omnath deck. Lets
  the UI's version-history strip develop end-to-end before real Forge
  data exists. 6 tests.

### Earlier 2026-04-27 — autonomous-improvement session

- **Shared `mtg_cards/` folder** at `C:\dev\mtg_cards\`. Both
  commander_builder and forge_py resolve their card cache via
  `MTG_CARDS_DIR` env var.
- **`scryfall_client.refresh_card()`** + `forge_py.cards.refresh()` —
  force-fetch bypassing cache (live-text directive).
- **`staples.py`** canonical universal-staples + `classify_role` +
  frequency labels + confidence tiers. Deduplicated
  `meta_test.UNIVERSAL_STAPLES`.
- **Suggestion-quality pass**: staples-exclusion, role-tagged adds,
  diagnosis-driven re-ranking. All four FP-006 suggestion-quality gates
  closed.

### Earlier 2026-04-26 — initial project management

- `BACKLOG.md`, `STATUS.md`, `CHANGELOG.md`, `docs/architecture.md`,
  `pyproject.toml` (`pip install -e .` works; `PYTHONPATH=src` no
  longer required). CLI entry points: `commander-import`,
  `commander-snapshot`, `commander-curate`, `commander-match`,
  `commander-compare`, `commander-iterate`, `commander-push`.
- `CONTRIBUTING.md` — dev setup walkthrough, conventions, ADR template.
- README.md rewritten to reflect Phase 2 workflow.
- `.gitignore` extended to cover `*.log`, `.cache/`, `*.sqlite`.

### Added
- New `archetype.py` module with heuristic classifier (filename hint →
  keyword content scan → midrange fallback). Replaces `_stub_classifier` in
  `pool_curator`. `claude_archetype` and `ollama_archetype` stubs in place
  for future LLM escalation. Closes GAP-001.
- `pool_curator` CLI `--max-candidates` (default 12) with seed-stable
  sampling — pool curation can now actually run end-to-end without 4+ hour
  wall times. Closes GAP-002.
- New `iteration_loop.resolve_deck_id()` — reads `Moxfield=<publicId>` from
  .dck metadata so iteration lineage survives Moxfield deck renames. Falls
  back to filename for legacy decks. Closes GAP-003.

### Fixed
- `archetype` regex bug: `+1/+1 counter` keyword had unescaped `+` causing
  `re.PatternError`. Caught immediately by the test suite — 173/173 passing
  after the fix.
- `pool_curator._filename_for_match` collision-suffix gap (GAP-004): now
  strips both `[USER]` prefix and `_uniquify` `(N)` suffix before matching;
  prefers exact stem over de-uniquified to disambiguate when both forms
  exist on disk. Was silently dropping wins for any deck whose filename had
  been uniquified.
- `pool_curator._split_into_slices` persistent-violation case (GAP-006):
  bounded swap search (5 swaps + default) replaces the prior one-shot 3↔4
  swap. If all candidates violate, ships default with a `WARN`. Also no
  longer mutates the caller's `top6` list.

### Tests (Tier 1 hardening pass)
- 173 → 183. Added `test_iteration_loop` (5 new tests for `run_one_iteration`
  with mocked `compare`), 3 new `_filename_for_match` tests (collision
  suffix, [USER] prefix, exact-over-deuniquified ordering), 3 new
  `_split_into_slices` tests (no-mutation, search-finds-non-violating,
  WARN-when-no-arrangement).

### Added (Tier 2 round)
- New `proposer.py` module + `commander-iterate --auto-propose` flag.
  Three-backend router (manual / Claude / Ollama) with graceful fallback to
  manual when LLM backends aren't available. Closes GAP-005.
- New `status.py` module + `commander-status` entry point. Reports decks
  per bracket, curated pools, recent matches/compares, knowledge_log stats.
  `--json` flag for scripting. Closes GAP-014.
- `ForgeRunner.run` accepts `stream=True` and `on_line=callback` for
  long-running sims. Default behavior unchanged (battle-tested blocking
  path). Closes GAP-008.
- New `propose_then_iterate()` in `iteration_loop` ties proposer +
  run_one_iteration into one call. The seam where the manual paste loop
  closes once `claude_propose` body is filled in.

### Tests (Tier 2 round)
- 183 → 218. New: `test_proposer` (15), `test_status` (13),
  `test_forge_runner` (7). All offline; LLM backends mocked or stubbed.

### Added (Tier 3 round — closing the iteration cycle)
- New `revert_to.py` module + `commander-revert` CLI. Restores a deck to a
  previous iteration's `deck_snapshot` blob and generates a Moxfield push
  blob ready for paste. Records the revert as its own iteration row by
  default. Closes GAP-017.
- New `edhrec_client.py` module. Fetches `edhrec.com/commanders/<slug>`
  pages and parses the embedded `__NEXT_DATA__` blob for top cards / high
  synergy / new cards / related commanders. 24-hour disk cache. Tolerant
  of EDHREC schema shifts. Closes GAP-009.
- New `game_changers.py` module. Fetches WotC's Game Changers list with
  HTML-list parsing + heuristic filtering, 7-day cache, fallback to bundled
  list on parse/network failure. Closes GAP-018.
- New `migrate_legacy_deck_ids()` in `knowledge_log`. Walks rows whose
  `deck_id` looks like a filename, looks up the publicId from the row's
  `deck_snapshot` `Moxfield=` line, updates. Dry-run mode supported.
  Closes GAP-024.
- `prompts/moxfield_audit_v3.md` Closing Summary now embeds a JS snippet
  using `URL.createObjectURL` to one-click download the
  `audit_manifest.json` with the right filename. Closes GAP-011.

### Tests (Tier 3 round)
- 218 → 260. New: `test_revert_to` (8), `test_edhrec_client` (13),
  `test_game_changers` (8), `test_compare_versions` integration tests (4),
  4 new `test_knowledge_log` tests for `migrate_legacy_deck_ids`. All
  offline; HTTP mocked, no external dependencies.

### Added (Tier 4 round — LLM bodies + ops)
- `analyst.claude_verdict` body wired with full anthropic SDK. Builds a
  system prompt describing the verdict taxonomy + JSON schema, calls
  `messages.create`, normalizes the response. Falls back to
  `NotImplementedError` cleanly without API key / SDK. Closes the
  remaining half of GAP-007.
- `analyst.ollama_verdict` body wired via `urllib` POST to
  `localhost:11434/api/generate` with `format: "json"`. Same fallback
  semantics on unreachable daemon.
- `proposer.claude_propose` body wired the same way, using
  `prompts/moxfield_audit_v3.md` as the system prompt. Strips markdown
  code fences from responses. Finishes GAP-005.
- `proposer.ollama_propose` body wired identically.
- New `doctor.py` module + `commander-doctor` CLI. 10 environment
  checks (Python, package, Forge, Java, decks dir, knowledge_log, two
  cache dirs, Anthropic key, Anthropic SDK, optional Ollama).
  GREEN/YELLOW/RED status with mapped exit codes. `--json` output.
  Verified GREEN on real env.
- `archetype._AGGRO_KEYWORDS` expanded with 14 tribal types + more
  aggressive keywords. Closes GAP-025.
- New `.github/workflows/test.yml` — matrix runs on Ubuntu+Windows,
  Python 3.10/3.11/3.12. Closes GAP-015.
- New `FUTURE_PLANS.md` — 5 parked architectural questions including the
  Forge replacement discussion (FP-001).

### Tests (Tier 4 round)
- 260 → 288. New `test_doctor` (13), 11 new tests across `test_analyst`
  and `test_proposer` for the LLM body success paths (mocked anthropic SDK
  via `types.ModuleType` injection, mocked `urlopen` for Ollama).
- Bug surfaced and fixed: existing `claude_verdict_is_unimplemented` test
  was leaking the dev-environment's stale `ANTHROPIC_API_KEY` and
  installed `anthropic` package, causing real API calls to leak through.
  Replaced with explicit `monkeypatch.delenv` and clearer module-injection
  pattern.

### Added (Tier 5 round — reporting + export + scope cuts)
- New `report.py` + `commander-history` CLI. Markdown rendering of a deck's
  full iteration lineage with per-iteration card-diff tables, win-rate
  trajectory line, verdict badges, and rationale + analyst notes.
  `--recent` mode gives a cross-deck summary table. Closes long-standing
  GAP-010 from PROJECT.md's Phase 1B component list.
- New `export.py` + `commander-export` CLI. JSON export/import of the
  knowledge log with full / per-deck / recent-N filtering. Skip-existing
  semantics on import so re-runs don't duplicate. Closes GAP-026.
- Personal-project scope decisions:
  - **GAP-022 / FP-005** (Moxfield API push) closed as WON'T-DO. The
    clipboard textarea workflow is the final design.
  - **GAP-023** (LICENSE) marked LOW-PRIORITY. `pyproject.toml` keeps
    `license = "TBD"` for personal use.
  - **CI simplified** to Windows + Python 3.12 only (drop multi-OS /
    multi-Python matrix that didn't match the actual dev environment).
  - **`CONTRIBUTING.md`** reframed as "session notes" rather than
    open-source contribution guide.

### Tests (Tier 5 round)
- 288 → 319. New: `test_report` (20), `test_export` (11). All offline.

### Added (Tier 6 round — improvement advisor + meta-reference benchmark)
- New `improvement_advisor.py` module + `commander-advise` CLI. Generates
  swap recommendations without needing a browser-Claude session. Pulls
  EDHREC inclusion-% / synergy data via `edhrec_client`, prior match
  history from `_matches/`, and synthesizes either a heuristic proposal
  (default) or a Claude-LLM-aided one (`--use-claude`). Output mirrors
  `audit_manifest.json` so it feeds `commander-iterate`. Closes GAP-027.
- New `meta_test.py` module + `commander-meta-test` CLI. Auto-fetches
  Moxfield top-likes deck + EDHREC "Average Deck" for a commander, imports
  both with `[REF]` prefix, runs `compare_versions` against each. Set-arith
  card diff identifies "must-add" (in all references, not user),
  "consider" (in some), "off-meta" (only in user). Closes GAP-028.
- New `moxfield_import.find_top_liked_deck_for_commander()` helper that
  uses the public read-API search endpoint (the same one `search_decks`
  already uses) with exact-name filtering.

### Tests (Tier 6 round)
- 319 → 355. New: `test_improvement_advisor` (18), `test_meta_test` (13),
  3 new `test_moxfield_import` cases for `find_top_liked_deck_for_commander`,
  2 new `test_compare_versions` integration tests for the runner-injection
  path. All offline; HTTP mocked.

### Fixed (Tier 7 round — meta-test bugs surfaced by live Hakbal run)
- `edhrec_client.fetch_average_deck()` — new function. EDHREC's "Average
  Deck" lives at `/average-decks/<slug>/<bracket>/<budget>`, not as a
  Moxfield link inside the commander page. Old logic was looking for
  `moxfield.com/decks/...` strings in EDHREC's `__NEXT_DATA__` blob; that
  data isn't there. New function constructs the canonical URL from
  bracket+budget, falls back to less-specific URLs if the most-specific
  404s. Closes GAP-029.
- `meta_test._fetch_edhrec_average_deck` rewired to use the new fetcher.
- `--reference-url` now smart-routes: EDHREC URLs go through
  `fetch_average_deck`, Moxfield URLs go through `fetch_deck` (existing).
- `find_top_liked_deck_for_commander` now uses two-step lookup
  (card-search → ID → deck-search by `commanderCardId`) instead of the
  unsupported `commanderName` query param. Old approach silently returned
  empty results.

### Added (Tier 7 round — suggestion quality)
- New `UNIVERSAL_STAPLES` frozenset in meta_test. Sol Ring, Arcane Signet,
  basic lands, Command Tower etc. are filtered from both must-add and
  off-meta because they're noise in either direction. The user's first
  meta-test run had Arcane Signet in off-meta (false signal); this fixes
  that class of bug.
- New `CardSuggestion` dataclass replacing flat `list[str]`. Each entry
  carries `in_n_references` / `total_references` / `role` so callers
  can rank by confidence and group by role.
- New `_classify_card_role()` heuristic: tags adds as
  finisher / lord / tutor / wipe / removal / counter / draw / ramp / other.
- `CardDiffReport.must_add_by_role()` groups suggestions in priority order
  (finisher first, since "deck can't close" is the common diagnosis).
- "All draws" framing: 0-0-N output now says "NEITHER deck could close —
  add a finisher", not "roughly even".

### Tests (Tier 7 round)
- 355 → 370. +5 new tests for universal-staples filter, frequency labels,
  role grouping. +5 new tests in `test_edhrec_client` for
  `fetch_average_deck`. +3 in `test_moxfield_import` for the two-step
  card-id lookup. +2 in `test_meta_test` for smart URL routing.

## [0.2.0] — 2026-04-26 (Phase 2 scaffolding)

### Added
- `prompts/moxfield_audit_v3.md` — Moxfield deck-audit prompt as the LLM
  proposer step, versioned in-repo
- `snapshot_deck.py` — pre/post-audit `.dck` versioning
- `compare_versions.py` — head-to-head A/B Forge sim with two modes (4-player
  same-pod default; 1v1 constructed)
- `scryfall_client.py` — disk-cached commander color identity lookups
- `knowledge_log.py` — SQLite iteration history (audit_manifest + sim_report
  + verdict + lineage chain via parent_id)
- `analyst.py` — verdict router with heuristic / Claude / Ollama backends
  (LLM backends stubbed pending API access)
- `iteration_loop.py` — orchestrator wiring compare → analyst → knowledge_log
- `moxfield_push.py` — clipboard-based "push to Moxfield" helper; `_api_push`
  stub for future authenticated API access
- `ml_dataset.py` — Phase 3 scaffolding: 25-feature schema, deck-level
  train/eval split, `dataset_summary()`
- `docs/audit_workflow.md` — end-to-end pipeline doc with Ollama design space
- `scripts/integration_test_b3.py` — full Phase 2 smoke against the 6 B3
  user decks

### Changed
- `log_parser.py`: added `Phase: Ai(N)-...` line tracking → real per-deck
  `confirm_action_by_deck` attribution; replaces the `/pod_size` even-split
  stopgap in `pool_curator`
- `pool_curator._read_color_identity` now calls `scryfall_client` instead of
  returning the `""` stub
- `pool_curator.curate_bracket` writes a second JSON
  (`_pools/B<n>_analysis.json`) with per-pod `MatchAnalysis`
- `pool_curator.preflight_candidate` rejects on timeout / non-zero exit /
  no-games-completed (was passing crashed sims through)
- `pool_curator.CuratedPool.to_dict` now persists computed properties
  (`win_rate`, `confirm_action_per_game`, `suspected_inflated`) that
  `asdict()` was silently dropping
- `moxfield_import._uniquify` raises after 99 collisions instead of silently
  overwriting
- `prompts/moxfield_audit_v3.md` Step 5.6 reframed as superseded-by-Forge for
  in-pipeline runs

### Fixed
- `log_parser._normalize` regex order (was `[B<n>]$` before `.dck$`, so the
  `$` anchor on the bracket regex never matched). Decorated names like
  `[USER] Foo [B3].dck` were leaving `[B3]` in the output, silently breaking
  match attribution everywhere downstream.

### Live runs
- B3 batch preflight: 6/6 pass
- B4 batch preflight: 6/6 pass (3 of 6 hit slow-match cutoff — useful real
  signal)
- Hakbal vs Hash 20-game smoke: passed end-to-end (18 of 20 games drew —
  exposed `analyst`'s "decks_drew_too_often" lesson)
- Integration test on the 6 B3 decks: full Phase 2 stack validated against
  real data

### Tests
- 81 → 144 (added `test_scryfall_client`, `test_knowledge_log`,
  `test_analyst`, `test_moxfield_push`, `test_ml_dataset`, plus active-player
  attribution cases in `test_log_parser`)

## [0.1.0] — 2026-04-26 (Phase 1B foundation)

Documented in `HANDOFF_2026-04-26.md`. Highlights:

- `forge_runner` (Forge headless harness)
- `log_parser` (sim stdout extraction)
- `game_analyzer` (per-game telemetry: turns, life curves, eliminations)
- `moxfield_import` (Moxfield → Forge `.dck` conversion + bulk-by-bracket
  harvest)
- `pool_curator` (tournament-style opponent meta selection)
- `run_match` (user deck vs pool with `MatchupReport`)
- 41 → 81 tests; suite under 1s

## [0.0.1] — 2026-04-26 (Phase 1A verifier)

Initial Forge verifier — surfaced the actual `sim` log format on Windows so
Phase 1B parser had a real schema to target. Documented authoritative parse
points (Match Result, Game Result) and the 4-player Game Outcome bug.
