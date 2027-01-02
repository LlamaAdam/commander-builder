"""Never-cast added cards: the "not tested" marking (2026-12-26).

WHY these tests read only real data. Every game log here is one of the
real Forge logs under ``tests/fixtures`` (provenance header in each file):

* ``forge_flow_game_2026-12-19.txt``          patched build, Flow lines
* ``forge_ai_decisions_game_2026-12-20.txt``  patched build, Flow lines
* ``forge_stock_game_2026-12-19.txt``         stock build, no Flow lines
* ``forge_cut_off_game_2026-12-20.txt``       trimmed (Turn lines only)

In the first three, seat 1 is the owner's "Miku Current" list. The deck
lists are the real ``miku_sim_*_2026-12-20.dck`` copies and the card types
come from ``oracle_miku_lists_2026-12-20.json`` (Scryfall, via the capture
lane). No Forge log line is written by hand.

LIMIT OF THE FIXTURES, stated rather than papered over: the repo holds no
real log of a NEW list drawing its added card. So the "swap" used with the
real logs is the REVERSE of the owner's batch 1 (old = Batch1, new =
Current), which makes the logged deck the new list; and the per-state
tests pass card names from that real deck straight to ``added_card_use``.
The one real "activated, never cast" row in the logs is a token (Junk
Token); no real log shows a card cycled or channelled from hand.

Cards put into play without being cast DO occur in the real logs, on the
filler seats only: Regal Force (fetched by Natural Order; stock log, seat
3) and Goblin Chainwhirler / Pashalik Mons / Goblin Dark-Dwellers /
Goblin Cratermaker (put in by Warren Instigator; patched log, seat 2). The
in-play tests read those seats. No real log here shows the owner's own
seat doing it, and none shows a card put into play that then did nothing.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from commander_builder import _swap_ledger_fill as fill
from commander_builder import compare_versions, sim_card_use as use
from commander_builder import swap_ledger as L
from commander_builder._proposer_sim import _ab_to_iteration_fields, _verdict_from_ab
from commander_builder.forge_batch import ABResult, run_ab_parallel, run_ab_simulation
from commander_builder.forge_runner import SimResult
from commander_builder.web._helpers import suggested_verdict

FIXTURES = Path(__file__).parent / "fixtures"
FLOW = (FIXTURES / "forge_flow_game_2026-12-19.txt").read_text(encoding="utf-8")
AI = (FIXTURES / "forge_ai_decisions_game_2026-12-20.txt").read_text(encoding="utf-8")
STOCK = (FIXTURES / "forge_stock_game_2026-12-19.txt").read_text(encoding="utf-8")
CUT_OFF = (FIXTURES / "forge_cut_off_game_2026-12-20.txt").read_text(encoding="utf-8")
CURRENT_DCK = FIXTURES / "miku_sim_current_2026-12-20.dck"
BATCH1_DCK = FIXTURES / "miku_sim_batch1_2026-12-20.dck"
REAL_REPORT = json.loads(
    (FIXTURES / "miku_batch1_compare_report_2026-12-19.json").read_text(encoding="utf-8"))
_MIKU = {k.lower(): v for k, v in json.loads(
    (FIXTURES / "oracle_miku_lists_2026-12-20.json").read_text(encoding="utf-8"))["cards"].items()}

# The four non-land cards the Current list has that Batch1 does not, and
# the one land (the reverse of the owner's batch 1).
REVERSE_SPELLS = ["Black Panther, Wakandan King", "Boon Reflection",
                  "Lathiel, the Bounteous Dawn", "Omnipresence"]


def lookup(name):
    return _MIKU.get(name.lower()) or _MIKU.get(name.split(" // ")[0].lower())


def no_card_data(name):
    return None


@pytest.fixture()
def flow_tally():
    return use.tally_log(FLOW, 1)


def _state(block, card):
    return use.card_state(block, card)["state"]


# -- the tally comes from flow_report, by seat ------------------------------

def test_tally_reads_the_seat_it_is_asked_for(flow_tally):
    assert flow_tally["games_logged"] == 1 and flow_tally["games_with_draws"] == 1
    # Seat 1 (Miku Current): Cultivate reached the hand and was never cast,
    # Farseek was cast, Sungrass Prairie was played as a land.
    assert flow_tally["cards"]["cultivate"] == {
        "name": "Cultivate", "seen": 1, "cast": 0, "drawn": 1,
        "activations": 0, "land": False, "triggers": 0, "combat": 0}
    assert flow_tally["cards"]["farseek"]["cast"] == 1
    assert flow_tally["cards"]["sungrass prairie"]["land"] is True
    # Seat 2 is a different deck: none of seat 1's cards.
    seat2 = use.tally_log(FLOW, 2)
    assert "cultivate" not in seat2["cards"] and "caged sun" in seat2["cards"]


def test_stock_log_has_no_draw_information():
    tally = use.tally_log(STOCK, 1)
    assert tally["games_logged"] == 1 and tally["games_with_draws"] == 0
    assert all(row["drawn"] == 0 for row in tally["cards"].values())


def test_no_game_log_gives_no_tally():
    assert use.tally_log("", 1) is None
    assert use.tally_log("Forge started\nsome banner\n", 1) is None
    assert use.tally_log(FLOW, 9) is None            # no such seat


def test_merge_sums_games_and_cards():
    both = use.merge_tallies(use.tally_log(FLOW, 1), use.tally_log(AI, 1))
    assert both["games_logged"] == 2 and both["games_with_draws"] == 2
    # Aura Shards: held and not cast in one game, cast in the other.
    assert (both["cards"]["aura shards"]["drawn"], both["cards"]["aura shards"]["cast"]) == (2, 1)
    assert use.merge_tallies(None, None) is None
    assert use.merge_tallies(None, use.tally_log(FLOW, 1))["games_logged"] == 1


# -- the six states, on cards of the real deck ------------------------------

def test_states_with_draws_logged(flow_tally):
    block = use.added_card_use(
        flow_tally,
        ["Cultivate", "Farseek", "Sungrass Prairie", "Halo Fountain", "Temple Garden"],
        lookup=lookup)
    assert block["tracked"] is True and block["games_logged"] == 1
    assert block["draws_tracked"] is True
    assert _state(block, "Cultivate") == use.STATE_DRAWN_NEVER_CAST
    assert _state(block, "Farseek") == use.STATE_CAST
    assert _state(block, "Sungrass Prairie") == use.STATE_CAST       # a land drop
    assert _state(block, "Halo Fountain") == use.STATE_NOT_DRAWN
    # A land that was never played is exempt (type from the oracle fixture).
    assert _state(block, "Temple Garden") == use.STATE_LAND
    cultivate = use.card_state(block, "cultivate")
    assert (cultivate["games_drawn"], cultivate["games_cast"]) == (1, 0)
    assert cultivate["tested"] is False
    assert block["not_tested"] is True
    assert block["not_tested_cards"] == ["Cultivate", "Halo Fountain"]
    text = block["text"]
    assert text.startswith("NOT TESTED: the sims never played Cultivate, Halo Fountain.")
    assert "Cultivate: drawn in 1 of 1 logged game and never cast" in text
    assert "Halo Fountain: not drawn in 1 logged game" in text
    # The stated limit.
    assert "a card put into play by another card that then did none of those" in text
    json.dumps(block)                                     # JSON-ready


def test_all_added_cards_cast_is_a_real_test(flow_tally):
    block = use.added_card_use(flow_tally, ["Farseek", "Rhys the Redeemed"], lookup=lookup)
    assert block["not_tested"] is False and block["text"] is None
    assert block["not_tested_cards"] == []
    assert use.card_use_lines(block) == [
        "Added cards in the sims: Farseek: cast in 1 of 1 logged game, drawn in 1. "
        "Rhys the Redeemed: cast in 1 of 1 logged game, drawn in 1."]


def test_stock_log_says_never_cast_and_that_draws_are_unknown():
    block = use.added_card_use(use.tally_log(STOCK, 1),
                               ["Cultivate", "Sakura-Tribe Elder"], lookup=lookup)
    assert block["draws_tracked"] is False
    assert _state(block, "Cultivate") == use.STATE_NEVER_CAST
    assert use.card_state(block, "Cultivate")["games_drawn"] is None
    assert _state(block, "Sakura-Tribe Elder") == use.STATE_CAST
    assert block["not_tested_cards"] == ["Cultivate"]
    assert "does not log draws" in block["text"]


def test_mixed_stock_and_flow_logs_do_not_claim_draw_counts():
    tally = use.merge_tallies(use.tally_log(FLOW, 1), use.tally_log(STOCK, 1))
    block = use.added_card_use(tally, ["Cultivate"], lookup=lookup)
    assert block["games_logged"] == 2 and block["draws_tracked"] is False
    assert _state(block, "Cultivate") == use.STATE_NEVER_CAST


def test_an_activation_without_a_cast_counts_as_use():
    # The only real "activated, never cast" row in the fixture logs is a
    # token. It pins the rule that an ability on the stack is use; no real
    # log here shows a card cycled or channelled from hand.
    tally = use.tally_log(AI, 1)
    assert tally["cards"]["junk token"]["cast"] == 0
    assert tally["cards"]["junk token"]["activations"] == 1
    block = use.added_card_use(tally, ["Junk Token"], lookup=no_card_data)
    assert _state(block, "Junk Token") == use.STATE_USED_NOT_CAST
    assert block["not_tested"] is False


# -- put into play without being cast (reanimated, cheated in) --------------

def test_a_card_put_into_play_by_another_card_counts_as_use_stock_log():
    # Real stock log, seat 3: "cast Natural Order" then "triggered Regal
    # Force"; Regal Force is later assigned to block. It was never cast.
    tally = use.tally_log(STOCK, 3)
    assert tally["cards"]["regal force"] == {
        "name": "Regal Force", "seen": 0, "cast": 0, "drawn": 0,
        "activations": 0, "land": False, "triggers": 1, "combat": 1}
    block = use.added_card_use(tally, ["Regal Force", "Natural Order"],
                               lookup=no_card_data)
    entry = use.card_state(block, "Regal Force")
    assert entry["state"] == use.STATE_USED_NOT_CAST and entry["tested"] is True
    assert (entry["triggers"], entry["combat"], entry["games_cast"]) == (1, 1, 0)
    assert entry["text"] == (
        "Regal Force: never cast in 1 logged game, but an ability of it "
        "triggered 1 time(s) and it attacked or blocked 1 time(s) (another "
        "card put it into play), so it was used.")
    assert _state(block, "Natural Order") == use.STATE_CAST
    assert block["not_tested"] is False and block["text"] is None


def test_a_card_put_into_play_from_hand_is_not_drawn_never_cast():
    # Real patched log, seat 2: Warren Instigator's trigger puts Goblins
    # from hand onto the battlefield. They were drawn and never cast, and
    # before this change read as "drawn, never cast" (not tested).
    tally = use.tally_log(AI, 2)
    names = ["Goblin Chainwhirler", "Pashalik Mons", "Goblin Dark-Dwellers",
             "Goblin Cratermaker"]
    block = use.added_card_use(tally, names, lookup=no_card_data)
    assert block["draws_tracked"] is True
    for name in names:
        entry = use.card_state(block, name)
        assert (entry["games_drawn"], entry["games_cast"]) == (1, 0), name
        assert entry["state"] == use.STATE_USED_NOT_CAST, name
    # Chainwhirler: its enters trigger, then six attacks. Dark-Dwellers and
    # Cratermaker never triggered: one attack each is all the log shows.
    chain = use.card_state(block, "Goblin Chainwhirler")
    dwellers = use.card_state(block, "Goblin Dark-Dwellers")
    assert (chain["triggers"], chain["combat"]) == (1, 6)
    assert (dwellers["triggers"], dwellers["combat"]) == (0, 1)
    assert block["not_tested"] is False


def test_in_play_counts_belong_to_the_seat_that_controlled_the_card():
    # The same real game read for another seat: Regal Force is seat 3's.
    assert "regal force" not in use.tally_log(STOCK, 1)["cards"]
    # A cast card that also triggers and fights stays 'cast'.
    tally = use.tally_log(AI, 2)
    row = tally["cards"]["warren instigator"]
    assert row["cast"] == 1 and row["triggers"] > 0 and row["combat"] > 0
    block = use.added_card_use(tally, ["Warren Instigator"], lookup=no_card_data)
    assert _state(block, "Warren Instigator") == use.STATE_CAST


def test_tallies_written_before_the_in_play_counters_still_merge_and_read():
    # A tally row without 'triggers' / 'combat' (the shape before this
    # change) merges and classifies as before.
    old_shape = use.tally_log(FLOW, 1)
    for row in old_shape["cards"].values():
        del row["triggers"], row["combat"]
    merged = use.merge_tallies(old_shape, use.tally_log(STOCK, 1))
    assert merged["games_logged"] == 2
    block = use.added_card_use(old_shape, ["Cultivate", "Farseek"], lookup=lookup)
    assert _state(block, "Cultivate") == use.STATE_DRAWN_NEVER_CAST
    assert _state(block, "Farseek") == use.STATE_CAST


def test_not_tested_text_names_a_long_list_once():
    # Several cards in the same state (stock log: draws unknown): the
    # names are listed once, not once per sentence.
    block = use.added_card_use(use.tally_log(STOCK, 1), REVERSE_SPELLS, lookup=lookup)
    assert block["not_tested_cards"] == REVERSE_SPELLS
    assert block["text"].startswith(
        "NOT TESTED: the sims never played " + ", ".join(REVERSE_SPELLS)
        + ". All of them: never cast in 1 logged game (this Forge build does "
        "not log draws")
    assert block["text"].count("Omnipresence") == 1


def test_unknown_card_type_is_said_not_guessed(flow_tally):
    # Card cache cold and the card never appeared in a log: it cannot be
    # recognised as a land, and the text says so.
    block = use.added_card_use(flow_tally, ["Temple Garden"], lookup=no_card_data)
    entry = use.card_state(block, "Temple Garden")
    assert entry["state"] == use.STATE_NOT_DRAWN and entry["land_checked"] is False
    assert "if it is a land, ignore this" in entry["text"]
    assert "Card type not in the local cache for Temple Garden" in block["text"]


def test_nothing_to_say_without_a_tally_or_added_cards(flow_tally):
    assert use.added_card_use(None, ["Cultivate"]) is None
    assert use.added_card_use(flow_tally, []) is None


# -- real deck files: the reverse of batch 1 --------------------------------

def test_added_cards_of_the_real_lists():
    from commander_builder import flow_report

    current = flow_report.read_decklist(CURRENT_DCK)
    batch1 = flow_report.read_decklist(BATCH1_DCK)
    # Plains goes 7 -> 8 in batch 1: a count change adds no new card.
    assert use.added_cards(current, batch1) == [
        "Angelic Accord", "Exalted Sunborn", "Ocelot Pride", "Ojer Taq, Deepest Foundation"]
    assert sorted(use.added_cards(batch1, current)) == sorted(
        REVERSE_SPELLS + ["Gaea's Cradle"])


def test_real_lists_and_real_logs_land_exempt_others_not_drawn():
    tally = use.merge_tallies(use.tally_log(FLOW, 1), use.tally_log(AI, 1))
    block = use.added_card_use_for_paths(tally, BATCH1_DCK, CURRENT_DCK, lookup=lookup)
    assert block["games_logged"] == 2 and block["draws_tracked"] is True
    assert _state(block, "Gaea's Cradle") == use.STATE_LAND
    for card in REVERSE_SPELLS:
        assert _state(block, card) == use.STATE_NOT_DRAWN
    assert sorted(block["not_tested_cards"]) == sorted(REVERSE_SPELLS)
    assert "not drawn in 2 logged games" in block["text"]
    assert "Gaea's Cradle" not in block["text"]


def test_unreadable_deck_file_gives_no_block(tmp_path, flow_tally):
    assert use.added_card_use_for_paths(flow_tally, tmp_path / "nope.dck", CURRENT_DCK) is None
    assert use.added_card_use_for_paths(None, BATCH1_DCK, CURRENT_DCK) is None


# -- verdict interaction ----------------------------------------------------

@pytest.mark.parametrize("verdict,shown,stored", [
    ("reverted", "not_tested", "inconclusive"),
    ("neutral", "not_tested", "inconclusive"),
    ("kept", "kept", "kept"),
    ("inconclusive", "inconclusive", "inconclusive"),
    ("pending", "pending", "pending"),
])
def test_only_worse_or_no_difference_is_relabelled(flow_tally, verdict, shown, stored):
    block = use.added_card_use(flow_tally, ["Cultivate"], lookup=lookup)
    assert use.reported_verdict(verdict, block) == shown
    assert use.stored_verdict(verdict, block) == stored
    # The stored label is always one the knowledge log accepts.
    assert stored in {"kept", "reverted", "neutral", "inconclusive", "pending"}


@pytest.mark.parametrize("verdict", ["reverted", "neutral", "kept", "inconclusive"])
def test_tested_or_untracked_evidence_changes_no_verdict(flow_tally, verdict):
    tested = use.added_card_use(flow_tally, ["Farseek"], lookup=lookup)
    for block in (tested, None, {}):
        assert use.reported_verdict(verdict, block) == verdict
        assert use.stored_verdict(verdict, block) == verdict


def test_stamp_verdict_keeps_what_the_maths_said(flow_tally):
    report = {use.REPORT_KEY: use.added_card_use(flow_tally, ["Cultivate"], lookup=lookup)}
    assert use.stamp_verdict(report, "reverted") == "inconclusive"
    assert report[use.REPORT_KEY]["verdict_before"] == "reverted"
    assert report[use.REPORT_KEY]["verdict_reported"] == "not_tested"
    # A report with no block (an old row) is left alone.
    old = {"wins_a": 3}
    assert use.stamp_verdict(old, "reverted") == "reverted" and old == {"wins_a": 3}
    assert use.stamp_verdict(None, "neutral") == "neutral"


def test_old_rows_read_as_not_tracked():
    assert use.REPORT_KEY not in REAL_REPORT          # written before this module
    assert use.tracked_text(REAL_REPORT.get(use.REPORT_KEY)) == use.NOT_TRACKED_TEXT
    assert use.card_use_lines(None) == []
    assert use.is_not_tested(None) is False


# -- the A/B harness keeps the tally (real logs through a stub runner) ------

def _ok(stdout: str) -> SimResult:
    return SimResult(cmd=["forge"], returncode=0, duration_sec=1.0,
                     stdout=stdout, stderr="", timed_out=False, error=None)


def _timed_out(stdout: str) -> SimResult:
    return SimResult(cmd=["forge"], returncode=None, duration_sec=360.0,
                     stdout=stdout, stderr="", timed_out=True,
                     error="Timed out after 360s")


class _SeqRunner:
    def __init__(self, sims):
        self.sims = list(sims)

    def run(self, deck_filenames, num_games, **kwargs):
        return self.sims.pop(0)


def _decks(tmp_path):
    """Real lists under the names the harness seats: A = Batch1 (old),
    B = Current (new)."""
    a = tmp_path / "[USER] Miku Batch1 [B3].dck"
    b = tmp_path / "[USER] Miku Current [B3].dck"
    shutil.copyfile(BATCH1_DCK, a)
    shutil.copyfile(CURRENT_DCK, b)
    return a, b


FILLERS = ["Filler Muxus 1 [B3].dck", "Filler Ezuri 1 [B3].dck"]


def test_harness_tallies_deck_b_by_seat(tmp_path):
    a, b = _decks(tmp_path)
    # The harness seats B second in game 1 and first in game 2, so it must
    # read seat 2 of the first log and seat 1 of the second. (The logs are
    # single real games, not games of this pairing: this pins which seat is
    # read, nothing about the decks.)
    ab = run_ab_simulation(a, b, games=2, runner=_SeqRunner([_ok(FLOW), _ok(AI)]),
                           fillers=FILLERS)
    assert ab.status == "done"
    tally = ab.card_use_b
    assert tally["games_logged"] == 2 and tally["games_with_draws"] == 2
    assert "caged sun" in tally["cards"]              # FLOW seat 2
    assert "phyrexian processor" in tally["cards"]    # AI seat 1
    assert "cultivate" not in tally["cards"]          # FLOW seat 1: not B that game
    # Working data only: never in the stored dict.
    assert "card_use_b" not in ab.to_dict()
    json.dumps(ab.to_dict())


def test_a_timed_out_game_adds_no_logged_game(tmp_path):
    a, b = _decks(tmp_path)
    ab = run_ab_simulation(a, b, games=2,
                           runner=_SeqRunner([_ok(AI), _timed_out("")]),
                           fillers=FILLERS)
    assert ab.timeouts == 1 and ab.games == 2
    assert ab.card_use_b["games_logged"] == 1


def test_parallel_chunks_merge_their_tallies(tmp_path, monkeypatch):
    a, b = _decks(tmp_path)
    monkeypatch.setattr("commander_builder.forge_runner._runner_for",
                        lambda profile: object())
    chunks = iter([ABResult(status="done", games=2, card_use_b=use.tally_log(FLOW, 1)),
                   ABResult(status="done", games=2, card_use_b=use.tally_log(AI, 1))])

    def sim_fn(*args, **kwargs):
        return next(chunks)

    ab = run_ab_parallel(a, b, games=4, fillers=FILLERS,
                         profiles=[tmp_path / "forge", tmp_path / "forge2"],
                         max_workers=2, _sim_fn=sim_fn)
    assert ab.card_use_b["games_logged"] == 2
    assert ab.card_use_b["cards"]["aura shards"]["cast"] == 1


# -- the stored sim_report --------------------------------------------------

def _ab_with_real_tally(wins_a, wins_b):
    """An A/B result carrying the tally of two real games of the new list
    (Current, seat 1). The win counts are set by the test."""
    return ABResult(deck_a="old.dck", deck_b="new.dck", status="done",
                    wins_a=wins_a, wins_b=wins_b, games=wins_a + wins_b + 10,
                    card_use_b=use.merge_tallies(use.tally_log(FLOW, 1),
                                                 use.tally_log(AI, 1)))


def test_sim_report_block_is_additive_and_numbers_are_unchanged(monkeypatch):
    monkeypatch.setattr(use, "_default_lookup", lookup)
    ab = _ab_with_real_tally(15, 5)
    plain = _ab_to_iteration_fields(ab)
    fields = _ab_to_iteration_fields(ab, old_deck=BATCH1_DCK, new_deck=CURRENT_DCK)
    block = fields["sim_report"][use.REPORT_KEY]
    assert block["not_tested"] is True
    assert sorted(block["not_tested_cards"]) == sorted(REVERSE_SPELLS)
    # Additive: without the deck files there is no block and nothing else moves.
    assert use.REPORT_KEY not in plain["sim_report"]
    for key in ("margin", "win_rate_old", "win_rate_new"):
        assert fields[key] == plain[key]
    for key, value in plain["sim_report"].items():
        assert fields["sim_report"][key] == value
    # The other two additions of this area are still there, untouched.
    assert fields["sim_report"]["verdict_if_played_only"] == "reverted"
    assert fields["sim_report"]["outcomes"] == plain["sim_report"]["outcomes"]
    json.dumps(fields["sim_report"])

    verdict = _verdict_from_ab(ab)
    assert verdict == "reverted"                       # 5-15: the maths
    assert use.stamp_verdict(fields["sim_report"], verdict) == "inconclusive"
    assert block["verdict_before"] == "reverted"
    assert block["verdict_reported"] == "not_tested"


def test_a_kept_verdict_stays_kept_with_the_note(monkeypatch):
    monkeypatch.setattr(use, "_default_lookup", lookup)
    ab = _ab_with_real_tally(5, 15)
    fields = _ab_to_iteration_fields(ab, old_deck=BATCH1_DCK, new_deck=CURRENT_DCK)
    assert use.stamp_verdict(fields["sim_report"], _verdict_from_ab(ab)) == "kept"
    block = fields["sim_report"][use.REPORT_KEY]
    assert block["verdict_reported"] == "kept" and block["not_tested"] is True


def test_no_tally_means_no_block():
    ab = ABResult(status="done", wins_a=15, wins_b=5, games=30)
    fields = _ab_to_iteration_fields(ab, old_deck=BATCH1_DCK, new_deck=CURRENT_DCK)
    assert use.REPORT_KEY not in fields["sim_report"]


# -- commander-compare ------------------------------------------------------

def _compare_real_game(tmp_path, monkeypatch, stdout):
    deck_dir = tmp_path / "decks" / "commander"
    deck_dir.mkdir(parents=True)
    shutil.copyfile(BATCH1_DCK, deck_dir / "[USER] Miku Batch1 [B3].dck")
    shutil.copyfile(CURRENT_DCK, deck_dir / "[USER] Miku Current [B3].dck")
    for name in ("Filler Muxus 1 [B3].dck", "Filler Ezuri 1 [B3].dck"):
        (deck_dir / name).write_text("[Commander]\n1 Test\n", encoding="utf-8")
    monkeypatch.setattr(compare_versions, "DECK_DIR", deck_dir)
    monkeypatch.setattr("commander_builder.run_match.DECK_DIR", deck_dir)
    monkeypatch.setattr("commander_builder.compare_versions._load_pool", lambda bracket: [])
    monkeypatch.setattr(use, "_default_lookup", lookup)

    class Runner:
        def run(self, *args, **kwargs):
            return _ok(stdout)

    # seat_parity=1 seats the NEW list first, as in the real log (Miku
    # Current is Ai(1)).
    return compare_versions.compare(
        old_deck="[USER] Miku Batch1 [B3].dck", new_deck="[USER] Miku Current [B3].dck",
        bracket=3, games_per_pod=1, filler_pairs=1, runner=Runner(),
        out_dir=tmp_path / "_compare", parallel=False, seat_parity=1)


def test_compare_report_carries_the_block_and_says_not_tested(tmp_path, monkeypatch):
    report = _compare_real_game(tmp_path, monkeypatch, FLOW)
    block = report.added_card_use
    assert block["games_logged"] == 1 and block["draws_tracked"] is True
    assert sorted(block["not_tested_cards"]) == sorted(REVERSE_SPELLS)
    assert _state(block, "Gaea's Cradle") == use.STATE_LAND
    # In the stored JSON, and numbers as the parsers gave them. Seat 2
    # won this real game; results are read by seat, and in this compare
    # pod seat 2 holds the OLD list (in the capture it was a filler).
    stored = json.loads(next((tmp_path / "_compare").glob("*.json")).read_text("utf-8"))
    assert stored[use.REPORT_KEY]["not_tested"] is True
    assert (report.old_stats.wins, report.new_stats.wins) == (1, 0)
    summary = compare_versions._format_summary(report)
    assert "Read this result as NOT TESTED, not as" in summary
    assert "NOT TESTED: the sims never played" in summary


def test_compare_summary_lists_use_when_every_added_card_was_cast(tmp_path, monkeypatch):
    report = _compare_real_game(tmp_path, monkeypatch, FLOW)
    # Same real tally, asked about cards the new list did cast in that game.
    report.added_card_use = use.added_card_use(
        use.tally_log(FLOW, 1), ["Farseek", "Rhys the Redeemed"], lookup=lookup)
    summary = compare_versions._format_summary(report)
    assert "NOT TESTED" not in summary
    assert "Added cards in the sims: Farseek: cast in 1 of 1 logged game" in summary


def test_old_compare_report_prints_as_before():
    # A report object with no block (what every older caller builds).
    report = compare_versions.ComparisonReport(
        old_deck="a.dck", new_deck="b.dck", bracket=3, timestamp="t", mode="pod",
        games_per_pod=1)
    assert report.added_card_use is None
    assert "NOT TESTED" not in compare_versions._format_summary(report)
    assert report.to_dict()[use.REPORT_KEY] is None


# -- swap ledger ------------------------------------------------------------

def _ledger_rows():
    return L.read_ledger(FIXTURES / "swap_ledger_miku_2026-12-19.csv")


def _batch1_block(lookup_fn=lookup):
    """Block for the owner's real batch 1 (old = Current, new = Batch1)
    against the two real Flow games. Those games are of the OLD list, so
    the four added cards are, truthfully, absent from them: a stand-in for
    a run in which they were never drawn. It exercises the ledger path."""
    tally = use.merge_tallies(use.tally_log(FLOW, 1), use.tally_log(AI, 1))
    return use.added_card_use_for_paths(tally, CURRENT_DCK, BATCH1_DCK, lookup=lookup_fn)


def test_ledger_fill_from_the_real_report_is_unchanged_without_a_block():
    rows = _ledger_rows()
    fill.fill_sim_from_report(rows, REAL_REPORT, source_name="report.json")
    hit = [r for r in rows if r["sim_source"]]
    assert hit and all(r["sim_verdict"] == "neutral" for r in hit)   # 9-15 over 24
    assert all("not tested" not in r["sim_source"] for r in hit)


def test_ledger_rows_of_never_played_cards_say_not_tested():
    rows = _ledger_rows()
    report = {**REAL_REPORT, use.REPORT_KEY: _batch1_block()}
    fill.fill_sim_from_report(rows, report, source_name="report.json")
    by_in = {r["card_in"]: r for r in rows if r["sim_source"]}
    ocelot = by_in["Ocelot Pride"]
    assert ocelot["sim_verdict"] == "not_tested"
    assert "not tested: Ocelot Pride: not drawn in 2 logged games." in ocelot["sim_source"]
    # The numbers are the run's, unchanged.
    plain = _ledger_rows()
    fill.fill_sim_from_report(plain, REAL_REPORT, source_name="report.json")
    plain_ocelot = next(r for r in plain if r["card_in"] == "Ocelot Pride")
    for column in ("sim_winrate_old", "sim_winrate_new", "sim_margin"):
        assert ocelot[column] == plain_ocelot[column]
    # A row whose added card is not in the block keeps the plain verdict.
    untouched = [r for r in by_in.values() if use.card_state(report[use.REPORT_KEY],
                                                             r["card_in"]) is None]
    assert all(r["sim_verdict"] == "neutral" for r in untouched)


def test_ledger_keeps_a_kept_verdict_and_adds_the_note():
    rows = _ledger_rows()
    report = {**REAL_REPORT, use.REPORT_KEY: _batch1_block(),
              "old_stats": {**REAL_REPORT["old_stats"], "wins": 5},
              "new_stats": {**REAL_REPORT["new_stats"], "wins": 19}}
    fill.fill_sim_from_report(rows, report, source_name="report.json")
    ocelot = next(r for r in rows if r["card_in"] == "Ocelot Pride")
    assert ocelot["sim_verdict"] == "kept"
    assert "not tested: Ocelot Pride" in ocelot["sim_source"]


# -- web suggestion ---------------------------------------------------------

def test_web_suggestion_turns_reverted_into_inconclusive(flow_tally):
    block = use.added_card_use(flow_tally, ["Cultivate"], lookup=lookup)
    plain = suggested_verdict(15, 5)
    assert plain["verdict"] == "reverted" and "not_tested" not in plain
    sv = suggested_verdict(15, 5, added_card_use=block)
    assert sv["verdict"] == "inconclusive" and sv["verdict_before"] == "reverted"
    assert sv["not_tested"] is True
    assert sv["basis"].startswith("NOT TESTED: the sims never played Cultivate.")
    assert sv["p_value"] == plain["p_value"] and sv["decisive"] == 20
    # 'kept' and tested / untracked evidence are left exactly as they were.
    assert suggested_verdict(5, 15, added_card_use=block) == suggested_verdict(5, 15)
    tested = use.added_card_use(flow_tally, ["Farseek"], lookup=lookup)
    assert suggested_verdict(15, 5, added_card_use=tested) == plain
    assert suggested_verdict(15, 5, added_card_use=None) == plain


# -- the writers: what lands in the knowledge log ---------------------------

def _seed_row(db):
    from commander_builder.knowledge_log import Iteration, init_db, record_iteration

    init_db(db)
    return record_iteration(Iteration(
        deck_id="miku", deck_name="miku", bracket=3,
        audit_manifest={"added": list(REVERSE_SPELLS), "removed": ["x"]},
        verdict="pending"), db_path=db)


def _auto_curate_args(deck, db=None):
    import argparse

    return argparse.Namespace(deck_path=deck, bracket=3, sim_games=40, sim_margin=1,
                              sim_fillers="F1.dck,F2.dck", json=False,
                              replicate=True, db_path=str(db) if db else None,
                              strategy="greedy")


def test_auto_curate_row_stores_inconclusive_and_says_not_tested(
        tmp_path, monkeypatch, capsys):
    """A 10-30 loss for the new list would be 'reverted'. Its added cards
    were not drawn in the logged games, so the row says not tested."""
    from commander_builder.knowledge_log import get_iteration
    from commander_builder.proposer import _run_sim_and_record

    monkeypatch.setattr(use, "_default_lookup", lookup)
    old, new = _decks(tmp_path)

    def fake_ab_sim(deck_a_path, deck_b_path, games=5, **kw):
        ab = _ab_with_real_tally(30, 10)
        ab.deck_a, ab.deck_b = deck_a_path.name, deck_b_path.name
        return ab
    monkeypatch.setattr("commander_builder.forge_runner.run_ab_simulation", fake_ab_sim)
    db = tmp_path / "kl.sqlite"
    iid = _seed_row(db)

    payload, error, verdict = _run_sim_and_record(
        _auto_curate_args(old), out_path=new, iteration_id=iid, db_path=db)

    assert error is None and verdict == "inconclusive"
    assert payload[use.REPORT_KEY]["verdict_reported"] == "not_tested"
    row = get_iteration(iid, db_path=db)
    assert row.verdict == "inconclusive"
    block = row.sim_report[use.REPORT_KEY]
    assert block["verdict_before"] == "reverted" and block["not_tested"] is True
    assert sorted(block["not_tested_cards"]) == sorted(REVERSE_SPELLS)
    # Numbers are the run's own: 10 of 40 decisive for the new list.
    assert (row.win_rate_old, row.win_rate_new, row.margin) == (0.75, 0.25, -20)
    assert (row.sim_report["wins_a"], row.sim_report["wins_b"]) == (30, 10)
    assert "NOT TESTED: the sims never played" in row.verdict_notes
    assert "[sim] NOT TESTED: the sims never played" in capsys.readouterr().err


def test_auto_curate_kept_row_stays_kept(tmp_path, monkeypatch):
    from commander_builder.knowledge_log import get_iteration
    from commander_builder.proposer import _run_sim_and_record

    monkeypatch.setattr(use, "_default_lookup", lookup)
    old, new = _decks(tmp_path)
    monkeypatch.setattr("commander_builder.forge_runner.run_ab_simulation",
                        lambda deck_a_path, deck_b_path, games=5, **kw:
                        _ab_with_real_tally(10, 30))
    db = tmp_path / "kl.sqlite"
    iid = _seed_row(db)
    _payload, _error, verdict = _run_sim_and_record(
        _auto_curate_args(old), out_path=new, iteration_id=iid, db_path=db)
    assert verdict == "kept"
    row = get_iteration(iid, db_path=db)
    assert row.verdict == "kept"
    assert row.sim_report[use.REPORT_KEY]["verdict_reported"] == "kept"
    assert "NOT TESTED" in row.verdict_notes


def test_auto_curate_row_without_a_tally_is_written_as_before(tmp_path, monkeypatch):
    from commander_builder.knowledge_log import get_iteration
    from commander_builder.proposer import _run_sim_and_record

    old, new = _decks(tmp_path)
    monkeypatch.setattr(
        "commander_builder.forge_runner.run_ab_simulation",
        lambda deck_a_path, deck_b_path, games=5, **kw:
        ABResult(status="done", wins_a=30, wins_b=10, games=40))
    db = tmp_path / "kl.sqlite"
    iid = _seed_row(db)
    _payload, _error, verdict = _run_sim_and_record(
        _auto_curate_args(old), out_path=new, iteration_id=iid, db_path=db)
    assert verdict == "reverted"
    row = get_iteration(iid, db_path=db)
    assert row.verdict == "reverted" and use.REPORT_KEY not in row.sim_report
    assert use.tracked_text(row.sim_report.get(use.REPORT_KEY)) == use.NOT_TRACKED_TEXT


def test_cli_summary_says_not_tested(tmp_path, monkeypatch, capsys):
    """The block the summary prints, from the same payload the writer
    returns."""
    monkeypatch.setattr(use, "_default_lookup", lookup)
    fields = _ab_to_iteration_fields(_ab_with_real_tally(30, 10),
                                     old_deck=BATCH1_DCK, new_deck=CURRENT_DCK)
    stored = use.stamp_verdict(fields["sim_report"], "reverted")
    block = fields["sim_report"][use.REPORT_KEY]
    assert stored == "inconclusive"
    assert use.card_use_lines(block) == [block["text"]]


def test_replication_run_that_never_played_the_card_is_not_a_refutation(
        tmp_path, monkeypatch):
    from commander_builder import improve
    from commander_builder.knowledge_log import SIM_REPORT_REPLICATION_KEY, get_iteration

    monkeypatch.setattr(use, "_default_lookup", lookup)
    old, new = _decks(tmp_path)
    monkeypatch.setattr("commander_builder.forge_runner.run_ab_simulation",
                        lambda deck_a_path, deck_b_path, games, fillers:
                        _ab_with_real_tally(22, 23))
    db = tmp_path / "kl.sqlite"
    iid = _seed_row(db)
    rep = improve._default_replicate_fn(old, new, _auto_curate_args(old, db), iid)
    # 22-23 is 'neutral' on the numbers; the added cards were not drawn.
    assert rep.confirmed is False and rep.verdict == "inconclusive"
    assert "not tested, the maths alone said neutral" in rep.notes
    row = get_iteration(iid, db_path=db)
    assert row.verdict == "inconclusive"
    run2 = row.sim_report[SIM_REPORT_REPLICATION_KEY]
    assert run2[use.REPORT_KEY]["verdict_before"] == "neutral"
    assert run2[use.REPORT_KEY]["verdict_reported"] == "not_tested"
    assert (run2["wins_old"], run2["wins_new"]) == (22, 23)


def test_iteration_loop_stores_inconclusive_and_drops_the_lessons(tmp_path, monkeypatch):
    from commander_builder.compare_versions import ComparisonReport, VersionStats
    from commander_builder.iteration_loop import run_one_iteration
    from commander_builder.knowledge_log import get_iteration

    deck_dir = tmp_path / "decks" / "commander"
    deck_dir.mkdir(parents=True)
    old = deck_dir / "[USER] Miku Batch1 [B3].dck"
    new = deck_dir / "[USER] Miku Current [B3].dck"
    shutil.copyfile(BATCH1_DCK, old)
    shutil.copyfile(CURRENT_DCK, new)
    monkeypatch.setattr("commander_builder.iteration_loop.DECK_DIR", deck_dir)
    tally = use.merge_tallies(use.tally_log(FLOW, 1), use.tally_log(AI, 1))
    canned = ComparisonReport(
        old_deck=old.name, new_deck=new.name, bracket=3,
        timestamp="2026-12-26T00:00:00Z", mode="pod", games_per_pod=10,
        total_games=20,
        old_stats=VersionStats(deck_filename=old.name, wins=16),
        new_stats=VersionStats(deck_filename=new.name, wins=4),
        added_card_use=use.added_card_use_for_paths(tally, old, new, lookup=lookup))
    monkeypatch.setattr("commander_builder.iteration_loop.compare", lambda **kw: canned)
    db = tmp_path / "kl.sqlite"

    result = run_one_iteration(
        deck_filename=old.name, new_deck_filename=new.name, bracket=3,
        audit_manifest={"added": list(REVERSE_SPELLS), "removed": ["x"]}, db_path=db)

    assert result.verdict.label == "inconclusive" and result.next_action == "stop"
    assert result.verdict.reasoning.startswith("NOT TESTED: the sims never played")
    assert "On the numbers alone the verdict was 'reverted'" in result.verdict.reasoning
    assert result.verdict.lessons == []
    row = get_iteration(result.iteration_id, db_path=db)
    assert row.verdict == "inconclusive"
    assert row.sim_report[use.REPORT_KEY]["verdict_before"] == "reverted"
    assert (row.win_rate_old, row.win_rate_new, row.margin) == (0.8, 0.2, -12)


def test_ledger_fill_from_a_knowledge_log_row_says_not_tested():
    from commander_builder.knowledge_log import Iteration

    block = _batch1_block()
    use.stamp_verdict({use.REPORT_KEY: block}, "reverted")
    diff = REAL_REPORT["card_diff"]
    it = Iteration(
        deck_id="miku", deck_name="miku", bracket=3,
        audit_manifest={"added": [fill._strip_qty(c) for c in diff["added"]],
                        "removed": [fill._strip_qty(c) for c in diff["removed"]]},
        verdict="inconclusive",          # what the writers store for such a row
        win_rate_old=0.75, win_rate_new=0.25, margin=-20,
        sim_report={"wins_a": 30, "wins_b": 10, use.REPORT_KEY: block})
    it.id = 7
    rows = _ledger_rows()
    fill.fill_sim_from_iterations(rows, [it], overwrite=True)
    ocelot = next(r for r in rows if r["card_in"] == "Ocelot Pride")
    assert ocelot["sim_verdict"] == "not_tested"
    assert (ocelot["sim_winrate_old"], ocelot["sim_winrate_new"], ocelot["sim_margin"]) == (
        "0.750", "0.250", "-20")
    assert ocelot["sim_source"].startswith("knowledge_log iteration 7; ")
    assert "not tested: Ocelot Pride: not drawn in 2 logged games." in ocelot["sim_source"]

    # The same row without the block (a row written before this module).
    it.sim_report = {"wins_a": 30, "wins_b": 10}
    it.verdict = "reverted"
    old_rows = _ledger_rows()
    fill.fill_sim_from_iterations(old_rows, [it], overwrite=True)
    old_ocelot = next(r for r in old_rows if r["card_in"] == "Ocelot Pride")
    assert old_ocelot["sim_verdict"] == "reverted"
    assert "not tested" not in old_ocelot["sim_source"]
