"""Every writer of a deck file emits the names Forge accepts (2026-12-28).

Card data: tests/fixtures/oracle_forge_names_2026-12-28.json and
oracle_miku_lists_2026-12-20.json (real Scryfall data); deck lines are
the owner's (green_gobby_b4_2026-12-28.dck).
"""
import gzip
import importlib.util
import json
from pathlib import Path

import pytest

from commander_builder import forge_names as fn
from commander_builder.oracle_file import lookup_from_files

REPO = Path(__file__).resolve().parents[1]
FIX = Path(__file__).parent / "fixtures"
GOBBY = FIX / "green_gobby_b4_2026-12-28.dck"

NORMAN = "Norman Osborn // Green Goblin"
BIRGI = "Birgi, God of Storytelling // Harnfel, Horn of Bounty"
VALAKUT = "Valakut Awakening // Valakut Stoneforge"


@pytest.fixture
def cards(monkeypatch):
    """The fixture card data as the local card cache the writers read."""
    lookup = lookup_from_files([
        FIX / "oracle_forge_names_2026-12-28.json",
        FIX / "oracle_miku_lists_2026-12-20.json",
    ])
    monkeypatch.setattr(fn, "cache_lookup", lookup)
    return lookup


def _names(text, section):
    from commander_builder.dck_utils import section_card_names
    return section_card_names(text, section)


# --- Moxfield / premade / EDHREC importers ---------------------------

def _mox_entry(name, layout=None, set_code="", cn=""):
    card = {"name": name, "set": set_code, "cn": cn}
    if layout:
        card["layout"] = layout
    return {"quantity": 1, "card": card}


def test_moxfield_card_line_uses_the_entry_layout():
    from commander_builder.moxfield_import import card_line
    assert card_line(_mox_entry(NORMAN, "modal_dfc", "spm", "39")) == \
        "1 Norman Osborn|SPM|39"
    assert card_line(_mox_entry("Fire // Ice", "split", "mh2", "290")) == \
        "1 Fire // Ice|MH2|290"
    assert card_line(_mox_entry("Sol Ring", "normal", "c21", "263")) == \
        "1 Sol Ring|C21|263"


def test_moxfield_real_deck_json_writes_front_faces():
    """A real Moxfield reply (top liked Hakbal decks): no line of the
    written deck keeps a non-split 'Front // Back' name."""
    from commander_builder.moxfield_import import to_dck
    doc = json.load(gzip.open(
        FIX / "moxfield_top_liked_hakbal_2026-12-28.json.gz"))

    def decks(obj):
        if isinstance(obj, dict):
            if "boards" in obj:
                yield obj
            for value in obj.values():
                yield from decks(value)
        elif isinstance(obj, list):
            for value in obj:
                yield from decks(value)

    found = list(decks(doc))
    assert found
    two_part = 0
    for deck in found:
        layouts = {}
        for board in deck["boards"].values():
            for entry in (board.get("cards") or {}).values():
                card = entry["card"]
                layouts[card["name"]] = card.get("layout")
        two_part += sum(1 for n, lay in layouts.items()
                        if " // " in n and lay != "split")
        text = to_dck(deck)
        for name in _names(text, "Main") + _names(text, "Commander"):
            if " // " in name:
                assert layouts[name] == "split", name
        assert "1 Glasspool Mimic|" in text or "Glasspool Mimic // " not in json.dumps(deck)
    assert two_part > 0


def test_moxfield_entry_without_layout_uses_the_card_cache(cards):
    from commander_builder.moxfield_import import to_dck
    deck = {"name": "T", "boards": {
        "commanders": {"cards": {"a": _mox_entry(NORMAN)}},
        "mainboard": {"cards": {"b": _mox_entry(BIRGI),
                                "c": _mox_entry("Fire // Ice")}},
    }}
    text = to_dck(deck)
    assert _names(text, "Commander") == ["Norman Osborn"]
    assert _names(text, "Main") == ["Birgi, God of Storytelling", "Fire // Ice"]


def test_moxfield_unknown_two_part_name_is_kept_and_said(capsys):
    from commander_builder.moxfield_import import to_dck
    deck = {"name": "T", "boards": {"mainboard": {"cards": {
        "a": _mox_entry(VALAKUT)}}}}
    text = to_dck(deck)          # empty card cache (tests/conftest.py)
    assert _names(text, "Main") == [VALAKUT]
    err = capsys.readouterr().err
    assert VALAKUT in err and fn.REPAIR_COMMAND in err


def test_premade_commander_repair_writes_the_front_face(cards):
    from commander_builder.premade_import import repair_premade_text
    text = "[metadata]\nName=x\nSource=edhrec\n[Main]\n" + \
        "".join(f"1 Card {i}\n" for i in range(98)) + "2 Mountain\n"
    fixed = repair_premade_text(text, [NORMAN])
    assert _names(fixed, "Commander") == ["Norman Osborn"]


