"""Reporting gaps left by sim_outcomes / sim_evidence / sim_card_use (2026-12-26).

WHY this file exists. The three modules shipped with a list of what they
did not cover. Each block below pins one of those being closed:

1. the bandit-pull knowledge-log writer attaches ``evidence_caution``;
2. ``commander-match`` and ``commander-meta-test`` print a clock-draw /
   timed-out-pod line;
3. ``scripts/merge_soak.py`` and ``scripts/margin_analysis.py`` add up the
   gauntlet counters soak rows carry (timeouts, clock draws,
   ``timeouts_excluded``);
4. gauntlet runs tally which cards the test deck played, and a v2 soak row
   says whether its added cards were played;
5. a search pull whose added card was never played gives no reward update
   (``--strategy bandit`` and ``--search-budget``), switchable.

REAL DATA ONLY. Every game log is one of the real Forge logs under
``tests/fixtures`` (provenance header in each file); the deck lists are the
owner's real ``miku_sim_*_2026-12-20.dck`` files; card types and oracle
text come from the committed Scryfall-derived fixtures. No Forge log line
is written by hand. A "timed-out game" is a runner result with
``timed_out=True`` and EMPTY output, which is what Forge leaves when it is
killed before a game completes (it prints the game log only afterwards).

LIMITS OF THE FIXTURES, stated: the repo holds no real log of a new list
playing its added card, so, as in ``test_sim_card_use``, the swap used
with the real logs is the reverse of the owner's batch 1 (old = Batch1,
new = Current), which makes the logged deck the new list. No real soak
JSONL file is in the repo (they live on the owner's PC): the soak rows
here are produced by the real recorder from real harness results.
"""
from __future__ import annotations

import argparse
import gzip
import json
import shutil
import sys
import threading
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import margin_analysis  # noqa: E402
import merge_soak  # noqa: E402
import soak_pool  # noqa: E402

from commander_builder import bandit, combo_detection, improve, improve_search  # noqa: E402
from commander_builder import meta_test, run_match, sim_card_use as use  # noqa: E402
from commander_builder import sim_evidence, sim_outcomes  # noqa: E402
from commander_builder.forge_batch import ABResult, run_gauntlet_simulation  # noqa: E402
from commander_builder.forge_runner import SimResult  # noqa: E402
from commander_builder.knowledge_log import (  # noqa: E402
    all_iterations, init_db, iterations_for_deck,
)

FIXTURES = Path(__file__).parent / "fixtures"
REPO = Path(__file__).resolve().parents[1]
# Seat 1 = the owner's "Miku Current" list in all four logs.
FLOW = (FIXTURES / "forge_flow_game_2026-12-19.txt").read_text(encoding="utf-8")     # seat 2 wins
STOCK = (FIXTURES / "forge_stock_game_2026-12-19.txt").read_text(encoding="utf-8")   # seat 1 wins
AI = (FIXTURES / "forge_ai_decisions_game_2026-12-20.txt").read_text(encoding="utf-8")
CUT_OFF = (FIXTURES / "forge_cut_off_game_2026-12-20.txt").read_text(encoding="utf-8")  # clock draw
CURRENT_DCK = FIXTURES / "miku_sim_current_2026-12-20.dck"
BATCH1_DCK = FIXTURES / "miku_sim_batch1_2026-12-20.dck"
_MIKU = {k.lower(): v for k, v in json.loads(
    (FIXTURES / "oracle_miku_lists_2026-12-20.json").read_text(encoding="utf-8"))["cards"].items()}
# Non-land cards the Current list has that Batch1 does not (see test_sim_card_use).
REVERSE_SPELLS = ["Black Panther, Wakandan King", "Boon Reflection",
                  "Lathiel, the Bounteous Dawn", "Omnipresence"]
GAUNTLET = ["Filler Muxus 1 [B3].dck", "Filler Ezuri 1 [B3].dck", "Filler Muxus 2 [B3].dck"]


def miku_lookup(name):
    return _MIKU.get(name.lower()) or _MIKU.get(name.split(" // ")[0].lower())


def _ok(stdout: str) -> SimResult:
    return SimResult(cmd=["forge"], returncode=0, duration_sec=1.0,
                     stdout=stdout, stderr="", timed_out=False, error=None)


def _timed_out_no_output() -> SimResult:
    return SimResult(cmd=["forge"], returncode=None, duration_sec=360.0,
                     stdout="", stderr="", timed_out=True,
                     error="Timed out after 360s")


class _SeqRunner:
    def __init__(self, sims):
        self.sims = list(sims)

    def run(self, *args, **kwargs):
        return self.sims.pop(0)


def _real_tally():
    """Two real games of the Current list (seat 1), one with draws logged."""
    return use.merge_tallies(use.tally_log(FLOW, 1), use.tally_log(AI, 1))


def _swap_decks(tmp_path):
    """old = Batch1, new = Current, under names the soak recorder pairs."""
    base = tmp_path / "[USER] Miku [B3].dck"
    v2 = tmp_path / "[USER] Miku v2 [B3].dck"
    shutil.copyfile(BATCH1_DCK, base)
    shutil.copyfile(CURRENT_DCK, v2)
    return base, v2


# == 1. the bandit-pull writer attaches evidence_caution ======================

GOBLINS = "arch:60036"      # Krenko primer list: primary win route is combo


def _goblin_decks(tmp_path):
    """A real combo list and the same list without one combo piece."""
    corpus = json.loads(
        (FIXTURES / "win_routes_corpus.json").read_text(encoding="utf-8"))["decks"][GOBLINS]

    def text(drop=()):
        return ("[metadata]\nName=Goblins\nMoxfield=gob1\n[Commander]\n"
                + "".join(f"1 {c}\n" for c in corpus["commanders"]) + "[Main]\n"
                + "".join(f"1 {c}\n" for c in corpus["cards"] if c not in drop))

    assert "Kiki-Jiki, Mirror Breaker" in corpus["cards"]
    base = tmp_path / "[USER] Goblins [B4].dck"
    cand = tmp_path / "[USER] Goblins v2 [B4].dck"
    base.write_text(text(drop=("Kiki-Jiki, Mirror Breaker",)), encoding="utf-8")
    cand.write_text(text(), encoding="utf-8")
    return base, cand


