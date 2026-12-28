"""scryfall_client tests. Pure-offline — no network in unit tests.

The `lookup_card` HTTP call is exercised by integration runs; here we test the
deterministic helpers (color normalization, .dck commander parsing, cache hit
path) plus mocked-failure behavior.
"""
import json
from pathlib import Path

import pytest

from commander_builder.scryfall_client import (
    _parse_commander_names_from_dck,
    color_identity_for_commander,
    lookup_card,
    normalize_color_identity,
)


# --- normalize_color_identity ----------------------------------------------

def test_normalize_color_identity_orders_to_wubrg():
    assert normalize_color_identity(["G", "W", "U"]) == "WUG"
    assert normalize_color_identity(["b", "r"]) == "BR"


def test_normalize_color_identity_empty_for_colorless():
    assert normalize_color_identity([]) == ""


def test_normalize_color_identity_dedups():
    assert normalize_color_identity(["W", "W", "B"]) == "WB"


def test_normalize_color_identity_handles_garbage():
    # Non-string elements should be ignored, not crash.
    assert normalize_color_identity(["W", None, 5, "B"]) == "WB"


# --- _parse_commander_names_from_dck ---------------------------------------

def _write_dck(tmp_path, content: str) -> Path:
    p = tmp_path / "test.dck"
    p.write_text(content, encoding="utf-8")
    return p


def test_parse_commander_names_basic(tmp_path):
    p = _write_dck(tmp_path, "\n".join([
        "[metadata]",
        "Name=Test",
        "[Commander]",
        "1 Atraxa, Praetors' Voice|CMM|1",
        "[Main]",
        "1 Sol Ring|CMM|1",
    ]))
    assert _parse_commander_names_from_dck(p) == ["Atraxa, Praetors' Voice"]


def test_parse_commander_names_handles_partner_pairs(tmp_path):
    p = _write_dck(tmp_path, "\n".join([
        "[Commander]",
        "1 Krark, the Thumbless|MH2|123",
        "1 Sakashima of a Thousand Faces|CMR|45",
        "[Main]",
        "1 Sol Ring",
    ]))
    names = _parse_commander_names_from_dck(p)
    assert names == ["Krark, the Thumbless", "Sakashima of a Thousand Faces"]


def test_parse_commander_names_no_set_suffix(tmp_path):
    p = _write_dck(tmp_path, "\n".join([
        "[Commander]",
        "1 Foo Commander",
    ]))
    assert _parse_commander_names_from_dck(p) == ["Foo Commander"]


def test_parse_commander_names_missing_section(tmp_path):
    p = _write_dck(tmp_path, "\n".join([
        "[Main]",
        "1 Sol Ring",
    ]))
    assert _parse_commander_names_from_dck(p) == []


def test_parse_commander_names_missing_file():
    assert _parse_commander_names_from_dck(Path("/does/not/exist.dck")) == []


# --- lookup_card cache hit (no network) ------------------------------------

def test_lookup_card_uses_cache(tmp_path, monkeypatch):
    # Pre-populate the cache and verify lookup_card doesn't try to fetch.
    monkeypatch.setattr("commander_builder.scryfall_client.CACHE_DIR", tmp_path)
    fake = {"name": "Foo", "color_identity": ["W", "B"]}
    (tmp_path / "foo.json").write_text('{"name": "Foo", "color_identity": ["W", "B"]}', encoding="utf-8")

    def fail_fetch(url):
        raise AssertionError(f"Should not have fetched {url}")
    monkeypatch.setattr("commander_builder.scryfall_client._http_get_json", fail_fetch)

    out = lookup_card("Foo")
    assert out == fake


def test_lookup_card_handles_404(tmp_path, monkeypatch):
    monkeypatch.setattr("commander_builder.scryfall_client.CACHE_DIR", tmp_path)
    monkeypatch.setattr("commander_builder.scryfall_client.REQUEST_SLEEP_SEC", 0)

    import urllib.error
    def raise_404(url):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
    monkeypatch.setattr("commander_builder.scryfall_client._http_get_json", raise_404)

    assert lookup_card("Nonexistent Card") is None


