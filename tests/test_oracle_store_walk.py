"""The errata check and the store walk: network failure is not a 404,
every face and the commander legality are compared, and the walk checks
and rewrites the file it read.

Card records are real: the multi-face cards, the banned card and the
art-card / card pair come from the dated captures under tests/fixtures.
The network is the ``scryfall_client._http_get_json`` seam.
"""
from __future__ import annotations

import copy
import json
import os
import time
import urllib.error
from pathlib import Path

import pytest

from commander_builder import doctor, oracle_store, scryfall_client

FIXTURES = Path(__file__).parent / "fixtures"


def _faces() -> dict:
    return json.loads((FIXTURES / "oracle_card_faces_2026-12-28.json")
                      .read_text(encoding="utf-8"))["cards"]


def _banned() -> dict:
    return json.loads((FIXTURES / "oracle_banned_card_2026-12-28.json")
                      .read_text(encoding="utf-8"))["cards"]["Channel"]


def _collisions() -> list[dict]:
    path = FIXTURES / "scryfall_oracle_bulk_layout_collisions_2026-12-22.jsonl"
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _by_name(name: str, layout: str) -> dict:
    return next(c for c in _collisions()
                if c["name"] == name and c["layout"] == layout)


@pytest.fixture
def store(tmp_path, monkeypatch):
    d = tmp_path / "oracle_snapshots"
    d.mkdir()
    monkeypatch.setattr(scryfall_client, "CACHE_DIR", d)
    monkeypatch.setattr(scryfall_client, "REQUEST_SLEEP_SEC", 0)
    scryfall_client.reset_network_breaker()
    yield d
    scryfall_client.reset_network_breaker()


def _put(store: Path, stem: str, card: object) -> Path:
    path = store / f"{stem}.json"
    path.write_text(json.dumps(card), encoding="utf-8")
    return path


def _requested_name(url: str) -> str:
    import urllib.parse
    return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["exact"][0]


# --- network failure is not a 404 -----------------------------------------

def test_one_network_failure_does_not_mark_later_cards_as_gone(
        store, monkeypatch):
    card = _banned()
    for stem in ("alpha", "bravo", "charlie"):
        _put(store, stem, {**card, "name": stem.title()})
    calls = []

    def flaky(url):
        calls.append(url)
        if len(calls) == 1:
            raise urllib.error.URLError("dns blip")
        return {**card, "name": _requested_name(url)}

    monkeypatch.setattr(scryfall_client, "_http_get_json", flaky)

    summary = oracle_store.bulk_refresh(["Alpha", "Bravo", "Charlie"])

    assert [(r["name"], r["status"]) for r in summary["results"]] == [
        ("Alpha", "network_error"), ("Bravo", "ok"), ("Charlie", "ok")]
    assert summary["stopped_early"] is False


def test_a_dead_network_stops_the_run_and_reports_the_rest_unchecked(
        store, monkeypatch):
    card = _banned()
    names = [f"Card {i}" for i in range(8)]
    for name in names:
        _put(store, scryfall_client._slug(name), {**card, "name": name})
    calls = []

    def dead(url):
        calls.append(url)
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(scryfall_client, "_http_get_json", dead)

    summary = oracle_store.bulk_refresh(names, write=True)

    statuses = [r["status"] for r in summary["results"]]
    limit = oracle_store.MAX_CONSECUTIVE_NETWORK_ERRORS
    assert statuses == (["network_error"] * limit
                        + ["not_checked"] * (len(names) - limit))
    assert "upstream_404" not in statuses
    assert len(calls) == limit
    assert summary["stopped_early"] is True
    assert summary["not_checked"] == len(names) - limit
    assert summary["checked"] == limit


def test_a_real_404_is_still_reported_as_upstream_404(store, monkeypatch):
    _put(store, "phantom", {**_banned(), "name": "Phantom"})

    def gone(url):
        raise urllib.error.HTTPError(url, 404, "Not Found", None, None)

    monkeypatch.setattr(scryfall_client, "_http_get_json", gone)

    assert oracle_store.check_errata("Phantom")["status"] == "upstream_404"


def test_cli_exits_nonzero_when_the_run_stopped_early(
        store, monkeypatch, capsys):
    for i in range(4):
        _put(store, f"card_{i}", {**_banned(), "name": f"Card {i}"})

    def dead(url):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(scryfall_client, "_http_get_json", dead)

    rc = oracle_store.main(["--all"])

    out = capsys.readouterr().out
    assert rc == 1
    assert "NOT checked" in out
    assert out.isascii()


