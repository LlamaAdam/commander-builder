"""Cache-key and slug safety for the EDHREC client.

Payloads are the real captures under tests/fixtures; nothing here talks
to the network.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from commander_builder import edhrec_client as ec

FIXTURES = Path(__file__).parent / "fixtures"
AVG_CAPTURE = FIXTURES / "edhrec_average_deck_trostani_bracket-3_2026-12-22.json"
PAGE_CACHE_CAPTURE = FIXTURES / "edhrec_page_cache_hakbal_2026-12-28.json"


@pytest.fixture
def cache_dir(tmp_path, monkeypatch):
    d = tmp_path / "cache" / "edhrec"
    monkeypatch.setattr(ec, "CACHE_DIR", d)
    monkeypatch.setattr(ec, "REQUEST_SLEEP_SEC", 0)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)
    return d


def _serve(monkeypatch, body: str) -> list[str]:
    seen: list[str] = []

    def fake_get(url):
        seen.append(url)
        return body
    monkeypatch.setattr(ec, "_http_get_text", fake_get)
    return seen


# --- a pasted URL and a commander fetch never share a cache file ----------

def test_direct_url_fetch_does_not_poison_commander_fetch(cache_dir, monkeypatch):
    body = AVG_CAPTURE.read_text(encoding="utf-8")
    seen = _serve(monkeypatch, body)

    by_url = ec.fetch_average_deck(
        "ignored",
        direct_url="https://edhrec.com/average-decks/"
                   "trostani-selesnyas-voice/bracket-3",
    )
    assert by_url is not None and by_url.commander_name == "Unknown"

    by_name = ec.fetch_average_deck("Trostani, Selesnya's Voice", bracket=3)

    assert by_name is not None
    assert by_name.commander_name == "Trostani, Selesnya's Voice"
    assert by_name.slug == "trostani-selesnyas-voice"
    # Two fetches: the commander fetch did not read the URL fetch's file.
    assert len(seen) == 2


def test_direct_url_fetch_is_still_cached_under_its_own_key(cache_dir, monkeypatch):
    seen = _serve(monkeypatch, AVG_CAPTURE.read_text(encoding="utf-8"))
    url = "https://edhrec.com/average-decks/trostani-selesnyas-voice/bracket-3"

    first = ec.fetch_average_deck("ignored", direct_url=url)
    second = ec.fetch_average_deck("ignored", direct_url=url)

    assert len(seen) == 1
    assert [c.name for c in second.cards] == [c.name for c in first.cards]
    files = sorted(p.name for p in (cache_dir.parent / "edhrec_avg").iterdir())
    assert len(files) == 1 and files[0].startswith("url_edhrec_com_")


# --- slugs are always cleaned; cache paths stay in the cache folder -------

@pytest.mark.parametrize("typed, slug", [
    ("niv-mizzet, parun", "niv-mizzet-parun"),
    ("../../outside-x", "outside-x"),
    ("tana-the-bloodsower-tymna-the-weaver",
     "tana-the-bloodsower-tymna-the-weaver"),
])
def test_commander_fetch_cleans_lowercase_hyphenated_input(
        cache_dir, monkeypatch, typed, slug):
    probed: list[str] = []
    monkeypatch.setattr(
        ec, "_try_fetch_page_payload", lambda path: probed.append(path))

    def fail(url):
        probed.append(url)
        raise OSError("stub")
    monkeypatch.setattr(ec, "_http_get_text_with_retry", fail)

    assert ec.fetch_commander_page(typed, cache=False) is None

    assert probed == [f"commanders/{slug}",
                      f"https://edhrec.com/commanders/{slug}"]


@pytest.mark.parametrize("stem", [
    "../../outside-x", "..\\..\\outside-x", "C:/x", "a/b", "top-../../x",
    "", "..",
])
def test_cache_paths_cannot_leave_the_cache_folder(cache_dir, stem):
    for path, folder in (
        (ec._cache_path(stem), cache_dir),
        (ec._card_cache_path(stem), cache_dir / "cards"),
    ):
        assert path.parent == folder
        assert path.resolve().is_relative_to(folder.resolve())


def test_clean_slug_keeps_its_cache_filename(cache_dir):
    assert ec._cache_path("krenko-mob-boss").name == "krenko-mob-boss.json"
    assert (ec._cache_path("krenko-mob-boss__expensive").name
            == "krenko-mob-boss__expensive.json")
    assert ec._cache_path("top-commanders-year").name == "top-commanders-year.json"


def test_tag_fetch_cleans_the_slug(cache_dir, monkeypatch):
    probed: list[str] = []
    monkeypatch.setattr(
        ec, "_try_fetch_page_payload", lambda path: probed.append(path))

    def fail(url):
        probed.append(url)
        raise OSError("stub")
    monkeypatch.setattr(ec, "_http_get_text_with_retry", fail)

    assert ec.fetch_tag_page("../../Outside X", cache=False) is None
    assert ec.fetch_tag_page("dragons", cache=False) is None

    assert probed == [
        "tags/outside-x", "https://edhrec.com/tags/outside-x",
        "tags/dragons", "https://edhrec.com/tags/dragons",
    ]
    assert not (cache_dir.parent.parent / "Outside X.json").exists()


# --- a cache file of the wrong shape is a miss, not a crash ---------------

def _captured_page_dict() -> dict:
    return json.loads(PAGE_CACHE_CAPTURE.read_text(encoding="utf-8"))["page"]


def _with_unknown_entry_key(page: dict) -> dict:
    page = json.loads(json.dumps(page))
    assert page["top_cards"], "capture should carry top cards"
    page["top_cards"][0]["field_from_a_newer_version"] = 1
    return page


def test_commander_cache_with_unknown_entry_key_is_a_miss(cache_dir, monkeypatch):
    page = _with_unknown_entry_key(_captured_page_dict())
    cache_dir.mkdir(parents=True)
    (cache_dir / f"{page['slug']}.json").write_text(
        json.dumps(page), encoding="utf-8")
    monkeypatch.setattr(ec, "_try_fetch_page_payload", lambda path: None)

    def fail(url):
        raise OSError("offline")
    monkeypatch.setattr(ec, "_http_get_text_with_retry", fail)

    assert ec.fetch_commander_page(page["slug"]) is None


def test_tag_cache_with_unknown_entry_key_is_a_miss(cache_dir, monkeypatch):
    page = _with_unknown_entry_key(_captured_page_dict())
    tag_dir = cache_dir.parent / "edhrec_tag"
    tag_dir.mkdir(parents=True)
    (tag_dir / "dragons.json").write_text(json.dumps(page), encoding="utf-8")
    monkeypatch.setattr(ec, "_try_fetch_page_payload", lambda path: None)

    def fail(url):
        raise OSError("offline")
    monkeypatch.setattr(ec, "_http_get_text_with_retry", fail)

    assert ec.fetch_tag_page("dragons") is None


def test_average_deck_cache_with_unknown_entry_key_is_a_miss(cache_dir, monkeypatch):
    seen = _serve(monkeypatch, AVG_CAPTURE.read_text(encoding="utf-8"))
    first = ec.fetch_average_deck("Trostani, Selesnya's Voice", bracket=3)
    assert first is not None and len(seen) == 1
    (cache_file,) = (cache_dir.parent / "edhrec_avg").iterdir()
    data = json.loads(cache_file.read_text(encoding="utf-8"))
    data["cards"][0]["field_from_a_newer_version"] = 1
    cache_file.write_text(json.dumps(data), encoding="utf-8")

    again = ec.fetch_average_deck("Trostani, Selesnya's Voice", bracket=3)

    assert again is not None and len(seen) == 2


@pytest.mark.parametrize("body", ["[]", "null", '"text"', "{}"])
def test_salt_cache_of_the_wrong_shape_is_a_miss(cache_dir, monkeypatch, body):
    salt_dir = cache_dir.parent / "edhrec_salt"
    salt_dir.mkdir(parents=True)
    (salt_dir / "top-salt.json").write_text(body, encoding="utf-8")
    monkeypatch.setattr(ec, "_try_fetch_page_payload", lambda path: None)

    def fail(url):
        raise OSError("offline")
    monkeypatch.setattr(ec, "_http_get_text_with_retry", fail)

    assert ec.fetch_salt_list() == {}


@pytest.mark.parametrize("fetch", [ec.fetch_top_cards, ec.fetch_top_commanders])
def test_top_cache_holding_a_list_is_a_miss(cache_dir, monkeypatch, fetch):
    cache_dir.mkdir(parents=True)
    for name in ("top-year.json", "top-commanders-year.json"):
        (cache_dir / name).write_text("[]", encoding="utf-8")

    def fail(url):
        raise OSError("offline")
    monkeypatch.setattr(ec, "_http_get_text_with_retry", fail)

    assert fetch("year") == []
