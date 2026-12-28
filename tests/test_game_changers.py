"""game_changers tests — fetch path mocked; fallback list verified."""
import json
from pathlib import Path

import pytest

from commander_builder.game_changers import (
    _FALLBACK,
    _MIN_SCRAPED_NAMES,
    _parse_card_names_from_html,
    _scrape_is_trustworthy,
    fetch_game_changers,
    is_game_changer,
    load_game_changers,
)


def _scrape_html(names) -> str:
    """Minimal WotC-page-shaped HTML carrying ``names`` as <li> items."""
    items = "".join(f"<li>{n}</li>" for n in names)
    return f"<html><body><main><ul>{items}</ul></main></body></html>"


def test_parser_strips_nav_header_footer_chrome():
    """Site-chrome <li> items in <nav>/<header>/<footer>/<aside> wrappers
    must NOT be returned as card names (the prior parser let "About",
    "Privacy Policy", "Wizards Play Network", etc. through).
    """
    html = """
    <html><body>
    <nav><ul>
        <li><a href="/about">About</a></li>
        <li><a href="/privacy">Privacy Policy</a></li>
        <li><a href="/wpn">Wizards Play Network</a></li>
    </ul></nav>
    <header><ul><li>Articles</li><li>Events</li></ul></header>
    <main>
        <ul>
            <li>Sol Ring</li>
            <li>Demonic Tutor</li>
            <li>Yawgmoth, Thran Physician</li>
        </ul>
    </main>
    <footer><ul><li>Terms</li><li>Sitemap</li></ul></footer>
    </body></html>
    """
    out = _parse_card_names_from_html(html)
    assert "Sol Ring" in out
    assert "Demonic Tutor" in out
    assert "Yawgmoth, Thran Physician" in out
    # Chrome must be stripped:
    for chrome in ("About", "Privacy Policy", "Wizards Play Network",
                   "Articles", "Events", "Terms", "Sitemap"):
        assert chrome not in out, f"chrome leaked: {chrome!r}"


def test_parser_decodes_html_entities_and_rejects_ampersand():
    """``&amp;`` must decode to ``&`` and then the entry must be rejected
    (no Magic card has ``&`` in its name -- this kills the
    "Banned &amp; Restricted List" entry the prior parser persisted)."""
    html = "<main><ul><li>Banned &amp; Restricted List</li><li>Sol Ring</li></ul></main>"
    out = _parse_card_names_from_html(html)
    assert "Sol Ring" in out
    assert "Banned & Restricted List" not in out
    assert "Banned &amp; Restricted List" not in out


def test_cache_path_is_versioned():
    """The cache filename is versioned so files written by an older
    parser / an older list are orphaned and ignored on read -- the
    cleanest "invalidate polluted caches everywhere" mechanism.

    REPINNED 2026-12-19: ``.v2.json`` -> ``.v3.json``. WHY the bump was
    required and not cosmetic is pinned by
    test_a_pre_2026_12_14_cache_would_have_passed_the_trust_bar below."""
    from commander_builder.game_changers import CACHE_PATH
    assert CACHE_PATH.name == "game_changers.v3.json", (
        f"unversioned cache path would still read pre-fix files: {CACHE_PATH}"
    )


def test_load_filters_punctuation_chrome_from_cache(tmp_path, monkeypatch):
    """Defense in depth: even if a cache somehow contains entries with
    sentence punctuation or ampersands (e.g. "Banned & Restricted List"),
    the post-read filter strips them. (Single-word chrome like "About"
    cannot be filtered after the fact -- the parser + cache-version bump
    handle that on the write side.)
    """
    from commander_builder import game_changers as gc
    polluted_cache = tmp_path / "gc.v2.json"
    # The cache body has to be a *trustworthy* list or the whole entry is
    # rejected before the per-name filter matters (see
    # test_untrusted_cache_is_not_served), so pollute a real one.
    polluted_cache.write_text(json.dumps({
        "cards": sorted(_FALLBACK) + [
            "Banned & Restricted List",      # has & -> filtered
            "Some sentence: with colon",     # has : -> filtered
            "Sol Ring",                      # legitimate
        ],
    }), encoding="utf-8")
    monkeypatch.setattr(gc, "CACHE_PATH", polluted_cache)
    monkeypatch.setattr(gc, "_cache_is_fresh", lambda p: True)
    out = fetch_game_changers(use_cache=True)
    assert "Sol Ring" in out
    assert "Demonic Tutor" in out
    assert "Banned & Restricted List" not in out
    assert "Some sentence: with colon" not in out


def test_fallback_includes_canonical_high_power_cards():
    """Sanity check the bundled list. Anything missing here would be a
    regression in audit prompt sync."""
    must_have = {
        "Smothering Tithe", "Cyclonic Rift", "Demonic Tutor",
        "Mana Crypt" if False else "Mana Vault", "Gaea's Cradle",
        "The One Ring", "Thassa's Oracle", "Underworld Breach",
    }
    assert must_have <= _FALLBACK


def test_parse_card_names_from_html_extracts_li_items():
    html = """
    <ul>
      <li>Smothering Tithe</li>
      <li>Cyclonic Rift</li>
      <li>This is a long sentence that shouldn't be matched as a card name.</li>
      <li>has a colon: not a card</li>
      <li>lowercase start</li>
    </ul>
    """
    names = _parse_card_names_from_html(html)
    assert "Smothering Tithe" in names
    assert "Cyclonic Rift" in names
    # Filtered out:
    assert not any("colon" in n for n in names)
    assert not any("lowercase" in n for n in names)
    assert not any("sentence" in n for n in names)


def test_parse_handles_html_entities_and_nested_tags():
    html = "<li><strong>Demonic Tutor</strong></li>"
    names = _parse_card_names_from_html(html)
    assert "Demonic Tutor" in names


def test_parse_skips_overlong_text():
    html = "<li>" + " ".join(["Word"] * 20) + "</li>"
    assert _parse_card_names_from_html(html) == set()