def test_lookup_card_empty_name():
    assert lookup_card("") is None


def test_lookup_card_cache_only_never_fetches(tmp_path, monkeypatch):
    monkeypatch.setattr("commander_builder.scryfall_client.CACHE_DIR", tmp_path)

    def fail_fetch(url):
        raise AssertionError(f"Should not have fetched {url}")
    monkeypatch.setattr("commander_builder.scryfall_client._http_get_json", fail_fetch)

    # Nothing cached + cache_only → None, no network attempt.
    assert lookup_card("Uncached Card", cache_only=True) is None

    # And the miss is NOT negatively memoized — "not snapshotted yet"
    # is not a 404, so a later networked call must still fetch.
    fake = {"name": "Uncached Card"}
    monkeypatch.setattr("commander_builder.scryfall_client.REQUEST_SLEEP_SEC", 0)
    monkeypatch.setattr(
        "commander_builder.scryfall_client._http_get_json", lambda url: fake,
    )
    assert lookup_card("Uncached Card") == fake


def test_lookup_card_cache_only_serves_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr("commander_builder.scryfall_client.CACHE_DIR", tmp_path)
    fake = {"name": "Foo", "color_identity": ["W", "B"]}
    (tmp_path / "foo.json").write_text(
        '{"name": "Foo", "color_identity": ["W", "B"]}', encoding="utf-8",
    )

    def fail_fetch(url):
        raise AssertionError(f"Should not have fetched {url}")
    monkeypatch.setattr("commander_builder.scryfall_client._http_get_json", fail_fetch)

    assert lookup_card("Foo", cache_only=True) == fake


# --- refresh_card (force-fetch, bypass cache) -----------------------------

def test_refresh_card_writes_fresh_snapshot(tmp_path, monkeypatch):
    from commander_builder.scryfall_client import refresh_card

    monkeypatch.setattr("commander_builder.scryfall_client.CACHE_DIR", tmp_path)
    monkeypatch.setattr("commander_builder.scryfall_client.REQUEST_SLEEP_SEC", 0)
    # Even if a stale cache file exists, refresh_card should re-fetch.
    (tmp_path / "sol_ring.json").write_text(
        '{"name": "Sol Ring", "oracle_text": "STALE"}', encoding="utf-8",
    )
    monkeypatch.setattr(
        "commander_builder.scryfall_client._http_get_json",
        lambda url: {"name": "Sol Ring", "oracle_text": "FRESH"},
    )

    result = refresh_card("Sol Ring")
    assert result["oracle_text"] == "FRESH"
    on_disk = json.loads((tmp_path / "sol_ring.json").read_text(encoding="utf-8"))
    assert on_disk["oracle_text"] == "FRESH"


def test_refresh_card_returns_none_on_404(tmp_path, monkeypatch):
    from commander_builder.scryfall_client import refresh_card
    import urllib.error

    monkeypatch.setattr("commander_builder.scryfall_client.CACHE_DIR", tmp_path)
    monkeypatch.setattr("commander_builder.scryfall_client.REQUEST_SLEEP_SEC", 0)

    def raise_404(url):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
    monkeypatch.setattr(
        "commander_builder.scryfall_client._http_get_json", raise_404
    )

    assert refresh_card("Nonexistent") is None
    # No file written on miss.
    assert not (tmp_path / "nonexistent.json").exists()


def test_refresh_card_empty_name():
    from commander_builder.scryfall_client import refresh_card
    assert refresh_card("") is None


# --- lookup_card_prints (all-printings cache) -------------------------------

def _full_printing(**over):
    """A Scryfall-shaped card object with extra fields the trim must drop."""
    base = {
        "name": "Counterspell",
        "set": "dsc",
        "set_name": "Duskmourn Commander",
        "set_type": "commander",
        "collector_number": "114",
        "border_color": "black",
        "oversized": False,
        "digital": False,
        "prices": {"usd": "3.88", "usd_foil": None, "usd_etched": None,
                   "eur": "2.89", "tix": "1.29"},
        "legalities": {"commander": "legal", "modern": "legal"},
        "oracle_text": "Counter target spell.",   # must be trimmed away
        "image_uris": {"png": "http://example/x.png"},  # ditto
    }
    base.update(over)
    return base