# --- every face, layout and legality --------------------------------------

def test_errata_on_one_face_of_a_multi_face_card_is_detected(
        store, monkeypatch):
    name = "Esika, God of the Tree // The Prismatic Bridge"
    old = _faces()[name]
    new = copy.deepcopy(old)
    new["card_faces"][1]["oracle_text"] += " Changed."
    _put(store, scryfall_client._slug(name), old)
    monkeypatch.setattr(scryfall_client, "_http_get_json", lambda url: new)

    res = oracle_store.check_errata(name)

    assert res["changed"] is True and res["text_changed"] is True
    assert "Changed." in res["after"] and "Changed." not in res["before"]


def test_an_unchanged_multi_face_card_is_not_drift(store, monkeypatch):
    name = "Fire // Ice"
    card = _faces()[name]
    _put(store, scryfall_client._slug(name), card)
    monkeypatch.setattr(scryfall_client, "_http_get_json",
                        lambda url: copy.deepcopy(card))

    res = oracle_store.check_errata(name)

    assert res["changed"] is False
    assert res["before"]  # both halves' text, not ""


def _mana_crypt() -> dict:
    return json.loads((FIXTURES / "oracle_local_snapshots_2026-12-28.json")
                      .read_text(encoding="utf-8"))["cards"]["Mana Crypt"]


def test_a_newly_banned_card_with_unchanged_text_is_drift(
        store, monkeypatch):
    banned = _mana_crypt()
    assert banned["legalities"]["commander"] == "banned"
    stored = copy.deepcopy(banned)
    stored["legalities"]["commander"] = "legal"
    path = _put(store, "mana_crypt", stored)
    monkeypatch.setattr(scryfall_client, "_http_get_json", lambda url: banned)

    summary = oracle_store.bulk_refresh(["Mana Crypt"], write=True)

    res = summary["results"][0]
    assert res["legality_changed"] is True and res["text_changed"] is False
    assert (res["legality_before"], res["legality_after"]) == (
        "legal", "banned")
    assert summary["refreshed"] == 1
    assert json.loads(path.read_text(encoding="utf-8"))[
        "legalities"]["commander"] == "banned"


def test_a_snapshot_that_is_json_but_not_an_object_is_corrupt(store):
    _put(store, "listy", ["not", "a", "card"])

    assert oracle_store.check_errata("Listy")["status"] == "corrupt"


def test_card_reference_shows_the_text_of_both_faces(store):
    name = "Bonecrusher Giant // Stomp"
    card = _faces()[name]
    _put(store, scryfall_client._slug(name), card)

    block = scryfall_client.format_card_for_display(name)

    for face in card["card_faces"]:
        assert face["oracle_text"] in block
        assert face["name"] in block


# --- the walk checks the file it read -------------------------------------

def test_walk_replaces_an_art_card_stored_under_the_card_name(
        store, monkeypatch):
    art = _by_name("Brightglass Gearhulk // Brightglass Gearhulk",
                   "art_series")
    real = _by_name("Brightglass Gearhulk", "normal")
    path = _put(store, "brightglass_gearhulk", art)
    asked = []

    def fetch(url):
        asked.append(_requested_name(url))
        return real

    monkeypatch.setattr(scryfall_client, "_http_get_json", fetch)

    summary = oracle_store.bulk_refresh(None, write=True)

    res = summary["results"][0]
    assert set(asked) == {"Brightglass Gearhulk"}
    assert res["status"] == "ok" and res["layout_changed"] is True
    assert res["refreshed"] is True
    assert json.loads(path.read_text(encoding="utf-8"))["layout"] == "normal"
    assert [p.name for p in store.glob("*.json")] == [
        "brightglass_gearhulk.json"]


def test_walk_rewrites_a_stale_front_face_alias_in_place(store, monkeypatch):
    name = "Esika, God of the Tree // The Prismatic Bridge"
    fresh = _faces()[name]
    stale = copy.deepcopy(fresh)
    stale["card_faces"][0]["oracle_text"] = "Old wording."
    alias = _put(store, "esika_god_of_the_tree", stale)
    full = _put(store, scryfall_client._slug(name), fresh)
    monkeypatch.setattr(scryfall_client, "_http_get_json", lambda url: fresh)

    summary = oracle_store.bulk_refresh(None, write=True)

    by_path = {Path(r["path"]).name: r for r in summary["results"]}
    assert by_path["esika_god_of_the_tree.json"]["changed"] is True
    assert by_path[full.name]["changed"] is False
    assert summary["refreshed"] == 1
    assert json.loads(alias.read_text(encoding="utf-8")) == fresh