def test_archidekt_adventure_entry_goes_by_card_data(cards):
    from commander_builder.archidekt_client import _entry_name

    def entry(name, layout):
        return {"card": {"oracleCard": {"name": name, "layout": layout,
                                        "faces": []}}}
    assert _entry_name(entry("Virtue of Courage // Embereth Blaze",
                             "adventure")) == "Virtue of Courage"
    assert _entry_name(entry("Fire // Ice", "split")) == "Fire // Ice"
    assert _entry_name(entry("Mystery // Card", "adventure")) == "Mystery // Card"


def test_arena_paste_writes_front_faces(cards):
    from commander_builder.import_formats import arena_to_dck
    text = arena_to_dck(
        "Commander\n1 Norman Osborn // Green Goblin (SPM) 39\n\n"
        "Deck\n1 Valakut Awakening // Valakut Stoneforge (ZNR) 174\n"
        "1 Fire // Ice (MH2) 290\n1 Sol Ring (C21) 263\n")
    assert _names(text, "Commander") == ["Norman Osborn"]
    assert _names(text, "Main") == ["Valakut Awakening", "Fire // Ice", "Sol Ring"]


def test_plain_and_dck_pastes_write_front_faces(cards):
    from commander_builder.web.deck_text_ops import _normalize_pasted_deck
    plain = _normalize_pasted_deck(f"1 {VALAKUT}\n1 Fire // Ice\n1 Sol Ring\n")
    assert _names(plain, "Main") == ["Valakut Awakening", "Fire // Ice", "Sol Ring"]
    dck = _normalize_pasted_deck(GOBBY.read_bytes().decode("utf-8"))
    assert _names(dck, "Commander") == ["Norman Osborn"]
    assert "Birgi, God of Storytelling|KHM|123" in dck
    assert " // " not in dck


# --- Builder ---------------------------------------------------------

def test_deck_builder_render_writes_front_faces(cards):
    from commander_builder.deck_builder import _render_dck
    text = _render_dck([NORMAN], [BIRGI, "Sol Ring", "Fire // Ice"],
                       ["Command Tower"], {"Island": 3})
    assert _names(text, "Commander") == ["Norman Osborn"]
    assert _names(text, "Main") == [
        "Birgi, God of Storytelling", "Sol Ring", "Fire // Ice",
        "Command Tower", "Island"]


# --- Swap writers ----------------------------------------------------

class _Rec:
    def __init__(self, card, action):
        self.card, self.action = card, action


def test_apply_swaps_writes_the_added_card_and_old_lines_by_front_face(
        cards, monkeypatch):
    from commander_builder.web import deck_text_ops
    monkeypatch.setattr(deck_text_ops, "_format_added_line",
                        lambda name, qty=1: f"{qty} {name}")
    original = GOBBY.read_bytes().decode("utf-8").replace("\r\n", "\n")
    new_text, added, removed, _kept = deck_text_ops._apply_swaps_to_dck(
        original, [_Rec(VALAKUT, "add"), _Rec("Underworld Breach", "cut")])
    assert added == [VALAKUT] and removed == ["Underworld Breach"]
    main = _names(new_text, "Main")
    assert "Valakut Awakening" in main and VALAKUT not in main
    assert "Birgi, God of Storytelling" in main       # line the deck already had
    assert _names(new_text, "Commander") == ["Norman Osborn"]
    assert not fn.check_deck_text(new_text).dropped


def test_apply_swaps_cuts_a_front_face_line_by_its_full_name(cards, monkeypatch):
    from commander_builder.web import deck_text_ops
    monkeypatch.setattr(deck_text_ops, "_format_added_line",
                        lambda name, qty=1: f"{qty} {name}")
    repaired = fn.forge_deck_text(
        GOBBY.read_bytes().decode("utf-8").replace("\r\n", "\n"))
    new_text, _added, removed, _kept = deck_text_ops._apply_swaps_to_dck(
        repaired, [_Rec("Worn Powerstone", "add"), _Rec(BIRGI, "cut")])
    assert removed == [BIRGI]
    assert "Birgi" not in new_text and "1 Worn Powerstone" in new_text


