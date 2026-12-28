"""edhrec_client tests — offline-only.

Network calls are mocked; HTML parsing logic is exercised against
hand-crafted next-data blobs.
"""
import json
from pathlib import Path

import pytest

from commander_builder.edhrec_client import (
    CardEntry,
    CommanderPage,
    _extract_next_data,
    _http_get_text_with_retry,
    _is_cache_fresh,
    _page_from_dict,
    _parse_commander_page,
    _walk_for_cardlists,
    commander_slug,
    fetch_commander_page,
)


# --- commander_slug --------------------------------------------------------

def test_commander_slug_handles_apostrophes_and_commas():
    assert commander_slug("Atraxa, Praetors' Voice") == "atraxa-praetors-voice"


def test_commander_slug_lowercase():
    assert commander_slug("Edgar Markov") == "edgar-markov"


def test_commander_slug_collapses_whitespace_and_strips_punctuation():
    assert commander_slug("Krark, the Thumbless") == "krark-the-thumbless"


def test_commander_slug_empty_returns_unknown():
    assert commander_slug("...") == "unknown"


def _real_commander_urls() -> list[tuple[str, str]]:
    """Every (commander name, slug) pair EDHREC itself printed in the
    card pages captured 2026-12-20: each entry whose ``url`` is
    ``/commanders/<slug>``. Real data, read from the bundle as it is."""
    import lzma

    bundle = (Path(__file__).parent / "fixtures"
              / "edhrec_card_pages_fp021_2026-12-20.json.xz")
    with lzma.open(bundle, "rt", encoding="utf-8") as fh:
        data = json.load(fh)
    found: set[tuple[str, str]] = set()

    def walk(node) -> None:
        if isinstance(node, dict):
            name, url = node.get("name"), node.get("url")
            if (isinstance(name, str) and isinstance(url, str)
                    and url.startswith("/commanders/")):
                found.add((name, url[len("/commanders/"):]))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    return sorted(found)


def test_commander_slug_folds_accents_like_edhrec_does():
    accented = [(n, slug) for n, slug in _real_commander_urls()
                if "//" not in n and not n.isascii()]

    # Premise: the capture holds accented commanders, Eowyn among them.
    assert ("\u00c9owyn, Shieldmaiden", "eowyn-shieldmaiden") in accented
    assert len(accented) >= 5
    for name, slug in accented:
        assert commander_slug(name) == slug


def test_commander_slug_matches_every_single_commander_in_the_capture():
    singles = [(n, slug) for n, slug in _real_commander_urls()
               if "//" not in n]

    assert len(singles) > 500
    assert [n for n, slug in singles if commander_slug(n) != slug] == []


def test_partner_slug_joins_both_names_like_edhrec_does():
    from commander_builder.edhrec_client import partner_slug

    pairs = [(n, slug) for n, slug in _real_commander_urls() if "//" in n]

    assert ("Tana, the Bloodsower // Tymna the Weaver",
            "tana-the-bloodsower-tymna-the-weaver") in pairs
    assert len(pairs) >= 40
    for name, slug in pairs:
        halves = [h.strip() for h in name.split("//")]
        assert partner_slug(halves) == slug
        # The plain rule keeps the first partner only: another page.
        assert commander_slug(name) != slug


def test_partner_slug_of_one_name_is_the_commander_slug():
    from commander_builder.edhrec_client import partner_slug

    assert partner_slug(["Atraxa, Praetors' Voice"]) == "atraxa-praetors-voice"


def test_commander_slug_dfc_uses_front_face():
    """Double-faced commanders use only the front face on EDHREC.
    Without the front-face split, the slug would include both halves
    and EDHREC returns 404."""
    slug = commander_slug(
        "Sephiroth, Fabled SOLDIER // Sephiroth, One-Winged Angel",
    )
    assert slug == "sephiroth-fabled-soldier"


def test_commander_slug_dfc_keeps_apostrophe_strip():
    slug = commander_slug("Brimaz, Blight of Oreskos // Brimaz, King of Oreskos")
    assert slug == "brimaz-blight-of-oreskos"


# --- _walk_for_cardlists ---------------------------------------------------

def test_walk_for_cardlists_buckets_by_header():
    blob = {
        "container": {
            "json_dict": {
                "cardlists": [
                    {
                        "header": "Top Cards",
                        "cardviews": [
                            {"name": "Sol Ring", "inclusion": 95.0, "synergy": 0.05, "num_decks": 1000},
                            {"name": "Arcane Signet", "inclusion": 80.0},
                        ],
                    },
                    {
                        "header": "High Synergy Cards",
                        "cardviews": [
                            {"name": "Tergrid", "inclusion": 60.0, "synergy": 0.55, "num_decks": 200},
                        ],
                    },
                    {
                        "header": "New Cards",
                        "cardviews": [
                            {"name": "Recent Card", "inclusion": 12.0},
                        ],
                    },
                ],
            }
        }
    }
    out: dict = {}
    _walk_for_cardlists(blob, out)
    assert len(out["top_cards"]) == 2
    assert out["top_cards"][0].name == "Sol Ring"
    assert out["top_cards"][0].inclusion_pct == 95.0
    assert out["top_cards"][0].num_decks == 1000
    # Synergy is multiplied by 100 so it scales the same as inclusion.
    assert out["high_synergy"][0].synergy_pct == pytest.approx(55.0)
    assert out["new_cards"][0].name == "Recent Card"


def test_walk_for_cardlists_handles_missing_fields():
    """Tolerant of EDHREC schema shifts — a malformed entry shouldn't crash
    the whole walk."""
    blob = {
        "header": "Top Cards",
        "cardviews": [
            {"name": "Foo"},                     # missing inclusion/synergy
            {"sanitized": "bar-card"},           # uses sanitized instead of name
            "not-a-dict",                         # garbage
        ],
    }
    out: dict = {}
    _walk_for_cardlists(blob, out)
    assert len(out["top_cards"]) == 2
    assert out["top_cards"][0].name == "Foo"
    assert out["top_cards"][1].name == "bar-card"


def test_walk_for_cardlists_recurses_through_nested_structure():
    blob = {
        "props": {
            "pageProps": {
                "data": {
                    "container": {
                        "header": "Top Cards",
                        "cardviews": [{"name": "Deeply Nested Card", "inclusion": 30.0}],
                    },
                },
            },
        },
    }
    out: dict = {}
    _walk_for_cardlists(blob, out)
    assert out["top_cards"][0].name == "Deeply Nested Card"


# --- _extract_next_data ----------------------------------------------------

def test_extract_next_data_parses_embedded_blob():
    html = '''
    <html>
    <body>
    <script id="__NEXT_DATA__" type="application/json">{"foo": "bar"}</script>
    </body>
    </html>
    '''
    assert _extract_next_data(html) == {"foo": "bar"}


def test_extract_next_data_raises_when_missing():
    with pytest.raises(ValueError, match="not found"):
        _extract_next_data("<html><body>no script here</body></html>")


def test_extract_next_data_raises_on_invalid_json():
    html = '<script id="__NEXT_DATA__" type="application/json">{ broken</script>'
    with pytest.raises(ValueError, match="isn't valid JSON"):
        _extract_next_data(html)


# --- _parse_commander_page -------------------------------------------------

def test_parse_commander_page_extracts_sections():
    next_data = {
        "props": {
            "pageProps": {
                "data": {
                    "deck_count": 12345,
                    "cardlists": [
                        {
                            "header": "Top Cards",
                            "cardviews": [
                                {"name": "Sol Ring", "inclusion": 95.0},
                            ],
                        },
                    ],
                },
            },
        },
    }
    html = (
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(next_data) +
        '</script>'
    )
    page = _parse_commander_page("Test Commander", "test-commander", html)
    assert page.commander_name == "Test Commander"
    assert page.slug == "test-commander"
    assert page.deck_count == 12345
    assert len(page.top_cards) == 1
    assert page.top_cards[0].name == "Sol Ring"


def test_parse_commander_page_returns_empty_on_missing_blob():
    """A 404 or redirect that doesn't contain __NEXT_DATA__ should produce
    an empty page, not raise."""
    page = _parse_commander_page("Foo", "foo", "<html>oops</html>")
    assert page.top_cards == []
    assert page.deck_count is None