def _log_pull(tmp_path, base, cand, ab, adds, cuts):
    from commander_builder.proposer import Proposal

    db = tmp_path / "kl.sqlite"
    init_db(db)
    proposal = Proposal(adds=adds, cuts=cuts, rationale="x", source="bandit")
    proposal.applied_adds, proposal.applied_cuts = list(adds), list(cuts)
    args = argparse.Namespace(db_path=str(db), sim_margin=1, bracket=4,
                              sim_fillers=None, bandit_policy="ucb1")
    row_id = improve._log_bandit_pull({}, base, cand, proposal, ab, "kept", args)
    assert row_id is not None
    return next(it for it in all_iterations(db_path=db) if it.id == row_id)


def test_bandit_pull_row_carries_the_weak_evidence_caution(tmp_path, monkeypatch, capsys):
    with gzip.open(FIXTURES / "win_routes_oracle.json.gz", "rt", encoding="utf-8") as fh:
        oracle = {k.lower(): v for k, v in json.load(fh)["cards"].items()}
    monkeypatch.setattr(sim_evidence, "_default_lookup",
                        lambda n: oracle.get(n.lower()) or oracle.get(n.split(" // ")[0].lower()))
    monkeypatch.setattr(combo_detection, "SHIPPED_COMBO_PATH",
                        REPO / "src" / "commander_builder" / "data" / "combos_top1500.json")
    base, cand = _goblin_decks(tmp_path)
    ab = ABResult(deck_a=base.name, deck_b=cand.name, wins_a=8, wins_b=24,
                  games=40, status="done")
    row = _log_pull(tmp_path, base, cand, ab, ["Kiki-Jiki, Mirror Breaker"], [])
    caution = row.sim_report["evidence_caution"]
    assert caution["weak_evidence"] is True and caution["checked"] is True
    assert caution["reasons"] == ["deck_combo", "card_combo_piece"]
    assert caution["flagged_cards"][0]["card"] == "Kiki-Jiki, Mirror Breaker"
    assert caution["text"].startswith("CAUTION, weak evidence:")
    # Advisory only: the row's numbers and verdict are what they were.
    assert row.verdict == "kept" and row.margin == 16
    assert (row.sim_report["wins_a"], row.sim_report["wins_b"]) == (8, 24)
    # Said on stderr once, like the other writers.
    assert "[bandit] CAUTION, weak evidence:" in capsys.readouterr().err


def test_bandit_pull_row_with_a_cold_card_cache_says_not_checked(tmp_path):
    # No card text available (the default lookup reads the local cache,
    # which is empty in the suite): the field is present and says so,
    # rather than being absent as it was before.
    base, cand = _goblin_decks(tmp_path)
    ab = ABResult(deck_a=base.name, deck_b=cand.name, wins_a=8, wins_b=24,
                  games=40, status="done")
    row = _log_pull(tmp_path, base, cand, ab, ["Kiki-Jiki, Mirror Breaker"], [])
    caution = row.sim_report["evidence_caution"]
    assert caution["checked"] is False and caution["weak_evidence"] is False


def test_bandit_pull_row_still_carries_added_card_use(tmp_path, monkeypatch):
    monkeypatch.setattr(use, "_default_lookup", miku_lookup)
    base, cand = _swap_decks(tmp_path)
    ab = ABResult(deck_a=base.name, deck_b=cand.name, wins_a=3, wins_b=17,
                  games=40, status="done", card_use_b=_real_tally())
    row = _log_pull(tmp_path, base, cand, ab, ["Omnipresence"], ["Cultivate"])
    block = row.sim_report[use.REPORT_KEY]
    assert block["not_tested"] is True and "Omnipresence" in block["not_tested_cards"]
    assert block["verdict_before"] == "kept" and block["verdict_reported"] == "kept"
    assert row.verdict == "kept"
    assert "evidence_caution" in row.sim_report


# == 2. commander-match / commander-meta-test print the rate line =============

def _match_world(tmp_path, monkeypatch):
    deck_dir = tmp_path / "decks" / "commander"
    deck_dir.mkdir(parents=True)
    shutil.copyfile(CURRENT_DCK, deck_dir / "[USER] Miku Current [B3].dck")
    for name in GAUNTLET:
        (deck_dir / name).write_text("[Commander]\n1 Test\n", encoding="utf-8")
    monkeypatch.setattr(run_match, "DECK_DIR", deck_dir)
    monkeypatch.setattr(run_match, "_load_pool", lambda bracket: list(GAUNTLET))


def test_match_summary_prints_clock_draws_and_timed_out_pods(tmp_path, monkeypatch):
    _match_world(tmp_path, monkeypatch)
    # Pod 1: a real played-out game the user deck won. Pod 2: the real
    # game Forge's clock stopped. Pod 3: killed with no output.
    report = run_match.run_matchup(
        user_deck="[USER] Miku Current [B3].dck", bracket=3, games_per_pod=1,
        num_pods=3, runner=_SeqRunner([_ok(STOCK), _ok(CUT_OFF), _timed_out_no_output()]),
        out_dir=tmp_path / "_matches")
    assert (report.games_played, report.user_wins, report.draws) == (2, 1, 1)
    assert report.clock_draws == 1 and report.failed_pods == 1
    d = report.to_dict()
    assert d["clock_draws"] == 1 and d["clock_draw_rate"] == 0.5
    assert d["timed_out_pod_rate"] == 0.0
    # The stored JSON carries it too.
    stored = json.loads(next((tmp_path / "_matches").glob("*.json")).read_text("utf-8"))
    assert stored["clock_draws"] == 1
    summary = run_match._format_summary(report)
    assert ("Stopped by Forge's clock: 1 of 2 games (50%) - counted as draws, not wins; "
            "timed-out pods: 0 of 3 (0%) cut short, 1 failed and excluded") in summary


