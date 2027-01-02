"""The swap ledger (handoff task 2, 2026-12-19).

Everything is pinned against the deck owner's REAL hand-filled ledger
(``fixtures/swap_ledger_miku_2026-12-19.csv``), real EDHREC captures of
the regular and the expensive Trostani page, real Scryfall captures of
the batch-1 cards and his own deck files. No network.
"""
from __future__ import annotations

import builtins
import csv
import io
import json
from pathlib import Path

import pytest

from commander_builder import _swap_ledger_fill as fill
from commander_builder import combo_detection, edhrec_client, knowledge_log
from commander_builder import swap_ledger as L
from commander_builder.compare_versions import ComparisonReport, VersionStats
from commander_builder.game_changers import offline_game_changers as bundled_gcs

FIXTURES = Path(__file__).parent / "fixtures"
HAND_CSV = FIXTURES / "swap_ledger_miku_2026-12-19.csv"
HAND_BYTES = HAND_CSV.read_bytes()
REGULAR = json.loads((FIXTURES / "edhrec_commander_page_trostani_regular_2026-12-19.json").read_text("utf-8"))
EXPENSIVE = json.loads((FIXTURES / "edhrec_commander_page_trostani_expensive_2026-12-19.json").read_text("utf-8"))
CARDS = json.loads((FIXTURES / "scryfall_named_miku_batch1_2026-12-19.json").read_text("utf-8"))["cards"]
MIKU_CURRENT = (FIXTURES / "miku_current_2026-12-19.dck").read_text("utf-8")
MIKU_BATCH1 = (FIXTURES / "miku_batch1_2026-12-19.dck").read_text("utf-8")
COMMANDER = "Trostani, Selesnya's Voice"
SLUG = "trostani-selesnyas-voice"

SYNERGY_COLUMNS = ("exp_synergy_in", "exp_synergy_out", "reg_synergy_in", "reg_synergy_out")


def _page(payload: dict):
    return edhrec_client._page_from_payload(COMMANDER, SLUG, payload)


def _lookup(name: str):
    for full, card in CARDS.items():
        if full == name or full.split(" // ")[0] == name:
            return card
    return None


@pytest.fixture(autouse=True)
def _hermetic_sources(tmp_path, monkeypatch):
    """The CLI reads whatever is cached on the machine (card snapshots,
    EDHREC pages, the Game Changers scrape, a refreshed combo list, a
    registered collection). Point every one of those at this test's own
    data so a developer's warm caches cannot fill a cell the assertions
    expect blank."""
    from commander_builder import collection, game_changers, scryfall_client
    monkeypatch.setattr(scryfall_client, "lookup_card",
                        lambda name, cache=True, cache_only=False: _lookup(name))
    monkeypatch.setattr(edhrec_client, "CACHE_DIR", tmp_path / "edhrec-cache")
    monkeypatch.setattr(game_changers, "CACHE_PATH", tmp_path / "no-gc-cache.json")
    monkeypatch.setattr(combo_detection, "COMBO_DATA_PATH", tmp_path / "no-combos.json")
    monkeypatch.setenv(collection._OVERRIDE_ENV_VAR, str(tmp_path / "no-collection.txt"))
    monkeypatch.delenv(L.LEDGER_ENV_VAR, raising=False)


def _hand_rows() -> list[dict]:
    return L.read_ledger(HAND_CSV)


def _blank_evidence(rows):
    for row in rows:
        for column in SYNERGY_COLUMNS + ("in_owned", "in_price", "bracket_gc_ok", "combo_check"):
            row[column] = ""
    return rows


# --- schema + round trip ----------------------------------------------------

def test_base_columns_are_the_owners_header_exactly_and_in_order():
    header = HAND_BYTES.decode("utf-8").splitlines()[0].split(",")
    assert list(L.BASE_COLUMNS) == header
    assert len(L.BASE_COLUMNS) == 33
    assert L.COLUMNS == L.BASE_COLUMNS + (
        "exp_lift_in", "exp_lift_out", "reg_lift_in", "reg_lift_out",
        "signal_conflict", "sim_source")