def test_lookup_card_prints_fetches_trims_and_caches(tmp_path, monkeypatch):
    from commander_builder.scryfall_client import lookup_card_prints

    monkeypatch.setattr(
        "commander_builder.scryfall_client.PRINTS_CACHE_DIR", tmp_path,
    )
    monkeypatch.setattr("commander_builder.scryfall_client.REQUEST_SLEEP_SEC", 0)
    monkeypatch.setattr(
        "commander_builder.scryfall_client._http_get_json",
        lambda url: {"data": [_full_printing()], "has_more": False},
    )

    out = lookup_card_prints("Counterspell")
    assert isinstance(out, list) and len(out) == 1
    p = out[0]
    # Pricing-relevant fields kept…
    assert p["set"] == "dsc"
    assert p["collector_number"] == "114"
    assert p["prices"]["usd"] == "3.88"
    assert p["legalities"] == {"commander": "legal"}
    # …bulk fields trimmed (cache size + documented downstream contract).
    assert "oracle_text" not in p
    assert "image_uris" not in p
    # Cached under a "printings" key so the format can grow metadata.
    on_disk = json.loads(
        (tmp_path / "counterspell.json").read_text(encoding="utf-8"),
    )
    assert on_disk["printings"] == out


def test_lookup_card_prints_uses_cache_without_network(tmp_path, monkeypatch):
    from commander_builder.scryfall_client import lookup_card_prints

    monkeypatch.setattr(
        "commander_builder.scryfall_client.PRINTS_CACHE_DIR", tmp_path,
    )
    (tmp_path / "foo.json").write_text(
        '{"name": "Foo", "printings": [{"set": "abc"}]}', encoding="utf-8",
    )

    def fail_fetch(url):
        raise AssertionError(f"Should not have fetched {url}")
    monkeypatch.setattr(
        "commander_builder.scryfall_client._http_get_json", fail_fetch,
    )
    assert lookup_card_prints("Foo") == [{"set": "abc"}]


def test_lookup_card_prints_follows_pagination(tmp_path, monkeypatch):
    from commander_builder.scryfall_client import lookup_card_prints

    monkeypatch.setattr(
        "commander_builder.scryfall_client.PRINTS_CACHE_DIR", tmp_path,
    )
    monkeypatch.setattr("commander_builder.scryfall_client.REQUEST_SLEEP_SEC", 0)
    pages = {
        None: {"data": [_full_printing(set="aaa")], "has_more": True,
               "next_page": "http://page2"},
        "http://page2": {"data": [_full_printing(set="bbb")],
                         "has_more": False},
    }

    def fake_fetch(url):
        return pages["http://page2"] if url == "http://page2" else pages[None]
    monkeypatch.setattr(
        "commander_builder.scryfall_client._http_get_json", fake_fetch,
    )
    out = lookup_card_prints("Counterspell")
    assert [p["set"] for p in out] == ["aaa", "bbb"]


def test_lookup_card_prints_cache_only_never_fetches(tmp_path, monkeypatch):
    from commander_builder.scryfall_client import lookup_card_prints

    monkeypatch.setattr(
        "commander_builder.scryfall_client.PRINTS_CACHE_DIR", tmp_path,
    )

    def fail_fetch(url):
        raise AssertionError(f"Should not have fetched {url}")
    monkeypatch.setattr(
        "commander_builder.scryfall_client._http_get_json", fail_fetch,
    )
    # Nothing cached + cache_only → None, no network attempt.
    assert lookup_card_prints("Uncached Card", cache_only=True) is None


