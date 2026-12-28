"""``commander-bracket-audit`` (owner decision BR-D2, 2026-12-20): list the
decks whose declared ``[B<n>]`` tag the 2026-12-14 rules contradict, with
the reason in plain words — and never write, rename or retag anything.

Real decks: the owner's Miku lists under ``sims/miku`` (read only) and the
dated fixture copies of them.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from commander_builder import bracket_audit as ba
from commander_builder import cli

REPO = Path(__file__).resolve().parents[1]
MIKU_DIR = REPO / "sims" / "miku"
FIXTURES = Path(__file__).parent / "fixtures"
MIKU_CURRENT = (FIXTURES / "miku_current_2026-12-19.dck").read_text("utf-8")
MIKU_BATCH1 = (FIXTURES / "miku_batch1_2026-12-19.dck").read_text("utf-8")

CRADLE = "Gaea's Cradle is Permanent Fast Mana - not allowed in Bracket 3"


def _snapshot(folder: Path) -> dict:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
            for p in sorted(folder.iterdir())}


def _with_cards(deck_text: str, cards: list[str]) -> str:
    """A real fixture list plus extra main-deck lines."""
    return deck_text.rstrip("\n") + "\n" + "".join(f"1 {c}\n" for c in cards)


def _by_name(report: dict) -> dict:
    return {f["deck"]: f for f in report["findings"]}


# --- the owner's decks ------------------------------------------------------

def test_miku_current_is_listed_because_of_gaeas_cradle():
    before = _snapshot(MIKU_DIR)
    report = ba.audit_dir([MIKU_DIR])
    listed = {f["deck"]: f for f in report["contradicted"]}
    hit = listed["[USER] Miku Current [B3].dck"]
    assert hit["declared"] == 3 and hit["floor"] == 4 and hit["estimate"] == 4
    assert hit["reasons"] == [CRADLE]
    assert hit["confidence"] == "high"
    assert hit["estimate_note"] == "estimates B4 (high confidence)"
    # Read-only: not a byte or an mtime under sims/ moved.
    assert _snapshot(MIKU_DIR) == before


def test_miku_batch1_is_not_listed():
    report = ba.audit_dir([MIKU_DIR])
    assert "[USER] Miku Batch1 [B3].dck" not in {
        f["deck"] for f in report["contradicted"]}
    batch1 = _by_name(report)["[USER] Miku Batch1 [B3].dck"]
    assert batch1["state"] == "ok" and batch1["floor"] == 3
    assert batch1["reasons"] == []
    assert not any("Cradle" in r for f in report["findings"]
                   if f["deck"] != "[USER] Miku Current [B3].dck"
                   for r in f["reasons"])


def test_only_the_cradle_deck_is_listed_in_the_miku_folder():
    assert [f["deck"] for f in ba.audit_dir([MIKU_DIR])["contradicted"]] == [
        "[USER] Miku Current [B3].dck"]


# --- reasons in plain words -------------------------------------------------

def _audit_text(tmp_path, name: str, text: str) -> dict:
    (tmp_path / name).write_text(text, encoding="utf-8")
    return _by_name(ba.audit_dir([tmp_path]))[name]


def test_two_card_combo_names_both_cards(tmp_path):
    f = _audit_text(tmp_path, "[USER] Blood [B3].dck", _with_cards(
        MIKU_BATCH1, ["Exquisite Blood", "Sanguine Bond"]))
    assert f["contradicted"] and f["floor"] == 4
    assert any(r.startswith("two-card combo ") and "Exquisite Blood" in r
               and "Sanguine Bond" in r and r.endswith("floors at 4")
               for r in f["reasons"])


def test_game_changer_count_over_bracket_four(tmp_path):
    extra = ["Rhystic Study", "Cyclonic Rift", "Smothering Tithe",
             "Demonic Tutor", "Vampiric Tutor"]
    f = _audit_text(tmp_path, "[USER] Pile [B4].dck",
                    _with_cards(MIKU_CURRENT, extra))
    assert f["contradicted"] and f["floor"] == 5
    assert any(r.startswith("8 Game Changers exceeds Bracket 4's six")
               for r in f["reasons"])


def test_two_extra_turn_cards(tmp_path):
    f = _audit_text(tmp_path, "[USER] Turns [B3].dck", _with_cards(
        MIKU_BATCH1, ["Time Warp", "Temporal Manipulation"]))
    assert f["contradicted"]
    assert any(r.startswith("2 extra-turn cards (Time Warp; Temporal "
                            "Manipulation)") or
               r.startswith("2 extra-turn cards (Temporal Manipulation; "
                            "Time Warp)") for r in f["reasons"])


def test_mass_land_denial_and_too_much_fast_mana_at_bracket_four(tmp_path):
    f = _audit_text(tmp_path, "[USER] Mean [B4].dck", _with_cards(
        MIKU_CURRENT, ["Armageddon", "Mana Vault", "Chrome Mox",
                       "Ancient Tomb"]))
    assert f["floor"] == 5
    # 2026-12-26: the line also says what the card's text does (the rule
    # shape from bracket_card_rules), so the reader sees why it counts.
    assert any("mass land denial (Armageddon: destroys, exiles, bounces or "
               "takes all lands) - only Bracket 5 allows it" == r
               for r in f["reasons"])
    assert any(r.startswith("4 Permanent Fast Mana Game Changers exceeds "
                            "Bracket 4's three") for r in f["reasons"])


def test_game_changer_in_a_bracket_two_deck(tmp_path):
    f = _audit_text(tmp_path, "[USER] Casual [B2].dck", MIKU_BATCH1)
    assert f["contradicted"] and f["floor"] == 3
    assert f["reasons"] == [
        "2 Game Changers (Aura Shards; Seedborn Muse) - Bracket 2 allows none"]


def test_same_list_tagged_bracket_four_is_not_listed(tmp_path):
    f = _audit_text(tmp_path, "[USER] Miku Current [B4].dck", MIKU_CURRENT)
    assert f["state"] == "ok" and not f["contradicted"]


def test_untagged_and_stub_decks_are_reported_not_accused(tmp_path):
    (tmp_path / "No Tag.dck").write_text(MIKU_CURRENT, encoding="utf-8")
    (tmp_path / "[USER] Stub [B4].dck").write_text(
        "[Commander]\n1 Forest\n[Main]\n1 Forest\n", encoding="utf-8")
    report = ba.audit_dir([tmp_path])
    assert report["contradicted"] == []
    assert report["untagged"] == 1
    stub = _by_name(report)["[USER] Stub [B4].dck"]
    # The estimator's own "insufficient signal" state is passed through.
    assert stub["mismatch_level"] == "low_signal"
    assert "insufficient signal" in stub["estimate_note"]
    assert report["insufficient_signal"] == 1


# --- offline, and honest about it -------------------------------------------

def test_offline_run_says_what_it_could_not_check(tmp_path, monkeypatch):
    from commander_builder import game_changers as gc

    monkeypatch.setattr(gc, "CACHE_PATH", tmp_path / "no-cache.json")
    report = ba.audit_dir([MIKU_DIR])  # network_block is autouse
    assert report["online"] is False
    assert report["unchecked"] == [
        "Game Changers: no trusted local cache - the bundled list was used (to refresh it, "
        "with internet:  python -m commander_builder.game_changers --refresh)"]
    text = ba.format_text(report)
    assert "offline (local caches only)" in text
    assert "not checked: Game Changers" in text


def test_offline_pin_is_restored_afterwards():
    from commander_builder import game_changers as gc

    sentinel = (0.0, frozenset({"x"}), 1.0)
    gc._MEMO = sentinel
    with ba.offline_game_changers():
        assert gc._MEMO is not sentinel
    assert gc._MEMO is sentinel


# --- CLI ---------------------------------------------------------------------

def test_cli_text_and_json(capsys):
    assert ba.main(["--deck-dir", str(MIKU_DIR)]) == 0
    text = capsys.readouterr().out
    assert "[USER] Miku Current [B3].dck" in text
    assert "declares B3, rules floor B4; estimates B4 (high confidence)" in text
    assert f"      - {CRADLE}" in text
    assert "Batch1" not in text
    assert "nothing is written, renamed or retagged" in text

    assert ba.main(["--deck-dir", str(MIKU_DIR), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["rules_as_of"] == "2026-12-14"
    assert [f["deck"] for f in payload["contradicted"]] == [
        "[USER] Miku Current [B3].dck"]
    assert payload["decks_scanned"] == 3


def test_cli_missing_directory_is_an_error(tmp_path, capsys):
    assert ba.main(["--deck-dir", str(tmp_path / "nope")]) == 2
    assert "deck directory not found" in capsys.readouterr().out


def test_umbrella_cli_knows_the_command():
    cmd = {c.name: c for c in cli.COMMANDS}["bracket-audit"]
    assert cmd.script == "commander-bracket-audit"
    assert cmd.target == "bracket_audit:main"


def test_audit_never_writes(tmp_path):
    for name, text in (("[USER] A [B3].dck", MIKU_CURRENT),
                       ("[USER] B [B3].dck", MIKU_BATCH1)):
        (tmp_path / name).write_text(text, encoding="utf-8")
    before = _snapshot(tmp_path)
    ba.main(["--deck-dir", str(tmp_path), "--json"])
    assert _snapshot(tmp_path) == before


# --- a failed check is "not checked", never "ok" (2026-12-28) ----------------

def _write_miku(tmp_path):
    for name, text in (("[USER] Current [B3].dck", MIKU_CURRENT),
                       ("[USER] Batch1 [B3].dck", MIKU_BATCH1)):
        (tmp_path / name).write_text(text, encoding="utf-8")


def test_a_failed_combo_check_marks_the_deck_not_checked(tmp_path, monkeypatch):
    from commander_builder import combo_detection
    _write_miku(tmp_path)
    assert _by_name(ba.audit_dir([tmp_path]))["[USER] Batch1 [B3].dck"]["state"] == "ok"

    def boom(*_a, **_kw):
        raise RuntimeError("combo list unreadable")

    monkeypatch.setattr(combo_detection, "detect_combos_in_deck", boom)
    report = ba.audit_dir([tmp_path])
    found = _by_name(report)
    batch1 = found["[USER] Batch1 [B3].dck"]
    assert batch1["state"] == "not_checked" and not batch1["contradicted"]
    assert batch1["errors"] == ["combo check failed (RuntimeError: combo list unreadable)"]
    # A rule that did run still lists the deck (Gaea's Cradle in a B3 deck).
    current = found["[USER] Current [B3].dck"]
    assert current["state"] == "contradicted" and current["errors"]
    assert [f["deck"] for f in report["not_checked"]] == ["[USER] Batch1 [B3].dck"]

    text = ba.format_text(report)
    assert "Not checked (a rule check failed" in text
    assert "      - combo check failed (RuntimeError: combo list unreadable)" in text
    assert "not checked: 1" in text
    assert not any(ch in text for ch in "\u2014\u2013\u2018\u2019\u201c\u201d")


def test_a_failed_estimator_marks_the_deck_not_checked(tmp_path, monkeypatch):
    from commander_builder import bracket_estimator as be
    _write_miku(tmp_path)

    def boom(*_a, **_kw):
        raise ValueError("broken weights")

    monkeypatch.setattr(be, "_estimate_bracket_inner", boom)
    report = ba.audit_dir([tmp_path])
    assert report["contradicted"] == []
    assert sorted(f["state"] for f in report["findings"]) == ["not_checked", "not_checked"]
    text = ba.format_text(report)
    assert "No tagged deck breaks its declared bracket's rules." not in text
    assert "2 deck(s) were NOT checked" in text
    assert "estimator failed (ValueError: broken weights)" in text


def test_a_clean_run_has_no_not_checked_section():
    report = ba.audit_dir([MIKU_DIR])
    assert report["not_checked"] == []
    assert all(f["errors"] == [] for f in report["findings"])
    assert "Not checked (a rule check failed" not in ba.format_text(report)
