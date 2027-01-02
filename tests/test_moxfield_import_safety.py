"""Moxfield import safety: double-faced commander lookup, visible "no
decks" outcomes, atomic deck writes with a backup, the empty-deck guard,
backoff after failed requests, and role tags in web-sourced names.

Replays tests/fixtures/moxfield_top_liked_hakbal_2026-12-28.json.gz (every
response ``_http_get_json`` returned during one real top-liked lookup).
The double-faced card rows are real Moxfield card objects taken from the
decks in that capture; a card-search reply for one of them was not
captured, so those tests put the real card object in the captured
card-search envelope.
"""
from __future__ import annotations

import copy
import gzip
import importlib.util
import io
import json
import os
import sys
import urllib.error
from pathlib import Path

import pytest

from commander_builder import moxfield_import as mi
from commander_builder import moxfield_push

FIXTURES = Path(__file__).parent / "fixtures"
HAKBAL = "Hakbal of the Surging Soul"


def _responses() -> dict:
    path = FIXTURES / "moxfield_top_liked_hakbal_2026-12-28.json.gz"
    return json.loads(gzip.open(path).read().decode("utf-8"))["responses"]


def _decks() -> list[dict]:
    return [v for u, v in _responses().items() if "/decks/all/" in u]


def _card_search_envelope() -> dict:
    return copy.deepcopy(next(
        v for u, v in _responses().items() if "/cards/search" in u))


def _dfc_card(name: str) -> dict:
    for deck in _decks():
        for slot in deck["boards"]["mainboard"]["cards"].values():
            if slot["card"]["name"] == name:
                return copy.deepcopy(slot["card"])
    raise AssertionError(f"{name} is not in the capture")


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch):
    naps: list[float] = []
    monkeypatch.setattr(mi.time, "sleep", lambda s: naps.append(s))
    return naps


def _replay(monkeypatch, *, fail_decks=None):
    responses = _responses()
    seen: list[str] = []

    def fake_get(url):
        seen.append(url)
        if "/decks/search" in url:
            return copy.deepcopy(next(
                v for u, v in responses.items() if "/decks/search" in u))
        if fail_decks is not None and "/decks/all/" in url:
            raise fail_decks(url)
        return copy.deepcopy(responses[url])

    monkeypatch.setattr(mi, "_http_get_json", fake_get)
    return seen


# --- double-faced commander lookup ----------------------------------------

def test_card_id_lookup_matches_the_front_face_of_a_double_faced_card(
        monkeypatch):
    card = _dfc_card("Hadana's Climb // Winged Temple of Orazca")
    body = _card_search_envelope()
    body["data"] = [card]
    monkeypatch.setattr(mi, "_http_get_json", lambda url: body)

    assert mi.lookup_moxfield_card_id("Hadana's Climb") == card["id"]
    # Apostrophe and case folding come with match_key.
    assert mi.lookup_moxfield_card_id("hadana\u2019s climb") == card["id"]


def test_card_id_lookup_prefers_an_exact_full_name_match(monkeypatch):
    dfc = _dfc_card("Commit // Memory")
    exact = copy.deepcopy(dfc)
    exact["id"], exact["name"] = "exact-id", "Commit"
    body = _card_search_envelope()
    body["data"] = [dfc, exact]
    monkeypatch.setattr(mi, "_http_get_json", lambda url: body)

    assert mi.lookup_moxfield_card_id("Commit") == "exact-id"


def test_card_id_lookup_still_rejects_a_different_card(monkeypatch):
    body = _card_search_envelope()  # holds Hakbal only
    monkeypatch.setattr(mi, "_http_get_json", lambda url: body)

    assert mi.lookup_moxfield_card_id("Hakbal Junior") is None


# --- "no decks" is said out loud ------------------------------------------

def test_no_card_id_is_reported_without_verbose(monkeypatch, capsys):
    body = _card_search_envelope()
    body["data"] = []
    monkeypatch.setattr(mi, "_http_get_json", lambda url: body)

    assert mi.find_top_liked_decks_for_commander("Esika, God of the Tree") == []
    assert mi.find_top_liked_deck_for_commander("Esika, God of the Tree") is None

    err = capsys.readouterr().err
    assert err.count("no decks for 'Esika, God of the Tree'") == 2
    assert err.isascii()