# --- cache helpers + fetch (with mocked HTTP) ------------------------------

def test_is_cache_fresh_within_ttl(tmp_path):
    p = tmp_path / "x.json"
    p.write_text("{}")
    assert _is_cache_fresh(p, ttl_hours=24)


def test_is_cache_fresh_missing_file(tmp_path):
    assert not _is_cache_fresh(tmp_path / "ghost.json")


def test_fetch_commander_page_uses_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path,
    )
    cached = CommanderPage(
        commander_name="Cached", slug="cached",
        fetched_at="2026-04-26T00:00:00",
        top_cards=[CardEntry(name="Cache Hit")],
    )
    (tmp_path / "cached.json").write_text(cached.to_json(), encoding="utf-8")

    def fail_fetch(url):
        raise AssertionError(f"should not have hit network: {url}")
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text", fail_fetch,
    )

    page = fetch_commander_page("cached")
    assert page.top_cards[0].name == "Cache Hit"


def test_fetch_commander_page_writes_to_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0,
    )
    # The page must carry at least one card: empty parses are
    # deliberately NOT cached (cache-poisoning guard — see
    # _page_has_card_signal), so this fixture includes a cardlist to
    # exercise the "valid page → cached" happy path.
    next_data = {
        "props": {"pageProps": {"data": {
            "deck_count": 42,
            "cardlists": [
                {"header": "Top Cards", "cardviews": [
                    {"name": "Sol Ring", "inclusion": 61.0, "synergy": 0.05},
                ]},
            ],
        }}}
    }
    html = (
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(next_data) + '</script>'
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text",
        lambda url: html,
    )

    page = fetch_commander_page("New Commander")
    assert page.deck_count == 42
    assert page.top_cards[0].name == "Sol Ring"
    # File written, with the card signal intact.
    cache_file = tmp_path / "new-commander.json"
    assert cache_file.exists()
    assert "Sol Ring" in cache_file.read_text(encoding="utf-8")


# --- round-trip ------------------------------------------------------------

def test_page_from_dict_round_trip():
    original = CommanderPage(
        commander_name="Foo", slug="foo", fetched_at="x",
        top_cards=[CardEntry(name="Card", inclusion_pct=50.0)],
        deck_count=100,
    )
    rehydrated = _page_from_dict(json.loads(original.to_json()))
    assert rehydrated.commander_name == "Foo"
    assert rehydrated.top_cards[0].name == "Card"
    assert rehydrated.deck_count == 100


# --- fetch_average_deck (mocked HTTP) --------------------------------------

def _avg_deck_html(card_names: list[str]) -> str:
    """Build an EDHREC-style HTML response with __NEXT_DATA__ embedded."""
    next_data = {
        "props": {
            "pageProps": {
                "data": {
                    "container": {
                        "header": "Average Deck",
                        "cardviews": [
                            {"name": n, "num_decks": 1} for n in card_names
                        ],
                    },
                },
            },
        },
    }
    return (
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(next_data) + '</script>'
    )


def test_fetch_average_deck_builds_url_from_bracket(tmp_path, monkeypatch):
    from commander_builder.edhrec_client import (
        BRACKET_SLUG,
        CACHE_DIR,
        fetch_average_deck,
    )
    monkeypatch.setattr("commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr("commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0)

    captured_urls: list[str] = []

    def fake_get(url):
        captured_urls.append(url)
        return _avg_deck_html(["Hakbal of the Surging Soul", "Sol Ring", "Forest"])
    monkeypatch.setattr("commander_builder.edhrec_client._http_get_text", fake_get)

    deck = fetch_average_deck("Hakbal of the Surging Soul", bracket=3,
                              budget="expensive")
    assert deck is not None
    # JSON-first: the json.edhrec.com twin is tried first; the HTML body
    # this mock serves isn't JSON, so the fetch falls back to the HTML URL.
    assert len(captured_urls) == 2
    assert captured_urls[0] == (
        "https://json.edhrec.com/pages/average-decks/"
        "hakbal-of-the-surging-soul/bracket-3/expensive.json"
    )
    # URL should match what the user's deck used.
    assert "/average-decks/hakbal-of-the-surging-soul/bracket-3/expensive" in captured_urls[1]
    assert deck.bracket_slug == "bracket-3"
    assert deck.budget_slug == "expensive"
    names = [c.name for c in deck.cards]
    assert "Sol Ring" in names


def test_fetch_average_deck_returns_none_on_404(tmp_path, monkeypatch):
    from commander_builder.edhrec_client import fetch_average_deck
    monkeypatch.setattr("commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr("commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0)

    import urllib.error
    def raise_404(url):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
    monkeypatch.setattr("commander_builder.edhrec_client._http_get_text", raise_404)
    assert fetch_average_deck("Foo", bracket=3) is None


def test_fetch_average_deck_returns_none_when_blob_has_no_cards(tmp_path, monkeypatch):
    from commander_builder.edhrec_client import fetch_average_deck
    monkeypatch.setattr("commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr("commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0)

    empty_html = '<script id="__NEXT_DATA__" type="application/json">{"props": {}}</script>'
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text", lambda url: empty_html,
    )
    assert fetch_average_deck("Foo", bracket=3) is None


def test_fetch_salt_list_parses_salt_scores(tmp_path, monkeypatch):
    """``fetch_salt_list`` returns a dict mapping lowercased card
    name to a 0-5 salt score, parsed from EDHREC's
    ``label: "Salt Score: X.XX"`` annotation."""
    from commander_builder.edhrec_client import fetch_salt_list

    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache",
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0,
    )

    salt_html = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"props": {"data": {"cardlist": {"header": "Salty",'
        ' "cardviews": ['
        '{"name": "Smothering Tithe", "label": "Salt Score: 2.58"},'
        '{"name": "Stasis", "label": "Salt Score: 3.06"},'
        '{"name": "Boring Card", "label": "no salt here"}'
        ']}}}}</script>'
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text", lambda url: salt_html,
    )
    salt = fetch_salt_list()
    assert salt["stasis"] == 3.06
    assert salt["smothering tithe"] == 2.58
    # Cards without a "Salt Score:" label are skipped.
    assert "boring card" not in salt


def test_fetch_salt_list_returns_empty_dict_on_fetch_failure(
    tmp_path, monkeypatch,
):
    """Best-effort: HTTP errors must not break the audit."""
    from commander_builder.edhrec_client import fetch_salt_list

    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache",
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0,
    )

    # Simulate the failure with a REAL network exception type: since the
    # except-narrowing (fetch failures are caught as OSError, matching
    # what urllib actually raises), a RuntimeError would propagate — by
    # design, so programming errors can't masquerade as "EDHREC down".
    import urllib.error

    def boom(url):
        raise urllib.error.URLError("network down")
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text", boom,
    )
    # URLError is retryable, so the retry loop's backoff sleeps fire —
    # neutralize them to keep the test instant.
    import commander_builder.edhrec_client as ec
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)
    assert fetch_salt_list() == {}


def test_fetch_average_deck_uses_direct_url_when_provided(tmp_path, monkeypatch):
    from commander_builder.edhrec_client import fetch_average_deck
    monkeypatch.setattr("commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr("commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0)

    captured: list[str] = []
    def fake_get(url):
        captured.append(url)
        return _avg_deck_html(["Card A", "Card B"])
    monkeypatch.setattr("commander_builder.edhrec_client._http_get_text", fake_get)

    deck = fetch_average_deck(
        "irrelevant",
        direct_url="https://edhrec.com/average-decks/foo/upgraded/expensive",
    )
    assert deck is not None
    # JSON-first maps the pasted URL's path onto its json.edhrec.com twin;
    # the HTML body isn't JSON so it falls back to the direct URL itself
    # (used as given, not constructed from the commander name).
    assert captured == [
        "https://json.edhrec.com/pages/average-decks/foo/upgraded/expensive.json",
        "https://edhrec.com/average-decks/foo/upgraded/expensive",
    ]
    assert len(deck.cards) == 2