def test_proposer_writes_front_faces(cards, tmp_path, monkeypatch):
    from commander_builder import proposer, scryfall_client
    from commander_builder.web import deck_text_ops
    monkeypatch.setattr(deck_text_ops, "_format_added_line",
                        lambda name, qty=1: f"{qty} {name}")
    # The writer's legality guards (swap_legality) resolve the add and the
    # commander; they read the same fixture card data, never the network.
    monkeypatch.setattr(scryfall_client, "lookup_card",
                        lambda name, **_kw: cards(name))
    monkeypatch.delenv("COMMANDER_BUILDER_ALLOW_UNRESOLVED_CARDS")
    src = tmp_path / "[USER] Green Gobby [B4].dck"
    src.write_bytes(GOBBY.read_bytes())
    proposal = proposer.Proposal(adds=[VALAKUT], cuts=["Underworld Breach"],
                                 rationale="t", source="manual")
    out = proposer.apply_proposal_to_deck(src, proposal)
    assert proposal.applied_adds == [VALAKUT]
    assert not proposal.dropped_for_user_guard
    assert out.name == "[USER] Green Gobby v2 [B4].dck"
    text = out.read_text(encoding="utf-8")
    assert _names(text, "Commander") == ["Norman Osborn"]
    assert "Valakut Awakening" in _names(text, "Main")
    assert not fn.check_deck_text(text).dropped


def _swap_script():
    spec = importlib.util.spec_from_file_location(
        "apply_bracket_swaps_fn", REPO / "scripts" / "apply_bracket_swaps.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_apply_bracket_swaps_writes_front_faces(cards, tmp_path, capsys):
    mod = _swap_script()
    d = tmp_path / "decks"
    d.mkdir()
    deck = d / "[USER] Green Gobby [B4].dck"
    deck.write_bytes(GOBBY.read_bytes())
    swaps = tmp_path / "s.csv"
    swaps.write_text(
        "deck,card_out,card_in\n"
        f"[USER] Green Gobby [B4].dck,Underworld Breach,{VALAKUT}\n",
        encoding="utf-8")
    mod.main([str(swaps), "--deck-dir", str(d), "--apply",
              "--allow-unresolved", "--override-owner-rules"],
             card_lookup=cards)
    out = capsys.readouterr().out
    assert "Forge name: 1 Norman Osborn // Green Goblin|SPM|39  ->  " \
           "1 Norman Osborn|SPM|39" in out
    text = deck.read_bytes().decode("utf-8")
    assert _names(text, "Commander") == ["Norman Osborn"]
    assert "Valakut Awakening" in _names(text, "Main")
    assert " // " not in text
    assert (d / "[USER] Green Gobby [B4].dck.bak").read_bytes() == GOBBY.read_bytes()


def test_revert_and_iteration_writers_call_the_name_fix():
    """Both write a stored deck text; the fix is the last step before
    the write."""
    for name in ("revert_to.py", "iteration_loop.py"):
        src = (REPO / "src" / "commander_builder" / name).read_text("utf-8")
        assert "forge_deck_text(" in src, name


# --- Web editor save -------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch, cards):
    from commander_builder.web.app import create_app
    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    (deck_dir / "[USER] Green Gobby [B4].dck").write_bytes(GOBBY.read_bytes())
    monkeypatch.setattr("commander_builder.scryfall_client.lookup_card",
                        lambda name, **_: cards(name))
    monkeypatch.setattr("commander_builder.scryfall_client.lookup_card_prints",
                        lambda name, **_: None)
    monkeypatch.setenv("COMMANDER_BUILDER_CONFIG", str(tmp_path / "no.json"))
    app = create_app(deck_dir=deck_dir)
    app.config.update(TESTING=True)
    return app.test_client(), deck_dir


def test_web_save_normalises_names_and_reports_them(client):
    from urllib.parse import quote
    web, deck_dir = client
    url = f"/api/deck_text?deck={quote('[USER] Green Gobby [B4]')}"
    text = GOBBY.read_bytes().decode("utf-8") + "1 Fire // Ice\n1 Mystery // Card\n"
    resp = web.put(url, json={"text": text})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["saved"] is True
    assert body["forge_names"]["changed"] == [
        {"old": "1 Norman Osborn // Green Goblin|SPM|39",
         "new": "1 Norman Osborn|SPM|39"},
        {"old": "1 Birgi, God of Storytelling // Harnfel, Horn of Bounty|KHM|123",
         "new": "1 Birgi, God of Storytelling|KHM|123"},
    ]
    assert body["forge_names"]["unresolved"] == ["Mystery // Card"]
    saved = (deck_dir / "[USER] Green Gobby [B4].dck").read_bytes().decode("utf-8")
    assert "1 Norman Osborn|SPM|39" in saved and "1 Fire // Ice" in saved
    assert NORMAN not in saved and BIRGI not in saved


def test_web_save_of_only_renamed_lines_is_not_a_mainboard_change(client):
    from urllib.parse import quote
    web, _deck_dir = client
    url = f"/api/deck_text?deck={quote('[USER] Green Gobby [B4]')}"
    body = web.put(url, json={
        "text": GOBBY.read_bytes().decode("utf-8")}).get_json()
    assert body["forge_names"]["changed"]
    assert body["bracket_tag_unverified"] is False