def test_match_summary_prints_the_line_for_a_clean_run(tmp_path, monkeypatch):
    _match_world(tmp_path, monkeypatch)
    report = run_match.run_matchup(
        user_deck="[USER] Miku Current [B3].dck", bracket=3, games_per_pod=1,
        num_pods=1, runner=_SeqRunner([_ok(STOCK)]), out_dir=tmp_path / "_matches")
    assert ("Stopped by Forge's clock: 0 of 1 games (0%) - counted as draws, not wins; "
            "timed-out pods: 0 of 1 (0%) cut short, 0 failed and excluded"
            ) in run_match._format_summary(report)


def test_a_match_report_object_without_pods_prints_na():
    report = run_match.MatchupReport(user_deck="a.dck", bracket=3, timestamp="t")
    assert report.clock_draw_rate is None and report.timed_out_pod_rate is None
    assert "0 of 0 games (n/a)" in run_match._format_summary(report)


def _meta_world(tmp_path, monkeypatch, stdouts):
    """run_meta_test with the REAL compare() on real game output; only the
    reference fetch (network) and the Forge process are replaced."""
    from commander_builder import compare_versions

    deck_dir = tmp_path / "decks" / "commander"
    deck_dir.mkdir(parents=True)
    shutil.copyfile(CURRENT_DCK, deck_dir / "[USER] Miku Current [B3].dck")
    shutil.copyfile(BATCH1_DCK, deck_dir / "[USER] Miku Batch1 [B3].dck")
    for name in GAUNTLET:
        (deck_dir / name).write_text("[Commander]\n1 Test\n", encoding="utf-8")
    monkeypatch.setattr(compare_versions, "DECK_DIR", deck_dir)
    monkeypatch.setattr(run_match, "DECK_DIR", deck_dir)
    monkeypatch.setattr(compare_versions, "_load_pool", lambda bracket: [])
    monkeypatch.setattr(use, "_default_lookup", miku_lookup)
    refs = [meta_test.ReferenceDeck(
        source="manual", moxfield_id=None, name="Batch1", bracket=3,
        deck_filename="[USER] Miku Batch1 [B3].dck", main_cards=["Forest"])
        for _ in stdouts]
    monkeypatch.setattr(meta_test, "_parse_commander_names_from_dck", lambda p: ["Cmdr"])
    monkeypatch.setattr(meta_test, "fetch_reference_decks", lambda *a, **kw: refs)
    runner = _SeqRunner([_ok(s) for s in stdouts])
    real_compare = compare_versions.compare

    def compare_on_real_logs(**kwargs):
        kwargs.pop("seat_parity", None)
        # seat_parity=0 seats the user deck (old) first, as in the real logs.
        return real_compare(runner=runner, out_dir=tmp_path / "_compare",
                            parallel=False, seat_parity=0, **kwargs)

    monkeypatch.setattr(meta_test, "compare", compare_on_real_logs)
    return meta_test.run_meta_test(
        user_deck="[USER] Miku Current [B3].dck", bracket=3, games_per_pod=1,
        out_dir=tmp_path / "_meta", deck_dir=deck_dir)


def test_meta_test_report_adds_up_clock_draws_and_prints_the_line(tmp_path, monkeypatch):
    report = _meta_world(tmp_path, monkeypatch, [STOCK, CUT_OFF])
    rec = report.user_record
    assert rec["total_games"] == 2 and rec["clock_draws"] == 1
    assert rec["draws"] == 1                     # the clock draw IS the draw
    assert (rec["timed_out_pods"], rec["failed_pods"], rec["pods"]) == (0, 0, 2)
    text = meta_test.format_report_text(report)
    assert ("Stopped by Forge's clock: 1 of 2 games (50%) - counted as draws, not wins; "
            "timed-out pods: 0 of 2 (0%) cut short, 0 failed and excluded") in text


def test_meta_test_report_saved_before_the_counters_prints_no_line():
    report = meta_test.MetaTestReport(
        user_deck="user.dck", bracket=3, timestamp="2026-04-26T00:00:00",
        user_record={"user_wins": 3, "user_losses": 17, "draws": 0,
                     "total_games": 20, "win_rate": 0.15})
    assert "Stopped by Forge's clock" not in meta_test.format_report_text(report)


# == 4. gauntlet runs tally the test deck's card use ==========================

def _gauntlet(test_deck: Path, sims):
    return run_gauntlet_simulation(test_deck, GAUNTLET, games=len(sims),
                                   runner=_SeqRunner(sims))


def test_gauntlet_result_keeps_the_test_decks_tally(tmp_path):
    _base, v2 = _swap_decks(tmp_path)
    # Game 1: test deck in seat 1, real game with draws logged. Game 2:
    # test seat 2 of the real stock game (a filler's cards: this pins the
    # SEAT that is read, not the deck). Game 3: killed, no log.
    res = _gauntlet(v2, [_ok(FLOW), _ok(STOCK), _timed_out_no_output()])
    assert res.status == "loop_unattributed" and res.games == 2
    tally = res.card_use
    assert tally["games_logged"] == 2 and tally["games_with_draws"] == 1
    assert tally["cards"]["farseek"]["cast"] == 1            # FLOW, seat 1
    assert "goblin piledriver" in tally["cards"]             # STOCK, seat 2
    assert "sakura-tribe elder" not in tally["cards"]        # STOCK seat 1: not read


def test_gauntlet_with_no_game_log_has_no_tally(tmp_path):
    _base, v2 = _swap_decks(tmp_path)
    assert _gauntlet(v2, [_timed_out_no_output()]).card_use is None


def _soak_stub(tmp_path: Path):
    s = types.SimpleNamespace()
    s.lock = threading.Lock()
    s.sims_done = s.sims_failed = s.games_done = s.wins_a = s.wins_b = 0
    s.args = types.SimpleNamespace(label="testhost", out=tmp_path / "rows.jsonl")
    s.args.out.write_text("", encoding="utf-8")
    return s


def _rows(out: Path) -> list[dict]:
    return [json.loads(l) for l in out.read_text(encoding="utf-8").splitlines() if l.strip()]