def test_import_then_export_is_byte_stable_on_his_33_columns(tmp_path):
    rows = _hand_rows()
    assert len(rows) == 5
    assert L.to_csv_text(rows, L.BASE_COLUMNS).encode("utf-8") == HAND_BYTES
    # Through the stored ledger and the CLI as well.
    store, out = tmp_path / "store.csv", tmp_path / "out.csv"
    rc = L.main(["--ledger", str(store), "--import", str(HAND_CSV), "--deck", "Miku",
                 "--out", str(out), "--base-columns", "--no-fetch"])
    assert rc == 0
    assert out.read_bytes() == HAND_BYTES
    # The full export keeps his 33 cells per row and appends the six.
    full = list(csv.reader(io.StringIO(L.to_csv_text(L.read_ledger(store)))))
    hand = list(csv.reader(io.StringIO(HAND_BYTES.decode("utf-8"))))
    assert [r[:33] for r in full] == hand
    assert full[0][33:] == list(L.EXTRA_COLUMNS)


def test_unknown_column_and_missing_key_column_are_one_line_errors():
    with pytest.raises(L.LedgerError, match="unknown column.*probation_statsu"):
        L.parse_ledger("deck,batch,card_in,card_out,probation_statsu\nM,1,A,B,x\n")
    with pytest.raises(L.LedgerError, match="missing required column.*card_out"):
        L.parse_ledger("deck,batch,card_in\nM,1,A\n")
    with pytest.raises(L.LedgerError, match="line 2 has 5 cells for 4 columns"):
        L.parse_ledger("deck,batch,card_in,card_out\nM,1,Black Panther, Wakandan King,B\n")


# --- signal_conflict --------------------------------------------------------

def test_signal_conflict_flags_exactly_the_angelic_accord_row():
    rows = _hand_rows()
    L.recompute(rows)
    flagged = [(r["card_in"], r["card_out"]) for r in rows if r["signal_conflict"]]
    assert flagged == [("Angelic Accord", "Lathiel, the Bounteous Dawn")]
    note = next(r["signal_conflict"] for r in rows if r["signal_conflict"])
    assert "$$$ synergy" in note and "0.21 > " in note and "0.09" in note


def test_signal_conflict_rules():
    row = L.new_row(card_in="A", card_out="B", verdict="ADD",
                    reg_synergy_in="0.10", reg_synergy_out="0.30")
    # $$$ missing on a side -> the regular page decides.
    assert "regular synergy" in L.signal_conflict(row)
    # $$$ present on both sides decides alone, even against the regular page.
    row.update(exp_synergy_in="0.50", exp_synergy_out="0.20")
    assert L.signal_conflict(row) == ""
    # Not an ADD verdict -> never flagged (the required Cradle cut).
    cradle = next(r for r in _hand_rows() if r["card_out"] == "Gaea's Cradle")
    assert cradle["verdict"] == "CUT (required)" and L.signal_conflict(cradle) == ""
    # A side with no figure on either page is no evidence.
    assert L.signal_conflict(L.new_row(card_in="A", card_out="B", verdict="ADD",
                                       exp_synergy_in="0.51")) == ""


# --- EDHREC: regular + expensive page ---------------------------------------

def test_synergy_cells_reproduce_the_owners_values_to_two_decimals():
    """Every synergy figure he wrote down by hand comes back from the
    two captured pages, and cards on neither page stay blank."""
    hand = _hand_rows()
    rows = _blank_evidence(_hand_rows())
    ctx = fill.FillContext(regular=_page(REGULAR), expensive=_page(EXPENSIVE))
    fill.fill_rows(rows, ctx)
    checked = 0
    for mine, his in zip(rows, hand):
        for column in SYNERGY_COLUMNS:
            if his[column] != "":
                assert mine[column] == his[column], (his["card_in"], column)
                checked += 1
    assert checked == 14
    by_in = {r["card_in"]: r for r in rows}
    assert by_in["Ocelot Pride"]["exp_synergy_out"] == ""        # Black Panther: on neither page
    assert by_in["Ojer Taq, Deepest Foundation"]["reg_synergy_out"] == ""  # Omnipresence
    # Lift is filled beside synergy; it separates the pair synergy did not.
    accord = by_in["Angelic Accord"]
    assert (accord["exp_lift_in"], accord["exp_lift_out"]) == ("8.49", "5.58")
    assert (accord["reg_lift_in"], accord["reg_lift_out"]) == ("7.70", "6.57")
    assert by_in["Exalted Sunborn"]["reg_lift_out"] == "9.82"    # Boon Reflection


