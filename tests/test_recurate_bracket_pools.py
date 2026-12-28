"""``scripts/recurate_bracket_pools.py`` (owner decision BR-D3, 2026-12-20).

Synthetic pool JSONs built from the real Miku fixture lists (the over-limit
Bracket 4 deck is the real "Miku Current" list plus real Game Changers —
no fixture deck breaks the new Bracket 4 on its own).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import recurate_bracket_pools as rbp  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
MIKU_CURRENT = (FIXTURES / "miku_current_2026-12-19.dck").read_text("utf-8")
MIKU_BATCH1 = (FIXTURES / "miku_batch1_2026-12-19.dck").read_text("utf-8")
OVER_B4 = MIKU_CURRENT.rstrip("\n") + "\n" + "".join(
    f"1 {c}\n" for c in ("Rhystic Study", "Cyclonic Rift", "Smothering Tithe",
                         "Demonic Tutor", "Vampiric Tutor"))

CRADLE_3 = "Cradle Deck [B3].dck"      # Gaea's Cradle: floor 4
FINE_3 = "Fine Deck [B3].dck"          # floor 3
FINE_3B = "Other Fine [B3].dck"
FINE_4 = "Fine Four [B4].dck"          # floor 4, fits Bracket 4
OVER_4 = "Old Optimized [B4].dck"      # 8 Game Changers: floor 5
NOW = datetime(2026, 12, 20, 15, 0, 0, tzinfo=timezone.utc)


def _pool(bracket: int, a: list[str], b: list[str]) -> dict:
    return {"bracket": bracket, "created_at": "2026-09-01T00:00:00+00:00",
            "pool_a": a, "pool_b": b,
            "scores": [{"filename": n, "wins": 3, "games_played": 9}
                       for n in a + b],
            "rejected": []}


@pytest.fixture
def decks(tmp_path) -> Path:
    deck_dir = tmp_path / "commander"
    pool_dir = deck_dir / "_pools"
    pool_dir.mkdir(parents=True)
    for name, text in ((CRADLE_3, MIKU_CURRENT), (FINE_3, MIKU_BATCH1),
                       (FINE_3B, MIKU_BATCH1), (FINE_4, MIKU_CURRENT),
                       (OVER_4, OVER_B4),
                       ("[REF] Popular [B3].dck", MIKU_CURRENT),
                       ("[PREMADE] Precon [B3].dck", MIKU_BATCH1)):
        (deck_dir / name).write_text(text, encoding="utf-8")
    (pool_dir / "B3.json").write_text(json.dumps(_pool(
        3, [CRADLE_3, FINE_3], [FINE_3B, "Gone Missing [B3].dck"])), "utf-8")
    (pool_dir / "B4.json").write_text(json.dumps(_pool(
        4, [FINE_4, OVER_4], [])), "utf-8")
    (pool_dir / "B4_analysis.json").write_text('{"bracket": 4, "pods": []}', "utf-8")
    return deck_dir


def _files(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def test_plan_proposes_moves_with_reasons(decks):
    summary = rbp.plan(decks, decks / "_pools")
    moves = {m["deck"]: m for m in summary["moves"]}
    assert set(moves) == {CRADLE_3, OVER_4}
    cradle = moves[CRADLE_3]
    assert (cradle["from"], cradle["to"]) == (3, 4)
    assert cradle["reasons"] == [
        "Gaea's Cradle is Permanent Fast Mana - not allowed in Bracket 3"]
    assert cradle["target_pool_exists"] is True
    over = moves[OVER_4]
    assert (over["from"], over["to"]) == (4, 5)
    assert any(r.startswith("8 Game Changers exceeds Bracket 4's six")
               for r in over["reasons"])
    # No B5.json in this deck dir: said, not invented.
    assert over["target_pool_exists"] is False
    assert summary["kept"] == 3
    assert summary["unchecked"] == [{
        "deck": "Gone Missing [B3].dck", "pool": 3,
        "why": "deck file not found in the deck directory — left in its pool"}]
    assert summary["sizes_after"] == {3: 3, 4: 2}


def test_reference_sets_are_reported_only(decks):
    summary = rbp.plan(decks, decks / "_pools")
    assert [r["deck"] for r in summary["reference"]] == ["[REF] Popular [B3].dck"]
    assert summary["reference"][0]["floor"] == 4


def test_dry_run_is_the_default_and_writes_nothing(decks, capsys):
    before = _files(decks)
    assert rbp.main(["--deck-dir", str(decks)]) == 0
    out = capsys.readouterr().out
    assert _files(decks) == before
    assert "DRY-RUN (pass --apply to write)" in out
    assert f"{CRADLE_3}\n    B3 pool -> B4 pool" in out
    assert "Gaea's Cradle is Permanent Fast Mana" in out
    assert "no B5.json on disk: the deck only LEAVES B4" in out
    assert "commander-curate --bracket 5" in out
    assert "NOT CHECKED: Gone Missing [B3].dck" in out
    assert "WARNING: below the 3 opponents" in out  # B4 after: 2 decks
    assert "report only, nothing is changed: 1 deck(s)" in out


def test_apply_rewrites_only_pool_membership_with_backups(decks):
    pool_dir = decks / "_pools"
    before = _files(decks)
    summary = rbp.apply(rbp.plan(decks, pool_dir), pool_dir, now=NOW)
    after = _files(decks)

    b3 = json.loads(after["_pools/B3.json"])
    b4 = json.loads(after["_pools/B4.json"])
    assert b3["pool_a"] == [FINE_3]
    assert b3["pool_b"] == [FINE_3B, "Gone Missing [B3].dck"]
    # Cradle joined the shorter Bracket 4 slice; the over-limit deck left.
    assert b4["pool_a"] == [FINE_4] and b4["pool_b"] == [CRADLE_3]
    # Measured records are left exactly as they were.
    old3, old4 = (json.loads(before[f"_pools/B{n}.json"]) for n in (3, 4))
    assert b3["scores"] == old3["scores"] and b4["scores"] == old4["scores"]
    assert [(e["deck"], e["from"], e["to"], e["joined_target_pool"])
            for e in b3["recurated"]] == [(CRADLE_3, 3, 4, True)]
    assert [(e["deck"], e["from"], e["to"], e["joined_target_pool"])
            for e in b4["recurated"]] == [
        (CRADLE_3, 3, 4, True), (OVER_4, 4, 5, False)]
    assert b4["recurated"][0]["rules_as_of"] == "2026-12-14"

    # Backups hold the old bytes, beside the pools.
    for n in (3, 4):
        name = f"_pools/B{n}.json.bak-20261220T150000Z"
        assert after[name] == before[f"_pools/B{n}.json"]
    assert sorted(Path(b).name for b in summary["backups"]) == [
        "B3.json.bak-20261220T150000Z", "B4.json.bak-20261220T150000Z"]

    # Nothing else changed: no deck renamed or edited, no B5.json created,
    # the analysis file untouched, no temp files left behind.
    changed = {k for k in after if before.get(k) != after[k]}
    assert changed == {"_pools/B3.json", "_pools/B4.json",
                       "_pools/B3.json.bak-20261220T150000Z",
                       "_pools/B4.json.bak-20261220T150000Z"}
    assert set(before) <= set(after)


def test_apply_is_idempotent(decks, capsys):
    assert rbp.main(["--deck-dir", str(decks), "--apply"]) == 0
    first = _files(decks)
    assert "APPLIED" in capsys.readouterr().out
    assert rbp.main(["--deck-dir", str(decks), "--apply"]) == 0
    assert _files(decks) == first  # nothing to move: no new backup either
    assert "to move: 0" in capsys.readouterr().out


def test_over_limit_bracket_four_deck_joins_an_existing_bracket_five_pool(decks):
    pool_dir = decks / "_pools"
    (decks / "Turbo [B5].dck").write_text(OVER_B4, encoding="utf-8")
    (pool_dir / "B5.json").write_text(
        json.dumps(_pool(5, ["Turbo [B5].dck"], [])), "utf-8")
    summary = rbp.apply(rbp.plan(decks, pool_dir), pool_dir, now=NOW)
    b5 = json.loads((pool_dir / "B5.json").read_text("utf-8"))
    assert b5["pool_a"] == ["Turbo [B5].dck"] and b5["pool_b"] == [OVER_4]
    assert summary["sizes_after"][5] == 2
    assert (pool_dir / "B5.json.bak-20261220T150000Z").is_file()


def test_missing_pool_directory_is_an_error(tmp_path, capsys):
    assert rbp.main(["--deck-dir", str(tmp_path)]) == 2
    assert "pool directory not found" in capsys.readouterr().err


def test_json_output(decks, capsys):
    assert rbp.main(["--deck-dir", str(decks), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["applied"] is False and len(payload["moves"]) == 2
