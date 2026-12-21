"""oracle_file: capture-lane oracle JSON as an offline card lookup."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from commander_builder import oracle_file as of

FIXTURES = Path(__file__).parent / "fixtures"
BULK = FIXTURES / "oracle_miku_lists_2026-12-20.json"            # {"cards": {name: card}}
NAMED = FIXTURES / "scryfall_named_miku_batch1_2026-12-19.json"   # per-card /cards/named captures


def test_both_capture_shapes_load():
    bulk = of.load_cards(BULK)
    assert len(bulk) == 123 and all(card.get("name") for card in bulk)
    named = of.load_cards(NAMED)
    assert len(named) == 10 and all(card.get("name") for card in named)


def test_lookup_is_case_insensitive_and_knows_front_faces():
    lookup = of.lookup_from_files([BULK])
    assert lookup("sol ring")["type_line"] == "Artifact"
    assert lookup("  Sol   Ring ")["name"] == "Sol Ring"
    full = "Ojer Taq, Deepest Foundation // Temple of Civilization"
    assert lookup("Ojer Taq, Deepest Foundation")["name"] == full
    assert lookup(full)["name"] == full
    assert lookup("No Such Card") is None and lookup("") is None
    # A copy: mutating the answer does not poison the next one.
    lookup("Sol Ring")["type_line"] = "changed"
    assert lookup("Sol Ring")["type_line"] == "Artifact"


def test_earlier_files_win_and_index_prefers_full_names():
    first = of.lookup_from_files([NAMED, BULK])
    assert "prices" in first("Ocelot Pride") or "_source" in first("Ocelot Pride")
    assert "prices" not in of.lookup_from_files([BULK, NAMED])("Ocelot Pride")
    index = of.index_cards([{"name": "A // B", "x": 1}, {"name": "A", "x": 2}])
    assert index["a"]["x"] == 2 and index["a // b"]["x"] == 1
    assert of.index_cards([None, {"name": ""}, {"no": "name"}]) == {}


def test_wrong_files_are_an_error_not_an_empty_lookup(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"something": "else"}), "utf-8")
    with pytest.raises(ValueError, match="not an oracle capture"):
        of.load_cards(bad)
    with pytest.raises(OSError):
        of.lookup_from_files([tmp_path / "missing.json"])


def test_chain_takes_the_first_answer_and_survives_a_broken_source():
    def boom(name):
        raise RuntimeError("cache unreadable")

    lookup = of.chain(None, boom, of.lookup_from_files([BULK]), lambda name: {"name": "fallback"})
    assert lookup("Sol Ring")["name"] == "Sol Ring"
    assert lookup("Not In The File") == {"name": "fallback"}
    assert of.chain()("Sol Ring") is None