def test_expensive_page_goes_through_the_same_fetch_and_its_own_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(edhrec_client, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(edhrec_client, "REQUEST_SLEEP_SEC", 0.0)
    urls: list[str] = []

    def served(url):
        urls.append(url)
        return json.dumps(EXPENSIVE if url.endswith("/expensive.json") else REGULAR)
    monkeypatch.setattr(edhrec_client, "_http_get_text", served)

    exp = edhrec_client.fetch_commander_page(COMMANDER, budget="expensive")
    reg = edhrec_client.fetch_commander_page(COMMANDER)
    assert urls == [
        f"https://json.edhrec.com/pages/commanders/{SLUG}/expensive.json",
        f"https://json.edhrec.com/pages/commanders/{SLUG}.json",
    ]
    ocelot = lambda page: fill.page_index(page)["ocelot pride"]
    assert round(ocelot(exp).synergy_pct / 100, 2) == 0.51
    assert round(ocelot(reg).synergy_pct / 100, 2) == 0.18
    # Separate cache files; a second call is served from disk.
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        f"{SLUG}.json", f"{SLUG}__expensive.json"]
    again = edhrec_client.fetch_commander_page(COMMANDER, budget="expensive")
    assert len(urls) == 2 and ocelot(again).lift == ocelot(exp).lift
    with pytest.raises(ValueError, match="budget must be"):
        edhrec_client.fetch_commander_page(COMMANDER, budget="cheap")


# --- owned, price, bracket, combos ------------------------------------------

def test_owned_from_a_manabox_csv_by_exact_name(tmp_path):
    manabox = tmp_path / "manabox.csv"
    manabox.write_text(
        "Name,Set code,Quantity\n"
        "Ocelot Pride,MH3,1\n"
        "\"Ojer Taq, Deepest Foundation // Temple of Civilization\",LCI,1\n"
        "Exalted Sunborn Angel,XXX,1\n", encoding="utf-8")
    rows = _blank_evidence(_hand_rows())
    fill.fill_rows(rows, fill.FillContext(owned_keys=fill.owned_keys_from(str(manabox))))
    owned = {r["card_in"]: r["in_owned"] for r in rows}
    assert owned == {
        "Ocelot Pride": "1",
        "Exalted Sunborn": "0",        # "Exalted Sunborn Angel" is another name
        "Ojer Taq, Deepest Foundation": "1",   # front face of the export's full name
        "Angelic Accord": "0",
        "Plains": "many",
    }
    # No collection at all -> the cell is left alone, not written as 0.
    blank = _blank_evidence(_hand_rows())
    fill.fill_rows(blank, fill.FillContext(owned_keys=None))
    assert {r["in_owned"] for r in blank} == {""}


def test_price_from_the_scryfall_snapshot_and_unpriced_stays_blank():
    rows = _blank_evidence(_hand_rows())
    unpriced = dict(_lookup("Angelic Accord"), prices={"usd": None, "usd_foil": "3.10"})
    lookup = lambda name: unpriced if name == "Angelic Accord" else _lookup(name)
    fill.fill_rows(rows, fill.FillContext(card_lookup=lookup))
    price = {r["card_in"]: r["in_price"] for r in rows}
    assert price["Ocelot Pride"] == CARDS["Ocelot Pride"]["prices"]["usd"] == "48.28"
    assert price["Ojer Taq, Deepest Foundation"] == "34.00"
    assert price["Angelic Accord"] == ""       # no usd price: blank, never 0
    assert price["Plains"] == ""               # no snapshot: blank


@pytest.mark.parametrize("deck", [MIKU_CURRENT, MIKU_BATCH1])
def test_bracket_and_combo_cells_describe_the_deck_after_the_batch(deck):
    """Given either the old or the new deck file, the cells are about
    the deck AFTER the rows' swaps — and reproduce his "Yes (2 GCs)"."""
    hand = _hand_rows()
    rows = _blank_evidence(_hand_rows())
    ctx = fill.FillContext(deck_text=deck, bracket=3, game_changers=bundled_gcs(),
                           combos=combo_detection.load_combos(force_fallback=True))
    fill.fill_rows(rows, ctx)
    assert {r["bracket_gc_ok"] for r in rows} == {"Yes (2 GCs)"}
    assert hand[0]["bracket_gc_ok"] == "Yes (2 GCs)"
    assert {r["combo_check"] for r in rows} == {"None found"} == {hand[0]["combo_check"]}


def test_bracket_cell_names_the_breach_and_combo_cell_names_the_pair():
    from commander_builder.deck_library_analyzer import iter_deck_cards
    names = [n for _q, n in iter_deck_cards(MIKU_CURRENT)]      # still has Cradle
    cells = fill.deck_cells(names + ["Sanguine Bond", "Exquisite Blood"], 3,
                            combo_detection.load_combos(force_fallback=True), bundled_gcs())
    assert cells["bracket_gc_ok"].startswith("No: Gaea's Cradle is Permanent Fast Mana")
    assert cells["combo_check"] == "FOUND: Sanguine Bond + Exquisite Blood"