def test_fetch_game_changers_uses_cache(tmp_path, monkeypatch):
    cache_file = tmp_path / "game_changers.json"
    cache_file.write_text(json.dumps({
        "fetched_at": "2026-04-26T00:00:00",
        "cards": sorted(_FALLBACK) + ["Cached Card"],
        "scraped_count": len(_FALLBACK) + 1,
        "fallback_count": len(_FALLBACK),
    }), encoding="utf-8")
    monkeypatch.setattr("commander_builder.game_changers.CACHE_PATH", cache_file)

    def fail_fetch(url, timeout=None):
        raise AssertionError(f"should not have hit network: {url}")
    monkeypatch.setattr("commander_builder.game_changers._http_get_text", fail_fetch)

    cards = fetch_game_changers()
    assert "Cached Card" in cards
    assert "Cyclonic Rift" in cards


def test_fetch_game_changers_falls_back_on_network_error(tmp_path, monkeypatch):
    monkeypatch.setattr("commander_builder.game_changers.CACHE_PATH", tmp_path / "fresh.json")
    import urllib.error
    def network_down(url, timeout=None):
        raise urllib.error.URLError("offline")
    monkeypatch.setattr("commander_builder.game_changers._http_get_text", network_down)

    cards = fetch_game_changers()
    # Fallback list is what we get back.
    assert cards == set(_FALLBACK)


def test_fetch_writes_cache_after_successful_fetch(tmp_path, monkeypatch):
    cache_file = tmp_path / "fresh.json"
    monkeypatch.setattr("commander_builder.game_changers.CACHE_PATH", cache_file)
    monkeypatch.setattr(
        "commander_builder.game_changers._http_get_text",
        lambda url, timeout=None: _scrape_html(
            sorted(_FALLBACK) + ["Surprise New Card"]),
    )
    cards = fetch_game_changers()
    assert cache_file.exists()
    data = json.loads(cache_file.read_text(encoding="utf-8"))
    assert "Surprise New Card" in data["cards"]
    # The scrape carried the whole list, so the fallback names persist too.
    assert all(name in data["cards"] for name in _FALLBACK)
    # And the in-memory return matches.
    assert "Surprise New Card" in cards


def test_load_game_changers_returns_fallback_on_outer_exception(monkeypatch):
    """The outer wrapper should never raise — even if `fetch` blows up,
    audits get a non-empty list."""
    def boom(*a, **kw):
        raise RuntimeError("unexpected")
    monkeypatch.setattr("commander_builder.game_changers.fetch_game_changers", boom)
    cards = load_game_changers()
    assert cards == set(_FALLBACK)


def test_is_game_changer_lookup(monkeypatch):
    monkeypatch.setattr(
        "commander_builder.game_changers.load_game_changers",
        lambda **kw: {"Cyclonic Rift", "Smothering Tithe"},
    )
    assert is_game_changer("Cyclonic Rift") is True
    assert is_game_changer("Sol Ring") is False


def test_is_game_changer_is_case_insensitive(monkeypatch):
    """Every other card-name membership check in the codebase folds case
    (deck files / user input / EDHREC disagree on capitalization); the GC
    lookup must too — an exact-case check silently returned False for
    e.g. 'smothering tithe'."""
    monkeypatch.setattr(
        "commander_builder.game_changers.load_game_changers",
        lambda **kw: {"Cyclonic Rift", "Smothering Tithe"},
    )
    assert is_game_changer("cyclonic rift") is True
    assert is_game_changer("SMOTHERING TITHE") is True
    assert is_game_changer("CyClOnIc RiFt") is True
    assert is_game_changer("sol ring") is False


def test_failed_scrape_is_not_cached(tmp_path, monkeypatch):
    """A failed/empty WotC scrape must degrade to the fallback WITHOUT
    persisting the cache -- otherwise the fallback-only list would look
    "fresh" for the whole TTL and never retry."""
    from commander_builder import game_changers
    cache = tmp_path / "game_changers.json"
    monkeypatch.setattr(game_changers, "CACHE_PATH", cache)

    def _boom(url, *a, **kw):
        raise OSError("network down")
    monkeypatch.setattr(game_changers, "_http_get_text", _boom)

    result = game_changers.fetch_game_changers(use_cache=True)
    assert result == set(game_changers._FALLBACK)   # degrades to fallback
    assert not cache.exists()                        # but does NOT persist it


# --------------------------------------------------------------------------- #
# Merge policy: a trusted scrape REPLACES the bundled fallback
#
# The old merge returned ``scraped | _FALLBACK``. A union can only ever grow,
# so a card WotC REMOVED from the Game Changers list stayed on ours forever
# and kept flooring innocent decks to B3. These pin the replace semantics and
# the sanity gate that makes destructive replacement safe.
# --------------------------------------------------------------------------- #

def test_wotc_url_points_at_the_maintained_format_page():
    """The beta ANNOUNCEMENT post is frozen — it still carries the
    launch-era list and will never be edited again. The maintained list
    lives on the Commander format page."""
    from commander_builder.game_changers import WOTC_URL
    assert WOTC_URL == "https://magic.wizards.com/en/formats/commander"
    assert "announcements" not in WOTC_URL


def test_trusted_scrape_replaces_fallback_so_removals_stick(tmp_path, monkeypatch):
    """THE BUG THIS FIXES: WotC drops a card; the scrape omits it; the
    result must omit it too. Under the old union it came back forever."""
    from commander_builder import game_changers as gc
    monkeypatch.setattr(gc, "CACHE_PATH", tmp_path / "fresh.json")
    removed = "Braids, Cabal Minion"
    assert removed in _FALLBACK
    kept = sorted(set(_FALLBACK) - {removed})
    monkeypatch.setattr(
        gc, "_http_get_text",
        lambda url, timeout=None: _scrape_html(kept + ["Brand New Banger"]),
    )

    cards = gc.fetch_game_changers()
    assert removed not in cards          # the removal actually sticks
    assert "Brand New Banger" in cards   # and additions still land
    assert "Cyclonic Rift" in cards      # untouched entries survive