def test_average_deck_to_moxfield_shape_routes_commander(tmp_path, monkeypatch):
    """The commander entry in the cards list should land in [Commander],
    everything else in [Main]."""
    from commander_builder.edhrec_client import AverageDeck, CardEntry
    deck = AverageDeck(
        commander_name="Hakbal of the Surging Soul",
        slug="hakbal-of-the-surging-soul",
        url="x",
        bracket_slug="upgraded",
        budget_slug="expensive",
        cards=[
            CardEntry(name="Hakbal of the Surging Soul"),  # the commander
            CardEntry(name="Sol Ring"),
            CardEntry(name="Forest"),
        ],
    )
    payload = deck.to_moxfield_shape(bracket_int=3)
    assert payload["bracket"] == 3
    cmdrs = payload["boards"]["commanders"]["cards"]
    main = payload["boards"]["mainboard"]["cards"]
    assert len(cmdrs) == 1
    assert any(c["card"]["name"] == "Hakbal of the Surging Soul"
               for c in cmdrs.values())
    assert any(c["card"]["name"] == "Sol Ring" for c in main.values())
    assert any(c["card"]["name"] == "Forest" for c in main.values())


# --- _http_get_text_with_retry — backoff on transient failures ------------

def _make_http_error(code: int):
    """Construct a urllib HTTPError with a given status code.

    Pass an explicit empty BytesIO for ``fp`` so Python's HTTPError
    doesn't allocate its own SpooledTemporaryFile under the hood —
    that tempfile triggers a ResourceWarning at GC time when the
    exception is raised + caught without being explicitly closed
    (12 such warnings surfaced under -W default before this fix).
    """
    import io
    import urllib.error
    return urllib.error.HTTPError(
        url="https://edhrec.com/x", code=code, msg="boom",
        hdrs=None, fp=io.BytesIO(b""),
    )


def test_retry_succeeds_after_503_then_ok(monkeypatch):
    """503 then 200 — wrapper retries and returns the success body."""
    import commander_builder.edhrec_client as ec
    calls = {"n": 0}

    def flaky(url):
        calls["n"] += 1
        if calls["n"] == 1:
            raise _make_http_error(503)
        return "<html>ok</html>"

    sleeps: list[float] = []
    monkeypatch.setattr(ec, "_http_get_text", flaky)
    monkeypatch.setattr(ec.time, "sleep", lambda s: sleeps.append(s))

    body = _http_get_text_with_retry(
        "https://edhrec.com/x", max_retries=3, base_delay=1.0,
    )
    assert body == "<html>ok</html>"
    assert calls["n"] == 2
    # One backoff slept between attempt 1 and attempt 2.
    assert sleeps == [1.0]


def test_retry_uses_exponential_backoff(monkeypatch):
    """Successive failures should sleep 1s, 2s, 4s."""
    import commander_builder.edhrec_client as ec

    def always_503(url):
        raise _make_http_error(503)

    sleeps: list[float] = []
    monkeypatch.setattr(ec, "_http_get_text", always_503)
    monkeypatch.setattr(ec.time, "sleep", lambda s: sleeps.append(s))

    import urllib.error
    with pytest.raises(urllib.error.HTTPError):
        _http_get_text_with_retry(
            "https://edhrec.com/x", max_retries=3, base_delay=1.0,
        )
    # 3 retries → 3 backoffs between 4 attempts.
    assert sleeps == [1.0, 2.0, 4.0]


def test_retry_does_not_retry_on_404(monkeypatch):
    """404 is deterministic — no retries."""
    import commander_builder.edhrec_client as ec
    calls = {"n": 0}

    def four_oh_four(url):
        calls["n"] += 1
        raise _make_http_error(404)

    sleeps: list[float] = []
    monkeypatch.setattr(ec, "_http_get_text", four_oh_four)
    monkeypatch.setattr(ec.time, "sleep", lambda s: sleeps.append(s))

    import urllib.error
    with pytest.raises(urllib.error.HTTPError) as info:
        _http_get_text_with_retry("https://edhrec.com/x", max_retries=3)
    assert info.value.code == 404
    assert calls["n"] == 1  # exactly one attempt
    assert sleeps == []


def test_retry_on_urlerror_then_succeeds(monkeypatch):
    """Network failure (URLError / timeout) is also retried."""
    import commander_builder.edhrec_client as ec
    import urllib.error
    calls = {"n": 0}

    def flaky(url):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.URLError("connection refused")
        return "<html>ok</html>"

    monkeypatch.setattr(ec, "_http_get_text", flaky)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)

    body = _http_get_text_with_retry(
        "https://edhrec.com/x", max_retries=3, base_delay=0.01,
    )
    assert body == "<html>ok</html>"
    assert calls["n"] == 2


def test_retry_does_not_retry_4xx_other_than_429(monkeypatch):
    """Client errors (400, 401, 403) are deterministic — don't retry."""
    import commander_builder.edhrec_client as ec
    import urllib.error
    calls = {"n": 0}

    def forbidden(url):
        calls["n"] += 1
        raise _make_http_error(403)

    monkeypatch.setattr(ec, "_http_get_text", forbidden)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)

    with pytest.raises(urllib.error.HTTPError):
        _http_get_text_with_retry("https://edhrec.com/x", max_retries=3)
    assert calls["n"] == 1


def test_retry_retries_on_429_rate_limit(monkeypatch):
    """429 means EDHREC is rate-limiting us — back off and retry."""
    import commander_builder.edhrec_client as ec
    calls = {"n": 0}

    def rate_limited(url):
        calls["n"] += 1
        if calls["n"] < 3:
            raise _make_http_error(429)
        return "<html>finally</html>"

    monkeypatch.setattr(ec, "_http_get_text", rate_limited)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)

    body = _http_get_text_with_retry("https://edhrec.com/x", max_retries=3)
    assert body == "<html>finally</html>"
    assert calls["n"] == 3


def test_retry_on_incomplete_read_then_succeeds(monkeypatch):
    """http.client.IncompleteRead (mid-body disconnect from resp.read())
    is NOT an OSError — urllib doesn't wrap exceptions raised after
    urlopen() hands the response back. It's as transient as a 503, so
    the retry loop must catch and retry it rather than letting it
    escape and crash the caller."""
    import http.client
    import commander_builder.edhrec_client as ec
    calls = {"n": 0}

    def cut_off_mid_body(url):
        calls["n"] += 1
        if calls["n"] < 3:
            raise http.client.IncompleteRead(b"<html>par", expected=4096)
        return "<html>ok</html>"

    monkeypatch.setattr(ec, "_http_get_text", cut_off_mid_body)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)

    body = _http_get_text_with_retry("https://edhrec.com/x", max_retries=3)
    assert body == "<html>ok</html>"
    assert calls["n"] == 3  # two IncompleteReads retried, third succeeded


def test_retry_exhaustion_reraises_incomplete_read(monkeypatch):
    """Every attempt dies mid-body → the wrapper re-raises the final
    HTTPException after using ALL attempts (it must not bail on the
    first one). Fetch-site handlers translate this into None."""
    import http.client
    import commander_builder.edhrec_client as ec
    calls = {"n": 0}

    def always_cut_off(url):
        calls["n"] += 1
        raise http.client.IncompleteRead(b"", expected=4096)

    monkeypatch.setattr(ec, "_http_get_text", always_cut_off)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)

    with pytest.raises(http.client.IncompleteRead):
        _http_get_text_with_retry("https://edhrec.com/x", max_retries=3)
    assert calls["n"] == 4  # 1 initial + 3 retries, all consumed


# --- fetch_commander_page — integration with retry -------------------------

def test_fetch_commander_page_recovers_from_transient_503(tmp_path, monkeypatch):
    """503 then valid HTML → page is returned, cache is written."""
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.time.sleep", lambda s: None,
    )
    # Card signal included so the page qualifies for the cache write
    # (empty parses are deliberately not cached).
    next_data = {
        "props": {"pageProps": {"data": {
            "deck_count": 7,
            "cardlists": [
                {"header": "Top Cards", "cardviews": [
                    {"name": "Lightning Greaves", "inclusion": 40.0},
                ]},
            ],
        }}}
    }
    html = (
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(next_data) + '</script>'
    )
    calls = {"n": 0}

    def flaky(url):
        calls["n"] += 1
        if calls["n"] == 1:
            raise _make_http_error(503)
        return html
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text", flaky,
    )

    page = fetch_commander_page("Sephiroth")
    assert page is not None
    assert page.deck_count == 7
    # Call 1: the JSON-first attempt eats the 503 and retries; call 2
    # hands it HTML (not JSON → soft miss); call 3 is the HTML-scrape
    # fallback that succeeds.
    assert calls["n"] == 3
    assert (tmp_path / "sephiroth.json").exists()