def test_combo_cell_says_so_when_only_the_builtin_list_was_checked(tmp_path, monkeypatch):
    monkeypatch.setattr(combo_detection, "COMBO_DATA_PATH", tmp_path / "absent.json")
    cells = fill.deck_cells(["Plains"], 3, None, bundled_gcs())
    assert cells["combo_check"] == "None found" + fill.BUILTIN_COMBO_NOTE


# --- who owns which cell ----------------------------------------------------

def test_probation_columns_survive_a_refresh_and_cannot_be_written_by_one():
    rows = _hand_rows()
    rows[0].update(probation_status="kept after 4 games", games_played_since="4")
    rows[3].update(probation_status="reverted - clunky", games_played_since="3")
    before = [(r["probation_status"], r["games_played_since"]) for r in rows]
    ctx = fill.FillContext(
        regular=_page(REGULAR), expensive=_page(EXPENSIVE), card_lookup=_lookup,
        owned_keys=frozenset(), deck_text=MIKU_BATCH1, bracket=3,
        game_changers=bundled_gcs(), overwrite=True,
        combos=combo_detection.load_combos(force_fallback=True))
    assert fill.fill_rows(rows, ctx) > 0
    assert [(r["probation_status"], r["games_played_since"]) for r in rows] == before
    for column in L.HAND_KEPT:
        with pytest.raises(L.LedgerError, match="edited by hand"):
            L.set_cell(rows[0], column, "x", overwrite=True)


def test_refresh_fills_blanks_only_unless_asked_and_never_blanks_or_rejudges():
    row = _hand_rows()[0]
    assert row["in_price"] == "43.71"                       # his figure
    ctx = fill.FillContext(card_lookup=_lookup)
    fill.fill_rows([row], ctx)
    assert row["in_price"] == "43.71"                       # kept by default
    ctx.overwrite = True
    fill.fill_rows([row], ctx)
    assert row["in_price"] == "48.28"                       # --refresh-computed
    # A source with nothing to say never erases a cell.
    assert L.set_cell(row, "in_price", "", overwrite=True) is False
    assert row["in_price"] == "48.28"
    # Judgement cells are his even under overwrite.
    assert L.set_cell(row, "confidence", "Low", overwrite=True) is False
    assert row["confidence"] == "High"


def test_checklist_fills_blank_judgement_cells_only():
    from commander_builder.advisor_checklist import SwapChecklist
    hand = _hand_rows()[1]
    chk = SwapChecklist(
        card_in=hand["card_in"], card_out=hand["card_out"], role="Something else",
        quadrants_in={"developing": "Weak"}, quadrants_out={"ahead": "Good"},
        dead_in_hand="advisor text", confidence="Low")
    blank = L.new_row(deck="Miku", batch="1", card_in=hand["card_in"],
                      card_out=hand["card_out"])
    fill.fill_rows([blank, hand], fill.FillContext(checklists=[chk]))
    assert (blank["role"], blank["in_developing"], blank["out_ahead"],
            blank["dead_in_hand"], blank["confidence"]) == (
        "Something else", "Weak", "Good", "advisor text", "Low")
    assert (hand["role"], hand["in_developing"], hand["confidence"]) == (
        "Token doubler", "Good", "High")


def test_import_merges_by_key_and_a_blank_never_erases(tmp_path):
    store = _hand_rows()
    store[0]["sim_verdict"] = "kept"
    edited = _hand_rows()
    edited[0].update(probation_status="kept after 5 games", games_played_since="5",
                     deck="miku", card_out="Black Panther,  Wakandan King")
    edited.append(L.new_row(deck="Miku", batch="2", card_in="Selvala, Heart of the Wilds",
                            card_out="Avacyn's Pilgrim", verdict="ADD"))
    merged = L.merge_import(store, edited)
    assert len(merged) == 6
    assert (merged[0]["probation_status"], merged[0]["games_played_since"]) == (
        "kept after 5 games", "5")
    assert merged[0]["sim_verdict"] == "kept"       # blank in the import: kept
    assert merged[5]["batch"] == "2"
    assert merged[3]["signal_conflict"]             # recomputed on merge


# --- sim columns ------------------------------------------------------------

_ADDED = ["Ocelot Pride", "Exalted Sunborn", "Ojer Taq, Deepest Foundation",
          "Angelic Accord", "Plains"]
_REMOVED = ["Black Panther, Wakandan King", "Boon Reflection", "Omnipresence",
            "Lathiel, the Bounteous Dawn", "Gaea's Cradle"]