def _soak_gauntlet_rows(tmp_path, monkeypatch) -> list[dict]:
    """Soak rows written by the real recorder from real harness results:
    a base row and a v2 row, each over real games."""
    monkeypatch.setattr(use, "_default_lookup", miku_lookup)
    base, v2 = _swap_decks(tmp_path)
    s = _soak_stub(tmp_path)
    # base: wins the real stock game from seat 1; game 2 is the real
    # clock-stopped game (test seat 2, nobody credited).
    soak_pool.Soak._record_gauntlet(s, _gauntlet(base, [_ok(STOCK), _ok(CUT_OFF)]), None, base)
    # v2: loses the real flow game from seat 1; game 2 killed with no
    # output (not attributable, excluded from 'games').
    soak_pool.Soak._record_gauntlet(
        s, _gauntlet(v2, [_ok(FLOW), _timed_out_no_output()]), None, v2)
    return _rows(s.args.out)


def test_soak_gauntlet_rows_record_how_a_batch_with_timeouts_ended(tmp_path, monkeypatch):
    """Since 2026-12-28 a timed-out game no longer ends the batch, so a row
    says how many games were asked for and whether timeouts cut it short
    (additive keys beside the existing counters)."""
    base_row, v2_row = _soak_gauntlet_rows(tmp_path, monkeypatch)
    assert (base_row["games_requested"], base_row["stopped_on_timeouts"]) == (2, False)
    assert (v2_row["games_requested"], v2_row["stopped_on_timeouts"]) == (2, False)
    assert (v2_row["games"], v2_row["timeouts"], v2_row["timeouts_excluded"]) == (1, 1, 1)


def test_v2_soak_row_says_whether_its_added_cards_were_played(tmp_path, monkeypatch):
    base_row, v2_row = _soak_gauntlet_rows(tmp_path, monkeypatch)
    assert base_row["role"] == "base" and base_row["added_card_use"] is None
    block = v2_row["added_card_use"]
    assert v2_row["role"] == "v2" and block["tracked"] is True
    assert block["games_logged"] == 1 and block["draws_tracked"] is True
    assert sorted(block["not_tested_cards"]) == sorted(REVERSE_SPELLS)
    assert use.card_state(block, "Gaea's Cradle")["state"] == use.STATE_LAND
    # Win / loss fields are what the harness counted.
    assert (v2_row["wins"], v2_row["losses"], v2_row["games"]) == (0, 1, 1)


def test_v2_soak_row_without_its_base_list_is_not_tracked(tmp_path, monkeypatch):
    monkeypatch.setattr(use, "_default_lookup", miku_lookup)
    _base, v2 = _swap_decks(tmp_path)
    _base.unlink()
    s = _soak_stub(tmp_path)
    soak_pool.Soak._record_gauntlet(s, _gauntlet(v2, [_ok(FLOW)]), None, v2)
    (row,) = _rows(s.args.out)
    assert row["added_card_use"] is None
    assert use.tracked_text(row["added_card_use"]) == use.NOT_TRACKED_TEXT


def test_ab_soak_row_carries_the_counters_and_the_block(tmp_path, monkeypatch):
    from commander_builder.forge_batch import run_ab_simulation

    monkeypatch.setattr(use, "_default_lookup", miku_lookup)
    base, v2 = _swap_decks(tmp_path)
    # Game 1: B (v2) sits in seat 2 of the real clock-stopped game. Game 2:
    # B sits in seat 1 of the real flow game.
    ab = run_ab_simulation(base, v2, games=2, fillers=GAUNTLET[:2],
                           runner=_SeqRunner([_ok(CUT_OFF), _ok(FLOW)]))
    s = _soak_stub(tmp_path)
    soak_pool.Soak._record(s, ab, None, base, v2)
    (row,) = _rows(s.args.out)
    assert row["clock_draws"] == 1 and row["timeouts"] == 0
    assert row["added_card_use"]["not_tested"] is True
    assert row["added_card_use"]["games_logged"] == 2
    # A failed sim writes the keys as null: "not recorded".
    soak_pool.Soak._record(s, None, "OSError: launch failed", base, v2)
    failed = _rows(s.args.out)[1]
    assert failed["timeouts"] is None and failed["added_card_use"] is None


# == 3. merge_soak / margin_analysis add the gauntlet counters up =============

def _tag(rows, source="box1"):
    return [dict(r, source=source) for r in rows]


def test_sum_gauntlet_outcomes_over_real_soak_rows(tmp_path, monkeypatch):
    rows = _soak_gauntlet_rows(tmp_path, monkeypatch)
    total = sim_outcomes.sum_gauntlet_outcomes(rows)
    # base: 2 games (1 played win, 1 clock draw). v2: 1 game counted (a
    # played loss) + 1 hung game excluded.
    assert total["rows_tracked"] == 2 and total["rows_untracked"] == 0
    assert total["games"] == 3 and total["attempted"] == 4
    assert total["timeouts"] == 1 and total["timeouts_excluded"] == 1
    assert total["clock_draws"] == 1
    assert (total["clock_draw_wins"], total["clock_draw_losses"]) == (0, 0)
    assert (total["played_wins"], total["played_losses"]) == (1, 1)
    assert total["timeout_rate"] == 0.25 and total["clock_draw_rate"] == 0.25
    assert total["no_result_rate"] == 0.5
    lines = sim_outcomes.gauntlet_summary_lines(total)
    assert lines[0] == (
        "timeouts: 1 of 4 games (25%), of which 1 could not be credited to a "
        "seat and are in no win/loss count; Forge clock draws: 1 of 4 (25%)")