def test_fetch_commander_page_returns_none_after_exhausted_retries(
    tmp_path, monkeypatch,
):
    """All 4 attempts fail with 503 → graceful None so the audit
    falls through to the no-EDHREC heuristic path."""
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.time.sleep", lambda s: None,
    )

    def always_503(url):
        raise _make_http_error(503)
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text", always_503,
    )

    page = fetch_commander_page("Sephiroth")
    assert page is None


def test_fetch_commander_page_degrades_on_persistent_incomplete_read(
    tmp_path, monkeypatch, capsys,
):
    """Retries exhausted on IncompleteRead → the fetch site catches the
    HTTPException (NOT an OSError — the pre-fix ``except OSError``
    missed it and crashed CLI callers with a traceback) and degrades to
    None, emitting the loud grep-able warning from 5c7b3d6."""
    import http.client
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.time.sleep", lambda s: None,
    )

    def always_cut_off(url):
        raise http.client.IncompleteRead(b"<html>par", expected=4096)
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text", always_cut_off,
    )

    page = fetch_commander_page("Sephiroth")  # must not raise
    assert page is None
    out = capsys.readouterr().err
    # The degradation is loud: warning line carries the exception repr.
    assert "[edhrec] WARNING" in out
    assert "IncompleteRead" in out


def test_fetch_top_cards_degrades_on_persistent_incomplete_read(
    tmp_path, monkeypatch, capsys,
):
    """Same HTTPException gap on the JSON-endpoint path: fetch_top_cards
    must degrade to [] (with the warning) instead of crashing."""
    import http.client
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.time.sleep", lambda s: None,
    )

    def always_cut_off(url):
        raise http.client.IncompleteRead(b"{", expected=4096)
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text", always_cut_off,
    )

    from commander_builder.edhrec_client import fetch_top_cards
    cards = fetch_top_cards("year")  # must not raise
    assert cards == []
    out = capsys.readouterr().err
    assert "[edhrec] WARNING" in out
    assert "IncompleteRead" in out


# --- Retry-After header handling + retry logging ---------------------------

def _make_http_error_with_headers(code: int, headers: dict):
    """HTTPError with a real headers dict (email.message-like .get()).

    Same BytesIO-as-fp trick as ``_make_http_error`` — avoids
    HTTPError's auto-allocated tempfile and the resulting
    ResourceWarning at GC.
    """
    import io
    import urllib.error
    from email.message import Message
    msg = Message()
    for k, v in headers.items():
        msg[k] = v
    return urllib.error.HTTPError(
        url="https://edhrec.com/x", code=code, msg="boom",
        hdrs=msg, fp=io.BytesIO(b""),
    )


def test_retry_respects_retry_after_seconds(monkeypatch):
    """429 with `Retry-After: 5` → sleep 5s, not the exp-backoff 1s."""
    import commander_builder.edhrec_client as ec
    calls = {"n": 0}

    def rate_limited(url):
        calls["n"] += 1
        if calls["n"] == 1:
            raise _make_http_error_with_headers(429, {"Retry-After": "5"})
        return "<html>ok</html>"

    sleeps: list[float] = []
    monkeypatch.setattr(ec, "_http_get_text", rate_limited)
    monkeypatch.setattr(ec.time, "sleep", lambda s: sleeps.append(s))

    body = _http_get_text_with_retry(
        "https://edhrec.com/x", max_retries=3, base_delay=1.0,
    )
    assert body == "<html>ok</html>"
    # First (and only) backoff respected the server's hint.
    assert sleeps == [5.0]


def test_retry_caps_retry_after(monkeypatch):
    """A server saying `Retry-After: 999` should not block the user
    for 16 minutes — clamp to the module-level cap."""
    import commander_builder.edhrec_client as ec
    from commander_builder.edhrec_client import MAX_RETRY_AFTER_SEC

    def always_429(url):
        raise _make_http_error_with_headers(429, {"Retry-After": "999"})

    sleeps: list[float] = []
    monkeypatch.setattr(ec, "_http_get_text", always_429)
    monkeypatch.setattr(ec.time, "sleep", lambda s: sleeps.append(s))

    import urllib.error
    with pytest.raises(urllib.error.HTTPError):
        _http_get_text_with_retry(
            "https://edhrec.com/x", max_retries=3, base_delay=1.0,
        )
    # All three retries were clamped to the cap.
    assert all(s <= MAX_RETRY_AFTER_SEC for s in sleeps)
    assert sleeps == [MAX_RETRY_AFTER_SEC] * 3


def test_retry_after_http_date_format(monkeypatch):
    """Retry-After can be an HTTP-date — should be parsed as 'wait until
    that timestamp', not as seconds."""
    import commander_builder.edhrec_client as ec
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    from email.utils import format_datetime

    # 3 seconds from "now".
    target = _dt.now(_tz.utc) + _td(seconds=3)
    date_str = format_datetime(target, usegmt=True)
    calls = {"n": 0}

    def rate_limited(url):
        calls["n"] += 1
        if calls["n"] == 1:
            raise _make_http_error_with_headers(503, {"Retry-After": date_str})
        return "<html>ok</html>"

    sleeps: list[float] = []
    monkeypatch.setattr(ec, "_http_get_text", rate_limited)
    monkeypatch.setattr(ec.time, "sleep", lambda s: sleeps.append(s))

    body = _http_get_text_with_retry(
        "https://edhrec.com/x", max_retries=3, base_delay=1.0,
    )
    assert body == "<html>ok</html>"
    # Should be ~3s (the Retry-After target). Lower bound deliberately
    # above the 1.0s exp-backoff default so a no-op implementation
    # cannot pass this test by coincidence.
    assert 2.0 <= sleeps[0] <= 4.0


def test_retry_after_malformed_falls_back_to_exp_backoff(monkeypatch):
    """Garbage Retry-After header → ignore it, use exp backoff."""
    import commander_builder.edhrec_client as ec

    def always_503(url):
        raise _make_http_error_with_headers(503, {"Retry-After": "not a number"})

    sleeps: list[float] = []
    monkeypatch.setattr(ec, "_http_get_text", always_503)
    monkeypatch.setattr(ec.time, "sleep", lambda s: sleeps.append(s))

    import urllib.error
    with pytest.raises(urllib.error.HTTPError):
        _http_get_text_with_retry(
            "https://edhrec.com/x", max_retries=3, base_delay=1.0,
        )
    # Falls back to 1s, 2s, 4s.
    assert sleeps == [1.0, 2.0, 4.0]


def test_retry_logs_each_attempt(monkeypatch, capsys):
    """Every retry should emit a single-line log so the operator sees
    'EDHREC was 503, retried' rather than silent slowdowns."""
    import commander_builder.edhrec_client as ec
    calls = {"n": 0}

    def flaky(url):
        calls["n"] += 1
        if calls["n"] < 3:
            raise _make_http_error(503)
        return "<html>ok</html>"

    monkeypatch.setattr(ec, "_http_get_text", flaky)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)

    _http_get_text_with_retry("https://edhrec.com/x", max_retries=3)

    out = capsys.readouterr().err
    # Two retries fired (attempts 1 and 2 failed, attempt 3 succeeded).
    assert out.count("[edhrec] retry") == 2
    # Each log line names the status that triggered the retry.
    assert "503" in out


def test_no_log_when_first_attempt_succeeds(monkeypatch, capsys):
    """Happy path stays quiet — log only fires on actual retries."""
    import commander_builder.edhrec_client as ec
    monkeypatch.setattr(ec, "_http_get_text", lambda url: "<html>ok</html>")
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)

    _http_get_text_with_retry("https://edhrec.com/x")
    assert "[edhrec] retry" not in capsys.readouterr().err