def _log(added, removed, *, wins_old, wins_new, verdict, deck_id="miku-id"):
    decisive = wins_old + wins_new
    it = knowledge_log.Iteration(
        deck_id=deck_id, deck_name="[USER] Miku Current [B3]", bracket=3,
        audit_manifest={"added": added, "removed": removed, "rationale": "batch"},
        verdict=verdict,
        win_rate_old=knowledge_log.decisive_win_rate(wins_old, decisive),
        win_rate_new=knowledge_log.decisive_win_rate(wins_new, decisive),
        margin=knowledge_log.decisive_margin(wins_old, wins_new),
        deck_snapshot=MIKU_BATCH1)
    it.id = knowledge_log.record_iteration(it)
    return it


def test_sim_fill_from_a_knowledge_log_iteration_marks_the_batch():
    it = _log(_ADDED, _REMOVED, wins_old=9, wins_new=15, verdict="neutral")
    rows = _hand_rows()
    changed = fill.fill_sim_from_iterations(rows, fill.iterations_for("miku-id"))
    assert changed == 5 * 5
    for row in rows:
        assert (row["sim_winrate_old"], row["sim_winrate_new"], row["sim_margin"],
                row["sim_verdict"]) == ("0.375", "0.625", "6", "neutral")
        assert row["sim_source"] == (
            f"knowledge_log iteration {it.id}; batch of 5 - not per-swap")


def test_sim_fill_single_swap_and_blank_margin_at_zero_decisive_games():
    one = _log(["Ocelot Pride"], ["Black Panther, Wakandan King"],
               wins_old=0, wins_new=0, verdict="inconclusive")
    rows = _hand_rows()
    fill.fill_sim_from_iterations(rows, fill.iterations_for("miku-id"))
    assert rows[0]["sim_source"] == f"knowledge_log iteration {one.id}; single swap"
    # Zero decisive games: NULL in the log, blank here — never 0.
    assert (rows[0]["sim_winrate_old"], rows[0]["sim_winrate_new"],
            rows[0]["sim_margin"], rows[0]["sim_verdict"]) == ("", "", "", "inconclusive")
    assert rows[1]["sim_source"] == "" and rows[1]["sim_verdict"] == ""


def test_pending_iterations_are_not_measurements_and_latest_measured_wins():
    _log(_ADDED, _REMOVED, wins_old=10, wins_new=10, verdict="neutral")
    later = _log(_ADDED, _REMOVED, wins_old=5, wins_new=20, verdict="kept")
    _log(_ADDED, _REMOVED, wins_old=0, wins_new=0, verdict="pending")
    rows = _hand_rows()
    fill.fill_sim_from_iterations(rows, fill.iterations_for("miku-id"))
    assert {r["sim_verdict"] for r in rows} == {"kept"}
    assert str(later.id) in rows[0]["sim_source"]
    # Already-filled sim cells are kept unless a refresh is asked for.
    rows[0]["sim_verdict"] = "typed by hand"
    fill.fill_sim_from_iterations(rows, fill.iterations_for("miku-id"))
    assert rows[0]["sim_verdict"] == "typed by hand"


def _compare_report(tmp_path, *, wins_old, wins_new, added=_ADDED, removed=_REMOVED) -> Path:
    """A report written by the real ``ComparisonReport.to_json`` — the
    file ``commander-compare`` leaves under ``_compare/``."""
    report = ComparisonReport(
        old_deck="[USER] Miku Current [B3].dck", new_deck="[USER] Miku Batch1 [B3].dck",
        bracket=3, timestamp="2026-12-19T00:00:00Z", mode="pod", games_per_pod=10,
        total_games=wins_old + wins_new + 6, draws=1,
        old_stats=VersionStats(deck_filename="[USER] Miku Current [B3].dck", wins=wins_old),
        new_stats=VersionStats(deck_filename="[USER] Miku Batch1 [B3].dck", wins=wins_new),
        card_diff={"added": list(added), "removed": list(removed)})
    path = tmp_path / "Miku_Current__vs__Miku_Batch1_B3.json"
    path.write_text(report.to_json(), encoding="utf-8")
    return path