def test_rows_from_before_the_counters_are_not_recorded_not_zero(tmp_path, monkeypatch):
    rows = _soak_gauntlet_rows(tmp_path, monkeypatch)
    # The same real rows as an older soak_pool wrote them: without the keys.
    old = [{k: v for k, v in r.items()
            if k not in sim_outcomes.GAUNTLET_COUNTERS and k != "added_card_use"}
           for r in rows]
    total = sim_outcomes.sum_gauntlet_outcomes(old)
    assert total["rows_tracked"] == 0 and total["rows_untracked"] == 2
    assert total["games_untracked"] == 3
    assert total["timeout_rate"] is None and total["clock_draw_rate"] is None
    assert sim_outcomes.gauntlet_summary_lines(total) == [
        "timeouts / Forge clock draws: not recorded in these 2 gauntlet row(s) "
        "(written before 2026-12-26)"]
    # Scored as stored, whatever the mode.
    for row in old:
        assert sim_outcomes.gauntlet_scored(row) == (row["wins"], row["losses"])
    # Mixed with tracked rows: counted apart.
    mixed = sim_outcomes.sum_gauntlet_outcomes(rows + old)
    assert (mixed["rows_tracked"], mixed["rows_untracked"], mixed["attempted"]) == (2, 2, 4)
    assert "2 older row(s) (3 games) carry no counters" in \
        sim_outcomes.gauntlet_summary_lines(mixed)[-1]


def test_merge_soak_prints_the_no_result_table(tmp_path, monkeypatch, capsys):
    rows = _soak_gauntlet_rows(tmp_path, monkeypatch)
    src = tmp_path / "gauntlet.jsonl"
    src.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    assert merge_soak.main([f"box1={src}", "--out", str(tmp_path / "combined.jsonl")]) == 0
    out = capsys.readouterr().out
    assert "Gauntlet rows: games that ended without a played result" in out
    assert "timeouts: 1 of 4 games (25%)" in out
    assert "added-card use (v2 rows): 1 of 1 tracked, 1 NOT TESTED" in out
    result = merge_soak.no_result_report(_tag(rows))
    assert result["by_source"]["box1"]["timeouts_excluded"] == 1
    assert result["total"]["clock_draws"] == 1
    assert result["total"]["v2_rows_not_tested"] == 1


def test_merge_soak_prints_nothing_extra_without_gauntlet_rows(capsys):
    ab_only = [{"source": "box1", "status": "done", "deck_a": "a.dck",
                "deck_b": "b.dck", "games": 40, "wins_a": 12, "wins_b": 15}]
    result = merge_soak.no_result_report(ab_only)
    assert result["total"]["rows_tracked"] == 0 and result["by_source"] == {}
    assert capsys.readouterr().out == ""


def test_merge_soak_fold_scores_an_ab_row_on_played_out_games(tmp_path, monkeypatch):
    from commander_builder.forge_batch import run_ab_simulation

    monkeypatch.delenv(sim_outcomes.NO_RESULT_SCORING_ENV, raising=False)
    monkeypatch.setattr(use, "_default_lookup", miku_lookup)
    base, v2 = _swap_decks(tmp_path)
    # Real clock-stopped game (the old multi-game log's second game is the
    # one fixture where the life leader, seat 1, gets the policy credit).
    multi = (FIXTURES / "replays" / "multi_game.log").read_text(encoding="utf-8").splitlines()
    g1 = next(i for i, l in enumerate(multi) if l.startswith("Game Result: Game 1"))
    g2 = next(i for i, l in enumerate(multi) if l.startswith("Game Result: Game 2"))
    # Seat 4 has no Life line in that game (still at 40): its real line
    # from game 3 of the capture keeps seat 1 (39) the sole leader.
    seat4 = "Life: Life: Ai(4)-Delta Combo [B3] 40 > 37"
    assert seat4 in multi
    game2 = multi[g1 + 1:g2 + 1]
    clock_draw_seat1_leads = "\n".join([game2[0], seat4, *game2[1:]]) + "\n"
    # Game 1: A in seat 1 -> A is credited the clock draw.
    ab = run_ab_simulation(base, v2, games=1, fillers=GAUNTLET[:2],
                           runner=_SeqRunner([_ok(clock_draw_seat1_leads)]))
    assert (ab.wins_a, ab.wins_b, ab.clock_draw_wins_a) == (1, 0, 1)
    s = _soak_stub(tmp_path)
    soak_pool.Soak._record(s, ab, None, base, v2)
    db = tmp_path / "kl.sqlite"
    counters = merge_soak.fold_to_knowledge_log(_tag(_rows(s.args.out)), db, margin=1)
    assert counters["written"] == 1
    (it,) = all_iterations(db_path=db)
    # Stored pair is the credited one, with the counters beside it; the
    # scored columns count only played-out wins (default played_only): 0-0.
    assert (it.sim_report["wins_a"], it.sim_report["wins_b"]) == (1, 0)
    assert it.sim_report["clock_draw_wins_a"] == 1
    # Nothing decisive was scored: the margin column is NULL, the one
    # convention of knowledge_log.decisive_margin (this fold wrote 0).
    assert it.margin is None and it.win_rate_old is None and it.win_rate_new is None
    # No decisive game was scored, so the shared verdict rule already says
    # 'inconclusive' (this fold's own rule used to say 'neutral' here);
    # the not-tested stamp keeps it, as every other writer does.
    assert it.verdict == "inconclusive"
    assert it.sim_report[use.REPORT_KEY]["verdict_before"] == "inconclusive"
    # 'credit' restores the old scoring, and a refold of the same row is
    # still recognised as the same sim.
    monkeypatch.setenv(sim_outcomes.NO_RESULT_SCORING_ENV, "credit")
    again = merge_soak.fold_to_knowledge_log(_tag(_rows(s.args.out)), db, margin=1)
    assert again == {"written": 0, "skipped_duplicate": 1, "skipped_gauntlet": 0}
    db2 = tmp_path / "kl2.sqlite"
    merge_soak.fold_to_knowledge_log(_tag(_rows(s.args.out)), db2, margin=1)
    (credited,) = all_iterations(db_path=db2)
    assert credited.margin == -1
    # One credited game is one decisive game: far below the 20 the shared
    # verdict rule needs (this fold's own rule called 1-0 'reverted').
    assert credited.sim_report[use.REPORT_KEY]["verdict_before"] == "inconclusive"
    assert credited.verdict == "inconclusive"


