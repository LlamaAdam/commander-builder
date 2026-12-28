"""Temporary probe decks (``TMP-PROBE-<pid>``) never reach a deck list.

A search / bandit probe is a throwaway copy of a deck written beside it
in the decks folder (``proposer.probe_path_for``). A run that crashes
leaves the file behind. Every lister goes through
``dck_utils.list_deck_files`` so none of them shows a probe, and stale
probes are swept.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

DECK_TEXT = "[metadata]\nName=x\n[Commander]\n1 Atraxa, Praetors' Voice\n[Main]\n1 Sol Ring\n"
REAL = "[USER] Foo [B3].dck"
PROBE = "[USER] Foo TMP-PROBE-4242 [B3].dck"
POOL_PROBE = "Filler TMP-PROBE-17 [B3].dck"


def _decks(tmp_path: Path) -> Path:
    for name in (REAL, PROBE, POOL_PROBE, "Filler [B3].dck"):
        (tmp_path / name).write_text(DECK_TEXT, encoding="utf-8")
    return tmp_path


def test_probe_name_helper_matches_what_the_proposer_writes(tmp_path):
    from commander_builder import dck_utils
    from commander_builder.proposer import PROBE_TAG, is_probe_path, probe_path_for

    assert PROBE_TAG == dck_utils.PROBE_TAG
    probe = probe_path_for(tmp_path / REAL)
    assert dck_utils.is_probe_name(probe.name)
    assert is_probe_path(probe)
    assert not dck_utils.is_probe_name(REAL)
    # A deck whose own name merely mentions the words is still a deck.
    assert not dck_utils.is_probe_name("[USER] TMP-PROBE fan deck [B3].dck")


def test_list_deck_files_is_sorted_and_skips_probes(tmp_path):
    from commander_builder.dck_utils import list_deck_files

    _decks(tmp_path)
    listed = list_deck_files(tmp_path)
    assert listed == sorted(listed)
    assert {p.name for p in listed} == {"Filler [B3].dck", REAL}
    assert [p.name for p in list_deck_files(tmp_path, "[[]USER[]]*.dck")] == [REAL]
    assert list_deck_files(tmp_path / "missing") == []


def test_web_deck_list_hides_probes(tmp_path):
    from commander_builder.web.app import _list_decks

    _decks(tmp_path)
    assert [d["id"] for d in _list_decks(tmp_path)] == ["[USER] Foo [B3]"]
    assert sorted(d["id"] for d in _list_decks(tmp_path, user_only=False)) == [
        "Filler [B3]", "[USER] Foo [B3]"]


def test_web_decks_route_hides_probes(tmp_path):
    from commander_builder.web.app import create_app

    _decks(tmp_path)
    client = create_app(deck_dir=tmp_path, knowledge_db=tmp_path / "k.sqlite").test_client()
    body = client.get("/api/decks").get_json()
    decks = body["decks"] if isinstance(body, dict) else body
    assert [d["id"] for d in decks] == ["[USER] Foo [B3]"]


def test_decks_containing_card_skips_probes(tmp_path):
    from commander_builder.web import deck_insights

    _decks(tmp_path)
    found = deck_insights.decks_containing_card(tmp_path, "Sol Ring")
    assert sorted(found) == ["Filler [B3]", "[USER] Foo [B3]"]


def test_status_listings_skip_probes(tmp_path):
    from commander_builder import status

    _decks(tmp_path)
    assert status._count_decks(tmp_path) == {3: {"user": 1, "filler": 1, "total": 2}}


def test_sweep_stale_probes_removes_old_leftovers_only(tmp_path):
    from commander_builder.proposer import probe_path_for, sweep_stale_probes

    _decks(tmp_path)
    past = time.time() - 48 * 3600
    os.utime(tmp_path / PROBE, (past, past))
    # This process's own probe is live even if it looks old.
    own = probe_path_for(tmp_path / REAL)
    own.write_text(DECK_TEXT, encoding="utf-8")
    os.utime(own, (past, past))

    removed = sweep_stale_probes(tmp_path)

    assert [p.name for p in removed] == [PROBE]
    assert not (tmp_path / PROBE).exists()
    assert (tmp_path / POOL_PROBE).exists()      # recent: may be in use
    assert own.exists()
    assert (tmp_path / REAL).exists()
    assert sweep_stale_probes(tmp_path / "missing") == []


def test_web_startup_sweeps_stale_probes(tmp_path):
    from commander_builder.web.app import _cleanup_stale_staged_files

    _decks(tmp_path)
    past = time.time() - 48 * 3600
    os.utime(tmp_path / PROBE, (past, past))
    assert _cleanup_stale_staged_files(tmp_path) == 1
    assert not (tmp_path / PROBE).exists()
    assert (tmp_path / REAL).exists()