def test_walk_reports_an_unreadable_snapshot_with_its_path(
        store, monkeypatch):
    (store / "broken.json").write_text("{nope", encoding="utf-8")
    monkeypatch.setattr(scryfall_client, "_http_get_json",
                        lambda url: pytest.fail("no request for a bad file"))

    summary = oracle_store.bulk_refresh(None)

    res = summary["results"][0]
    assert res["status"] == "corrupt" and res["path"].endswith("broken.json")
    assert summary["errors"] == 1


def test_a_404_on_rewrite_is_not_counted_as_refreshed(store, monkeypatch):
    stored = copy.deepcopy(_banned())
    stored["oracle_text"] = "Old wording."
    _put(store, "channel", stored)
    monkeypatch.setattr(scryfall_client, "_http_get_json",
                        lambda url: _banned())
    monkeypatch.setattr(scryfall_client, "refresh_card", lambda name: None)

    summary = oracle_store.bulk_refresh(["Channel"], write=True)

    assert summary["changed"] == 1 and summary["refreshed"] == 0
    assert summary["results"][0]["refreshed"] is False


def test_list_nonplayable_names_the_card_the_file_is_stored_as(
        store, capsys):
    _put(store, "brightglass_gearhulk", _by_name(
        "Brightglass Gearhulk // Brightglass Gearhulk", "art_series"))

    assert oracle_store.main(["--list-nonplayable"]) == 0

    out = capsys.readouterr().out
    assert '--name "Brightglass Gearhulk" --from-bulk' in out


# --- advised commands parse, and doctor reads the refresh marker ----------

@pytest.mark.parametrize("module", [
    "doctor", "deck_legality", "ban_list", "archetype", "price_status"])
def test_advised_refresh_commands_carry_a_selector(module):
    import importlib
    import re
    mod = importlib.import_module(f"commander_builder.{module}")
    source = Path(mod.__file__).read_text(encoding="utf-8")
    joined = re.sub(r'"\s*\n\s*f?"', "", source)
    commands = re.findall(r"commander-oracle-refresh((?: --[a-z-]+)+)", joined)
    assert commands, f"{module} advises no refresh command"
    for flags in commands:
        if "--from-bulk" in flags:
            assert any(sel in flags for sel in (
                "--everything", "--all", "--deck", "--name")), flags


def test_data_file_advises_a_runnable_refresh_command():
    import commander_builder
    text = (Path(commander_builder.__file__).parent / "data"
            / "commander_banned.json").read_text(encoding="utf-8")
    import re
    assert not re.search(
        r"commander-oracle-refresh --from-bulk(?! --everything)", text)


def _age(path: Path, days: float) -> None:
    then = time.time() - days * 86400
    os.utime(path, (then, then))


def test_doctor_one_new_snapshot_does_not_hide_an_old_refresh(
        store, monkeypatch):
    old = _put(store, "channel", _banned())
    _age(old, 400)
    _put(store, "brightglass_gearhulk",
         _by_name("Brightglass Gearhulk", "normal"))  # cached today
    marker = oracle_store.refresh_marker_path()
    marker.write_text(json.dumps(
        {"refreshed_at": time.time() - 400 * 86400}), encoding="utf-8")

    result = doctor._check_oracle_snapshots()

    assert result.status == doctor.YELLOW
    assert "--from-bulk --everything" in result.message


def test_doctor_fresh_marker_is_green(store):
    _put(store, "channel", _banned())
    oracle_store.write_refresh_marker("bulk-everything", 1)

    assert doctor._check_oracle_snapshots().status == doctor.GREEN


# --- printings cache has a real TTL ---------------------------------------

@pytest.fixture
def prints_dir(tmp_path, monkeypatch):
    d = tmp_path / "prints"
    monkeypatch.setattr(scryfall_client, "PRINTS_CACHE_DIR", d)
    monkeypatch.setattr(scryfall_client, "REQUEST_SLEEP_SEC", 0)
    return d


def _search_page() -> dict:
    return {"object": "list", "has_more": False,
            "data": [_by_name("Brightglass Gearhulk", "normal")]}