def test_trusted_scrape_logs_divergence_from_bundled_list(tmp_path, monkeypatch, capsys):
    """Divergence between a trusted scrape and _FALLBACK is the staleness
    alarm — the only signal a maintainer gets that WotC moved and the
    bundled list + audit prompt need re-syncing. It must be loud."""
    from commander_builder import game_changers as gc
    monkeypatch.setattr(gc, "CACHE_PATH", tmp_path / "fresh.json")
    kept = sorted(set(_FALLBACK) - {"Braids, Cabal Minion"})
    monkeypatch.setattr(
        gc, "_http_get_text",
        lambda url, timeout=None: _scrape_html(kept + ["Brand New Banger"]),
    )

    gc.fetch_game_changers()
    out = capsys.readouterr().err
    assert "[game_changers]" in out
    assert "Brand New Banger" in out          # reported as ADDED
    assert "Braids, Cabal Minion" in out      # reported as REMOVED


def test_identical_scrape_logs_nothing(tmp_path, monkeypatch, capsys):
    """No divergence, no alarm — the steady state must stay quiet or the
    real alarm gets ignored."""
    from commander_builder import game_changers as gc
    monkeypatch.setattr(gc, "CACHE_PATH", tmp_path / "fresh.json")
    monkeypatch.setattr(
        gc, "_http_get_text",
        lambda url, timeout=None: _scrape_html(sorted(_FALLBACK)),
    )
    assert gc.fetch_game_changers() == set(_FALLBACK)
    assert capsys.readouterr().out == ""


def test_short_parse_falls_back_wholesale_and_is_not_cached(tmp_path, monkeypatch):
    """A parse that yields a handful of names found a redesigned page or an
    error page, not the list. Fall back WHOLESALE (not union — a 3-name
    union is indistinguishable from the fallback anyway) and do NOT poison
    the cache with it for the full TTL."""
    from commander_builder import game_changers as gc
    cache = tmp_path / "fresh.json"
    monkeypatch.setattr(gc, "CACHE_PATH", cache)
    monkeypatch.setattr(
        gc, "_http_get_text",
        lambda url, timeout=None: _scrape_html(["Rhystic Study", "Cyclonic Rift"]),
    )

    assert gc.fetch_game_changers() == set(_FALLBACK)
    assert not cache.exists()


def test_garbage_parse_falls_back_wholesale_and_is_not_cached(tmp_path, monkeypatch):
    """Enough names to clear the count bar, but none of them are ours —
    that is a different page (or a broken parser), not a WotC revision."""
    from commander_builder import game_changers as gc
    cache = tmp_path / "fresh.json"
    monkeypatch.setattr(gc, "CACHE_PATH", cache)
    junk = [f"Bogus Entry {i}" for i in range(_MIN_SCRAPED_NAMES + 10)]
    monkeypatch.setattr(
        gc, "_http_get_text", lambda url, timeout=None: _scrape_html(junk),
    )

    result = gc.fetch_game_changers()
    assert result == set(_FALLBACK)
    assert "Bogus Entry 0" not in result
    assert not cache.exists()


def test_rejected_scrape_is_logged(tmp_path, monkeypatch, capsys):
    """"We parsed something and it wasn't the list" needs a human; "the
    network was down" does not. Only the former prints."""
    from commander_builder import game_changers as gc
    monkeypatch.setattr(gc, "CACHE_PATH", tmp_path / "fresh.json")
    monkeypatch.setattr(
        gc, "_http_get_text",
        lambda url, timeout=None: _scrape_html(["Rhystic Study"]),
    )
    gc.fetch_game_changers()
    assert "rejecting scrape" in capsys.readouterr().err

    import urllib.error
    def _down(url, timeout=None):
        raise urllib.error.URLError("offline")
    monkeypatch.setattr(gc, "_http_get_text", _down)
    gc.fetch_game_changers()
    assert capsys.readouterr().out == ""


def test_untrusted_cache_is_not_served(tmp_path, monkeypatch):
    """A cache entry is a persisted scrape and faces the same trust bar —
    it is returned INSTEAD of the fallback, so a truncated/hand-edited one
    must not be honored. It falls through to a live re-fetch."""
    from commander_builder import game_changers as gc
    cache = tmp_path / "gc.v2.json"
    cache.write_text(json.dumps({"cards": ["Rhystic Study"]}), encoding="utf-8")
    monkeypatch.setattr(gc, "CACHE_PATH", cache)
    monkeypatch.setattr(gc, "_cache_is_fresh", lambda p: True)
    monkeypatch.setattr(
        gc, "_http_get_text",
        lambda url, timeout=None: _scrape_html(sorted(_FALLBACK) + ["Refetched"]),
    )

    cards = gc.fetch_game_changers(use_cache=True)
    assert "Refetched" in cards  # the stale cache did not short-circuit us


def test_trust_gate_thresholds():
    """The gate itself: count bar AND overlap bar, both required."""
    fallback = sorted(_FALLBACK)
    # Real list, unchanged -> trusted, 100% overlap.
    trusted, overlap = _scrape_is_trustworthy(set(fallback))
    assert trusted and overlap == 1.0
    # Too few names -> rejected regardless of overlap quality.
    trusted, _ = _scrape_is_trustworthy(set(fallback[:_MIN_SCRAPED_NAMES - 1]))
    assert not trusted
    # Enough names, none of them ours -> rejected on overlap.
    trusted, overlap = _scrape_is_trustworthy(
        {f"Bogus {i}" for i in range(_MIN_SCRAPED_NAMES + 10)})
    assert not trusted and overlap == 0.0
    # Additions must NOT count against a scrape (overlap is fallback
    # coverage, not Jaccard).
    trusted, overlap = _scrape_is_trustworthy(
        set(fallback) | {f"New Card {i}" for i in range(50)})
    assert trusted and overlap == 1.0


def test_load_game_changers_memoizes_within_process(monkeypatch):
    """The 2026-07-25 perf pass: repeat calls must not re-fetch. Before the
    memo, the rejected-scrape path performed a live HTTPS round-trip on
    EVERY call (~6 per deck build) because a failed scrape deliberately
    never writes the disk cache."""
    from commander_builder import game_changers as gc
    calls = {"n": 0}

    def counting_fetch(use_cache=True):
        calls["n"] += 1
        return {"Rhystic Study"}

    monkeypatch.setattr(gc, "fetch_game_changers", counting_fetch)
    gc.clear_memo()
    first = gc.load_game_changers()
    second = gc.load_game_changers()
    assert first == second == {"Rhystic Study"}
    assert calls["n"] == 1

    # force_refresh bypasses AND repopulates the memo.
    monkeypatch.setattr(
        gc, "fetch_game_changers",
        lambda use_cache=True: {"Smothering Tithe"},
    )
    refreshed = gc.load_game_changers(force_refresh=True)
    assert refreshed == {"Smothering Tithe"}
    assert gc.load_game_changers() == {"Smothering Tithe"}