def test_lookup_card_prints_returns_none_on_404(tmp_path, monkeypatch):
    from commander_builder.scryfall_client import lookup_card_prints
    import urllib.error

    monkeypatch.setattr(
        "commander_builder.scryfall_client.PRINTS_CACHE_DIR", tmp_path,
    )
    monkeypatch.setattr("commander_builder.scryfall_client.REQUEST_SLEEP_SEC", 0)

    def raise_404(url):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
    monkeypatch.setattr(
        "commander_builder.scryfall_client._http_get_json", raise_404,
    )
    assert lookup_card_prints("Nonexistent") is None
    # No cache file written on miss.
    assert not (tmp_path / "nonexistent.json").exists()


def test_lookup_card_prints_propagates_network_errors(tmp_path, monkeypatch):
    """URLError must NOT be swallowed — deck_pricing's offline circuit
    breaker needs to distinguish 'offline' from 'card doesn't exist'."""
    from commander_builder.scryfall_client import lookup_card_prints
    import urllib.error

    monkeypatch.setattr(
        "commander_builder.scryfall_client.PRINTS_CACHE_DIR", tmp_path,
    )
    monkeypatch.setattr("commander_builder.scryfall_client.REQUEST_SLEEP_SEC", 0)

    def raise_urlerror(url):
        raise urllib.error.URLError("connection refused")
    monkeypatch.setattr(
        "commander_builder.scryfall_client._http_get_json", raise_urlerror,
    )
    with pytest.raises(urllib.error.URLError):
        lookup_card_prints("Counterspell")


def test_lookup_card_prints_empty_name():
    from commander_builder.scryfall_client import lookup_card_prints
    assert lookup_card_prints("") is None


# --- color_identity_for_commander ------------------------------------------

def test_color_identity_for_commander_uses_scryfall(tmp_path, monkeypatch):
    p = _write_dck(tmp_path, "\n".join([
        "[Commander]",
        "1 Atraxa, Praetors' Voice",
        "[Main]",
        "1 Sol Ring",
    ]))
    monkeypatch.setattr("commander_builder.scryfall_client.CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **_: {"color_identity": ["W", "U", "B", "G"]} if "Atraxa" in name else None,
    )
    assert color_identity_for_commander(p) == "WUBG"


def test_color_identity_merges_partner_pair(tmp_path, monkeypatch):
    p = _write_dck(tmp_path, "\n".join([
        "[Commander]",
        "1 Krark, the Thumbless",     # red
        "1 Sakashima of a Thousand Faces",   # blue
    ]))
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **_: {
            "Krark, the Thumbless": {"color_identity": ["R"]},
            "Sakashima of a Thousand Faces": {"color_identity": ["U"]},
        }.get(name),
    )
    assert color_identity_for_commander(p) == "UR"


def test_color_identity_for_colorless_commander(tmp_path, monkeypatch):
    p = _write_dck(tmp_path, "[Commander]\n1 Kozilek, the Great Distortion")
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **_: {"color_identity": []},
    )
    assert color_identity_for_commander(p) == ""


def test_color_identity_when_lookup_fails(tmp_path, monkeypatch):
    p = _write_dck(tmp_path, "[Commander]\n1 Mystery Commander")
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **_: None,
    )
    assert color_identity_for_commander(p) == ""


# ---------------------------------------------------------------------------
# format_card_for_display + diff_oracle_text — FP-009 parity API
# ---------------------------------------------------------------------------

def test_format_card_for_display_renders_known_card(monkeypatch):
    from commander_builder.scryfall_client import format_card_for_display
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **_: {
            "name": "Lightning Bolt",
            "mana_cost": "{R}",
            "type_line": "Instant",
            "oracle_text": "Lightning Bolt deals 3 damage to any target.",
            "cmc": 1.0,
            "color_identity": ["R"],
        },
    )
    text = format_card_for_display("Lightning Bolt")
    assert "Lightning Bolt" in text
    assert "{R}" in text
    assert "Instant" in text
    assert "deals 3 damage" in text
    assert "Color identity: R" in text
    assert "CMC: 1" in text


def test_format_card_for_display_returns_empty_when_unknown(monkeypatch):
    from commander_builder.scryfall_client import format_card_for_display
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **_: None,
    )
    assert format_card_for_display("Made Up") == ""