# --- empty-parse cache-poisoning guard --------------------------------------
# An HTTP-200 response with no __NEXT_DATA__ (CDN bot-challenge page,
# redirect interstitial, schema change) parses to an EMPTY CommanderPage.
# Caching that would silently zero out EDHREC signal for the whole 24h
# TTL — so empty parses must be returned WITHOUT being cached, loudly.

_CHALLENGE_HTML = (
    "<html><head><title>Just a moment...</title></head>"
    "<body>Checking your browser before accessing edhrec.com</body></html>"
)


def _valid_page_html(card_name: str = "Sol Ring") -> str:
    """Minimal commander/tag page HTML that parses to a NON-empty page."""
    next_data = {
        "props": {"pageProps": {"data": {
            "deck_count": 5,
            "cardlists": [
                {"header": "Top Cards", "cardviews": [
                    {"name": card_name, "inclusion": 50.0},
                ]},
            ],
        }}}
    }
    return (
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(next_data) + '</script>'
    )


def test_fetch_commander_page_does_not_cache_challenge_page(
    tmp_path, monkeypatch, capsys,
):
    """200-OK challenge page → empty page returned (contract unchanged),
    NOTHING written to the cache, and a loud warning printed."""
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text",
        lambda url: _CHALLENGE_HTML,
    )

    page = fetch_commander_page("Vexing Commander")
    # Return contract unchanged: callers still get an (empty) page.
    assert page is not None
    assert page.top_cards == []
    assert page.category_lists == {}
    # The poison never reaches disk.
    assert not (tmp_path / "vexing-commander.json").exists()
    assert list(tmp_path.glob("*.json")) == []
    out = capsys.readouterr().err
    assert "[edhrec] WARNING" in out
    assert "vexing-commander" in out
    assert "NOT cached" in out


def test_fetch_commander_page_caches_after_empty_parse_recovery(
    tmp_path, monkeypatch, capsys,
):
    """The whole point of not caching the empty parse: the NEXT call
    re-fetches, and a now-valid page is parsed + cached normally."""
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0,
    )
    responses = [_CHALLENGE_HTML, _valid_page_html("Arcane Signet")]
    calls = {"html": 0}

    def sequenced(url):
        # The JSON-first attempt (json.edhrec.com) 404s so each
        # fetch_commander_page call exercises exactly one HTML fetch,
        # keeping the sequenced responses aligned with the calls.
        if "json.edhrec.com" in url:
            raise _make_http_error(404)
        body = responses[calls["html"]]
        calls["html"] += 1
        return body
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text", sequenced,
    )

    first = fetch_commander_page("Vexing Commander")
    assert first.top_cards == []
    assert not (tmp_path / "vexing-commander.json").exists()

    # Second call must hit the network again (nothing poisoned the
    # cache) and this time succeed + cache.
    second = fetch_commander_page("Vexing Commander")
    assert calls["html"] == 2
    assert second.top_cards[0].name == "Arcane Signet"
    assert (tmp_path / "vexing-commander.json").exists()

    # Third call is served from the fresh, VALID cache — no network.
    third = fetch_commander_page("Vexing Commander")
    assert calls["html"] == 2
    assert third.top_cards[0].name == "Arcane Signet"


def test_fetch_tag_page_does_not_cache_challenge_page(
    tmp_path, monkeypatch, capsys,
):
    """Same guard on the tag-page path (separate cache directory)."""
    from commander_builder.edhrec_client import fetch_tag_page
    # Tag cache lives at CACHE_DIR.parent / "edhrec_tag".
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "edhrec",
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text",
        lambda url: _CHALLENGE_HTML,
    )

    page = fetch_tag_page("dragons")
    assert page is not None
    assert page.top_cards == []
    assert not (tmp_path / "edhrec_tag" / "dragons.json").exists()
    out = capsys.readouterr().err
    assert "[edhrec] WARNING" in out
    assert "dragons" in out
    assert "NOT cached" in out


def test_fetch_tag_page_caches_valid_page_after_empty_parse(
    tmp_path, monkeypatch,
):
    """Tag path: empty parse not cached → next call re-fetches and a
    valid page caches normally."""
    from commander_builder.edhrec_client import fetch_tag_page
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "edhrec",
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0,
    )
    responses = [_CHALLENGE_HTML, _valid_page_html("Terror of the Peaks")]
    calls = {"html": 0}

    def sequenced(url):
        # 404 the JSON-first attempt so each fetch_tag_page call maps to
        # exactly one HTML fetch (same shape as the commander-page test).
        if "json.edhrec.com" in url:
            raise _make_http_error(404)
        body = responses[calls["html"]]
        calls["html"] += 1
        return body
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text", sequenced,
    )

    first = fetch_tag_page("dragons")
    assert first.top_cards == []
    assert not (tmp_path / "edhrec_tag" / "dragons.json").exists()

    second = fetch_tag_page("dragons")
    assert calls["html"] == 2
    assert second.top_cards[0].name == "Terror of the Peaks"
    assert (tmp_path / "edhrec_tag" / "dragons.json").exists()


def test_fetch_salt_list_challenge_page_warns_and_does_not_cache(
    tmp_path, monkeypatch, capsys,
):
    """Salt path already refused to cache empty maps (the precedent for
    the guard); it must now also WARN instead of degrading silently."""
    from commander_builder.edhrec_client import fetch_salt_list
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "edhrec",
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0,
    )
    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text",
        lambda url: _CHALLENGE_HTML,
    )

    assert fetch_salt_list() == {}
    assert not (tmp_path / "edhrec_salt" / "top-salt.json").exists()
    out = capsys.readouterr().err
    assert "[edhrec] WARNING" in out
    assert "NOT cached" in out


# --- narrowed exception handling in fetch_* ---------------------------------

def test_fetch_commander_page_warns_on_network_failure(
    tmp_path, monkeypatch, capsys,
):
    """Network failures (URLError et al.) still degrade to None, but now
    leave a diagnosable warning with the exception repr."""
    import urllib.error
    import commander_builder.edhrec_client as ec
    monkeypatch.setattr(ec, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ec, "REQUEST_SLEEP_SEC", 0)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)  # retry backoff

    def dns_down(url):
        raise urllib.error.URLError("getaddrinfo failed")
    monkeypatch.setattr(ec, "_http_get_text", dns_down)

    assert fetch_commander_page("Sephiroth") is None
    out = capsys.readouterr().err
    assert "[edhrec] WARNING" in out
    assert "URLError" in out  # exception repr present


def test_fetch_commander_page_no_longer_swallows_programming_errors(
    tmp_path, monkeypatch,
):
    """The old blanket ``except Exception`` converted ANY bug into a
    silent None ("EDHREC unavailable"). After narrowing to OSError, a
    programming error (e.g. TypeError) propagates to the caller."""
    import commander_builder.edhrec_client as ec
    monkeypatch.setattr(ec, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ec, "REQUEST_SLEEP_SEC", 0)

    def buggy(url):
        raise TypeError("someone broke the fetch layer")
    monkeypatch.setattr(ec, "_http_get_text", buggy)

    with pytest.raises(TypeError):
        fetch_commander_page("Sephiroth")

# ---------------------------------------------------------------------------
# AverageDeck.to_moxfield_shape — basic-land distribution
# ---------------------------------------------------------------------------

def _build_avg_deck(commander, non_basic_count, basics_listed):
    """Helper: build an AverageDeck with N non-basics + the named basics."""
    from commander_builder.edhrec_client import AverageDeck, CardEntry
    cards: list[CardEntry] = [CardEntry(name=commander, num_decks=1)]
    for i in range(non_basic_count):
        cards.append(CardEntry(name=f"NonBasic{i:03d}", num_decks=100))
    for b in basics_listed:
        # 5000 is the kind of "appears in N decks" count that used to be
        # capped at 40 by the old code — the bug we're fixing.
        cards.append(CardEntry(name=b, num_decks=5000))
    return AverageDeck(
        commander_name=commander,
        slug="test", url="x", bracket_slug=None, budget_slug=None,
        cards=cards,
    )


