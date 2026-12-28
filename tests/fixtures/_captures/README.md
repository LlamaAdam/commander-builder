Scratch landing zone for raw API responses fetched by `.github/workflows/fetch-archidekt-capture.yml` (commit a deck id to `request.txt` to trigger a capture; the sandbox has no egress) — captures are raw material only: hand-trim one into a checked-in fixture with provenance, then delete it — along with `request.txt`, which is how the workflow knows the request was consumed. Done twice so far: 2026-08-20 → `tests/fixtures/archidekt_deck_shape.json` (deck 24864897), and 2026-08-27 → `tests/fixtures/archidekt_deck_mdfc_shape.json` (deck 5273595, the MDFC deck that closed the double-faced gap and caught a real front-face bug in the adapter). This directory holding only this README is the resting state.

Since 2026-12-19 the workflow pushes captures to the `capture-out` branch (force-overwritten each run) instead of committing them here, so an open PR is not emailed per capture; fetch that branch to read them, and delete `request.txt` here once consumed.

Request forms are documented in the workflow file. The newest (2026-12-26) is `estimate-bracket: <deck.dck>` or `estimate-bracket: <corpus.json>#<deck name substring>`: it POSTs that deck to Commander Spellbook's `/estimate-bracket` through `commander_builder.spellbook_bracket` and saves `spellbook_bracket_<key>.body` (reply bytes) and `.json` (request, status, headers). Consumed 2026-12-26 into `tests/fixtures/spellbook_bracket_2026-12-26.json`.

Consumed 2026-12-26 (bracket check gaps): one request of Scryfall searches, two WotC pages and an `oracle-names:` list, hand-trimmed into `tests/fixtures/scryfall_bracket_card_pools_2026-12-26.json.gz`, `wotc_mass_land_denial_definition_2026-12-26.txt`, `wotc_banned_restricted_commander_2026-12-26.txt` and `src/commander_builder/data/commander_banned.json`; and `combos: 5000`, filtered into `data/combos_two_card_supplement.json`.

Consumed 2026-12-26 (fixes from the owner's first audit run): an `oracle-names:` list of 82 cards, kept whole as `tests/fixtures/oracle_audit_run_2026-12-26.json`, and two Scryfall searches (every card that removes "all ... permanents", every "chooses ... sacrifices the rest" card), trimmed into `tests/fixtures/scryfall_all_permanents_pool_2026-12-26.json.gz`.

Consumed 2026-12-26 (build shape lines): an `oracle-names:` list of 30 looting, rummaging and plain-draw cards, kept whole as `tests/fixtures/oracle_looting_2026-12-26.json`.

Consumed 2026-12-26 (draw tag): one request of 30 Scryfall searches (`f:commander otag:<tag>` ordered by EDHREC rank, first pages, and `f:commander o:draw -otag:draw -otag:card-advantage` whole), capture-out commit f814c8c, trimmed into `tests/fixtures/scryfall_role_tag_pools_2026-12-26.json.gz`.

Consumed 2026-12-26 (owner decisions: looting, ramp, removal, wipes): one request of 23 Scryfall oracle-text searches (20 came back, 21 pages; for three no page came back) and an `oracle-names:` list of 233 cards (231 found), request commit f17b00c, capture-out commit ed9f501, trimmed into `tests/fixtures/scryfall_owner_decision_pools_2026-12-26.json.gz`.

Consumed 2026-12-27 (three-card loops, second swap list): an `oracle-names:` list of 32 cards (32 found), request commit 2b6c851, capture-out commit c5b4824, kept whole as `tests/fixtures/oracle_three_card_2026-12-27.json`.

Consumed 2026-12-27 (possible basic padding): an `oracle-names:` list of 96 cards (96 found), the two copies of one Hakbal of the Surging Soul list, request commit ca97c22, capture-out commit a452569, kept whole as `tests/fixtures/oracle_hakbal_pair_2026-12-27.json`.

Consumed 2026-12-27 (second swap list, two replacements changed after the owner's dry run): an `oracle-names:` list of 2 cards (2 found), capture-out commit 13b9eec, kept whole as `tests/fixtures/oracle_swap_fix_2026-12-27.json`.

Consumed 2026-12-28 (third swap list): an `oracle-names:` list of 55 cards (55 found), the replacement cards and the five decks' commanders, capture-out commit e7b41b5, kept whole as `tests/fixtures/oracle_third_list_2026-12-28.json`.