def test_load_game_changers_concurrent_cold_loads_fetch_once(monkeypatch):
    """Eight threads arrive while the memo is cold. One fetches; the
    others wait for it and take its result. Before the lock each of
    them ran its own fetch."""
    import threading
    import time

    from commander_builder import game_changers as gc
    calls = {"n": 0}
    count_lock = threading.Lock()
    workers = 8
    start = threading.Barrier(workers)

    def slow_fetch(use_cache=True):
        with count_lock:
            calls["n"] += 1
        time.sleep(0.1)  # long enough for every thread to pile up
        return {"Rhystic Study"}

    monkeypatch.setattr(gc, "fetch_game_changers", slow_fetch)
    gc.clear_memo()
    results: list[set] = []

    def worker():
        start.wait(timeout=5)
        cards = gc.load_game_changers()
        with count_lock:
            results.append(cards)

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert calls["n"] == 1
    assert results == [{"Rhystic Study"}] * workers


def test_load_game_changers_force_refresh_fetches_despite_a_warm_memo(
        monkeypatch):
    from commander_builder import game_changers as gc
    calls = {"n": 0}

    def counting_fetch(use_cache=True):
        calls["n"] += 1
        return {"Rhystic Study"}

    monkeypatch.setattr(gc, "fetch_game_changers", counting_fetch)
    gc.clear_memo()
    gc.load_game_changers()

    gc.load_game_changers(force_refresh=True)

    assert calls["n"] == 2


def test_load_game_changers_memo_returns_defensive_copies(monkeypatch):
    """Callers mutate the returned set (deck_builder folds it into derived
    sets) — a shared mutable memo would leak one caller's edits into the
    next."""
    from commander_builder import game_changers as gc
    monkeypatch.setattr(
        gc, "fetch_game_changers", lambda use_cache=True: {"Rhystic Study"},
    )
    gc.clear_memo()
    first = gc.load_game_changers()
    first.add("Injected Card")
    assert gc.load_game_changers() == {"Rhystic Study"}


def test_transient_fetch_failure_pins_fallback_only_briefly(monkeypatch, capsys):
    """One network blip must not freeze the bundled fallback for the full
    15-minute memo window — a bracket audit inside it would silently run
    on a possibly-stale list (pre-memo code retried on every call).
    Degraded results are pinned for _FAILURE_TTL_SEC and the pin is
    logged loudly, once per pin."""
    import urllib.error
    from commander_builder import game_changers as gc

    clock = {"t": 1000.0}
    monkeypatch.setattr(gc.time, "monotonic", lambda: clock["t"])
    calls = {"n": 0}

    def flaky_fetch(use_cache=True):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.URLError("transient blip")
        return {"Rhystic Study"}

    monkeypatch.setattr(gc, "fetch_game_changers", flaky_fetch)
    gc.clear_memo()

    assert gc.load_game_changers() == set(gc._FALLBACK)  # degraded
    assert "fallback" in capsys.readouterr().err  # loud once per pin

    # Inside the failure window: pinned, no re-fetch, no re-log.
    clock["t"] += gc._FAILURE_TTL_SEC - 1
    assert gc.load_game_changers() == set(gc._FALLBACK)
    assert calls["n"] == 1
    assert capsys.readouterr().err == ""

    # Just past the failure window — far inside the 15-minute success
    # TTL — the retry happens and recovers.
    clock["t"] += 2
    assert gc.load_game_changers() == {"Rhystic Study"}
    assert calls["n"] == 2

    # The healthy result is pinned for the FULL window again.
    clock["t"] += gc._FAILURE_TTL_SEC + 5
    assert gc.load_game_changers() == {"Rhystic Study"}
    assert calls["n"] == 2


