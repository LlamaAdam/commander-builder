# sims/ — deck pairs simulated in CI

`.github/workflows/sim-compare.yml` runs `commander-compare` for every entry
in `requests.json` on a GitHub runner (real Forge, latest release) whenever a
file under `sims/` changes on the working branch. It exists because the
development sandbox has no Forge; the owner's PC remains the place where
results land in the real knowledge log.

Honest limits, stated once: filler seats are two real fixture lists
(`tests/fixtures/e2e_walkthrough_muxus.dck`, `e2e_walkthrough_green.dck`),
each seeded twice, not a curated bracket pool; the CI knowledge log is
thrown away; and a Forge margin is evidence about a swap, never a verdict
about the table (README, "what the sim cannot see").

## miku/ (handoff of 2026-12-19)

The owner's Trostani deck (Secret Lair "Miku" printing), its batch-1 rework
and a Moxfield target list. Three Secret Lair flavor names were resolved to
Oracle names through Scryfall (capture lane, 2026-12-19) and replace the
three placeholder Plains the handoff shipped: Cascade of Song = Halo
Fountain, Miku, Voice Over All = Shalai, Voice of Plenty, Miku, the Complete
Performer = Vorinclex, Voice of Hunger.
