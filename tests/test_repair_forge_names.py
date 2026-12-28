"""commander-repair-forge-names (2026-12-28): the owner's real deck file,
byte for byte, and real card data."""
import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest

from commander_builder import repair_forge_names as repair
from commander_builder.dck_utils import backup_path
from commander_builder.oracle_file import lookup_from_files

REPO = Path(__file__).resolve().parents[1]
FIX = Path(__file__).parent / "fixtures"
GOBBY = FIX / "green_gobby_b4_2026-12-28.dck"
NAME = "[USER] Green Gobby [B4].dck"

OLD_1 = b"1 Norman Osborn // Green Goblin|SPM|39\r\n"
NEW_1 = b"1 Norman Osborn|SPM|39\r\n"
OLD_2 = b"1 Birgi, God of Storytelling // Harnfel, Horn of Bounty|KHM|123\r\n"
NEW_2 = b"1 Birgi, God of Storytelling|KHM|123\r\n"


@pytest.fixture(scope="module")
def lookup():
    return lookup_from_files([FIX / "oracle_forge_names_2026-12-28.json"])


@pytest.fixture
def deck_dir(tmp_path):
    d = tmp_path / "decks"
    d.mkdir()
    (d / NAME).write_bytes(GOBBY.read_bytes())
    return d


def test_fixture_is_the_owners_file_with_crlf():
    raw = GOBBY.read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n") == 105
    assert OLD_1 in raw and OLD_2 in raw


def test_dry_run_lists_lines_and_writes_nothing(deck_dir, lookup, capsys):
    assert repair.main([str(deck_dir)], lookup=lookup) == 0
    out = capsys.readouterr().out
    assert "dry run (nothing written; --apply to write)" in out
    assert f"{NAME}: 2 line(s)" in out
    assert ("    1 Norman Osborn // Green Goblin|SPM|39  ->  "
            "1 Norman Osborn|SPM|39") in out
    assert ("    1 Birgi, God of Storytelling // Harnfel, Horn of Bounty|KHM|123"
            "  ->  1 Birgi, God of Storytelling|KHM|123") in out
    assert "would repair 2 line(s) in 1 deck(s)" in out
    assert "unresolved: none" in out
    assert (deck_dir / NAME).read_bytes() == GOBBY.read_bytes()
    assert sorted(p.name for p in deck_dir.iterdir()) == [NAME]


def test_apply_changes_only_the_two_lines_byte_for_byte(deck_dir, lookup, capsys):
    assert repair.main(["--deck-dir", str(deck_dir), "--apply"], lookup=lookup) == 0
    out = capsys.readouterr().out
    assert f"original kept as {NAME}.bak" in out
    assert "repaired 2 line(s) in 1 deck(s)" in out
    raw = GOBBY.read_bytes()
    assert (deck_dir / NAME).read_bytes() == \
        raw.replace(OLD_1, NEW_1).replace(OLD_2, NEW_2)
    assert (deck_dir / (NAME + ".bak")).read_bytes() == raw
    # nothing left: a second run changes and backs up nothing
    assert repair.main([str(deck_dir), "--apply"], lookup=lookup) == 0
    assert "repaired 0 line(s) in 0 deck(s)" in capsys.readouterr().out
    assert sorted(p.name for p in deck_dir.iterdir()) == [NAME, NAME + ".bak"]


def test_existing_bak_is_never_overwritten(deck_dir, lookup):
    first = deck_dir / (NAME + ".bak")
    first.write_bytes(b"an earlier backup")
    assert repair.main([str(deck_dir), "--apply"], lookup=lookup) == 0
    assert first.read_bytes() == b"an earlier backup"
    others = [p for p in deck_dir.iterdir()
              if p.name.startswith(NAME + ".bak.")]
    assert len(others) == 1
    assert others[0].read_bytes() == GOBBY.read_bytes()