def test_format_card_for_display_includes_pt_for_creatures(monkeypatch):
    from commander_builder.scryfall_client import format_card_for_display
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **_: {
            "name": "Llanowar Elves", "mana_cost": "{G}",
            "type_line": "Creature - Elf Druid",
            "oracle_text": "{T}: Add {G}.",
            "cmc": 1.0, "color_identity": ["G"],
            "power": 1, "toughness": 1,
        },
    )
    assert "1/1" in format_card_for_display("Llanowar Elves")


def test_format_card_for_display_handles_empty_name(monkeypatch):
    from commander_builder.scryfall_client import format_card_for_display
    assert format_card_for_display("") == ""


def test_diff_oracle_text_detects_change(monkeypatch):
    from commander_builder.scryfall_client import diff_oracle_text
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **_: {"name": "Bolt", "oracle_text": "Old text."},
    )
    diff = diff_oracle_text("Bolt", "New text.")
    assert diff is not None
    assert diff["changed"] is True
    assert diff["before"] == "Old text."
    assert diff["after"] == "New text."


def test_diff_oracle_text_reports_no_change(monkeypatch):
    from commander_builder.scryfall_client import diff_oracle_text
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **_: {"name": "Bolt", "oracle_text": "Same."},
    )
    assert diff_oracle_text("Bolt", "Same.")["changed"] is False


def test_diff_oracle_text_returns_none_when_unknown(monkeypatch):
    from commander_builder.scryfall_client import diff_oracle_text
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **_: None,
    )
    assert diff_oracle_text("Mystery", "anything") is None


# --- P1: process-level lookup memo + negative caching -----------------------
# (OPTIMIZATION_AUDIT_2026-07-25 P1. The autouse conftest fixture clears
# the memo between tests, so each test starts cold.)

import urllib.error

from commander_builder import scryfall_client as sc


@pytest.fixture
def cache_dir(tmp_path, monkeypatch):
    d = tmp_path / "snaps"
    d.mkdir()
    monkeypatch.setattr(sc, "CACHE_DIR", d)
    return d


def _snapshot(cache_dir, name, payload):
    p = cache_dir / f"{sc._slug(name)}.json"
    p.write_text(json.dumps(payload), encoding="utf-8")
    return p


def _http_counter(monkeypatch, payload=None, status=None):
    calls = {"n": 0}

    def fake(url):
        calls["n"] += 1
        if status is not None:
            raise urllib.error.HTTPError(url, status, "err", None, None)
        return payload

    monkeypatch.setattr(sc, "_http_get_json", fake)
    monkeypatch.setattr(sc, "REQUEST_SLEEP_SEC", 0)
    return calls


def test_lookup_memo_serves_repeat_calls_without_disk(cache_dir, monkeypatch):
    _http_counter(monkeypatch, status=500)  # any I/O would raise loudly
    snap = _snapshot(cache_dir, "Sol Ring", {"name": "Sol Ring"})
    assert lookup_card("Sol Ring")["name"] == "Sol Ring"
    snap.unlink()  # disk gone — only the memo can answer now
    assert lookup_card("Sol Ring")["name"] == "Sol Ring"


def test_lookup_memo_caches_404_misses(cache_dir, monkeypatch):
    calls = _http_counter(monkeypatch, status=404)
    assert lookup_card("Not A Card") is None
    assert lookup_card("Not A Card") is None
    assert calls["n"] == 1  # second miss answered from the memo


def test_lookup_cache_false_bypasses_memo(cache_dir, monkeypatch):
    calls = _http_counter(monkeypatch, payload={"name": "Fresh"})
    _snapshot(cache_dir, "Sol Ring", {"name": "Stale"})
    assert lookup_card("Sol Ring")["name"] == "Stale"   # memo populated
    assert lookup_card("Sol Ring", cache=False)["name"] == "Fresh"
    assert calls["n"] == 1
    # cache=False never wrote the memo — cached path still serves Stale.
    assert lookup_card("Sol Ring")["name"] == "Stale"