def test_sim_fill_from_a_compare_report(tmp_path):
    path = _compare_report(tmp_path, wins_old=6, wins_new=14)
    rows = _hand_rows()
    rows.append(L.new_row(deck="Miku", batch="2", card_in="Selvala, Heart of the Wilds",
                          card_out="Avacyn's Pilgrim"))
    hit = fill.fill_sim_from_report(rows, json.loads(path.read_text("utf-8")),
                                    source_name=path.name)
    assert hit == 5 * 5
    for row in rows[:5]:
        assert (row["sim_winrate_old"], row["sim_winrate_new"], row["sim_margin"]) == (
            "0.300", "0.700", "8")
        assert row["sim_verdict"] == "neutral"       # 14-6 over 20: p = 0.115
        assert row["sim_source"] == f"{path.name}; batch of 5 - not per-swap"
    assert rows[5]["sim_source"] == ""               # not in the report's diff


def test_compare_report_with_zero_decisive_games_writes_blanks(tmp_path):
    path = _compare_report(tmp_path, wins_old=0, wins_new=0)
    rows = _hand_rows()
    fill.fill_sim_from_report(rows, json.loads(path.read_text("utf-8")))
    assert (rows[0]["sim_winrate_old"], rows[0]["sim_winrate_new"],
            rows[0]["sim_margin"], rows[0]["sim_verdict"]) == ("", "", "", "inconclusive")


def test_compare_report_without_a_card_diff_is_refused():
    with pytest.raises(L.LedgerError, match="no card_diff"):
        fill.fill_sim_from_report(_hand_rows(), {"old_stats": {"wins": 3},
                                                 "new_stats": {"wins": 4}})


# --- CLI + storage ----------------------------------------------------------

def test_ledger_is_stored_beside_the_knowledge_log_and_env_overrides(tmp_path, monkeypatch):
    assert L.ledger_path() == knowledge_log.DEFAULT_DB_PATH.parent / "swap_ledger.csv"
    monkeypatch.setenv(L.LEDGER_ENV_VAR, str(tmp_path / "mine.csv"))
    assert L.ledger_path() == tmp_path / "mine.csv"


def test_cli_import_sim_report_and_refresh_keep_the_hand_columns(tmp_path, capsys):
    store, out = tmp_path / "store.csv", tmp_path / "ledger.csv"
    assert L.main(["--ledger", str(store), "--import", str(HAND_CSV), "--no-fetch"]) == 0
    # He plays games and edits the stored file by hand.
    rows = L.read_ledger(store)
    rows[1].update(probation_status="kept after 3 games", games_played_since="3")
    L.write_csv(rows, store)
    report = _compare_report(tmp_path, wins_old=6, wins_new=14)
    rc = L.main(["--ledger", str(store), "--deck", "Miku", "--sim-report", str(report),
                 "--out", str(out), "--no-fetch", "--refresh-computed"])
    assert rc == 0
    exported = L.read_ledger(out)
    assert len(exported) == 5
    assert (exported[1]["probation_status"], exported[1]["games_played_since"]) == (
        "kept after 3 games", "3")
    assert exported[0]["probation_status"] == "in probation"
    assert exported[0]["sim_margin"] == "8"
    printed = capsys.readouterr().out
    assert "signal conflict: Angelic Accord for Lathiel, the Bounteous Dawn" in printed
    # Re-importing the same hand file changes nothing he typed since.
    assert L.main(["--ledger", str(store), "--import", str(HAND_CSV), "--no-fetch"]) == 0
    again = L.read_ledger(store)
    assert len(again) == 5 and again[0]["sim_margin"] == "8"


def test_cli_adds_rows_for_logged_swaps_without_duplicating_hand_rows(tmp_path):
    _log(_ADDED[:2] + ["Selvala, Heart of the Wilds"],
         _REMOVED[:2] + ["Avacyn's Pilgrim"], wins_old=8, wins_new=13, verdict="neutral")
    store = tmp_path / "store.csv"
    assert L.main(["--ledger", str(store), "--import", str(HAND_CSV), "--no-fetch"]) == 0
    assert L.main(["--ledger", str(store), "--deck", "miku-id", "--label", "Miku",
                   "--no-fetch"]) == 0
    rows = L.read_ledger(store)
    assert len(rows) == 6
    new = rows[5]
    assert (new["deck"], new["batch"], new["card_in"], new["card_out"], new["verdict"],
            new["probation_status"], new["games_played_since"]) == (
        "Miku", "1", "Selvala, Heart of the Wilds", "Avacyn's Pilgrim", "ADD",
        "in probation", "0")
    assert new["sim_source"].endswith("batch of 3 - not per-swap")
    assert new["bracket_gc_ok"] == "Yes (2 GCs)"     # from the logged snapshot