def test_merge_soak_fold_of_an_older_ab_row_is_unchanged(tmp_path):
    row = {"source": "box1", "ts": "2026-07-19T01:02:03+00:00", "host": "box1",
           "status": "done", "deck_a": "[USER] Atraxa [B3].dck",
           "deck_b": "[USER] Atraxa v2 [B3].dck", "games": 40,
           "wins_a": 12, "wins_b": 15}
    db = tmp_path / "kl.sqlite"
    merge_soak.fold_to_knowledge_log([row], db, margin=1)
    (it,) = all_iterations(db_path=db)
    stored = dict(it.sim_report)
    assert stored.pop("verdict_params")["min_decisive"] == 20
    assert stored == {"wins_a": 12, "wins_b": 15, "games": 40}
    # 12-15 is inside binomial noise: 'neutral' under the shared verdict
    # rule (this fold used to call any non-tied split kept / reverted).
    assert it.margin == 3 and it.verdict == "neutral"


def _gauntlet_key(row):
    # Since 2027-01-01 a gauntlet pair is keyed on BOTH decks: the base
    # and the version tested against it (two versions of one base used to
    # be pooled into one "v2" side).
    return (row["pair_base"], row["test_deck"])


def test_margin_analysis_scores_gauntlet_rows_on_played_out_games(tmp_path, monkeypatch):
    monkeypatch.delenv(sim_outcomes.NO_RESULT_SCORING_ENV, raising=False)
    _base, v2 = _swap_decks(tmp_path)
    # v2 in seat 1 of the real game whose clock draw is credited to seat 1.
    multi = (FIXTURES / "replays" / "multi_game.log").read_text(encoding="utf-8").splitlines()
    g1 = next(i for i, l in enumerate(multi) if l.startswith("Game Result: Game 1"))
    g2 = next(i for i, l in enumerate(multi) if l.startswith("Game Result: Game 2"))
    # Seat 4 has no Life line in that game (still at 40): its real line
    # from game 3 of the capture keeps seat 1 (39) the sole leader.
    seat4 = "Life: Life: Ai(4)-Delta Combo [B3] 40 > 37"
    assert seat4 in multi
    game2 = multi[g1 + 1:g2 + 1]
    res = _gauntlet(v2, [_ok("\n".join([game2[0], seat4, *game2[1:]]) + "\n")])
    assert (res.wins, res.clock_draw_wins) == (1, 1)
    s = _soak_stub(tmp_path)
    soak_pool.Soak._record_gauntlet(s, res, None, v2)
    rows = _rows(s.args.out)
    pair = margin_analysis.aggregate_gauntlet(rows)[_gauntlet_key(rows[0])]
    assert (pair.v2_w, pair.v2_l, pair.v2_g) == (0, 0, 1)      # the credit is not a win
    monkeypatch.setenv(sim_outcomes.NO_RESULT_SCORING_ENV, "credit")
    pair = margin_analysis.aggregate_gauntlet(rows)[_gauntlet_key(rows[0])]
    assert (pair.v2_w, pair.v2_l) == (1, 0)                    # the 2026-05 policy