def test_old_printings_are_fetched_again(prints_dir, monkeypatch):
    calls = []
    monkeypatch.setattr(scryfall_client, "_http_get_json",
                        lambda url: calls.append(url) or _search_page())
    scryfall_client.lookup_card_prints("Brightglass Gearhulk")
    path = scryfall_client._prints_cache_path("Brightglass Gearhulk")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert scryfall_client.prints_cache_age_days("Brightglass Gearhulk") < 1

    scryfall_client.lookup_card_prints("Brightglass Gearhulk")
    assert len(calls) == 1  # fresh: served from the file

    data["fetched_at"] = time.time() - 60 * 86400
    path.write_text(json.dumps(data), encoding="utf-8")
    assert scryfall_client.prints_cache_age_days("Brightglass Gearhulk") > 59

    scryfall_client.lookup_card_prints("Brightglass Gearhulk")
    assert len(calls) == 2  # past the TTL: fetched again


def test_old_printings_are_still_served_offline_with_their_age(
        prints_dir, monkeypatch):
    monkeypatch.setattr(scryfall_client, "_http_get_json",
                        lambda url: _search_page())
    scryfall_client.lookup_card_prints("Brightglass Gearhulk")
    path = scryfall_client._prints_cache_path("Brightglass Gearhulk")
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("fetched_at")  # a file written before the field existed
    path.write_text(json.dumps(data), encoding="utf-8")
    _age(path, 60)

    def dead(url):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(scryfall_client, "_http_get_json", dead)

    with pytest.raises(urllib.error.URLError):
        scryfall_client.lookup_card_prints("Brightglass Gearhulk")
    served = scryfall_client.lookup_card_prints(
        "Brightglass Gearhulk", cache_only=True)
    assert served and served[0]["set"] == "dft"
    assert scryfall_client.prints_cache_age_days("Brightglass Gearhulk") > 59


def test_an_empty_printings_reply_is_not_stored(prints_dir, monkeypatch):
    monkeypatch.setattr(
        scryfall_client, "_http_get_json",
        lambda url: {"object": "list", "has_more": False, "data": []})

    assert scryfall_client.lookup_card_prints("Nothing Here") == []
    assert not scryfall_client._prints_cache_path("Nothing Here").exists()


def test_savings_panel_age_is_the_printings_age(prints_dir, store,
                                                monkeypatch):
    from commander_builder.web import deck_pricing
    monkeypatch.setattr(scryfall_client, "_http_get_json",
                        lambda url: _search_page())
    scryfall_client.lookup_card_prints("Brightglass Gearhulk")
    path = scryfall_client._prints_cache_path("Brightglass Gearhulk")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["fetched_at"] = time.time() - 90 * 86400
    path.write_text(json.dumps(data), encoding="utf-8")

    age, stale = deck_pricing._older_of_printings(
        0.0, False, ["Brightglass Gearhulk"])

    assert age >= 89 and stale is True


def test_legality_reader_and_store_agree_on_what_is_not_a_card():
    from commander_builder import deck_legality
    assert deck_legality.NOT_A_CARD_LAYOUTS == oracle_store.NONPLAYABLE_LAYOUTS
    assert deck_legality.is_corrupt_snapshot({"layout": "front_card"})


# --- the dated ban list versus a stale snapshot ---------------------------

def test_a_snapshot_older_than_the_ban_list_does_not_hide_a_ban(store):
    from commander_builder import deck_legality
    stale = copy.deepcopy(_mana_crypt())
    stale["legalities"]["commander"] = "legal"  # written before the ban
    path = _put(store, "mana_crypt", stale)
    _age(path, 3000)

    scan = deck_legality._scan_banned(
        ["Mana Crypt"], deck_legality._Cards(None))

    assert scan.banned == ("Mana Crypt",)


def test_a_snapshot_newer_than_the_ban_list_is_trusted(store):
    from commander_builder import deck_legality
    newer = copy.deepcopy(_mana_crypt())
    newer["legalities"]["commander"] = "legal"  # as if unbanned since
    _put(store, "mana_crypt", newer)  # written now, after the list's date

    scan = deck_legality._scan_banned(
        ["Mana Crypt"], deck_legality._Cards(None))

    assert scan.banned == ()


def test_an_injected_lookup_is_not_second_guessed_by_the_ban_list(store):
    from commander_builder import deck_legality
    card = copy.deepcopy(_mana_crypt())
    card["legalities"]["commander"] = "legal"

    scan = deck_legality._scan_banned(
        ["Mana Crypt"], deck_legality._Cards(lambda name: card))

    assert scan.banned == ()