def test_refresh_card_updates_the_memo(cache_dir, monkeypatch):
    _http_counter(monkeypatch, payload={"name": "Sol Ring", "v": 2})
    _snapshot(cache_dir, "Sol Ring", {"name": "Sol Ring", "v": 1})
    assert lookup_card("Sol Ring")["v"] == 1
    assert sc.refresh_card("Sol Ring")["v"] == 2
    assert lookup_card("Sol Ring")["v"] == 2  # memo invalidated


def test_lookup_memo_keys_on_cache_dir(tmp_path, monkeypatch):
    _http_counter(monkeypatch, status=500)
    d1, d2 = tmp_path / "a", tmp_path / "b"
    d1.mkdir(); d2.mkdir()
    monkeypatch.setattr(sc, "CACHE_DIR", d1)
    _snapshot(d1, "Sol Ring", {"name": "From A"})
    assert lookup_card("Sol Ring")["name"] == "From A"
    monkeypatch.setattr(sc, "CACHE_DIR", d2)
    _snapshot(d2, "Sol Ring", {"name": "From B"})
    # Different dir -> different memo entry, not A's cached answer.
    assert lookup_card("Sol Ring")["name"] == "From B"


def test_lookup_memo_is_bounded(cache_dir, monkeypatch):
    monkeypatch.setattr(sc, "_LOOKUP_MEMO_MAX", 3)
    for i in range(5):
        _snapshot(cache_dir, f"Card {i}", {"name": f"Card {i}"})
        lookup_card(f"Card {i}")
    assert len(sc._LOOKUP_MEMO) <= 3


def test_refresh_card_404_evicts_stale_memo_and_snapshot(cache_dir, monkeypatch):
    """A 404 on refresh means Scryfall disowned the name (gone/renamed).
    Both stale layers must be evicted: before this fix the positive memo
    entry and the disk snapshot survived, so lookup_card kept serving
    data for a card Scryfall says doesn't exist."""
    snap = _snapshot(cache_dir, "Renamed Card", {"name": "Renamed Card"})
    assert lookup_card("Renamed Card")["name"] == "Renamed Card"  # memo warm
    calls = _http_counter(monkeypatch, status=404)
    assert sc.refresh_card("Renamed Card") is None
    assert not snap.exists()  # snapshot evicted alongside the memo entry
    # Subsequent lookups answer None from the negative memo — the stale
    # dict is gone and the 404 verdict is not re-fetched.
    assert lookup_card("Renamed Card") is None
    assert calls["n"] == 1  # only refresh_card itself hit the network


def test_lookup_card_returns_defensive_copies(cache_dir, monkeypatch):
    """lookup_card hands out a fresh top-level dict per call, so a caller
    that mutates its result cannot poison the process-wide memo. (The
    copy is shallow — nested values stay shared and READ-ONLY; see the
    memo contract note in scryfall_client.)"""
    _http_counter(monkeypatch, status=500)  # any refetch would raise loudly
    _snapshot(cache_dir, "Sol Ring", {"name": "Sol Ring", "cmc": 1})
    first = lookup_card("Sol Ring")   # disk-load branch
    first["name"] = "MUTATED"
    first["injected"] = True
    second = lookup_card("Sol Ring")  # memo-hit branch
    assert second == {"name": "Sol Ring", "cmc": 1}
    assert second is not first
    second["name"] = "ALSO MUTATED"   # memo-hit copies are independent too
    assert lookup_card("Sol Ring")["name"] == "Sol Ring"


# --- memo freshness, network breaker, atomic snapshot writes ---------------
#
# The two card payloads are real snapshot files, copied whole from the
# local Scryfall snapshot cache (oracle_snapshots/sol_ring.json and
# arcane_signet.json, written from the oracle_cards export of 2026-12-22).

_FIXTURES = Path(__file__).parent / "fixtures"
_SOL_RING_SNAPSHOT = _FIXTURES / "scryfall_snapshot_sol_ring_2026-12-22.json"
_ARCANE_SIGNET_SNAPSHOT = (
    _FIXTURES / "scryfall_snapshot_arcane_signet_2026-12-22.json")