def test_backup_path_convention_is_the_swap_scripts(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "apply_bracket_swaps_bak", REPO / "scripts" / "apply_bracket_swaps.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.backup_path is backup_path
    deck = tmp_path / "d.dck"
    deck.write_text("x", encoding="utf-8")
    assert backup_path(deck).name == "d.dck.bak"
    (tmp_path / "d.dck.bak").write_text("x", encoding="utf-8")
    now = datetime(2026, 12, 28, 9, 30, 5, tzinfo=timezone.utc)
    assert backup_path(deck, now=now).name == "d.dck.bak.20261228T093005Z"


def test_lf_file_metadata_comments_and_split_cards_stay(tmp_path, lookup):
    d = tmp_path / "decks"
    d.mkdir()
    body = ("[metadata]\nName=Split // Test\nProtect=Fire // Ice\n[Commander]\n"
            "1 Norman Osborn // Green Goblin+|SPM|39\n[Main]\n"
            "1 Fire // Ice|MH2|290\n1 Commit // Memory\n"
            "1 Bottomless Pool // Locker Room|DSK|43\n"
            "# 1 Valakut Awakening // Valakut Stoneforge\n"
            "2 Virtue of Courage // Embereth Blaze|WOE|157\n"
            "1 Erayo, Soratami Ascendant // Erayo's Essence\n"
            "96 Island")                       # no newline at end of file
    (d / "t.dck").write_bytes(body.encode("utf-8"))
    assert repair.main([str(d), "--apply"], lookup=lookup) == 0
    assert (d / "t.dck").read_bytes().decode("utf-8") == body.replace(
        "1 Norman Osborn // Green Goblin+|SPM|39", "1 Norman Osborn+|SPM|39"
    ).replace(
        "2 Virtue of Courage // Embereth Blaze|WOE|157",
        "2 Virtue of Courage|WOE|157"
    ).replace(
        "1 Erayo, Soratami Ascendant // Erayo's Essence",
        "1 Erayo, Soratami Ascendant")


def test_probe_decks_and_backups_are_skipped(deck_dir, lookup, capsys):
    probe = deck_dir / "[USER] Green Gobby TMP-PROBE-123 [B4].dck"
    probe.write_bytes(GOBBY.read_bytes())
    stale = deck_dir / (NAME + ".bak")
    stale.write_bytes(GOBBY.read_bytes())
    assert repair.main([str(deck_dir), "--apply"], lookup=lookup) == 0
    out = capsys.readouterr().out
    assert "TMP-PROBE" not in out
    assert "looked at 1 deck file(s)" in out
    assert probe.read_bytes() == GOBBY.read_bytes()
    assert stale.read_bytes() == GOBBY.read_bytes()


def test_unresolved_names_are_reported_and_left(deck_dir, capsys):
    """No card data at all (tests/conftest.py: empty cache): nothing is
    guessed, nothing is written, and the exit code says so."""
    assert repair.main([str(deck_dir), "--apply"]) == 1
    out = capsys.readouterr().out
    assert "repaired 0 line(s) in 0 deck(s)" in out
    assert "unresolved: 2 two-part name(s)" in out
    assert f"    Norman Osborn // Green Goblin  ({NAME})" in out
    assert (deck_dir / NAME).read_bytes() == GOBBY.read_bytes()
    assert sorted(p.name for p in deck_dir.iterdir()) == [NAME]


def test_subfolders_only_with_recursive(deck_dir, lookup, capsys):
    sub = deck_dir / "_padded_v2"
    sub.mkdir()
    (sub / "x.dck").write_bytes(GOBBY.read_bytes())
    pools = deck_dir / "_pools"
    pools.mkdir()
    (pools / "B4.json").write_text('{"decks": ["' + NAME + '"]}', encoding="utf-8")
    assert repair.main([str(deck_dir)], lookup=lookup) == 0
    assert "looked at 1 deck file(s)" in capsys.readouterr().out
    assert repair.main([str(deck_dir), "--recursive", "--apply"], lookup=lookup) == 0
    out = capsys.readouterr().out
    assert "looked at 2 deck file(s)" in out and "x.dck: 2 line(s)" in out
    assert OLD_1 not in (sub / "x.dck").read_bytes()
    assert (pools / "B4.json").read_text(encoding="utf-8") == \
        '{"decks": ["' + NAME + '"]}'


def test_file_that_is_not_utf8_is_named_and_left(tmp_path, lookup, capsys):
    d = tmp_path / "decks"
    d.mkdir()
    raw = b"[Main]\n1 Lim-D\xfbl's Vault\n1 Norman Osborn // Green Goblin\n"
    (d / "bad.dck").write_bytes(raw)
    assert repair.main([str(d), "--apply"], lookup=lookup) == 1
    out = capsys.readouterr().out
    assert "SKIPPED: not valid UTF-8" in out
    assert (d / "bad.dck").read_bytes() == raw


def test_missing_folder_is_exit_2(tmp_path, capsys):
    assert repair.main([str(tmp_path / "nope")]) == 2
    assert "deck directory not found" in capsys.readouterr().err


def test_script_and_console_entry_point_at_the_same_main():
    spec = importlib.util.spec_from_file_location(
        "repair_dck_forge_names", REPO / "scripts" / "repair_dck_forge_names.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main is repair.main
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    assert ('commander-repair-forge-names = '
            '"commander_builder.repair_forge_names:main"') in pyproject