def test_zero_usable_decks_is_reported_without_verbose(monkeypatch, capsys):
    _replay(monkeypatch)

    # No captured Hakbal deck is bracket 1.
    assert mi.find_top_liked_decks_for_commander(HAKBAL, bracket=1) == []

    err = capsys.readouterr().err
    assert f"no decks for {HAKBAL!r}" in err and "bracket 1" in err


def test_a_found_deck_prints_no_warning(monkeypatch, capsys):
    _replay(monkeypatch)

    decks = mi.find_top_liked_decks_for_commander(HAKBAL, bracket=3, n=2)

    assert len(decks) == 2
    assert "no decks for" not in capsys.readouterr().err


# --- failed requests back off ---------------------------------------------

def test_a_rate_limited_deck_fetch_stops_the_walk(monkeypatch, capsys):
    def limited(url):
        return urllib.error.HTTPError(url, 429, "Too Many Requests",
                                      {"Retry-After": "7"}, io.BytesIO())

    seen = _replay(monkeypatch, fail_decks=limited)

    assert mi.find_top_liked_decks_for_commander(HAKBAL, bracket=3) == []

    assert sum("/decks/all/" in u for u in seen) == 1
    assert "fetch(es) failed" in capsys.readouterr().err


def test_a_failed_deck_fetch_waits_before_the_next(monkeypatch,
                                                   _no_real_sleep):
    seen = _replay(monkeypatch,
                   fail_decks=lambda url: urllib.error.URLError("reset"))

    mi.find_top_liked_decks_for_commander(HAKBAL, bracket=3, n=2)

    fetches = sum("/decks/all/" in u for u in seen)
    assert fetches >= 2
    assert len(_no_real_sleep) == fetches
    assert all(nap >= mi.FETCH_SLEEP_SEC for nap in _no_real_sleep)


def test_failed_searches_wait_retry_the_page_then_give_up(
        monkeypatch, tmp_path, _no_real_sleep):
    calls = []

    def limited(*args, **kwargs):
        calls.append(kwargs.get("page"))
        raise urllib.error.HTTPError(
            "u", 429, "Too Many Requests", {"Retry-After": "5"}, io.BytesIO())

    monkeypatch.setattr(mi, "search_decks", limited)

    assert mi.import_by_bracket(3, 5, out_dir=tmp_path, max_pages=8) == []

    # The same page, a bounded number of times: not eight pages in a row.
    assert calls == [1] * (mi.SEARCH_PAGE_RETRIES + 1)
    assert _no_real_sleep == [5.0, 10.0]


def test_bulk_import_waits_after_a_failed_fetch(monkeypatch, tmp_path,
                                                _no_real_sleep):
    def down(deck_id):
        raise urllib.error.URLError("down")

    monkeypatch.setattr(mi, "fetch_deck", down)

    result = mi.bulk_import(["aaa", "bbb", "ccc"], out_dir=tmp_path,
                            sleep_sec=1.0)

    assert result.failure_count == 3
    assert len(_no_real_sleep) == 2  # before each further request


def test_bulk_import_refuses_an_archidekt_url_and_strips_a_bom(
        monkeypatch, tmp_path):
    deck = _decks()[0]
    fetched = []
    monkeypatch.setattr(
        mi, "fetch_deck", lambda deck_id: fetched.append(deck_id) or deck)

    result = mi.bulk_import(
        ["\ufeff" + deck["publicId"],
         "https://archidekt.com/decks/86888/some-deck"],
        out_dir=tmp_path, sleep_sec=0)

    assert fetched == [deck["publicId"]]
    assert result.success_count == 1
    assert "Archidekt" in result.failures[0]["error"]


# --- writers: atomic, backed up, never empty ------------------------------

def _import_first(monkeypatch, tmp_path, deck: dict) -> Path:
    monkeypatch.setattr(mi, "fetch_deck", lambda deck_id: copy.deepcopy(deck))
    return mi.import_deck(deck["publicId"], out_dir=tmp_path, is_user=True)