@pytest.fixture
def clock(monkeypatch):
    """A clock the test moves by hand: ``clock["now"] += seconds``."""
    state = {"now": 1000.0}
    monkeypatch.setattr(sc, "_monotonic", lambda: state["now"])
    return state


def _network_down(monkeypatch):
    """Every request fails the way an unreachable host does."""
    calls = {"n": 0}

    def fake(url):
        calls["n"] += 1
        raise urllib.error.URLError("no route to host")

    monkeypatch.setattr(sc, "_http_get_json", fake)
    monkeypatch.setattr(sc, "REQUEST_SLEEP_SEC", 0)
    return calls


def _replace_snapshot(path, source):
    """Overwrite a snapshot with another card's file, mtime moved on."""
    import os

    before = path.stat().st_mtime_ns
    path.write_bytes(source.read_bytes())
    os.utime(path, ns=(before + 5_000_000_000, before + 5_000_000_000))


def test_lookup_memo_rereads_a_snapshot_that_changed_on_disk(
        cache_dir, monkeypatch, clock):
    _http_counter(monkeypatch, status=500)  # any request would raise
    snap = cache_dir / "sol_ring.json"
    snap.write_bytes(_SOL_RING_SNAPSHOT.read_bytes())
    assert lookup_card("Sol Ring")["name"] == "Sol Ring"

    _replace_snapshot(snap, _ARCANE_SIGNET_SNAPSHOT)

    # Inside the re-stat interval the remembered card is served as is.
    clock["now"] += 59
    assert lookup_card("Sol Ring")["name"] == "Sol Ring"
    # Past it the file is stat'ed, seen changed, and read again.
    clock["now"] += 2
    assert lookup_card("Sol Ring")["name"] == "Arcane Signet"