def test_margin_analysis_gauntlet_report_adds_the_block(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(sim_outcomes.NO_RESULT_SCORING_ENV, raising=False)
    rows = _soak_gauntlet_rows(tmp_path, monkeypatch)
    summary = margin_analysis.gauntlet_no_result_summary(rows)
    assert summary["rows_tracked"] == 2 and summary["scoring"] == "played_only"
    assert summary["by_role"]["base"]["clock_draws"] == 1
    assert summary["by_role"]["v2"]["timeouts_excluded"] == 1
    assert (summary["v2_rows"], summary["v2_rows_not_tested"]) == (1, 1)
    # Through the CLI: the JSON report gains the key, and the text says it.
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "soak_gauntlet.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    # An empty deck dir: the deck-feature regression has nothing to read
    # (it would look card text up), which does not touch these totals.
    argv = ["--inbox", str(inbox), "--mode", "gauntlet", "--min-games", "0",
            "--decks", str(inbox)]
    assert margin_analysis.main(argv + ["--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["no_result_games"]["timeouts"] == 1
    assert margin_analysis.main(argv) == 0
    text = capsys.readouterr().out
    assert "timeouts: 1 of 4 games (25%)" in text
    assert "margins score those games as: played_only" in text


def test_margin_analysis_timeout_totals_survive_the_min_games_filter(
        tmp_path, monkeypatch, capsys):
    """A row cut short by a timeout is the row --min-games drops, so the
    totals are taken before the filter and the drop is reported."""
    monkeypatch.delenv(sim_outcomes.NO_RESULT_SCORING_ENV, raising=False)
    rows = _soak_gauntlet_rows(tmp_path, monkeypatch)
    assert all(r["games"] < 40 for r in rows)
    summary = margin_analysis.gauntlet_no_result_summary(rows, 40)
    assert summary["rows_tracked"] == 2 and summary["timeouts"] == 1
    assert summary["below_min_games"]["rows"] == 2
    assert summary["v2_rows"] == 0          # card use: rows the margins used
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "soak_gauntlet.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    argv = ["--inbox", str(inbox), "--mode", "gauntlet", "--min-games", "40",
            "--decks", str(inbox)]
    assert margin_analysis.main(argv + ["--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["no_result_games"]["timeouts"] == 1
    assert report["rows_below_min_games"]["rows"] == 2
    assert margin_analysis.main(argv) == 0
    text = capsys.readouterr().out
    assert "timeouts: 1 of 4 games (25%)" in text
    assert "min_games=40 dropped 2 row(s)" in text


def test_margin_analysis_report_over_older_rows_has_no_new_key(tmp_path, monkeypatch, capsys):
    rows = _soak_gauntlet_rows(tmp_path, monkeypatch)
    old = [{k: v for k, v in r.items()
            if k not in sim_outcomes.GAUNTLET_COUNTERS and k != "added_card_use"}
           for r in rows]
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "soak_gauntlet.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in old), encoding="utf-8")
    assert margin_analysis.main(["--inbox", str(inbox), "--mode", "gauntlet",
                                 "--min-games", "0", "--decks", str(inbox),
                                 "--json"]) == 0
    assert "no_result_games" not in json.loads(capsys.readouterr().out)


# == 5. a not-tested pull gives no reward update ==============================

def test_pull_is_missing_rule(monkeypatch):
    monkeypatch.delenv(use.NOT_TESTED_PULLS_ENV, raising=False)
    not_tested = use.added_card_use(use.tally_log(FLOW, 1), ["Cultivate"], lookup=miku_lookup)
    tested = use.added_card_use(use.tally_log(FLOW, 1), ["Farseek"], lookup=miku_lookup)
    assert not_tested["not_tested"] is True and tested["not_tested"] is False
    for verdict in ("reverted", "neutral", "inconclusive"):
        assert use.pull_is_missing(not_tested, verdict) is True
        assert use.pull_is_missing(tested, verdict) is False
        assert use.pull_is_missing(None, verdict) is False       # untracked pull
    assert use.pull_is_missing(not_tested, "kept") is False       # the list won anyway
    monkeypatch.setenv(use.NOT_TESTED_PULLS_ENV, "score")
    assert use.pull_is_missing(not_tested, "reverted") is False
    monkeypatch.setenv(use.NOT_TESTED_PULLS_ENV, "sometimes")
    with pytest.raises(ValueError, match="COMMANDER_BUILDER_NOT_TESTED_PULLS"):
        use.pull_is_missing(not_tested, "reverted")


def test_the_skip_reason_is_classified_transient_without_a_warning(capsys):
    block = use.added_card_use(use.tally_log(FLOW, 1), ["Cultivate"], lookup=miku_lookup)
    reason = use.pull_skip_reason(block)
    assert reason == "added_card_not_tested: Cultivate never played in 1 logged game"
    assert bandit.classify_skip_reason(reason) == bandit.SKIP_TRANSIENT
    assert capsys.readouterr().err == ""


def _bandit_eval(monkeypatch, tmp_path, ab):
    """The REAL ``_make_swap_evaluator`` with its outermost dependencies
    replaced (apply / filler pick / Forge), on the two real lists."""
    monkeypatch.setattr(use, "_default_lookup", miku_lookup)
    base, cand = _swap_decks(tmp_path)

    def fake_apply(deck_path, proposal, dry_run=False, **_kw):
        proposal.applied_adds = list(proposal.adds)
        proposal.applied_cuts = list(proposal.cuts)
        return cand

    monkeypatch.setattr("commander_builder.proposer.apply_proposal_to_deck", fake_apply)
    monkeypatch.setattr("commander_builder._proposer_sim._pick_filler_decks",
                        lambda deck_dir, exclude_paths, count, target_bracket: GAUNTLET[:2])
    monkeypatch.setattr("commander_builder.forge_runner.run_ab_simulation",
                        lambda deck_a_path, deck_b_path, games, fillers: ab)
    state = {"deck": base}
    args = argparse.Namespace(sim_fillers=None, bracket=3, sim_games=45, sim_margin=1,
                              db_path=str(tmp_path / "kl.sqlite"))
    return state, base, cand, improve._make_swap_evaluator(state, args)


def _arm():
    return bandit.Arm(key="+Omnipresence / -Cultivate", add="Omnipresence", cut="Cultivate")


def _ab(wins_a, wins_b, tally):
    return ABResult(deck_a="old.dck", deck_b="new.dck", status="done",
                    wins_a=wins_a, wins_b=wins_b, games=45, card_use_b=tally)


def test_bandit_pull_on_a_never_played_card_updates_no_arm(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(use.NOT_TESTED_PULLS_ENV, raising=False)
    # New list lost 5-15, and the real games never played the added cards.
    state, base, _cand, evaluate = _bandit_eval(monkeypatch, tmp_path, _ab(15, 5, _real_tally()))
    arm = _arm()
    result = bandit.run_bandit([arm], 2, evaluate, bandit.make_policy("ucb1"))
    assert result.skipped == 2 and result.accepted == 0
    assert (arm.pulls, arm.mean, arm.skips) == (0, 0.0, 2)
    assert arm.retired is False                       # still in play
    assert arm.skip_reason.startswith("added_card_not_tested: ")
    assert state["deck"] == base
    assert "added_card_not_tested" in capsys.readouterr().err


def test_bandit_pull_scores_the_margin_when_switched_back(tmp_path, monkeypatch):
    monkeypatch.setenv(use.NOT_TESTED_PULLS_ENV, "score")
    _state, _base, _cand, evaluate = _bandit_eval(monkeypatch, tmp_path, _ab(15, 5, _real_tally()))
    outcome = evaluate(_arm())
    assert outcome.skipped is False and outcome.reward == pytest.approx(-0.5)
    assert outcome.verdict == "reverted"


def test_bandit_pull_that_is_kept_counts_even_when_not_tested(tmp_path, monkeypatch):
    monkeypatch.delenv(use.NOT_TESTED_PULLS_ENV, raising=False)
    state, _base, cand, evaluate = _bandit_eval(monkeypatch, tmp_path, _ab(3, 17, _real_tally()))
    outcome = evaluate(_arm())
    assert outcome.skipped is False and outcome.accepted is True
    assert outcome.reward == pytest.approx(0.7) and state["deck"] == cand
    # The logged row carries the note; 'kept' is not relabelled.
    (row,) = iterations_for_deck(row_deck_id(cand), db_path=tmp_path / "kl.sqlite")
    assert row.verdict == "kept" and row.sim_report[use.REPORT_KEY]["not_tested"] is True


def row_deck_id(candidate: Path) -> str:
    from commander_builder.deck_identity import resolve_deck_id, stable_deck_stem

    return resolve_deck_id(candidate, fallback=stable_deck_stem(candidate.name))


def test_bandit_pull_without_a_tally_is_scored_as_before(tmp_path, monkeypatch):
    monkeypatch.delenv(use.NOT_TESTED_PULLS_ENV, raising=False)
    _state, _base, _cand, evaluate = _bandit_eval(monkeypatch, tmp_path, _ab(15, 5, None))
    outcome = evaluate(_arm())
    assert outcome.skipped is False and outcome.reward == pytest.approx(-0.5)


def test_bandit_pull_whose_added_card_was_cast_is_scored(tmp_path, monkeypatch):
    monkeypatch.delenv(use.NOT_TESTED_PULLS_ENV, raising=False)
    # The real flow game cast Farseek. The swap here adds only Farseek:
    # the old list is the real Current list with that one line dropped
    # (the same way test_sim_evidence makes its swaps).
    monkeypatch.setattr(use, "_default_lookup", miku_lookup)
    base = tmp_path / "[USER] Miku [B3].dck"
    cand = tmp_path / "[USER] Miku v2 [B3].dck"
    current = CURRENT_DCK.read_text(encoding="utf-8")
    assert "1 Farseek" in current
    base.write_text("\n".join(l for l in current.splitlines() if "Farseek" not in l) + "\n",
                    encoding="utf-8")
    cand.write_text(current, encoding="utf-8")

    def fake_apply(deck_path, proposal, dry_run=False, **_kw):
        proposal.applied_adds, proposal.applied_cuts = list(proposal.adds), []
        return cand

    monkeypatch.setattr("commander_builder.proposer.apply_proposal_to_deck", fake_apply)
    monkeypatch.setattr("commander_builder._proposer_sim._pick_filler_decks",
                        lambda deck_dir, exclude_paths, count, target_bracket: GAUNTLET[:2])
    monkeypatch.setattr("commander_builder.forge_runner.run_ab_simulation",
                        lambda deck_a_path, deck_b_path, games, fillers:
                        _ab(15, 5, use.tally_log(FLOW, 1)))
    args = argparse.Namespace(sim_fillers=None, bracket=3, sim_games=45, sim_margin=1)
    evaluate = improve._make_swap_evaluator({"deck": base}, args)
    outcome = evaluate(bandit.Arm(key="+Farseek", add="Farseek", cut=None))
    assert outcome.skipped is False and outcome.reward == pytest.approx(-0.5)


# -- the --search-budget search ------------------------------------------------
# The real apply path looks card data up to check a swap; the shared
# ``offline_scryfall`` fixture makes that upstream miss instantly (as in
# test_improve_search), so the round runs offline.

def _search_round(tmp_path, monkeypatch, tally_for):
    """One real search round over two single-card swaps of a small deck.
    The probe sims return a losing split with the tally ``tally_for``
    gives; the search result is captured."""
    monkeypatch.setattr(use, "_default_lookup", miku_lookup)
    deck = tmp_path / "[USER] Foo [B3].dck"
    deck.write_text("[metadata]\nName=Test\n[Commander]\n1 Test Commander\n[Main]\n"
                    + "".join(f"1 {c}\n" for c in
                              ["Sol Ring", "OldCard A", "OldCard B", "Forest", "Forest", "Forest"]),
                    encoding="utf-8")
    args = argparse.Namespace(
        search_budget=4, search_min_pulls=2, ucb_c=1.4, bracket=3, source="heuristic",
        sim_games=45, sim_margin=1, sim_fillers="F1.dck,F2.dck",
        db_path=str(tmp_path / "kl.sqlite"), protect=[], protect_from=None,
        intent=None, json=True)

    def arm_builder(deck_path, bracket, source, *, protected=(), max_arms=None):
        return [improve_search.SearchArm(key="+Cultivate / -OldCard A",
                                         add="Cultivate", cut="OldCard A"),
                improve_search.SearchArm(key="+Farseek / -OldCard B",
                                         add="Farseek", cut="OldCard B")]

    def sim(deck_a_path, deck_b_path, games=None, fillers=None, **kw):
        return ABResult(deck_a=str(deck_a_path), deck_b=str(deck_b_path),
                        wins_a=15, wins_b=5, games=45, status="done",
                        card_use_b=tally_for())

    captured = {}
    real_search = improve_search.run_swap_search

    def capture(*a, **kw):
        captured["result"] = real_search(*a, **kw)
        return captured["result"]

    monkeypatch.setattr(improve_search, "run_swap_search", capture)
    round_fn = improve_search.make_search_round_fn(arm_builder=arm_builder, sim_fn=sim)
    improve.run_improve_loop(deck, "foo", 1, args, round_fn=round_fn)
    return {a["add"]: a for a in captured["result"].arm_stats}


@pytest.mark.usefixtures("offline_scryfall")
def test_search_probe_on_a_never_cast_card_gives_no_reward(tmp_path, monkeypatch):
    monkeypatch.delenv(use.NOT_TESTED_PULLS_ENV, raising=False)
    # The real flow game (seat 1): Cultivate was drawn and never cast;
    # Farseek was cast.
    stats = _search_round(tmp_path, monkeypatch, lambda: use.tally_log(FLOW, 1))
    assert stats["Cultivate"]["pulls"] == 0 and stats["Cultivate"]["dead"] is True
    assert stats["Cultivate"]["death_reason"] == "added_card_not_tested"
    # The cast card's probes are scored: 5 of 20 decisive = 0.25.
    assert stats["Farseek"]["pulls"] == 3 and stats["Farseek"]["dead"] is False
    assert stats["Farseek"]["mean"] == pytest.approx(0.25)


@pytest.mark.usefixtures("offline_scryfall")
def test_search_probe_scores_everything_when_switched_back(tmp_path, monkeypatch):
    monkeypatch.setenv(use.NOT_TESTED_PULLS_ENV, "score")
    stats = _search_round(tmp_path, monkeypatch, lambda: use.tally_log(FLOW, 1))
    assert stats["Cultivate"]["pulls"] == 2 and stats["Cultivate"]["dead"] is False
    assert stats["Cultivate"]["mean"] == pytest.approx(0.25)


@pytest.mark.usefixtures("offline_scryfall")
def test_search_probe_without_a_tally_is_scored_as_before(tmp_path, monkeypatch):
    monkeypatch.delenv(use.NOT_TESTED_PULLS_ENV, raising=False)
    stats = _search_round(tmp_path, monkeypatch, lambda: None)
    assert stats["Cultivate"]["pulls"] == 2 and stats["Cultivate"]["dead"] is False
