# Status — current state of the project

> Living tracker. Read this first to find out *"what's the project up to
> right now?"* without scrolling chat history.
>
> **Three sections** — *State of the tree* (right now), *Open backlog*
> (next work, ranked), *Parked plans* (deliberately deferred). History
> of what landed lives in [CHANGELOG.md](CHANGELOG.md); architecture +
> conventions live in [docs/architecture.md](architecture.md).

**Last updated:** 2026-08-03 (repo tidy) — `master` @ `74d258e`
(PR #68) is the live tip. PRs #36–#68 all landed via short-lived
branches PR'd to `master`. Full offline suite: **3200+ passed (hand-pinned counts rot; run `pytest -q` for the live number) / ~160
skipped** (re-verified on this box; the repo tidy moved 40 tests
belonging to one-off scripts out of the collected suite — master
before the tidy was 3042/158).

**Headlines since the 2026-07-30 sync (PRs #60–#68):**

- **FP-015 tier-3 validation CONCLUDED — flag stays OFF (PR #61).**
  The second gated run (9 paired decks) also failed the gate;
  whole-ordering bundle validation is exhausted. The named reopening
  path is per-swap measurement, and **PR #63 built that harness**
  (`scripts/validate_card_score_perswap.py`: per-swap A/B with a
  pre-registered gate — Spearman rho > 0, p < .05, top-K beats
  bottom-K; 31 offline tests). The gated per-swap RUN is still
  pending (see Open backlog).
- **Review-fix wave (PRs #64–#68):** hermetic deck_health stub kills
  the margin-analysis byte-identical flake (#64), staged-deck cleanup
  no longer leaks on bracketed stems in both harnesses (#65), seven
  premade-pipeline robustness fixes (#66), four oracle-bulk-path
  robustness fixes (#67), four corpus-norms / replay-retention /
  replay-viewer fixes (#68).
- Also: docs sync to master @ `3e26552` (PR #60); encoding-safe
  improve summary + forge_py sibling/env import resolution (PR #62).

**Headlines (PRs #36–#59):**

- **FP-002 is CLOSED — refuted (2026-07-30).** The n=93 re-check
  (PR #57; 37,120 games) collapsed the last surviving feature —
  `wincon_protection` fell to r=−0.055 (t=−0.53) and NOTHING clears
  |t|≥2; the n=66 hit was the false positive the caveats predicted.
  The follow-up substrate probe (PR #58: `margin_analysis --features
  clusters|card_score|all`, run at n=102) did not overturn the closure
  — no new-regressor signal either. Mean curator margin ≈ −0.01:
  heuristic curation is net-neutral. No advisor prior ships; reopening
  requires a genuinely new feature substrate, not more games. Full
  result blocks in [future-plans.md](future-plans.md).
- **FP-015 (`CardScore`): flag stays default-OFF.** The 2026-07-28
  gated tier-3 run FAILED the gate — 6 paired decks, mean bubble
  advantage +0.075, 95% CI [−0.159, +0.310] (includes zero). The
  follow-up 9-paired-deck run also failed (PR #61) — tier-3
  whole-ordering validation is concluded; see the PRs #60–#68
  headlines above for the per-swap path.
- **FP-016 replay-lite SHIPPED (PR #59)** — opt-in per-game log
  persistence (`COMMANDER_BUILDER_KEEP_GAME_LOGS=1` / `--keep-logs`,
  capped store), `replay_timeline.py` parser, and a "Replays" web
  viewer — all from Forge's own sim stdout. FP-007 slice 5 stays
  parked for state-level replay.
- **FP-012: code complete; live shakedown pending.** The
  budget-bounded UCB1 swap search (`commander-improve
  --search-budget`, 2026-07-24) plus the forge_py screening gate
  (`--screen`, PR #50 — screen, not judge; r≈0.898 vs Forge) are
  shipped and unit-verified against injected sims only; the real Forge
  shakedown is still pending.
- **FP-014 corpus-norms steering landed (PR #49, flag-gated).**
  `commander-corpus-themes` mines deck-corpus theme clusters + norms;
  with `COMMANDER_BUILDER_CORPUS_NORMS=1`, `commander-build` blends
  conservatively toward the measured population norms. Not yet
  A/B-validated.
- **Premade program (PRs #46–#48):** `[PREMADE]` deck role +
  Moxfield/EDHREC popularity importers, heuristic v2 minting for
  premade pairs, and `--premade-repair` (real `[Commander]` sections
  for EDHREC premades). **79 premade decks on disk, 50 base+v2 soak
  pairs** — this is the program that cleared FP-002's 80-pair gate
  (PR #55) before the n=93 re-check closed the question.
- **FP-010 EXE refreshed (PR #53)** — spec bundles the full package
  `data/` dir and collects the whole package as hidden imports;
  live-launch verified against everything shipped since the first
  freeze.
- **Soak state:** gauntlet mode on **both boxes** (`soak_pool --mode
  gauntlet --games 40 --append`). Scripts default the soak-inbox share
  to the `\\LLAMA` **hostname** (PR #54 — DHCP moved the box off its
  old IP), and the failure-storm breaker (PR #38: backoff, circuit
  breaker, row suppression at source) guards the row stream.
- Also landed: WCAG 2.1 AA accessibility pass (PR #36), real deck
  quantities through the advisor scoring seam (PR #37), tier-3 harness
  hardening + noise-floor/CI gate (PRs #39, #35), deck-audit latency
  breaker (PR #41), corpus TTL + Archidekt hardening (PR #40), pool
  coverage/profile fidelity (PR #42), memo hygiene (PR #43), FP-015
  boundary semantics (PR #44), Scryfall bulk-data snapshot path +
  429 backoff (PRs #51/#52), foil-marker parse fix (PR #56).

---

## State of the tree

- **Tests:** 3200+ passed (see `pytest -q` for the live count) — the full offline suite
  (`python -m pytest tests/ -q`), re-verified 2026-08-03 on this box.
- **Branch:** `master` (`74d258e`, PR #68) is the live tip — every
  branch through PR #68 is merged; nothing is in flight in the tree.
  **Working convention: short-lived branches cut from `master`**,
  PR'd back, squash-merged when CI is green.
- **In-flight (outside the tree):** the FP-015 per-swap gated run
  (harness shipped in PR #63; run pending) and the gauntlet soaks on
  both boxes.

The dated blocks below are historical session notes (details in
[CHANGELOG.md](CHANGELOG.md)).

**`feature/fp014-build-from-scratch` (2026-07-21, merged via PR #14):**
the FP-014 build-from-scratch first cut, 4 commits on top of
`feature/manafoundry-parity`.
`commander-build --commander "<name>" --bracket <n>`
assembles a legal exactly-99: EDHREC average-deck seed → color-source
manabase (`deck_builder_manabase.py`, full Karsten per-CMC source table) →
lift/bracket/collection personalization (`deck_builder_personalize.py`) →
optional `--improve N` hand-off to the empirical loop. Commits: `76f1ca7`
(core assembler `deck_builder.py` + CLI), `d02fc62` (manabase), `dd818b1`
(personalization), `545b2db` (web `POST /api/build_deck` +
`GET /api/build_job/<id>` + "Build from scratch" tab). **Live-verified**: a
real *Krenko, Mob Boss* build produced a legal mono-red 99 steered to B3 and
loaded in the dashboard. Honest scope: coherence is borrowed from the EDHREC
seed, not from-atoms synthesis; the improve loop is the intended quality
path. See CHANGELOG 2026-07-21 + FP-014 in
[docs/future-plans.md](future-plans.md).

**`feature/manafoundry-parity` (2026-07-21):** six user-facing features
closing the gap with from-scratch builders like ManaFoundry.gg —
cheaper-printing savings (`9d16fb2`), explainable bracket estimator
(`6b00ef5`), MTGA/CSV paste import (`c110041`), at-a-glance health grade
(`194dba1`), owned-card collection filter (`95a6ee7`), and co-occurrence
lift analysis (`e51f9cf`). Those same six modules + the improve-loop are the
ingredients **FP-014 (build-from-scratch deck assembly)** then composed into
a shipped first cut on the child `feature/fp014-build-from-scratch` branch
(see the note above). Tasks for **async-sim-jobs** and
**per-worker-forge-profiles** are queued next.

**Adversarial-review fix branch (2026-07-19/20):**
`fix/adversarial-review-2026-07-19` carries 40 commits across three
review rounds. Most important by theme: `Name=`/filename
win-attribution invariant (new `dck_meta.py`, all deck writers);
pod-failure surfacing in compare/run_match/iteration_loop (no more
silently diluted stats); proposer legality guards (cuts/singleton/99-card
invariant); shared robust LLM-JSON extractor (`_llm_json.py`, loud errors
instead of misleading fallbacks); BYO-key threading + `ANTHROPIC_API_KEY`
scrubbed from subprocess env + token-level secret scanner in CI; same-id
re-import overwrite with bracket-aware name uniquify + pre-revert
backups; turn-sample-weighted A/B recombination + draw-policy labels;
`_apply_swaps_to_dck` cut/add validation with drop reporting. See
CHANGELOG 2026-07-19 for the full list.

### 2026-07-04 session — stale PRs merged + looper-credit salvage fixed

- **PRs #9 + #10 merged** after re-review against the June module split
  (both predated it; `locate()` version-sort still resolved via the
  `_FORGE_JAR_VERSION_RE` re-export). #9: game_changers chrome-strip +
  versioned cache, Scryfall 429 retry, `locate()` parsed-version sort,
  EDHREC basics distribution. #10: advisor tribal-bypass cuts
  (cache-only Scryfall) + off-theme cut rephrase.
- **Looper-credit salvage fixed** (`6156514`) — the 4f9252b salvage's
  active-seat credit was a production no-op: `_run_blocking` loses
  Forge's buffered stdout on the timeout kill, so `_last_active_seat`
  never saw a Turn line. `ForgeRunner.run()` gained
  `keep_partial_output: bool` routing through `_run_streaming` (no
  terminal echo); both salvage sites in `forge_batch.py` set it. 3 TDD
  regression tests model the blocking-path stdout loss.
- **FP-013 gate items built** (the fp013-scope memo's two "do next"
  items): `knowledge_log.fp013_gate_progress()` +
  `commander-improve --health` report "high-confidence curator
  iterations: N / 1,000 toward FP-013" (live log reads 0 — the 5
  decided rows are 10–28-game sims, below the 40-game bar); and
  `scripts/eval_curator.py` — the paired baseline-vs-candidate eval
  interface (tested `evaluate()` loop with pluggable proposers/sim;
  `main()` is a dry-run until a candidate model exists).
- **Stale plan entries corrected** — FP-007 slices 1–4, FP-010 all
  five slices, and FP-012 slices A/B1 were already shipped but still
  listed as "next"/"awaiting go-ahead" in future-plans.md + Parked
  plans; marked shipped with commit refs.

### 2026-05-21/22 session — FP-003 shipped, A/B attribution fix, FP-002 concluded

See [CHANGELOG.md](CHANGELOG.md) for the full breakdown. Highlights:

- **FP-003 SHIPPED** — `forge_runner.run_ab_batch(jobs, runners)` runs
  A/B sims across cwd-isolated Forge profiles in parallel (≈2×
  throughput); `vendor/forge2` is recreatable via
  `scripts/setup_forge_profile.py`. (`0f8f945`)
- **A/B win-attribution bug fixed** (`e8777b6`) — `run_ab_simulation`
  credited wins by deck *name*, but A and B routinely share the same
  internal `Name=` → wins funnelled to one side. Now attributed by
  **seat**. ⚠️ Prior FP-002 labels (78 kept / 153 reverted) are
  measurement artifacts — train only on post-fix rows. As of schema v3
  (2026-08-17) prefer the `measurement_era` column over the old
  `--min-id 314` heuristic: era 1 is exactly this pre-attribution
  set, era 2 mixed win-rate denominators, era 3 head-to-head margin
  verdicts, era 4 significance-based verdicts, era 5 finished games
  only (2026-12-26), era 6 seat-position results (2027-01-01, the only
  era whose verdicts are compared or used for training). Rows whose era can't
  be established are NULL rather than guessed.
- **FP-002 concluded NOT VIABLE** via this pipeline — with correct
  attribution the curator's swaps almost never make a deck worse
  (detune depths 0–10 → 11 kept / 3 neutral / 0 reverted), so the
  kept-vs-reverted classifier has no negative class. Would need
  reframing (regress on improvement margin), not more sim hours.
- **Subscription-CLI curator routing** (`12d7f2c`) + **pre-commit
  secret scanner** (`803debe`, FP-011 piece).

### 2026-05-15/16 session — auto-curate loop + audit polish + Tier-3 refactor

29 commits landed; see [CHANGELOG.md](CHANGELOG.md) for the full
breakdown. Highlights:

- **`commander-auto-curate` end-to-end loop** — advisor → Claude
  curator → apply → optional Forge A/B sim → knowledge_log row with
  empirical verdict. `--mode polish/overhaul/free` presets, color-
  identity post-filter, bracket-aware filler picking, protected-card
  list, `--run-sim` closes the loop.
- **5 deck-health signals** in the audit panel (MDFC, spell density,
  mana sinks with activated-ability detection, wincon protection,
  self-mill).
- **EDHREC category fallback** via Scryfall type_line — was 21%
  uncategorized, now ~0%.
- **Manual verdict UI** — `PATCH /api/iterations/<id>/verdict` plus
  Kept/Reverted/Neutral buttons in the iteration-graph view.
- **`refresh_card_lists` script** — diff hardcoded `_MDFC_LANDS`
  against current Scryfall.
- **`proposer.py` split** (Tier-3 refactor): 1766 → 944 lines,
  three new private modules (`_proposer_filters`, `_proposer_sim`,
  `_proposer_cli`). Zero behavior change; all symbols re-exported.
- **External credentials file** at `~/.commander-builder/credentials`
  keeps `ANTHROPIC_API_KEY` outside the repo.

### Earlier session blocks (now in CHANGELOG)

Detailed per-commit history for prior sessions lives in
[CHANGELOG.md](CHANGELOG.md):

- **2026-05-14/15** — 7-phase overnight enrichment session: UI split
  for applied vs suggested adds (`b5ab5ea`), proposed-deck pricing
  (`ef33f58`), EDHREC tag-pages (`5446e7d`), theme detection (`756a6c2`),
  card thumbnails (`f57151b`), salt-list integration (`553187e`).
- **2026-05-13/14** — chrome-audit fixes for nine production-only
  bugs that synthetic-text tests hid (Cyclonic Rift / Crux of Fate /
  Coalition Victory / Three Visits / Sylvan Library / Toxic Deluge /
  Mystical Tutor / Craterhoof Behemoth / etc.) — pinned the rule that
  classifier tests source oracle text verbatim from Scryfall via
  `tests/fixtures/real_oracles.py`.

### Prior 2026-05-13/14 chrome-audit session (preserved for context)

Full per-commit detail now in [CHANGELOG.md](CHANGELOG.md). Headline:
chrome-audit closed the 2026-05-13 ranked bug list (1.1/1.2/1.3/1.4,
2.1, 3.1) and caught 9 production-only bugs that synthetic-text tests
were hiding — established the verbatim-Scryfall-text discipline
documented at `tests/fixtures/real_oracles.py`.

- **Modules:** ~30 production, plus the `web/` subpackage now split
  into 6 modules: `app.py` (302-line orchestrator), `_helpers.py`,
  and 5 blueprint factories (`routes_audit`, `routes_sim`,
  `routes_decks`, `routes_dashboard`, `routes_meta`). The advisor is
  similarly split: orchestrator + 7 `_advisor_*.py` sub-modules.
- **CLI entry points:** 14. `commander-advise` retains
  `--source`, `--claude-model`, `--budget`.
- **Knowledge log:** few rows (mix of integration tests + real saves).
  Phase 3 ML still gated on volume.

### How to resume from cold

1. `cd C:\dev\commander-builder && python -m pytest tests/ -q` — confirm
   green.
2. `git log --oneline master..HEAD` — see what's on the feature branch.
3. Skim *Open backlog* below, pick an item, or jump into the web app
   (`python -m commander_builder.web`) and run a propose-swap.

---

## Open backlog (ranked)

> Pruned 2026-07-30 — every previously listed item had shipped (their
> entries live in [CHANGELOG.md](CHANGELOG.md) and the FP sections of
> [future-plans.md](future-plans.md)). Current queue:

1. **FP-015 — CLOSED (2026-08-05).** The per-swap pooled gate FAILED
   (rho = −0.090, p = 0.70; box1 arm, 36 measured swaps); together
   with the two whole-ordering gate fails the flag stays default-off
   with nothing in flight. Only a replication of box2b's arm or a new
   pre-registered design reopens it. (This entry said "PENDING" until
   2026-09-09 — future-plans.md's FP-015 FINAL section is the record.)
2. **FP-012 — shakedown COMPLETE (2026-08-02/03)**: the screen engaged
   live, Forge judged the survivors, and the verdict machinery reverted
   a losing swap. Still open are the three tuning questions in
   future-plans.md (per-swap probing vs one large verdict sim, probe
   size, screening thresholds / pruned-arm regret) — measurement
   items, not blockers.
3. **Corpus-norms A/B.** `COMMANDER_BUILDER_CORPUS_NORMS=1` steering
   (PR #49) has never been validated empirically — A/B sim
   norm-steered vs plain `commander-build` output before any thought
   of a default flip.
4. **EDHREC salt backfill — BLOCKED.** Backfilling `Salt=` metadata
   for premade decks is blocked on EDHREC's bot-challenge pages; needs
   a workaround or an alternative source.

Long-tail watch item: **FP-004 (Forge sim seed)** — no `--seed` in
Forge 2.0.12; folded into the FP-001 Path-B fork as a free rider (see
Parked plans).

---

## Parked plans (big bets, blocked, or strategic forks)

> Items here are **deliberately out of the active queue**. Each is too
> big to start without a clear go-decision, blocked on data we don't
> have, or a strategic fork we want to keep visible. Move into the
> backlog above when its unblock condition fires.

### FP-001 — Replace Forge with a Python-native engine

Full rules-engine port: 6–12+ months of focused engineering. Rules-lite
"goldfish" sim: 1–2 weeks but useful only as consistency-metrics
supplement. **Forge AI replacement** (Claude/Ollama at decision points,
keep Forge's rule engine): 2–4 weeks; this is Phase 4 in the original
spec. Token cost: ~$0.10–$1.00 per game.

**Status: PARKED.** The wrapper we've built IS the streamlined Python
interface. Highest-leverage move toward "fewer draws / better signal" is
Claude/Ollama-piloted Forge AI, not a new engine. The **bounded go/no-go
spike ran 2026-05-22** ([docs/fp001-llm-pilot-spike.md](archive/fp001-llm-pilot-spike.md)):
**verdict NO-GO as scoped** — Forge 2.0.12 is an unpilotable compiled-JAR
black box (no decision-injection seam; no source), so the LLM-pilot idea
can't host on Forge at all. It's **redirected to `forge_py`** (Python
decision points an LLM can stand in for) and **gated** on a precise
unblock condition: promote only when `forge_py` is present in the
workspace AND plays a full turn-by-turn + combat game that already
correlates with Forge (its own P3+P5 milestone). At that point the spike
is ~1–2 days (add an `LLMAgent` over `analyst.py` + a Pearson-r helper;
run ≥30 paired games for r ≥ 0.90). Experiment design + reusable
scaffolding are documented in the memo.

**UPDATE 2026-05-27 — promoted to an ACTIVE experiment via Path B (fork
Forge), not Path A (forge_py).** Scoping confirmed Forge's decision seam
exists in source (`PlayerController` is abstract; subclass it), so a
*frozen* fork of Forge 2.0.12 with an LLM-piloted seat answers the
"does piloting help?" question in ~1–1.5 weeks with zero correlation
risk — vs weeks-to-months + unproven correlation for forge_py. A-vs-B
analysis + scoping result in [fp001-path-comparison.md](archive/fp001-path-comparison.md);
step-by-step build guide in [fp001-pathb-handoff.md](archive/fp001-pathb-handoff.md).
Path A (native engine) stays parked, funded only if the measured delta
proves worth having natively.

### FP-002 — Phase 3 ML predictor

**Status: CLOSED — REFUTED (2026-07-30).** The premade pair program
(PRs #46–#48) cleared the 80-pair gate (PR #55, n=66); the n=93
re-check (PR #57) then collapsed the last surviving feature
(`wincon_protection` → t=−0.53) with nothing at |t|≥2, and the
substrate probe (PR #58: corpus-theme clusters + CardScore components
as regressors, run at n=102) found no new signal either. No pre-sim
deck-health feature predicts curation margin at practical n; no
advisor prior ships. Reopening requires a genuinely new feature
substrate, not more games on the same features. Full result blocks in
[docs/future-plans.md](future-plans.md). The history below is kept
for the record.

The original *kept-vs-reverted classifier* was concluded NOT VIABLE on
2026-05-22 because, after the A/B win-attribution fix (`e8777b6`), the
curator's swaps almost never made a deck *worse* (detune depths 0–10 →
11 kept / 3 neutral / **0 reverted**) — no negative class. STATUS.md
proposed the unblock: *"regress on improvement margin."*

The accumulated **40-game** soak rows deliver exactly that. Both the
blocker and the framing are now resolved, and the result is
**cross-validated across two experimental designs**:
- **Negative class exists** at high confidence (A/B design): of 29 decks
  (≥40 games, 11,960 games), **kept=6 / reverted=4 / neutral=19**.
  Curation *can* hurt; it just usually doesn't.
- `scripts/margin_analysis.py` (pure stdlib — sklearn/numpy/scipy NOT
  installed) regresses win-rate margin on pre-sim deck-health features in
  two modes: `--mode ab` (v1-vs-v2 in-pod) and `--mode gauntlet` (each
  deck vs a fixed 3-deck gauntlet — *unconfounded*).
- **Finding (robust across both designs): curation is empirically
  ~neutral** — mean margin +0.0009 (A/B) and −0.0108 (gauntlet, 26 decks
  / 5,760 games), both ≈ 0; most decks land in the neutral band.
- **No feature survives cross-validation.** The A/B "significant"
  `wincon_protection` (r=+0.45, t=2.6) did **not** replicate in the
  cleaner gauntlet design (r=+0.22, t=1.1) → confound artifact, don't
  build on it. The only directionally-consistent (weak) signal is
  `deficit_total` / `under_built_roles` (negative in both): curation adds
  the **least** to structurally-deficient decks.

**Not yet a shippable predictor:** n≈26–29 decks is too thin and no
feature clears significance under cross-validation. Graduation needs
**more unique decks (~80+), not more games per deck**, and trusting only
features that agree across both designs. Actionable today (no model):
curation's expected gain is ~0; fix structure (F2 `under_built`) before
curating. Covered by `tests/test_margin_analysis.py` (22 tests).

**UPDATE 2026-07-23 — the ≥+10-deck unblock fired at gauntlet n=45**
(10,360 games). Re-analysis: mean margin −0.0133 (7 kept / 12 reverted /
26 neutral), **no feature at |t|≥2**, and the n=26-era candidate signals
— including the "directionally-consistent" `deficit_total` /
`under_built_roles` lever — **collapsed toward zero as n grew** (noise
signature, not an effect gaining power). Full table + honest reading in
[docs/future-plans.md](future-plans.md) "Result 2026-07-23".

**FINAL (2026-07-29/30):** the 80-pair gate cleared at n=66 (PR #55,
`wincon_protection` briefly the sole survivor), and the n=93 re-check
(PR #57) refuted it — see the CLOSED status at the top of this
section. Separately, the low-N noise problem this analysis exposed
was **fixed at the source**: A/B verdicts below 20 decisive games
record as `inconclusive`, not a confident kept/reverted
(`_proposer_sim.MIN_DECISIVE_GAMES_FOR_VERDICT`).

### FP-003 — Concurrent Forge sims

✅ **SHIPPED (2026-05-22, `0f8f945`).** `forge_runner.run_ab_batch(jobs,
runners)` runs A/B sims across cwd-isolated Forge profiles in parallel
(≈2× throughput). Second profile at `vendor/forge2`, recreatable via
`scripts/setup_forge_profile.py`. The feasibility spike confirmed
separate `cwd`-isolated profiles avoid file-locking races.

### FP-004 — Forge sim seed

Forge 2.0.12 has no `--seed`. JVM bytecode-instrumentation would be
brittle. **Status: PARKED standalone, but UNBLOCKED by the FP-001 fork
(2026-05-27)** — once we own a Forge source fork, seeding the engine RNG is
a small source patch, not brittle bytecode. Folded in as a free rider on the
FP-001 Path-B handoff (section 11); also lowers LLM-vs-stock sim variance.
Don't pursue standalone.

### FP-006 — Web GUI

✅ Shipped. All four suggestion-quality gates closed in 2026-04-27:
universal-staples exclusion, frequency labels, role categorization,
diagnosis-driven re-ranking. Backend + minimal UI live; ongoing polish
in the active backlog.

### FP-007 — Unified MTG application

Single web/desktop program consolidating deck testing + card reference
+ rules + library + replays. ~6–10 weeks. **Status: STARTED 2026-05-26
(incremental).** The FP-006 gate ("web app works for a full cycle via
browser") is met — verified end-to-end in Chrome this session. Plan +
slice breakdown in [docs/future-plans.md](future-plans.md); the
substrate is ~80% built (web shell, `oracle_store`, `mtg_cards/`,
combo/rules), so this is navigation + a shared card-reference surface,
not a rewrite. **Slices 1–4 SHIPPED** (card-reference panel, nav
shell, rules/combo lookup, library view — confirmed 2026-07-04).
**Update 2026-07-30:** FP-016 replay-lite (PR #59) covers the
practical 80% of slice 5 with log-based turn-by-turn replays; slice 5
stays parked (with FP-001) for STATE-level replay only.

### FP-008 / FP-009 — Card images + oracle-text store

Already-built substrate (`oracle_snapshots/`, `forge_py.cards`,
`scryfall_client.refresh_card`). Promoted to active backlog (Tier 2).
**Oracle text is authoritative; images are decorative** — a system
that *interprets* cards uses oracle, not OCR'd images.

### FP-010 — Package web app as desktop EXE

PyInstaller + pywebview, ~16 h. **Status: STARTED 2026-05-26 — launcher
+ freeze pipeline working, EXE builds** (`dist/CommanderBuilder/
CommanderBuilder.exe`, Flask assets bundled). `commander_builder/desktop.py`
+ `packaging/commander-builder.spec` + `scripts/build_desktop.py`;
`[desktop]` extra + `commander-builder-desktop` entry; 6 tests. Forge/JRE/
`mtg_cards/` external (too big) — first-run downloader is the next slice.
See [docs/future-plans.md](future-plans.md).

**All five remaining slices SHIPPED** (downloader + JRE extraction,
deck-dir picker, window chrome, Inno Setup installer, Windows CI build
job — confirmed 2026-07-04). **EXE refreshed 2026-07-29 (PR #53)**
against everything since the first freeze: the spec now bundles the
whole package `data/` dir and collects all of `commander_builder` as
hidden imports; live-launch verified. See FP-010 in
[docs/future-plans.md](future-plans.md).

### FP-011 — BYO LLM token

Per-user config file with redacted GET / permissions-restricted PUT.
Pre-commit hook scans staged diffs for `sk-ant-`, `Bearer `, JWT
prefixes. ✅ **SHIPPED (2026-05-22).** Secret-scan hook (`803debe`)
plus the web config GET/PUT surface + Settings panel (`config_store.py`
/ `web/routes_config.py`; config.json is the single BYO-key store).
See CHANGELOG 2026-05-22.

### FP-012 — Autonomous deck improvement agent

The everything-bagel: takes a Moxfield URL, learns the deck's intent,
converges on a better version unattended. Multi-arm bandit / Bayesian
opt for swap selection. ~120 h total across 8 components. **Status:
PARKED (full agent); slices 1+2 SHIPPED 2026-05-22.** All three gate
conditions are met — knowledge_log ≥150 rows, the proposer is
programmatic (`commander-auto-curate`), and `forge_runner` supports
concurrent JVMs (`run_ab_batch`, FP-003).
- **Slice 1 (A2):** `commander-improve` fixed-N greedy keep-if-better loop.
- **Slice 2:** `commander-improve --strategy bandit` — treats candidate
  swaps as arms and learns which move the win rate via an epsilon-greedy
  / UCB1 policy (`bandit.py`; per-arm reward = seat-attributed A/B sim
  margin; advances the base deck on improvement).
Still parked for the full agent: intent-learning, Bayesian opt, and the
unattended multi-deck orchestration. North star, not done.
- ~~**UNPARKED 2026-05-27** for two tractable next slices~~ ✅ **Both
  SHIPPED** (confirmed 2026-07-04; entry was stale): **Slice A —
  intent-learning** (`9968c4d` + `e5a9372`: `learn_intent`, auto-protect
  wincons, themes threaded into the advisor tag_pages soft-bias) and
  **Slice B1 — Thompson-sampling policy** (`c336822`,
  `--bandit-policy thompson`), merged via PRs #6/#8. **Slice B2 (full GP
  Bayesian-opt over swap combinations)** stays parked behind a
  numpy-dependency + sim-cost decision. Designs in
  [fp012-next-slices.md](archive/fp012-next-slices.md).
- **UPDATE 2026-07 — code complete; shakedown pending.** The full
  budget-bounded UCB1 swap search shipped 2026-07-24
  (`commander-improve --search-budget N`; `--search-budget 0` is
  byte-identical greedy, pinned by test) and the **forge_py screening
  gate** shipped via PR #50 (`--screen` /
  `COMMANDER_BUILDER_FORGEPY_SCREEN=1` — prunes the arm pool before
  any Forge games; SCREEN, NOT JUDGE: Forge remains the only verdict
  engine). Both are unit-verified against injected sims only — the
  **live Forge shakedown is still pending** (see Open backlog).
  Details in [docs/future-plans.md](future-plans.md).

### FP-013 — Project-tuned LLM (moonshot)

LoRA fine-tune Llama 3.1 8B / Qwen 2.5 7B on accumulated audit
manifests + sim outcomes + Magic rules + oracle snapshots. ~$80–$200
LoRA cost on A100. **Status: PARKED, do not promote.** Needs 2000+
iteration rows; realistic timeline 18–30 months out.

### FP-015 — Unified per-card scoring formula (`CardScore`)

Original gap analysis (pre-implementation; kept for rationale) —
there was **no per-card score anywhere in the codebase**: the advisor
ordered adds by bucket insertion order then `(role_rank, trending_rank)`,
and orders **cuts alphabetically** (`_advisor_heuristic.py:490` concedes
it). `inclusion_pct` / `synergy_pct` are boolean gates and rationale text
only — they never enter a sort key. Combo membership, mana value, role
deficit *magnitude*, salt, price, ownership, and Scryfall's cached
`edhrec_rank` + `produced_mana` are all discarded at ranking time.

The plan: gates × five weighted components (consensus, synergy, role fit,
curve fit, mana fit) × bounded modifiers, mirroring
`bracket_estimator.DEFAULT_WEIGHTS` as a single documented tuning surface.
Plugs into `_advisor_heuristic._rank`, the cut loop,
`deck_builder_personalize.synergy_scorer` (already a
`Callable[[str], float]` slot — zero signature churn), and
`deck_builder._fallback_candidates` (which decides the 99 on FP-014's
weak no-average-deck path).

**Status: SHIPPED behind the flag; flag default-OFF pending
validation (2026-07-30).** The implementation merged via PR #28
(`card_score.py`, `bubble_analysis.py`, every advise surface
budget-aware) and is flag-gated behind `COMMANDER_BUILDER_CARD_SCORE`.
Validation is by *ranking*, not face plausibility: arms A/B simmed
through the tier-3 harness (`scripts/validate_card_score.py`) under
the gate policy of PR #35 (paired 95% t-interval + noise reference).
The 3-deck pilot (2026-07-26) was inconclusive; the **2026-07-28 gated
run FAILED the gate** (6 paired decks, mean bubble advantage +0.075,
95% CI [−0.159, +0.310]); the follow-up **9-paired-deck run also
failed (PR #61) — tier-3 whole-ordering validation is CONCLUDED**.
The only reopening path is per-swap measurement; that harness shipped
via PR #63 (`scripts/validate_card_score_perswap.py`, pre-registered
gate, run pending). Framed throughout as a **ranking prior that shrinks the
space Forge validates**, not a power rating (FP-014's
"Forge-VALIDATED, not just heuristically scored" stance is preserved);
it also gives FP-012's bandit a warm prior instead of a uniform one.
Full result blocks in [docs/future-plans.md](future-plans.md).

**Small independently-shippable prerequisites** (ALL FIVE SHIPPED —
verified 2026-07-25; kept for the rationale), each worth doing alone:
Scryfall-backed legality (`_CORE_BANS` at `web/routes_decks.py:885` is
wrong in **both** directions post-2026-02-09 — it flags Coalition Victory
and Panoptic Mirror as banned when both are on the *Game Changers* list,
and misses 10 actually-banned cards incl. Fastbond, Flash, Griselbrand,
Karakas, Tolarian Academy, with no handling for Lutri's new "banned as a
companion" status); passing `avg_cmc` + `archetype` to **all three**
`estimate_bracket` callers (only the dashboard does today, so 1.5 points
of weight can never fire during `commander-build` bracket steering);
`manabase_report()` to run the existing Karsten math on existing decks;
an MV histogram; `finisher` in `ROLE_TARGETS`; and
`combo_detection.one_piece_away()`. Full spec in
[docs/future-plans.md](future-plans.md).

### FP-016 — Replay-lite (turn-by-turn game replays)

✅ **SHIPPED (2026-07-30, PR #59).** Opt-in per-game log persistence
(`COMMANDER_BUILDER_KEEP_GAME_LOGS=1` / `--keep-logs`; capped store
with oldest-run eviction), a pure log→timeline parser
(`replay_timeline.py`, reusing the log_parser/game_analyzer regex
vocabulary), and a "Replays" web viewer — all from the sim stdout
Forge already emits. Deliberately COARSER than state-level replay;
FP-007 slice 5 stays parked (with FP-001) for that. See FP-016 in
[docs/future-plans.md](future-plans.md).

### Sister projects

- **`forge_py`** at `C:\dev\forge_py\` — Python-native goldfish + combat
  simulator. Stays independent until its turn-by-turn (P3) and combat
  (P5) produce signal that correlates with Forge. Then fold the engine
  in as a fast pre-filter. User stated intent (2026-04-27): *"when
  forge_py works well I do want it in commander_builder."*
- **`mtga_draft_helper`** — separate project family; shares
  `mtg_cards/` but no code-level dependency. No merge planned.

---

## Decisions recently made (recent context)

For older decisions see [docs/architecture.md](architecture.md#key-decisions).

- **2026-08-03 — Hung-loop rate investigation CLOSED: cross-box
  contention NOT DETECTED** (deliberately not "refuted"). Loop rows
  carry two writer-vintage markers that must both be folded; the
  post-07-24 rate jump is measurement honesty from `d07409e`, and
  censoring is benign. Full record:
  [docs/loop-rate-investigation-2026-08.md](loop-rate-investigation-2026-08.md).

- **2026-05-14 — Synthetic test text is insufficient.** The chrome-
  audit follow-up caught 9 classifier bugs that all passed
  hand-written unit tests because the synthetic oracle text happened
  to match overly-permissive regexes. Real Scryfall data (with
  `\n` paragraph breaks, basic-land-type substitutions like "Forest
  card", typed alternation, etc.) exposed them. New tests pin
  byte-exact real card text; a shared real-oracle fixture is in the
  Tier 1 queue.
- **2026-05-14 — Manabase × bracket_peers dedup.** The two sources
  legitimately overlap on shock lands for 5-color decks. Without
  explicit dedup the proposed `.dck` had duplicate card lines
  (illegal in singleton Commander; Forge silently rejected).
  Dedup-by-card-name lives in `_advise_steps`, manabase wins on
  collision (prepended first + more-specific source tag).
- **2026-05-13 — Web blueprint split.** `web/app.py` 2,368 → 302
  lines via 5 Flask Blueprint factories
  (`routes_audit`/`_sim`/`_decks`/`_dashboard`/`_meta`) plus
  `_helpers.py` for Flask-independent utilities. Each blueprint is
  built by `make_<group>_blueprint(...)` closing over the deck dir +
  shared helpers; the orchestrator just creates the Flask app and
  registers the 5 factories.
- **2026-05-13 — Streaming audit pipeline.** `advise()` now wraps an
  `_advise_steps()` generator that yields `AdvicePhase` events
  (diagnosis → manabase → primary → complete). The new
  `/api/audit/stream` SSE endpoint drives the generator; the client
  renders manabase recs ~50ms in while Claude is still working.
- **2026-05-13 — Doc consolidation.** Reduced 15 markdown files to 4
  (README, STATUS, CHANGELOG, docs/architecture). Audit retrospectives,
  session-state snapshots, individual handoffs deleted as superseded.
  This file is now the single source for *operational state*.
- **2026-05-13 — Card-name validator scope.** Validate every card in
  `report.recommendations`, not just Claude-sourced ones. Heuristic
  EDHREC recs validate via cache (near-free); uniform pass means
  callers don't have to special-case.
- **2026-05-13 — `Retry-After` cap at 30s.** EDHREC's CDN occasionally
  sends `Retry-After: 300+` during incidents. Cap prevents a
  misbehaving server from pinning the audit; user prefers degraded
  result over indefinite block.
- **2026-04-29 — Sprint 1C reframed.** "JVM persistence" → "per-pod
  intra-pod abort." Original required Forge source mods and only saved
  ~10s/pod; reframed needs zero Forge changes and saves 20-50% on
  lopsided matches. See CHANGELOG.
- **2026-04-28 — Track 2 (forge_py multi-deck sim) runs
  opportunistically, not as a fast path.** forge_py's combat is shallow
  (single-attacker, no flying/reach/first-strike); systematic misjudge
  of control vs aggro is worse than waiting 3 min for Forge truth.
  Flip default only when r ≥ 0.90 per archetype across ≥30 paired rows.

---

## Stats

- **Modules**: ~30 production (advisor split into orchestrator + 7
  sub-modules; web split into orchestrator + 5 blueprints + helpers)
- **Tests**: 3200+ passed (see `pytest -q` for the live count) (full offline suite,
  2026-08-03)
- **CLI entry points**: 14
- **Shared with `forge_py`**: `C:\dev\mtg_cards\` cache
  (`MTG_CARDS_DIR` env var override available); ~32k per-card snapshots
  + 180 MB bulk dump.
- **Imported decks on disk**: B3=99, B4=115, B5=56 (approx, includes
  [USER]-tagged decks).
- **Knowledge log iterations**: 300+ rows. IDs < 314 are pre-fix
  measurement artifacts of the A/B name-attribution bug (`e8777b6`),
  kept as archive; train/analyze post-fix rows only via `--min-id 314`.

---

## How to update this file

- Tree state at the top stays current — bump the test count and the
  commit list whenever new work lands.
- Open backlog is the queue. Items move out when shipped (entry added
  to CHANGELOG) or when reclassified as parked.
- Parked plans are the long-tail. Items move out only when an unblock
  condition fires.
- Don't duplicate CHANGELOG content here — link out, don't restate.
