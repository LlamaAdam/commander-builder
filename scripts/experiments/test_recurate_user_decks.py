"""recurate_user_decks: dry run by default, and it never takes its own
output (a `` vN `` file) as a base. The curator is monkeypatched: no model
call, no network. Deck bytes are a real fixture list."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import recurate_user_decks  # noqa: E402

_FIXTURE = (Path(__file__).resolve().parents[2] / "tests" / "fixtures"
            / "miku_current_2026-12-19.dck").read_bytes()

_NAMES = [
    "[USER] Miku [B3].dck",                 # the base
    "[USER] Miku v2 [B3].dck",
    "[USER] Miku v3 [B3].dck",
    "[USER] Miku v12 [B3].dck",
    "[USER] Miku-detune [B3].dck",
    "[USER] SPDET Miku [B3].dck",
    "[USER] POP Miku [B3].dck",
    "[REF] Other [B3].dck",
]


@pytest.fixture
def deck_dir(tmp_path):
    for name in _NAMES:
        (tmp_path / name).write_bytes(_FIXTURE)
    return tmp_path


@pytest.fixture
def calls(monkeypatch):
    seen: list[list[str]] = []
    monkeypatch.setattr(recurate_user_decks, "auto_curate_main",
                        lambda argv: seen.append(argv) or 0)
    return seen


def test_only_the_unversioned_user_deck_is_a_base(deck_dir):
    assert [p.name for p in recurate_user_decks.base_decks(deck_dir)] == ["[USER] Miku [B3].dck"]


def test_bare_run_lists_and_curates_nothing(deck_dir, calls, capsys):
    before = {p.name: p.read_bytes() for p in deck_dir.iterdir()}
    assert recurate_user_decks.main(["--deck-dir", str(deck_dir)]) == 0
    out = capsys.readouterr().out
    assert calls == []
    assert "dry run" in out and "would curate: [USER] Miku [B3].dck (B3)" in out
    assert "would curate 1 deck(s)" in out
    assert {p.name: p.read_bytes() for p in deck_dir.iterdir()} == before


def test_apply_curates_the_base_once_and_no_version(deck_dir, calls):
    assert recurate_user_decks.main(["polish", "--apply", "--deck-dir", str(deck_dir)]) == 0
    assert calls == [[str(deck_dir / "[USER] Miku [B3].dck"),
                      "--bracket", "3", "--mode", "polish", "--no-log"]]


def test_a_failed_curate_is_not_reported_as_success(deck_dir, monkeypatch):
    monkeypatch.setattr(recurate_user_decks, "auto_curate_main", lambda argv: 1)
    assert recurate_user_decks.main(["--apply", "--deck-dir", str(deck_dir)]) == 1


def test_missing_deck_dir_is_an_error(tmp_path, calls):
    assert recurate_user_decks.main(["--apply", "--deck-dir", str(tmp_path / "nope")]) == 2
    assert calls == []
