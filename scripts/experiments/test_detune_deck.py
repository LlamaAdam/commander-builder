"""Tests for scripts/detune_deck.py -- the deck-weakening tool used to
manufacture positive ('kept') FP-002 training examples.

Pure-logic tests (no Forge, no DB). load_game_changers is mocked so the
tests are offline-deterministic and don't depend on the WotC cache.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import detune_deck  # noqa: E402


_DECK = """[metadata]
Name=T
[Commander]
1 Cmdr|S|1
[Main]
1 Sol Ring|C|1
1 Cyclonic Rift|C|2
1 Lightning Bolt|C|3
1 Random Creature|C|4
9 Forest|J|1
9 Island|J|2
"""


def _main_total(text: str) -> int:
    total, in_main = 0, False
    for ln in text.splitlines():
        s = ln.strip()
        if s.lower() == "[main]":
            in_main = True
            continue
        if s.startswith("["):
            in_main = False
            continue
        if in_main and s:
            m = re.match(r"^(\d+)\s", s)
            total += int(m.group(1)) if m else 1
    return total


def test_detune_preserves_card_count(monkeypatch):
    monkeypatch.setattr(detune_deck, "load_game_changers",
                        lambda: {"Sol Ring", "Cyclonic Rift"})
    before = _main_total(_DECK)  # 1+1+1+1+9+9 = 22
    out, removed, added = detune_deck.detune(_DECK, n=2, seed=1)
    assert len(removed) == 2 and added == 2
    assert _main_total(out) == before  # remove N cards, add N basics


def test_detune_removes_game_changers_first(monkeypatch):
    monkeypatch.setattr(detune_deck, "load_game_changers",
                        lambda: {"Sol Ring", "Cyclonic Rift"})
    _out, removed, _added = detune_deck.detune(_DECK, n=2, seed=7)
    # Both game-changers are removed before any non-GC card.
    assert set(removed) == {"Sol Ring", "Cyclonic Rift"}


def test_detune_is_seeded_deterministic(monkeypatch):
    monkeypatch.setattr(detune_deck, "load_game_changers", lambda: set())
    _o1, r1, _ = detune_deck.detune(_DECK, n=2, seed=42)
    _o2, r2, _ = detune_deck.detune(_DECK, n=2, seed=42)
    assert r1 == r2


def test_detune_never_removes_basics(monkeypatch):
    monkeypatch.setattr(detune_deck, "load_game_changers", lambda: set())
    _out, removed, _added = detune_deck.detune(_DECK, n=3, seed=3)
    assert not ({"Forest", "Island"} & set(removed))


def test_detune_no_basics_does_not_raise(monkeypatch):
    # No-basics decks used to raise "no basics to pad with"; the Wastes
    # fallback (commit 10220b8) lets them detune instead of crashing —
    # padding (when needed) uses colorless Wastes, legal under any
    # color identity.
    monkeypatch.setattr(detune_deck, "load_game_changers", lambda: set())
    no_basics = "[Main]\n1 Sol Ring|C|1\n1 Lightning Bolt|C|2\n"
    out = detune_deck.detune(no_basics, n=1, seed=1)
    deck_text = out[0]  # detune returns (deck_text, cuts, n)
    assert "Wastes" in deck_text  # padded with colorless Wastes, not raised


# -- 2027-01-01: real lists, both printing tails, seed, bounds, write guard --

_FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
#: A real list of the owner's: "|SET|NUM" tails, basics, double-faced cards.
_GOBBY = (_FIXTURES / "green_gobby_b4_2026-12-28.dck").read_text(encoding="utf-8")
_DFC = "Birgi, God of Storytelling // Harnfel, Horn of Bounty"


def _paren_tails(text: str) -> str:
    """The same list as a Moxfield text export writes it: 'N Name (SET) NUM'."""
    return re.sub(r"^(\d+ [^|\r\n]+)\|([^|\r\n]+)\|([^|\r\n]+)$", r"\1 (\2) \3",
                  text, flags=re.MULTILINE)


def _basic_names(text: str) -> set[str]:
    return {detune_deck._card_name(ln) for ln in text.splitlines()
            if ln[:1].isdigit() and detune_deck._is_basic(detune_deck._card_name(ln))}


def test_paren_printing_tails_pad_the_decks_own_basics_not_wastes(monkeypatch):
    monkeypatch.setattr(detune_deck, "load_game_changers", lambda: set())
    deck = _paren_tails(_GOBBY)
    assert "(UST) 213" in deck and "|UST|" not in deck      # the conversion took
    basics = _basic_names(deck)
    assert basics and "Wastes" not in basics
    out, removed, added = detune_deck.detune(deck, n=6, seed=1)
    assert added == 6 and len(removed) == 6
    assert "Wastes" not in out
    assert _main_total(out) == _main_total(deck)
    # a removed name is the card name, without the printing
    assert not any("(" in name or "|" in name for name in removed)


def test_nothing_removed_adds_no_wastes_line(monkeypatch):
    monkeypatch.setattr(detune_deck, "load_game_changers", lambda: set())
    no_basics = "\n".join(ln for ln in _GOBBY.splitlines()
                          if not detune_deck._is_basic(detune_deck._card_name(ln))) + "\n"
    out, removed, added = detune_deck.detune(no_basics, n=0, seed=1)
    assert removed == [] and added == 0
    assert "Wastes" not in out and out == no_basics
    assert detune_deck.read_seed(out) is None               # nothing was made


def test_double_faced_game_changer_is_matched_by_its_front_face(monkeypatch):
    assert _DFC in _GOBBY
    monkeypatch.setattr(detune_deck, "load_game_changers",
                        lambda: {"Birgi, God of Storytelling"})
    _out, removed, _added = detune_deck.detune(_GOBBY, n=1, seed=5)
    assert removed == [_DFC]


def test_seed_is_written_and_gives_the_same_list_again(monkeypatch):
    monkeypatch.setattr(detune_deck, "load_game_changers", lambda: set())
    out1, removed1, _ = detune_deck.detune(_GOBBY, n=3, seed=7)
    out2, removed2, _ = detune_deck.detune(_GOBBY, n=3, seed=7)
    assert out1 == out2 and removed1 == removed2
    assert detune_deck.read_seed(out1) == "7;n=3"
    assert "BasicsPadded=3" in out1
    # without a seed one is drawn, written, and reproduces the list
    out3, removed3, _ = detune_deck.detune(_GOBBY, n=3)
    seed = int(detune_deck.read_seed(out3).split(";")[0])
    assert detune_deck.detune(_GOBBY, n=3, seed=seed)[1] == removed3


def test_n_is_bounded_inside_the_function(monkeypatch):
    monkeypatch.setattr(detune_deck, "load_game_changers", lambda: set())
    with pytest.raises(ValueError, match="more than"):
        detune_deck.detune(_GOBBY, n=detune_deck.MAX_REMOVED + 1, seed=1)
    with pytest.raises(ValueError):
        detune_deck.detune(_GOBBY, n=-1, seed=1)
    _out, removed, _ = detune_deck.detune(_GOBBY, n=detune_deck.MAX_REMOVED + 1,
                                           seed=1, allow_large=True)
    assert len(removed) == detune_deck.MAX_REMOVED + 1


def test_write_detuned_refuses_a_deck_name_and_an_existing_file(tmp_path):
    with pytest.raises(ValueError, match="-detune"):
        detune_deck.write_detuned(tmp_path / "[USER] Gobby v2 [B4].dck", "x")
    assert list(tmp_path.iterdir()) == []
    existing = tmp_path / "[USER] Gobby-detune v2 [B4].dck"
    existing.write_bytes(b"the owner's file\r\n")
    with pytest.raises(FileExistsError):
        detune_deck.write_detuned(existing, "replacement")
    assert existing.read_bytes() == b"the owner's file\r\n"
    fresh = tmp_path / "[USER] Gobby-detune [B4].dck"
    detune_deck.write_detuned(fresh, "a\nb\n")
    assert fresh.read_bytes() == b"a\nb\n"


def test_main_reports_the_seed_and_never_replaces_a_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(detune_deck, "load_game_changers", lambda: set())
    src = tmp_path / "src.dck"
    src.write_text(_GOBBY, encoding="utf-8")
    out = tmp_path / "gobby-detune [B4].dck"
    assert detune_deck.main([str(src), "--out", str(out), "-n", "2", "--seed", "11"]) == 0
    assert "seed 11" in capsys.readouterr().out
    written = out.read_bytes()
    assert b"DetuneSeed=11;n=2" in written
    assert detune_deck.main([str(src), "--out", str(out), "-n", "2"]) == 2
    assert out.read_bytes() == written
    assert detune_deck.main([str(src), "--out", str(tmp_path / "x-detune.dck"),
                             "-n", "40"]) == 2
    assert not (tmp_path / "x-detune.dck").exists()