def test_lookup_memo_keeps_an_unchanged_snapshot_after_the_restat(
        cache_dir, monkeypatch, clock):
    _http_counter(monkeypatch, status=500)
    snap = cache_dir / "sol_ring.json"
    snap.write_bytes(_SOL_RING_SNAPSHOT.read_bytes())
    first = lookup_card("Sol Ring")

    clock["now"] += 3600
    reads = {"n": 0}
    real_read_text = Path.read_text

    def counting_read_text(self, *a, **k):
        reads["n"] += 1
        return real_read_text(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", counting_read_text)

    assert lookup_card("Sol Ring") == first
    assert lookup_card("Sol Ring") == first
    assert reads["n"] == 0  # same mtime: no re-read


def test_lookup_memo_forgets_a_404_after_fifteen_minutes(
        cache_dir, monkeypatch, clock):
    calls = _http_counter(monkeypatch, status=404)
    assert lookup_card("Not A Card") is None
    clock["now"] += 14 * 60
    assert lookup_card("Not A Card") is None
    assert calls["n"] == 1  # still remembered

    clock["now"] += 2 * 60
    assert lookup_card("Not A Card") is None
    assert calls["n"] == 2  # asked again


def test_network_failure_makes_later_lookups_cache_only(
        cache_dir, monkeypatch, clock, capsys):
    calls = _network_down(monkeypatch)
    (cache_dir / "sol_ring.json").write_bytes(_SOL_RING_SNAPSHOT.read_bytes())

    with pytest.raises(urllib.error.URLError):
        lookup_card("Arcane Signet")
    assert calls["n"] == 1
    assert sc.network_breaker_open()

    # One outage is not retried per card: no further requests.
    assert lookup_card("Arcane Signet") is None
    assert lookup_card("Command Tower") is None
    assert calls["n"] == 1
    # Cached cards are still served.
    assert lookup_card("Sol Ring")["name"] == "Sol Ring"
    # Said once, in plain characters.
    err = capsys.readouterr().err
    assert err.count("using cached cards only") == 1
    assert err.isascii()


def test_network_breaker_closes_after_sixty_seconds(
        cache_dir, monkeypatch, clock):
    calls = _network_down(monkeypatch)
    with pytest.raises(urllib.error.URLError):
        lookup_card("Arcane Signet")

    clock["now"] += 59
    assert lookup_card("Arcane Signet") is None
    assert calls["n"] == 1

    clock["now"] += 2
    monkeypatch.setattr(
        sc, "_http_get_json",
        lambda url: json.loads(_ARCANE_SIGNET_SNAPSHOT.read_text("utf-8")))
    assert lookup_card("Arcane Signet")["name"] == "Arcane Signet"
    assert not sc.network_breaker_open()


def test_cache_only_window_miss_is_not_remembered_as_a_404(
        cache_dir, monkeypatch, clock):
    _network_down(monkeypatch)
    with pytest.raises(urllib.error.URLError):
        lookup_card("Sol Ring")
    assert lookup_card("Arcane Signet") is None  # window open, no request

    sc.reset_network_breaker()
    monkeypatch.setattr(
        sc, "_http_get_json",
        lambda url: json.loads(_ARCANE_SIGNET_SNAPSHOT.read_text("utf-8")))
    assert lookup_card("Arcane Signet")["name"] == "Arcane Signet"


def test_force_network_and_refresh_ignore_the_breaker(
        cache_dir, monkeypatch, clock):
    calls = _network_down(monkeypatch)
    with pytest.raises(urllib.error.URLError):
        lookup_card("Sol Ring")
    assert calls["n"] == 1

    with pytest.raises(urllib.error.URLError):
        lookup_card("Sol Ring", force_network=True)
    assert calls["n"] == 2
    with pytest.raises(urllib.error.URLError):
        sc.refresh_card("Sol Ring")
    assert calls["n"] == 3


def test_reset_network_breaker_lets_the_next_lookup_try_again(
        cache_dir, monkeypatch, clock):
    calls = _network_down(monkeypatch)
    with pytest.raises(urllib.error.URLError):
        lookup_card("Sol Ring")

    sc.reset_network_breaker()

    with pytest.raises(urllib.error.URLError):
        lookup_card("Sol Ring")
    assert calls["n"] == 2


@pytest.mark.parametrize("status", [404, 500, 429])
def test_an_http_error_status_does_not_open_the_breaker(
        cache_dir, monkeypatch, clock, status):
    """The server answered: that is not an outage."""
    _http_counter(monkeypatch, status=status)
    try:
        lookup_card("Sol Ring")
    except urllib.error.HTTPError:
        pass

    assert not sc.network_breaker_open()


def test_a_timeout_opens_the_breaker(cache_dir, monkeypatch, clock):
    def fake(url):
        raise TimeoutError("timed out")

    monkeypatch.setattr(sc, "_http_get_json", fake)
    monkeypatch.setattr(sc, "REQUEST_SLEEP_SEC", 0)

    with pytest.raises(TimeoutError):
        lookup_card("Sol Ring")

    assert sc.network_breaker_open()


def test_fetched_snapshot_is_written_whole_with_no_temp_file_left(
        cache_dir, monkeypatch):
    payload = json.loads(_SOL_RING_SNAPSHOT.read_text("utf-8"))
    _http_counter(monkeypatch, payload=payload)

    assert lookup_card("Sol Ring")["name"] == "Sol Ring"

    assert [p.name for p in cache_dir.iterdir()] == ["sol_ring.json"]
    assert json.loads(
        (cache_dir / "sol_ring.json").read_text("utf-8")) == payload


def test_failed_snapshot_write_keeps_the_old_file(cache_dir, monkeypatch):
    """The new text goes to a temp file first; if the swap fails, the
    snapshot on disk is the old one, whole, and the temp file is gone."""
    import os

    snap = cache_dir / "sol_ring.json"
    snap.write_bytes(_SOL_RING_SNAPSHOT.read_bytes())

    def failing_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", failing_replace)

    with pytest.raises(OSError):
        sc.write_snapshot_text(
            snap, _ARCANE_SIGNET_SNAPSHOT.read_text("utf-8"))

    assert snap.read_bytes() == _SOL_RING_SNAPSHOT.read_bytes()
    assert [p.name for p in cache_dir.iterdir()] == ["sol_ring.json"]