def test_to_moxfield_shape_distributes_basics_to_fill_99():
    """Basics are split evenly across the listed basic types so the total
    mainboard = 99 cards (not 40-of-each)."""
    deck = _build_avg_deck("Atraxa, Praetors' Voice",
                           non_basic_count=65, basics_listed=["Forest", "Island"])
    shape = deck.to_moxfield_shape(bracket_int=4)
    main = shape["boards"]["mainboard"]["cards"]
    total = sum(e["quantity"] for e in main.values())
    assert total == 99, f"expected 99 mainboard cards, got {total}"
    # 99 - 65 = 34 basics, split 17/17 (even). Neither basic should be 5000.
    basic_qtys = {e["card"]["name"]: e["quantity"] for e in main.values()
                  if e["card"]["name"].lower() in {"forest", "island"}}
    assert basic_qtys == {"Forest": 17, "Island": 17}


def test_to_moxfield_shape_uneven_split_remainder_to_first_listed():
    """When (99 - non_basic) doesn't divide evenly, the remainder lands on
    the first-listed basic(s) (deterministic, by EDHREC ordering)."""
    deck = _build_avg_deck("Niv-Mizzet, Parun",
                           non_basic_count=64, basics_listed=["Island", "Mountain"])
    main = deck.to_moxfield_shape()["boards"]["mainboard"]["cards"]
    basic_qtys = {e["card"]["name"]: e["quantity"] for e in main.values()
                  if e["card"]["name"].lower() in {"island", "mountain"}}
    # 99 - 64 = 35 -> 18 + 17, remainder to first-listed (Island).
    assert basic_qtys == {"Island": 18, "Mountain": 17}


def test_to_moxfield_shape_no_basic_overshoot_when_already_99_nonbasic():
    """If non-basics already fill >=99, the basics get qty 0 (not negative,
    not the old 40-cap value)."""
    deck = _build_avg_deck("Krenko, Mob Boss",
                           non_basic_count=99, basics_listed=["Mountain"])
    main = deck.to_moxfield_shape()["boards"]["mainboard"]["cards"]
    mtn_qty = next(e["quantity"] for e in main.values()
                   if e["card"]["name"] == "Mountain")
    assert mtn_qty == 0


def test_to_moxfield_shape_non_basics_are_singletons():
    """Commander format -> every non-basic is qty 1 regardless of num_decks."""
    deck = _build_avg_deck("Sol", non_basic_count=10, basics_listed=[])
    main = deck.to_moxfield_shape()["boards"]["mainboard"]["cards"]
    for e in main.values():
        assert e["quantity"] == 1, e


def test_to_moxfield_shape_injects_commander_missing_from_payload():
    """Real average-deck payloads do NOT list the commander (verified
    against live pages) — the shape must inject it anyway, or the .dck
    is written with no [Commander] section at all (2026-07 bug)."""
    from commander_builder.edhrec_client import AverageDeck, CardEntry
    deck = AverageDeck(
        commander_name="Urtet, Remnant of Memnarch",
        slug="urtet-remnant-of-memnarch", url="x",
        bracket_slug=None, budget_slug=None,
        cards=[CardEntry(name="Sol Ring"), CardEntry(name="Island")],
    )
    shape = deck.to_moxfield_shape()
    cmdrs = shape["boards"]["commanders"]["cards"]
    main = shape["boards"]["mainboard"]["cards"]
    assert [c["card"]["name"] for c in cmdrs.values()] == [
        "Urtet, Remnant of Memnarch"]
    # 99-card main: Sol Ring + Island filled to 98.
    assert sum(e["quantity"] for e in main.values()) == 99
    assert all(e["card"]["name"] != "Urtet, Remnant of Memnarch"
               for e in main.values())


def test_to_moxfield_shape_partner_names_use_98_main_target():
    """Two commander_names (a partner pair) -> two commander entries and
    a 98-card mainboard (100 - commander_count invariant)."""
    deck = _build_avg_deck("ignored", non_basic_count=60,
                           basics_listed=["Forest", "Island"])
    shape = deck.to_moxfield_shape(
        commander_names=["Alpha One", "Beta Two"])
    cmdrs = shape["boards"]["commanders"]["cards"]
    main = shape["boards"]["mainboard"]["cards"]
    assert sorted(c["card"]["name"] for c in cmdrs.values()) == [
        "Alpha One", "Beta Two"]
    # The payload's "ignored" commander entry matches neither partner,
    # so it stays in [Main] as a 61st non-basic; 98 - 61 = 37 basics
    # split 19/18. Total lands exactly on the 98-card partner target.
    assert sum(e["quantity"] for e in main.values()) == 98


# ---------------------------------------------------------------------------
# JSON-first migration — json.edhrec.com tried before the HTML scrape.
# The JSON payload mirrors the __NEXT_DATA__ pageProps content, so these
# fixtures reuse the recorded container/json_dict/cardlists shape the
# fetch_top_cards / fetch_top_commanders tests already pin.
# ---------------------------------------------------------------------------

def _json_page_payload(card_name: str = "Sol Ring") -> str:
    """A json.edhrec.com page document (commander/tag shape)."""
    return json.dumps({
        "container": {"json_dict": {"cardlists": [
            {"header": "Top Cards", "cardviews": [
                {"name": card_name, "inclusion": 61.0, "synergy": 0.05,
                 "num_decks": 1200},
            ]},
        ]}},
        "num_decks": 4321,
    })


def _url_dispatch(monkeypatch, json_body=None, html_body=None):
    """Mock _http_get_text to answer json.edhrec.com and edhrec.com
    separately. A None body raises 404 for that host; captured URLs are
    returned for ordering assertions."""
    captured: list[str] = []

    def fake_get(url):
        captured.append(url)
        body = json_body if "json.edhrec.com" in url else html_body
        if body is None:
            raise _make_http_error(404)
        return body

    monkeypatch.setattr(
        "commander_builder.edhrec_client._http_get_text", fake_get,
    )
    return captured