def test_repull_with_no_boards_raises_and_leaves_the_deck(
        monkeypatch, tmp_path):
    deck = _decks()[0]
    path = _import_first(monkeypatch, tmp_path, deck)
    before = path.read_bytes()
    hollow = {"publicId": deck["publicId"], "name": deck["name"]}
    monkeypatch.setattr(mi, "fetch_deck", lambda deck_id: hollow)

    with pytest.raises(ValueError, match="no commander and no main-deck"):
        mi.import_deck(deck["publicId"], out_dir=tmp_path, is_user=True)

    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.glob("*.dck*")] == [path.name]


def test_pool_writer_and_bulk_import_refuse_an_empty_deck(
        monkeypatch, tmp_path):
    hollow = {"publicId": "hollow1", "name": "Hollow"}

    with pytest.raises(ValueError):
        mi._write_deck(hollow, 3, tmp_path)

    monkeypatch.setattr(mi, "fetch_deck", lambda deck_id: hollow)
    result = mi.bulk_import(["hollow1"], out_dir=tmp_path, sleep_sec=0)
    assert result.failure_count == 1
    assert list(tmp_path.glob("*.dck")) == []


def test_repull_keeps_a_backup_of_the_replaced_deck(monkeypatch, tmp_path):
    deck = _decks()[0]
    path = _import_first(monkeypatch, tmp_path, deck)
    before = path.read_bytes()
    changed = copy.deepcopy(deck)
    cards = changed["boards"]["mainboard"]["cards"]
    cards.pop(next(iter(cards)))

    _import_first(monkeypatch, tmp_path, changed)

    backup = path.with_name(path.name + ".bak")
    assert backup.read_bytes() == before
    assert path.read_bytes() != before
    # The backup is not a deck file for any *.dck listing.
    assert [p.name for p in tmp_path.glob("*.dck")] == [path.name]