def test_degraded_real_fetch_gets_the_short_pin(tmp_path, monkeypatch, capsys):
    """The non-raising degradation path — fetch_game_changers RETURNS the
    fallback after a dead scrape — must also get the short pin. It is
    signalled via _LAST_FETCH_DEGRADED (a content comparison against
    _FALLBACK cannot work: a trusted scrape identical to the bundled
    list is the healthy in-sync steady state)."""
    import urllib.error
    from commander_builder import game_changers as gc

    clock = {"t": 500.0}
    monkeypatch.setattr(gc.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(gc, "CACHE_PATH", tmp_path / "gc.v2.json")
    fetches = {"n": 0}

    def offline_http(url, timeout=20):
        fetches["n"] += 1
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(gc, "_http_get_text", offline_http)
    gc.clear_memo()

    assert gc.load_game_changers() == set(gc._FALLBACK)
    assert gc._LAST_FETCH_DEGRADED is True
    assert "fallback" in capsys.readouterr().err

    # Pinned within the failure TTL...
    clock["t"] += 10
    gc.load_game_changers()
    assert fetches["n"] == 1
    # ...and retried right after it, not 15 minutes later.
    clock["t"] += gc._FAILURE_TTL_SEC
    gc.load_game_changers()
    assert fetches["n"] == 2


# --- offline_game_changers (added 2026-08-27) ------------------------------
#
# Exists for callers that have promised not to touch the network — the deck
# judge's swap-direction labeling runs inside the improve loop's round on a
# cache-only-always path. `load_game_changers` is right almost everywhere
# else precisely because it CAN refresh; here that is the bug.

def test_offline_game_changers_never_fetches(monkeypatch, tmp_path):
    from commander_builder import game_changers as gc

    def explode(*a, **kw):
        raise AssertionError("offline_game_changers reached the network")
    monkeypatch.setattr(gc, "_http_get_text", explode)
    monkeypatch.setattr("urllib.request.urlopen", explode)
    monkeypatch.setattr(gc, "CACHE_PATH", tmp_path / "absent.json")

    cards = gc.offline_game_changers()
    assert cards == gc._FALLBACK
    assert "Rhystic Study" in cards


def test_offline_game_changers_prefers_a_trusted_cache(monkeypatch, tmp_path):
    """A cached WotC list is more current than the bundled one, and it is
    the only way a card WotC REMOVED can be absent here."""
    from commander_builder import game_changers as gc

    cache = tmp_path / "gc.json"
    # A plausible scrape: the bundled list minus one card, so it clears the
    # count + overlap trust bar but is demonstrably not the fallback.
    kept = sorted(gc._FALLBACK - {"Rhystic Study"})
    cache.write_text(json.dumps({"cards": kept}), encoding="utf-8")
    monkeypatch.setattr(gc, "CACHE_PATH", cache)

    cards = gc.offline_game_changers()
    assert "Rhystic Study" not in cards
    assert "Sol Ring" not in cards          # never was on this list
    assert "Necropotence" in cards


def test_offline_game_changers_rejects_an_untrusted_cache(monkeypatch, tmp_path):
    """Same trust bar a live scrape faces: a truncated or hand-edited cache
    must not be served, because this function cannot re-fetch to fix it."""
    from commander_builder import game_changers as gc

    cache = tmp_path / "gc.json"
    cache.write_text(json.dumps({"cards": ["Sol Ring", "Rhystic Study"]}),
                     encoding="utf-8")
    monkeypatch.setattr(gc, "CACHE_PATH", cache)
    assert gc.offline_game_changers() == gc._FALLBACK


def test_offline_game_changers_survives_a_corrupt_cache(monkeypatch, tmp_path):
    from commander_builder import game_changers as gc

    cache = tmp_path / "gc.json"
    cache.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(gc, "CACHE_PATH", cache)
    assert gc.offline_game_changers() == gc._FALLBACK


# --- Client-rendered WotC page (audit open bug 1, 2026-09-09) ---------------
# tests/fixtures/wotc_commander_page_2026-09-09.txt is VERBATIM payload cut
# from a CI capture of the live page (provenance in the file). It pins the
# shape that broke the scraper: the list lives in escaped JS strings, not
# in <li> HTML, so the legacy scan saw only chrome and the trust gate
# rejected every fetch -- every process served the bundled fallback.

def _real_wotc_page() -> str:
    from pathlib import Path
    path = Path(__file__).parent / "fixtures" / "wotc_commander_page_2026-09-09.txt"
    return path.read_text(encoding="utf-8")


def test_real_wotc_payload_parses_to_the_full_trusted_list():
    """The 2026-09-09 capture (the LEGACY colour shape) still parses.

    REPINNED 2026-12-19: this asserted ``names == set(_FALLBACK)`` and
    overlap 1.0, true while the bundled list WAS the 2026-09-09 list.
    WotC's update of 2026-12-14 moved the list (59 cards), so the old
    capture now differs from the bundled list by exactly the announced
    changes -- which is the stronger pin: four removals, ten additions,
    nothing else."""
    from commander_builder.game_changers import _FALLBACK
    names = _parse_card_names_from_html(_real_wotc_page())
    assert len(names) == 53
    assert names - set(_FALLBACK) == {
        "Biorhythm", "Coalition Victory", "Consecrated Sphinx",
        "Panoptic Mirror",
    }
    assert set(_FALLBACK) - names == {
        "Griselbrand", "Sylvan Primordial", "Entomb", "Demonic Consultation",
        "Tainted Pact", "Displacer Kitten", "Mana Drain", "Mox Opal",
        "Mox Amber", "Gemstone Caverns",
    }
    trusted, overlap = _scrape_is_trustworthy(names)
    assert trusted and overlap == pytest.approx(49 / 59)


def test_real_wotc_page_legacy_li_scan_sees_no_cards():
    """WHY the scraper was broken: the pre-refresh <li> scan finds nothing
    that is a card on the current page (the five <li> hits are chrome)."""
    from commander_builder.game_changers import _parse_card_names_from_li_html, _FALLBACK
    legacy = _parse_card_names_from_li_html(_real_wotc_page())
    assert not (legacy & set(_FALLBACK))
    trusted, _ = _scrape_is_trustworthy(legacy)
    assert not trusted


def test_payload_parser_selects_only_game_changer_entries():
    # Constructed minimal payload (NOT a capture): a nav entry that also
    # uses auto-card must not leak into the list -- the entryTitle is the
    # selector, and only "Game Changer" entries count.
    from commander_builder.game_changers import _parse_card_names_from_payload
    payload = (
        'entryTitle:"Site Nav | Formats | Commander",copy:"\\u003Cli\\u003E'
        '\\u003Cauto-card\\u003ESol Ring\\u003C\\u002Fauto-card\\u003E\\u003C\\u002Fli\\u003E"'
        ',entryTitle:"Formats | Commander Refresh | Game Changer Wiki R",'
        'copy:"\\u003Cli\\u003E\\u003Cauto-card\\u003EJeska\'s Will\\u003C\\u002F'
        'auto-card\\u003E\\u003C\\u002Fli\\u003E"'
    )
    assert _parse_card_names_from_payload(payload) == {"Jeska's Will"}


def test_plain_li_html_still_parses_when_no_payload_is_present():
    # The legacy shape keeps working: with no payload entries the parser
    # falls through to the <li> scan (the older tests above rely on it).
    html = "<ul><li>Rhystic Study</li><li>Smothering Tithe</li></ul>"
    assert _parse_card_names_from_html(html) == {"Rhystic Study", "Smothering Tithe"}


# --------------------------------------------------------------------------- #
# R4-FU B-10 (2026-10-02) — payload completeness: all seven colour entries
# --------------------------------------------------------------------------- #

def _page_without_entry(colour: str) -> str:
    """The real capture with ONE colour entry's title changed, as a CMS
    layout drift would present it (the names are still on the page, under
    a title the selector no longer matches)."""
    page = _real_wotc_page()
    needle = f'entryTitle:"Formats | Commander Refresh | Game Changer Wiki {colour}"'
    assert page.count(needle) == 1
    return page.replace(needle, 'entryTitle:"Formats | Commander Refresh | Moved"')


def test_real_payload_carries_all_seven_colour_entries():
    from commander_builder.game_changers import (
        _PAYLOAD_COLOUR_ENTRIES, _parse_payload_entries, _payload_missing_entries,
    )
    entries = _parse_payload_entries(_real_wotc_page())
    assert set(entries) == set(_PAYLOAD_COLOUR_ENTRIES)
    assert {c: len(n) for c, n in entries.items()} == {
        "W": 7, "U": 10, "B": 10, "R": 3, "G": 7, "Multi": 4, "Colorless": 12,
    }
    assert _payload_missing_entries(entries) == []
    assert "Info" not in entries           # the Info entry is never harvested


@pytest.mark.parametrize("colour", ["W", "U", "B", "R", "G", "Multi"])
def test_payload_missing_one_colour_entry_is_rejected_by_name(colour, capsys):
    """R4-FU B-10: on the colour-shaped page, losing any one entry except
    Colorless left 43-50 names — past the 80 % gate as it stood then,
    cached for a week and served with up to ten Game Changers gone. The
    completeness check rejects it first, naming the entry, so the gate
    is only the second line.

    REPINNED 2026-12-19: the "would have been trusted" half used to be
    asserted here against the bundled list. The bundled list is the
    2026-12-14 one now, so a truncated 2026-09-09 list no longer clears
    80 % of it; that property is asserted on the CURRENT shape in
    test_category_payload_missing_one_entry_is_rejected_by_name. What
    stays pinned here is the legacy shape's rejection, by name."""
    from commander_builder.game_changers import _parse_card_names_from_payload
    names = _parse_card_names_from_html(_page_without_entry(colour))
    assert names == set()
    err = capsys.readouterr().err
    assert f"colour entry {colour} missing or empty" in err
    partial = _parse_card_names_from_payload(_page_without_entry(colour))
    full = _parse_card_names_from_payload(_real_wotc_page())
    assert partial < full and len(partial) >= 43


def test_info_entry_names_are_never_harvested():
    """The eighth entry ("Game Changers Info") is prose about the list. On
    the capture it carries no card; if WotC ever auto-cards a name inside
    it, that name must still not join the list."""
    page = _real_wotc_page()
    needle = 'entryTitle:"Formats | Commander Refresh | Game Changers Info"'
    assert page.count(needle) == 1
    start = page.index(needle)
    copy_at = page.index('copy:"', start) + len('copy:"')
    doctored = (page[:copy_at]
                + "\\u003Cli\\u003E\\u003Cauto-card\\u003ESol Ring\\u003C\\u002Fauto-card\\u003E\\u003C\\u002Fli\\u003E"
                + page[copy_at:])
    names = _parse_card_names_from_html(doctored)
    assert len(names) == 53 and "Sol Ring" not in names


def test_fetch_rejects_an_incomplete_payload_and_does_not_cache(tmp_path, monkeypatch, capsys):
    from commander_builder import game_changers
    cache = tmp_path / "game_changers.json"
    monkeypatch.setattr(game_changers, "CACHE_PATH", cache)
    monkeypatch.setattr(game_changers, "_http_get_text",
                        lambda url, timeout=None: _page_without_entry("U"))
    result = game_changers.fetch_game_changers(use_cache=True)
    assert result == set(game_changers._FALLBACK)
    assert not cache.exists()
    assert game_changers._LAST_FETCH_DEGRADED is True
    assert "colour entry U missing" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# 2026-12-19 — WotC Commander Brackets Beta Update of 2026-12-14
# --------------------------------------------------------------------------- #
# Two verbatim captures (provenance inside each file):
#   * tests/fixtures/wotc_commander_page_2026-12-19.txt — the maintained
#     format page the scraper reads, in its NEW shape: five CATEGORY entries
#     instead of seven colour entries. The colour-only parser rejected it
#     ("colour entries ... missing or empty"), so every process served the
#     stale 53-card bundled list.
#   * tests/fixtures/wotc_brackets_announcement_2026-12-14.txt — the frozen
#     announcement article: the citation for the bundled list.
# Both are cut from real payloads; nothing below synthesizes a page shape
# except where a test says "doctored" and starts from the real capture.

_FIXTURES = Path(__file__).parent / "fixtures"


def _category_page() -> str:
    return (_FIXTURES / "wotc_commander_page_2026-12-19.txt").read_text(
        encoding="utf-8")


def _announcement_segments() -> list[str]:
    text = (_FIXTURES / "wotc_brackets_announcement_2026-12-14.txt").read_text(
        encoding="utf-8")
    segments = text.split("\n=====\n")
    assert len(segments) == 3
    return segments


_EXPECTED_CATEGORY_COUNTS = {
    "Disruption": 17, "Tutors": 15, "Resource Advantage": 11,
    "Permanent Fast Mana": 12, "Combo Pieces": 4,
}
_EXPECTED_FAST_MANA = {
    "Ancient Tomb", "Chrome Mox", "Gaea's Cradle", "Gemstone Caverns",
    "Grim Monolith", "Lion's Eye Diamond", "Mana Vault", "Mishra's Workshop",
    "Mox Amber", "Mox Diamond", "Mox Opal", "Serra's Sanctum",
}


def test_category_page_parses_to_the_59_card_list():
    """The page the scraper was REJECTING now parses, to exactly the
    bundled list, and clears the trust gate at full overlap."""
    from commander_builder.game_changers import _FALLBACK
    names = _parse_card_names_from_html(_category_page())
    assert len(names) == 59
    assert names == set(_FALLBACK)
    trusted, overlap = _scrape_is_trustworthy(names)
    assert trusted and overlap == 1.0


def test_category_page_entries_are_the_five_categories():
    """The shape itself: five entries keyed by category (multi-word titles
    intact — the old title pattern read "Permanent Fast Mana" as "Mana"),
    no colour entry, the Info entry never harvested."""
    from commander_builder.game_changers import (
        CATEGORIES, _parse_payload_entries, _payload_missing_entries,
        _payload_required_entries,
    )
    entries = _parse_payload_entries(_category_page())
    assert set(entries) == set(CATEGORIES)
    assert {c: len(n) for c, n in entries.items()} == _EXPECTED_CATEGORY_COUNTS
    assert _payload_required_entries(entries) is CATEGORIES
    assert _payload_missing_entries(entries) == []
    assert entries["Permanent Fast Mana"] == _EXPECTED_FAST_MANA


def test_auto_card_with_an_attribute_is_still_a_card():
    """On the real page Mox Amber is the one card whose element carries a
    ``face`` attribute. Matching only the bare element dropped it silently
    (58 names — inside every gate)."""
    page = _category_page()
    assert page.count("auto-card face=") == 1
    names = _parse_card_names_from_html(page)
    assert "Mox Amber" in names


def test_category_page_yields_the_category_map():
    from commander_builder.game_changers import (
        _FALLBACK_CATEGORIES, _parse_categories_from_html,
    )
    categories = _parse_categories_from_html(_category_page())
    assert categories == _FALLBACK_CATEGORIES
    assert categories["Gaea's Cradle"] == "Permanent Fast Mana"
    assert categories["Tainted Pact"] == "Tutors"      # WotC: fits two, listed in one
    # The legacy colour-shaped capture carries no categories at all.
    assert _parse_categories_from_html(_real_wotc_page()) == {}


def _category_page_without(category: str) -> str:
    """The real capture with ONE category entry's title changed, as a CMS
    drift would present it."""
    page = _category_page()
    needle = (f'entryTitle:"Formats | Commander Refresh | Game Changer Wiki '
              f'{category}"')
    assert page.count(needle) == 1
    return page.replace(needle, 'entryTitle:"Formats | Commander Refresh | Moved"')


@pytest.mark.parametrize("category", sorted(_EXPECTED_CATEGORY_COUNTS))
def test_category_payload_missing_one_entry_is_rejected_by_name(category, capsys):
    """The all-entries completeness gate, adapted to the category shape:
    any one of the five missing -> rejected, the entry named, loudly."""
    from commander_builder.game_changers import _parse_categories_from_html
    page = _category_page_without(category)
    assert _parse_card_names_from_html(page) == set()
    err = capsys.readouterr().err
    assert f"category entry {category} missing or empty" in err
    assert "need all 5" in err
    # ... and an incomplete payload never yields a category map either.
    assert _parse_categories_from_html(page) == {}


@pytest.mark.parametrize("category", ["Resource Advantage", "Combo Pieces"])
def test_truncated_category_list_would_have_passed_the_80_percent_gate(category):
    """WHY the completeness gate is the first line: without it, a page
    that lost one of these entries is TRUSTED by the overlap gate."""
    from commander_builder.game_changers import _parse_card_names_from_payload
    partial = _parse_card_names_from_payload(_category_page_without(category))
    trusted, overlap = _scrape_is_trustworthy(partial)
    assert trusted and 0.80 <= overlap < 1.0


def test_losing_the_fast_mana_entry_misses_the_gate_by_one_card():
    """The dangerous one: 47 of 59 = 0.797. The overlap gate alone stops
    it by a single card's margin — the completeness gate does not depend
    on that luck."""
    from commander_builder.game_changers import _parse_card_names_from_payload
    partial = _parse_card_names_from_payload(
        _category_page_without("Permanent Fast Mana"))
    assert len(partial) == 47
    _trusted, overlap = _scrape_is_trustworthy(partial)
    assert overlap == pytest.approx(47 / 59)


def test_a_page_with_both_shapes_is_held_to_the_category_shape(capsys):
    """Doctored from the two real captures: colour entries from 2026-09-09
    alongside an INCOMPLETE set of 2026-12-19 category entries. The seven
    complete colour entries must not carry it — the current shape wins."""
    page = _real_wotc_page() + "\n" + _category_page_without("Tutors")
    assert _parse_card_names_from_html(page) == set()
    assert "category entry Tutors missing or empty" in capsys.readouterr().err
    # With all five present, the colour leftovers are ignored entirely:
    # the four cards WotC removed do not sneak back in.
    both = _parse_card_names_from_html(_real_wotc_page() + "\n" + _category_page())
    assert len(both) == 59 and "Coalition Victory" not in both


def test_info_entry_states_the_rules_and_the_sol_ring_carve_out():
    """The Info entry is prose (never harvested) but it is where the page
    states the two facts bracket_rules encodes about Game Changers."""
    page = _category_page()
    assert "Sol Ring is not a Game Changer and is not counted as Permanent Fast Mana." in page
    assert "Bracket 3: 0 - 3 Game Changers, none from the Permanent Fast Mana category" in page
    assert "Bracket 4: 0 - 6 Game Changers, up to three from the Permanent Fast Mana category" in page
    names = _parse_card_names_from_html(page)
    assert "Sol Ring" not in names and "Tainted Pact" in names


def _auto_cards(html_text: str) -> list[str]:
    import html as _html
    import re as _re
    return [_html.unescape(n) for n in
            _re.findall(r"<auto-card\b[^>]*>(.*?)</auto-card>", html_text)]


def _blocks(html_text: str) -> dict[str, list[str]]:
    """``{heading: cards}`` for the announcement's card blocks — each is a
    centred <h3> heading followed by auto-card lines up to the next </div>."""
    import re as _re
    out: dict[str, list[str]] = {}
    for m in _re.finditer(
            r'<h3 style="text-align: center; margin: 0 0 10px 0;">([^<]+)</h3>'
            r"(.*?)</div>", html_text, _re.DOTALL):
        out[m.group(1)] = _auto_cards(m.group(2))
    return out


def test_bundled_list_matches_the_announcement_by_colour_and_by_category():
    """The bundled fallback is pinned name-for-name against the frozen
    announcement: the by-colour blocks (the full list) and the
    by-category blocks (the category map)."""
    from commander_builder.game_changers import (
        _FALLBACK, _FALLBACK_BY_CATEGORY,
    )
    blocks = _blocks(_announcement_segments()[0])
    colours = ["White", "Blue", "Black", "Red", "Green", "Multicolor",
               "Colorless"]
    assert {c: len(blocks[c]) for c in colours} == {
        "White": 7, "Blue": 11, "Black": 14, "Red": 3, "Green": 7,
        "Multicolor": 3, "Colorless": 14,
    }
    by_colour = [n for c in colours for n in blocks[c]]
    assert len(by_colour) == len(set(by_colour)) == 59
    assert set(by_colour) == set(_FALLBACK)
    for category, expected in _FALLBACK_BY_CATEGORY.items():
        assert sorted(blocks[category]) == sorted(expected), category
    # Every Game Changer is in exactly one category.
    by_category = [n for c in _FALLBACK_BY_CATEGORY for n in blocks[c]]
    assert len(by_category) == len(set(by_category)) == 59


def test_announcement_and_format_page_agree():
    """Two independent WotC pages, one list: the announcement's category
    blocks equal the maintained page's category entries."""
    from commander_builder.game_changers import _parse_payload_entries
    blocks = _blocks(_announcement_segments()[0])
    entries = _parse_payload_entries(_category_page())
    for category, names in entries.items():
        assert set(blocks[category]) == names, category


@pytest.mark.parametrize("card", [
    "Biorhythm", "Coalition Victory", "Consecrated Sphinx", "Panoptic Mirror",
])
def test_removed_cards_are_no_longer_game_changers(card, offline_game_changers):
    """WotC took these four off the list on 2026-12-14; they must stop
    counting everywhere the bundled list is served."""
    from commander_builder import game_changers as gc
    assert card not in gc._FALLBACK
    assert gc.is_game_changer(card) is False
    assert card not in gc.game_changer_categories()


@pytest.mark.parametrize("card", [
    "Griselbrand", "Sylvan Primordial", "Entomb", "Demonic Consultation",
    "Tainted Pact", "Displacer Kitten", "Mana Drain", "Mox Opal", "Mox Amber",
    "Gemstone Caverns",
])
def test_added_cards_are_game_changers(card, offline_game_changers):
    from commander_builder import game_changers as gc
    assert gc.is_game_changer(card) is True
    assert gc.game_changer_categories()[card] in gc.CATEGORIES


def test_permanent_fast_mana_accessor(tmp_path, monkeypatch):
    from commander_builder import game_changers as gc
    monkeypatch.setattr(gc, "CACHE_PATH", tmp_path / "absent.json")
    assert gc.permanent_fast_mana() == _EXPECTED_FAST_MANA
    assert "Sol Ring" not in gc.permanent_fast_mana()
    assert isinstance(gc.permanent_fast_mana(), frozenset)
    counts = {}
    for category in gc.game_changer_categories().values():
        counts[category] = counts.get(category, 0) + 1
    assert counts == _EXPECTED_CATEGORY_COUNTS


def test_fetch_caches_the_scraped_categories_and_the_accessors_read_them(
        tmp_path, monkeypatch):
    """A trusted category-shaped scrape persists its categories; the
    accessors then serve the SCRAPED map (so a WotC re-categorisation
    takes effect without a code change) — without touching the network."""
    from commander_builder import game_changers as gc
    cache = tmp_path / "game_changers.json"
    monkeypatch.setattr(gc, "CACHE_PATH", cache)
    # Doctored from the real capture: Mana Drain moved to the fast-mana
    # entry, so the scraped map is distinguishable from the bundled one.
    page = _category_page()
    drain = ("\\u003Cli\\u003E\\u003Cauto-card\\u003EMana Drain"
             "\\u003C\\u002Fauto-card\\u003E\\u003C\\u002Fli\\u003E")
    assert page.count(drain) == 1
    anchor = ("\\u003Cli\\u003E\\u003Cauto-card\\u003EAncient Tomb"
              "\\u003C\\u002Fauto-card\\u003E\\u003C\\u002Fli\\u003E")
    assert page.count(anchor) == 1
    page = page.replace(drain, "").replace(anchor, anchor + drain)
    monkeypatch.setattr(gc, "_http_get_text", lambda url, timeout=None: page)

    assert gc.fetch_game_changers(use_cache=True) == set(gc._FALLBACK)
    data = json.loads(cache.read_text(encoding="utf-8"))
    assert len(data["categories"]) == 59
    assert data["categories"]["Mana Drain"] == "Permanent Fast Mana"

    def _no_network(*a, **kw):
        raise AssertionError("category accessors must never fetch")
    monkeypatch.setattr(gc, "_http_get_text", _no_network)
    assert gc.game_changer_categories()["Mana Drain"] == "Permanent Fast Mana"
    assert "Mana Drain" in gc.permanent_fast_mana()
    assert len(gc.permanent_fast_mana()) == 13


def test_a_cache_without_categories_falls_back_to_the_bundled_map(
        tmp_path, monkeypatch):
    """A trusted cache written from a category-less page (or by hand)
    must not read as "nothing is fast mana"."""
    from commander_builder import game_changers as gc
    cache = tmp_path / "game_changers.json"
    cache.write_text(json.dumps({"cards": sorted(gc._FALLBACK)}),
                     encoding="utf-8")
    monkeypatch.setattr(gc, "CACHE_PATH", cache)
    assert gc.game_changer_categories() == gc._FALLBACK_CATEGORIES
    cache.write_text("{not json", encoding="utf-8")
    gc.clear_memo()
    assert gc.permanent_fast_mana() == _EXPECTED_FAST_MANA


def test_a_pre_2026_12_14_cache_would_have_passed_the_trust_bar():
    """WHY the cache filename had to move to v3: the old 53-card list
    still clears the 80 % bar against the new bundled list, so a v2 cache
    would have been served as trusted — four removed cards and all."""
    old_list = _parse_card_names_from_html(_real_wotc_page())
    trusted, overlap = _scrape_is_trustworthy(old_list)
    assert trusted and overlap >= 0.80
    assert "Coalition Victory" in old_list


def test_force_refresh_saves_the_fetched_list(monkeypatch, tmp_path):
    """The owner ran the refresh command the warning names (2026-12-27) and
    the warning stayed: a forced refresh read no cache and wrote none. It
    must save a trusted fetch. The page is the real 2026-12-19 capture."""
    from commander_builder import game_changers as gc
    page = (Path(__file__).parent / "fixtures"
            / "wotc_commander_page_2026-12-19.txt").read_text(encoding="utf-8")
    cache = tmp_path / "game_changers.v3.json"
    monkeypatch.setattr(gc, "CACHE_PATH", cache)
    monkeypatch.setattr(gc, "_http_get_text", lambda url: page)
    gc.clear_memo()
    cards = gc.load_game_changers(force_refresh=True)
    assert cache.exists()
    assert set(json.loads(cache.read_text(encoding="utf-8"))["cards"]) == cards
    assert gc._SAVE_ON_REFRESH is False
    gc.clear_memo()