def test_fetch_commander_page_prefers_json_api(tmp_path, monkeypatch):
    """A healthy json.edhrec.com answer satisfies the fetch outright —
    the HTML scrape never runs, and the page is cached as usual."""
    monkeypatch.setattr("commander_builder.edhrec_client.CACHE_DIR", tmp_path)
    monkeypatch.setattr("commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0)
    captured = _url_dispatch(
        monkeypatch, json_body=_json_page_payload("Arcane Signet"),
        html_body=None,  # HTML host would 404 — it must never be asked.
    )

    page = fetch_commander_page("New Commander")
    assert page is not None
    assert page.top_cards[0].name == "Arcane Signet"
    assert page.deck_count == 4321
    assert captured == [
        "https://json.edhrec.com/pages/commanders/new-commander.json",
    ]
    cache_file = tmp_path / "new-commander.json"
    assert cache_file.exists()
    assert "Arcane Signet" in cache_file.read_text(encoding="utf-8")


def test_fetch_commander_page_json_failure_falls_back_to_html(
    tmp_path, monkeypatch,
):
    """json.edhrec.com down/blocked (404/403/network) → the legacy HTML
    __NEXT_DATA__ scrape still serves the page. Behavior can only
    improve over the HTML-only client."""
    monkeypatch.setattr("commander_builder.edhrec_client.CACHE_DIR", tmp_path)
    monkeypatch.setattr("commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0)
    captured = _url_dispatch(
        monkeypatch, json_body=None, html_body=_valid_page_html("Sol Ring"),
    )

    page = fetch_commander_page("New Commander")
    assert page is not None
    assert page.top_cards[0].name == "Sol Ring"
    assert captured == [
        "https://json.edhrec.com/pages/commanders/new-commander.json",
        "https://edhrec.com/commanders/new-commander",
    ]
    assert (tmp_path / "new-commander.json").exists()


def test_fetch_commander_page_empty_json_payload_falls_back_to_html(
    tmp_path, monkeypatch,
):
    """A JSON answer with no recognizable cardlists (schema shift /
    challenge JSON) is a soft miss — fall back to HTML rather than
    returning an empty page while the HTML path could still work."""
    monkeypatch.setattr("commander_builder.edhrec_client.CACHE_DIR", tmp_path)
    monkeypatch.setattr("commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0)
    captured = _url_dispatch(
        monkeypatch, json_body=json.dumps({"nothing": "here"}),
        html_body=_valid_page_html("Lightning Greaves"),
    )

    page = fetch_commander_page("New Commander")
    assert page.top_cards[0].name == "Lightning Greaves"
    assert len(captured) == 2  # JSON tried, HTML fallback used.


def test_fetch_tag_page_prefers_json_api(tmp_path, monkeypatch):
    from commander_builder.edhrec_client import fetch_tag_page
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "edhrec",
    )
    monkeypatch.setattr("commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0)
    captured = _url_dispatch(
        monkeypatch, json_body=_json_page_payload("Terror of the Peaks"),
        html_body=None,
    )

    page = fetch_tag_page("dragons")
    assert page is not None
    assert page.top_cards[0].name == "Terror of the Peaks"
    assert page.commander_name == "tag:dragons"
    assert captured == ["https://json.edhrec.com/pages/tags/dragons.json"]
    assert (tmp_path / "edhrec_tag" / "dragons.json").exists()


def test_fetch_salt_list_prefers_json_api(tmp_path, monkeypatch):
    from commander_builder.edhrec_client import fetch_salt_list
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "edhrec",
    )
    monkeypatch.setattr("commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0)
    salt_json = json.dumps({
        "container": {"json_dict": {"cardlists": [
            {"header": "Salt", "cardviews": [
                {"name": "Stasis", "label": "Salt Score: 3.06"},
                {"name": "Smothering Tithe", "label": "Salt Score: 2.58"},
            ]},
        ]}},
    })
    captured = _url_dispatch(monkeypatch, json_body=salt_json, html_body=None)

    salt = fetch_salt_list()
    assert salt["stasis"] == 3.06
    assert salt["smothering tithe"] == 2.58
    assert captured == ["https://json.edhrec.com/pages/top/salt.json"]
    assert (tmp_path / "edhrec_salt" / "top-salt.json").exists()


def test_fetch_average_deck_prefers_json_api(tmp_path, monkeypatch):
    from commander_builder.edhrec_client import fetch_average_deck
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache",
    )
    monkeypatch.setattr("commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0)
    avg_json = json.dumps({
        "container": {"json_dict": {"cardlists": [
            {"header": "Average Deck", "cardviews": [
                {"name": "Sol Ring", "num_decks": 1},
                {"name": "Forest", "num_decks": 1},
            ]},
        ]}},
    })
    captured = _url_dispatch(monkeypatch, json_body=avg_json, html_body=None)

    deck = fetch_average_deck("Hakbal of the Surging Soul", bracket=3,
                              budget="expensive")
    assert deck is not None
    assert [c.name for c in deck.cards] == ["Sol Ring", "Forest"]
    assert deck.bracket_slug == "bracket-3"
    assert captured == [
        "https://json.edhrec.com/pages/average-decks/"
        "hakbal-of-the-surging-soul/bracket-3/expensive.json",
    ]


def test_fetch_average_deck_json_empty_falls_back_to_html(
    tmp_path, monkeypatch,
):
    """JSON payload with no cardlist → HTML fallback still parses."""
    from commander_builder.edhrec_client import fetch_average_deck
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache",
    )
    monkeypatch.setattr("commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0)
    captured = _url_dispatch(
        monkeypatch, json_body=json.dumps({"nothing": "here"}),
        html_body=_avg_deck_html(["Sol Ring", "Forest"]),
    )

    deck = fetch_average_deck("Foo", bracket=3)
    assert deck is not None
    assert [c.name for c in deck.cards] == ["Sol Ring", "Forest"]
    assert len(captured) == 2


def test_to_moxfield_shape_direct_url_unknown_sentinel_not_injected():
    """direct_url fetches store commander_name='Unknown' — that sentinel
    must never be injected as a commander card."""
    from commander_builder.edhrec_client import AverageDeck, CardEntry
    deck = AverageDeck(
        commander_name="Unknown", slug="", url="x",
        bracket_slug=None, budget_slug=None,
        cards=[CardEntry(name="Sol Ring")],
    )
    shape = deck.to_moxfield_shape()
    assert shape["boards"]["commanders"]["cards"] == {}
    assert [e["card"]["name"]
            for e in shape["boards"]["mainboard"]["cards"].values()] == [
        "Sol Ring"]


# --- Polite-delay accounting + JSON-twin probing (L4) ----------------------
#
# Two coupled costs the JSON-first rollout introduced:
#
#   1. ``_try_fetch_page_payload`` sleeps REQUEST_SLEEP_SEC and then the
#      HTML fallback slept AGAIN, so every fallback — the common case
#      whenever json.edhrec.com 404s a page shape — paid 2x the polite
#      delay. One LOGICAL fetch should cost one polite delay.
#   2. ``fetch_average_deck(direct_url=...)`` probed a json.edhrec.com
#      twin for whatever path the user pasted. Only
#      ``edhrec.com/average-decks/*`` has a twin; for anything else the
#      probe is a guaranteed miss that costs a request, a sleep and a
#      retry cycle before the real fetch starts.

def _count_polite_sleeps(monkeypatch) -> list[float]:
    """Record ``time.sleep`` calls with REQUEST_SLEEP_SEC left at its
    real value (nothing actually sleeps — sleep itself is stubbed), so
    the polite delays are distinguishable from retry backoffs."""
    import commander_builder.edhrec_client as ec
    slept: list[float] = []
    monkeypatch.setattr(ec.time, "sleep", lambda s: slept.append(s))
    return slept


def _polite(slept: list[float]) -> list[float]:
    from commander_builder.edhrec_client import REQUEST_SLEEP_SEC
    return [s for s in slept if s == REQUEST_SLEEP_SEC]


def test_commander_page_html_fallback_sleeps_once(tmp_path, monkeypatch):
    """JSON probe misses → HTML scrape runs. ONE logical fetch, so
    exactly one polite delay — not one per URL touched."""
    monkeypatch.setattr("commander_builder.edhrec_client.CACHE_DIR", tmp_path)
    slept = _count_polite_sleeps(monkeypatch)
    captured = _url_dispatch(
        monkeypatch,
        json_body="<html>challenge page, not json</html>",
        html_body=_valid_page_html("Sol Ring"),
    )

    page = fetch_commander_page("New Commander")
    assert page is not None
    assert len(captured) == 2  # both URLs were tried…
    assert len(_polite(slept)) == 1  # …but the delay was paid once.


def test_commander_page_json_hit_sleeps_once(tmp_path, monkeypatch):
    """The no-fallback path is the baseline the fallback must match."""
    monkeypatch.setattr("commander_builder.edhrec_client.CACHE_DIR", tmp_path)
    slept = _count_polite_sleeps(monkeypatch)
    _url_dispatch(
        monkeypatch, json_body=_json_page_payload("Arcane Signet"),
        html_body=None,
    )
    assert fetch_commander_page("New Commander") is not None
    assert len(_polite(slept)) == 1


def test_tag_page_html_fallback_sleeps_once(tmp_path, monkeypatch):
    from commander_builder.edhrec_client import fetch_tag_page
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache",
    )
    slept = _count_polite_sleeps(monkeypatch)
    _url_dispatch(
        monkeypatch, json_body="not json",
        html_body=_valid_page_html("Sol Ring"),
    )
    assert fetch_tag_page("dragon") is not None
    assert len(_polite(slept)) == 1


def test_salt_list_html_fallback_sleeps_once(tmp_path, monkeypatch):
    from commander_builder.edhrec_client import fetch_salt_list
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache",
    )
    slept = _count_polite_sleeps(monkeypatch)
    salt_html = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"props": {"data": {"cardlist": {"header": "Salty",'
        ' "cardviews": [{"name": "Stasis", "label": "Salt Score: 3.06"}]'
        '}}}}</script>'
    )
    _url_dispatch(monkeypatch, json_body="not json", html_body=salt_html)
    assert fetch_salt_list()["stasis"] == 3.06
    assert len(_polite(slept)) == 1


def test_average_deck_html_fallback_sleeps_once(tmp_path, monkeypatch):
    from commander_builder.edhrec_client import fetch_average_deck
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache",
    )
    slept = _count_polite_sleeps(monkeypatch)
    _url_dispatch(
        monkeypatch, json_body="not json",
        html_body=_avg_deck_html(["Sol Ring", "Forest"]),
    )
    assert fetch_average_deck("Foo", bracket=3) is not None
    assert len(_polite(slept)) == 1


# --- _json_twin_path -------------------------------------------------------

@pytest.mark.parametrize("url,expected", [
    # The one page shape that HAS a twin.
    ("https://edhrec.com/average-decks/hakbal/upgraded",
     "average-decks/hakbal/upgraded"),
    ("https://www.edhrec.com/average-decks/hakbal",
     "average-decks/hakbal"),
    ("https://edhrec.com/average-decks/hakbal/",
     "average-decks/hakbal"),
    # A pasted JSON URL is already the twin — normalized to the probe
    # path so _try_fetch_page_payload re-adds /pages + .json exactly once.
    ("https://json.edhrec.com/pages/average-decks/hakbal.json",
     "average-decks/hakbal"),
    # No twin: other edhrec.com shapes, and anything off-host.
    ("https://edhrec.com/commanders/hakbal", None),
    ("https://edhrec.com/decks/abc123", None),
    ("https://edhrec.com/", None),
    ("https://moxfield.com/decks/abc123", None),
    ("https://example.com/average-decks/hakbal", None),
])
def test_json_twin_path(url, expected):
    from commander_builder.edhrec_client import _json_twin_path
    assert _json_twin_path(url) == expected


def test_direct_url_without_twin_skips_the_json_probe(tmp_path, monkeypatch):
    """A pasted URL that has no JSON twin must go straight to the URL as
    given: no guaranteed-miss json.edhrec.com request, and still exactly
    one polite delay for the one logical fetch."""
    from commander_builder.edhrec_client import fetch_average_deck
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache",
    )
    slept = _count_polite_sleeps(monkeypatch)
    captured = _url_dispatch(
        monkeypatch, json_body=None,  # would 404 — must never be asked.
        html_body=_avg_deck_html(["Card A", "Card B"]),
    )

    deck = fetch_average_deck(
        "irrelevant", direct_url="https://edhrec.com/decks/abc123",
    )
    assert deck is not None
    assert captured == ["https://edhrec.com/decks/abc123"]
    assert not any("json.edhrec.com" in u for u in captured)
    assert len(_polite(slept)) == 1


def test_direct_url_with_twin_still_probes_json_first(tmp_path, monkeypatch):
    """The regression guard for the fix above: average-decks URLs DO
    have a twin and must keep taking the cheap JSON path."""
    from commander_builder.edhrec_client import fetch_average_deck
    monkeypatch.setattr(
        "commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache",
    )
    slept = _count_polite_sleeps(monkeypatch)
    captured = _url_dispatch(
        monkeypatch,
        json_body=json.dumps({"container": {"json_dict": {"cardlists": [
            {"header": "Average Deck", "cardviews": [{"name": "Sol Ring"}]},
        ]}}}),
        html_body=None,  # HTML host would 404 — the JSON hit ends it.
    )

    deck = fetch_average_deck(
        "irrelevant",
        direct_url="https://edhrec.com/average-decks/foo/upgraded",
    )
    assert deck is not None
    assert captured == [
        "https://json.edhrec.com/pages/average-decks/foo/upgraded.json",
    ]
    assert len(_polite(slept)) == 1


# --------------------------------------------------------------------------- #
# Live-shape drift (2026-10-02): cardviews carry num_decks/potential_decks,
# synergy, lift, trend_zscore -- and NO "inclusion" key. Pinned on a trimmed
# capture of the Krenko commander page (tests/fixtures/
# edhrec_commander_page_krenko_2026-10-02.json). Before the fix every
# CardEntry.inclusion_pct parsed to 0.0, which silently emptied the
# heuristic advisor's MIN_INCLUSION_PCT_FOR_ADD gates.
# --------------------------------------------------------------------------- #
_KRENKO_PAGE = json.loads(
    (Path(__file__).parent / "fixtures" / "edhrec_commander_page_krenko_2026-10-02.json")
    .read_text(encoding="utf-8"))


def test_live_cardviews_carry_no_inclusion_key():
    from commander_builder import edhrec_client as e
    views = [cv for cl in _KRENKO_PAGE["container"]["json_dict"]["cardlists"]
             for cv in cl["cardviews"]]
    assert views and all("inclusion" not in cv for cv in views)
    assert all({"num_decks", "potential_decks", "lift", "synergy"} <= set(cv) for cv in views)


def test_inclusion_pct_is_num_decks_over_potential_decks_on_the_live_shape():
    from commander_builder import edhrec_client as e
    out: dict = {}
    e._walk_for_cardlists(_KRENKO_PAGE, out)
    top = out["top_cards"]
    warchief = next(c for c in top if c.name == "Goblin Warchief")
    cv = next(cv for cl in _KRENKO_PAGE["container"]["json_dict"]["cardlists"]
              for cv in cl["cardviews"] if cv["name"] == "Goblin Warchief")
    assert warchief.inclusion_pct == pytest.approx(100.0 * cv["num_decks"] / cv["potential_decks"])
    assert 50.0 < warchief.inclusion_pct <= 100.0          # a Krenko staple, not 0
    assert warchief.lift == pytest.approx(cv["lift"])
    assert warchief.synergy_pct == pytest.approx(cv["synergy"] * 100)
    assert all(c.inclusion_pct > 0 for bucket in out.values() for c in bucket)


def test_entry_from_cardview_honors_an_explicit_inclusion_first():
    from commander_builder.edhrec_client import _entry_from_cardview
    e = _entry_from_cardview({"name": "X", "inclusion": 42.5, "num_decks": 1, "potential_decks": 100})
    assert e.inclusion_pct == 42.5
    e2 = _entry_from_cardview({"name": "Y", "num_decks": 3, "potential_decks": 0})
    assert e2.inclusion_pct == 0.0 and e2.lift == 0.0


# --- 2026-12-22 (BR-D4): EDHREC's post-update bracket slugs -------------

_FIX = Path(__file__).parent / "fixtures"


def test_bracket_slugs_are_edhrecs_post_update_bracket_n():
    """The named slugs answer with frozen pre-update data; bracket-N pages
    carry the live counts (real captures of 2026-12-22)."""
    from commander_builder.edhrec_client import BRACKET_SLUG, bracket_from_slug
    ev = json.loads((_FIX / "edhrec_bracket_slugs_2026-12-22.json").read_text(encoding="utf-8"))
    by_url = {p["url"].rsplit("/", 1)[-1]: p for p in ev["pages"]}
    assert by_url["bracket-3.json"]["sol_ring_potential_decks"] == 4244
    assert by_url["upgraded.json"]["sol_ring_potential_decks"] < 4244 // 2
    assert by_url["bracket-3.json"]["bracket_counts"]["3"] == 4244
    assert BRACKET_SLUG == {n: f"bracket-{n}" for n in range(1, 6)}
    assert bracket_from_slug("bracket-4") == 4
    assert bracket_from_slug("upgraded") == 3  # legacy cache entries still map
    assert bracket_from_slug("budget") is None and bracket_from_slug(None) is None


def test_real_bracket_3_average_deck_page_parses(tmp_path, monkeypatch):
    from commander_builder.edhrec_client import fetch_average_deck
    monkeypatch.setattr("commander_builder.edhrec_client.CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr("commander_builder.edhrec_client.REQUEST_SLEEP_SEC", 0)
    body = (_FIX / "edhrec_average_deck_trostani_bracket-3_2026-12-22.json").read_text(encoding="utf-8")
    captured = _url_dispatch(monkeypatch, json_body=body, html_body=None)
    deck = fetch_average_deck("Trostani, Selesnya's Voice", bracket=3)
    assert captured == ["https://json.edhrec.com/pages/average-decks/"
                        "trostani-selesnyas-voice/bracket-3.json"]
    assert deck is not None and deck.bracket_slug == "bracket-3"
    names = {c.name for c in deck.cards}
    assert len(names) == 83
    assert "Sol Ring" in names