def test_a_failed_replace_leaves_the_previous_deck_and_no_temp_file(
        monkeypatch, tmp_path):
    deck = _decks()[0]
    path = _import_first(monkeypatch, tmp_path, deck)
    before = path.read_bytes()
    changed = copy.deepcopy(deck)
    cards = changed["boards"]["mainboard"]["cards"]
    cards.pop(next(iter(cards)))

    def full_disk(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", full_disk)
    with pytest.raises(OSError):
        _import_first(monkeypatch, tmp_path, changed)

    assert path.read_bytes() == before
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


# --- a deck name cannot choose its own role -------------------------------

@pytest.mark.parametrize("name", [
    "[USER] Stranger Deck", "[user]  Stranger Deck",
    "[PREMADE] [USER] Stranger Deck", "[REF] Stranger Deck",
    "[CONTROL] Stranger Deck"])
def test_a_web_deck_name_cannot_claim_a_role(name, tmp_path):
    path = mi.deck_destination(name, 3, tmp_path, is_user=False)

    assert path.name == "Stranger Deck [B3].dck"
    assert mi._deck_role(path) == "pool"


def test_the_user_prefix_still_comes_from_the_import_mode(tmp_path):
    path = mi.deck_destination("[USER] Mine", 3, tmp_path, is_user=True)

    assert path.name == "[USER] Mine [B3].dck"


def test_premade_destination_strips_role_tags(tmp_path):
    from commander_builder import premade_import
    path = premade_import._premade_destination("[USER] Sneaky", 2, tmp_path)

    assert path.name == "[PREMADE] Sneaky [B2].dck"


# --- paste blob: commander and main deck only (2027-01-01) ----------------

def _dck_with_extras(tmp_path) -> Path:
    deck = next(d for d in _decks()
                if d["boards"]["sideboard"]["count"] > 0)
    text = mi.to_dck(deck)
    side = [s["card"]["name"]
            for s in deck["boards"]["sideboard"]["cards"].values()][:2]
    text += "[Sideboard]\n" + "".join(f"1 {n}\n" for n in side)
    text += "[Considering]\n1 " + side[0] + "\n"
    path = tmp_path / "with_extras.dck"
    path.write_text(text, encoding="utf-8")
    return path


def test_push_leaves_out_sideboard_and_considering_cards_and_says_so(
        tmp_path, capsys):
    path = _dck_with_extras(tmp_path)
    sections = moxfield_push.parse_dck_lines(path)
    deck_lines = len(sections["commander"]) + len(sections["main"])

    blob = moxfield_push.prepare_push(
        path, copy_to_clipboard=False, print_to_stdout=True)

    captured = capsys.readouterr()
    assert "Left out of the paste text" in captured.err
    assert "2 sideboard line(s)" in captured.err
    assert "1 considering line(s)" in captured.err
    assert captured.err.isascii()
    assert "Left out" not in captured.out  # the blob stays paste-clean
    assert blob == moxfield_push.dck_to_textarea(path)
    # Only the commander(s) and the main deck are in the blob.
    assert len(blob.splitlines()) == deck_lines
    assert moxfield_push.non_deck_section_counts(path) == {
        "sideboard": 2, "considering": 1}


def test_push_prints_no_warning_for_a_plain_deck(tmp_path, capsys):
    path = tmp_path / "plain.dck"
    path.write_text(mi.to_dck(_decks()[0]), encoding="utf-8")

    moxfield_push.prepare_push(path, copy_to_clipboard=False)

    assert capsys.readouterr().err == ""
    assert moxfield_push.non_deck_warning(path) is None


# --- scripts/pull_popular_decks.py ----------------------------------------

def _load_pull_script():
    path = (Path(__file__).resolve().parents[1] / "scripts"
            / "pull_popular_decks.py")
    spec = importlib.util.spec_from_file_location("pull_popular_decks", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["pull_popular_decks"] = module
    spec.loader.exec_module(module)
    return module


def _base_deck(source: Path, stem: str, commander: str) -> None:
    (source / f"{stem}.dck").write_text(
        f"[metadata]\nName={stem}\n[Commander]\n1 {commander}\n"
        f"[Main]\n99 Island\n", encoding="utf-8")


def test_popular_pull_files_a_fallback_deck_under_its_own_bracket(
        monkeypatch, tmp_path, capsys):
    pull = _load_pull_script()
    source, out = tmp_path / "decks", tmp_path / "out"
    source.mkdir()
    _base_deck(source, "[USER] Fish [B3]", HAKBAL)
    five = next(d for d in _decks() if mi.resolve_bracket(d) == 5)
    monkeypatch.setattr(
        pull, "find_top_liked_deck_for_commander",
        lambda cmd, bracket=None: None if bracket else copy.deepcopy(five))

    pull.main(["--out", str(out), "--source-dir", str(source)])

    assert [p.name for p in out.glob("*.dck")] == [
        "[USER] Hakbal of the Surging Soul POP [B5].dck"]
    assert "which is B5" in capsys.readouterr().out


def test_popular_pull_keeps_two_commanders_with_one_short_name_apart(
        monkeypatch, tmp_path):
    pull = _load_pull_script()
    source, out = tmp_path / "decks", tmp_path / "out"
    source.mkdir()
    _base_deck(source, "[USER] A [B3]", "Krenko, Mob Boss")
    _base_deck(source, "[USER] B [B3]", "Krenko, Tin Street Kingpin")
    _base_deck(source, "[USER] A v3 [B3]", "Krenko, Mob Boss")  # not a base
    three = next(d for d in _decks() if mi.resolve_bracket(d) == 3)

    def fake_find(cmd, bracket=None):
        deck = copy.deepcopy(three)
        slot = next(iter(deck["boards"]["commanders"]["cards"].values()))
        slot["card"]["name"] = cmd
        return deck

    monkeypatch.setattr(pull, "find_top_liked_deck_for_commander", fake_find)

    for _ in range(2):  # a second run must not shuffle the files
        pull.main(["--out", str(out), "--source-dir", str(source)])

    names = sorted(p.name for p in out.glob("*.dck"))
    assert names == ["[USER] Krenko POP [B3].dck",
                     "[USER] Krenko, Tin Street Kingpin POP [B3].dck"]
    assert "1 Krenko, Mob Boss" in (out / names[0]).read_text(encoding="utf-8")