def test_xlsx_export_with_openpyxl(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    out = tmp_path / "ledger.xlsx"
    rc = L.main(["--ledger", str(tmp_path / "s.csv"), "--import", str(HAND_CSV),
                 "--deck", "Miku", "--out", str(out), "--no-fetch"])
    assert rc == 0
    sheet = openpyxl.load_workbook(out).active
    table = [[("" if v is None else v) for v in row] for row in sheet.iter_rows(values_only=True)]
    assert table[0] == list(L.COLUMNS)
    hand = list(csv.reader(io.StringIO(HAND_BYTES.decode("utf-8"))))
    assert [r[:33] for r in table[1:]] == hand[1:]
    assert table[4][L.COLUMNS.index("signal_conflict")].startswith("verdict ADD but")


def test_xlsx_without_openpyxl_fails_with_one_line_naming_the_extra(tmp_path, monkeypatch, capsys):
    real_import = builtins.__import__

    def no_openpyxl(name, *args, **kwargs):
        if name == "openpyxl" or name.startswith("openpyxl."):
            raise ImportError("No module named 'openpyxl'")
        return real_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", no_openpyxl)
    store, out = tmp_path / "s.csv", tmp_path / "ledger.xlsx"
    rc = L.main(["--ledger", str(store), "--import", str(HAND_CSV),
                 "--out", str(out), "--no-fetch"])
    err = capsys.readouterr().err.strip()
    assert rc == 2 and not out.exists()
    assert err.splitlines() == [
        'ERROR: xlsx output needs the optional `ledger` extra: '
        'pip install "commander-builder[ledger]" (CSV output always works)']
    assert not store.exists()                        # failed before any work
    # CSV always works, with the same import blocked.
    assert L.main(["--ledger", str(store), "--import", str(HAND_CSV),
                   "--out", str(tmp_path / "ledger.csv"), "--no-fetch"]) == 0
    with pytest.raises(L.LedgerError, match="`ledger` extra"):
        L.write_xlsx(_hand_rows(), out)


def test_cli_fills_a_bare_hand_ledger_from_the_live_sources(tmp_path, monkeypatch,
                                                           offline_game_changers):
    """A ledger holding only the swaps and the judgement: one run fills
    every evidence cell from EDHREC (both pages), the collection, the
    card snapshots and the deck — and reproduces what he wrote by hand."""
    monkeypatch.setattr(edhrec_client, "REQUEST_SLEEP_SEC", 0.0)
    monkeypatch.setattr(
        edhrec_client, "_http_get_text",
        lambda url: json.dumps(EXPENSIVE if url.endswith("/expensive.json") else REGULAR))
    bare = tmp_path / "bare.csv"
    L.write_csv(_blank_evidence(_hand_rows()), bare, L.BASE_COLUMNS)
    deck = tmp_path / "[USER] Miku Current [B3].dck"
    deck.write_text(MIKU_CURRENT, encoding="utf-8")
    manabox = tmp_path / "manabox.csv"
    manabox.write_text("Name,Quantity\nOcelot Pride,1\nExalted Sunborn,1\n"
                       "\"Ojer Taq, Deepest Foundation\",1\n", encoding="utf-8")
    store = tmp_path / "store.csv"
    rc = L.main(["--ledger", str(store), "--import", str(bare), "--deck", "Miku",
                 "--dck", str(deck), "--collection", str(manabox)])
    assert rc == 0
    rows, hand = L.read_ledger(store), _hand_rows()
    for mine, his in zip(rows, hand):
        for column in SYNERGY_COLUMNS:
            if his[column] != "":
                assert mine[column] == his[column], (his["card_in"], column)
    assert [r["in_owned"] for r in rows] == [h["in_owned"] for h in hand]
    assert [r["bracket_gc_ok"] for r in rows[:4]] == [h["bracket_gc_ok"] for h in hand[:4]]
    assert rows[0]["in_price"] == "48.28" and rows[4]["in_price"] == ""
    assert [bool(r["signal_conflict"]) for r in rows] == [False, False, False, True, False]
    # Nothing the run could not know was invented.
    assert [(r["probation_status"], r["games_played_since"]) for r in rows] == [
        (h["probation_status"], h["games_played_since"]) for h in hand]
    assert {r["sim_verdict"] for r in rows} == {""}


def test_sim_fill_from_the_real_ci_report_with_quantity_prefixed_diff():
    """2026-12-19: the first real report (CI sim-compare run 50524135184,
    Current vs Batch 1, one pod of two; values transcribed from the job
    log through ``ComparisonReport.to_json``) matched no ledger row,
    because ``diff_decks`` entries carry a quantity ("1 Ocelot Pride",
    "8 Plains") and the matcher keyed the raw strings."""
    import json as _json
    from pathlib import Path as _P
    from commander_builder import swap_ledger as sl
    from commander_builder._swap_ledger_fill import fill_sim_from_report
    fx = _P(__file__).parent / "fixtures"
    report = _json.loads((fx / "miku_batch1_compare_report_2026-12-19.json").read_text(encoding="utf-8"))
    assert report["card_diff"]["added"][0][0].isdigit()          # the shape that broke it
    rows = sl.read_ledger(fx / "swap_ledger_miku_2026-12-19.csv")
    assert rows, "ledger fixture did not load"
    n = fill_sim_from_report(rows, report)
    assert n > 0
    by_in = {r["card_in"]: r for r in rows}
    for name in ("Ocelot Pride", "Exalted Sunborn", "Ojer Taq, Deepest Foundation", "Angelic Accord", "Plains"):
        assert by_in[name]["sim_margin"] == "6", name            # 15 - 9
        assert "batch of" in by_in[name]["sim_source"]


# --- review round 5 (2026-12-31): F14, F16 -----------------------------------

def test_post_swap_names_applies_a_row_as_a_swap_or_not_at_all():
    """Two rejected rounds both cut Skullclamp: the list grew by one card
    and the bracket / combo cells described a deck that never existed."""
    from commander_builder._swap_ledger_fill import post_swap_names
    from commander_builder.swap_ledger import new_row
    deck = "[Commander]\n1 Muxus, Goblin Grandee\n[Main]\n1 Skullclamp\n1 Sol Ring\n"
    rows = [new_row(deck="x", batch="1", card_in="Impact Tremors", card_out="Skullclamp"),
            new_row(deck="x", batch="2", card_in="Goblin Matron", card_out="Skullclamp")]
    names = post_swap_names(deck, rows)
    assert names == ["Muxus, Goblin Grandee", "Impact Tremors", "Sol Ring"]
    assert len(names) == 3


def test_post_swap_names_leaves_a_deck_that_already_has_the_swap():
    """The file given is the new version: the swap is not applied twice."""
    from commander_builder._swap_ledger_fill import post_swap_names
    from commander_builder.swap_ledger import new_row
    deck = "[Commander]\n1 Muxus, Goblin Grandee\n[Main]\n1 Skullclamp\n1 Sol Ring\n"
    done = new_row(deck="x", batch="1", card_in="Sol Ring", card_out="Goblin Matron")
    assert post_swap_names(deck, [done]) == [
        "Muxus, Goblin Grandee", "Skullclamp", "Sol Ring"]
    held = new_row(deck="x", batch="1", card_in="Sol Ring", card_out="Skullclamp")
    assert post_swap_names(deck, [held]) == [
        "Muxus, Goblin Grandee", "Skullclamp", "Sol Ring"]


def test_a_failed_ledger_write_leaves_the_old_file(tmp_path, monkeypatch):
    import os
    from commander_builder import swap_ledger
    path = tmp_path / "ledger.csv"
    path.write_text("kept by hand\n", encoding="utf-8")

    def boom(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", boom)
    row = swap_ledger.new_row(deck="x", batch="1", card_in="Sol Ring",
                              card_out="Skullclamp")
    with pytest.raises(OSError):
        swap_ledger.write_csv([row], path)
    monkeypatch.undo()
    assert path.read_text(encoding="utf-8") == "kept by hand\n"
    # No temp file is left; the copy kept before the write is the old text.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ledger.csv", "ledger.csv.bak"]
    assert (tmp_path / "ledger.csv.bak").read_text(encoding="utf-8") == "kept by hand\n"
    swap_ledger.write_csv([row], path)
    assert b"\r\n" not in path.read_bytes() and b"Sol Ring" in path.read_bytes()


def test_rewriting_a_ledger_keeps_the_previous_file(tmp_path):
    from commander_builder import swap_ledger
    path = tmp_path / "ledger.csv"
    row = swap_ledger.new_row(deck="x", batch="1", card_in="Sol Ring",
                              card_out="Skullclamp")
    swap_ledger.write_csv([row], path)
    first = path.read_bytes()
    assert not (tmp_path / "ledger.csv.bak").exists()
    swap_ledger.write_csv([row], path)                 # no change: no backup
    assert not (tmp_path / "ledger.csv.bak").exists()
    swap_ledger.write_csv([row, swap_ledger.new_row(
        deck="x", batch="2", card_in="Impact Tremors", card_out="Goblin Matron")], path)
    assert (tmp_path / "ledger.csv.bak").read_bytes() == first
