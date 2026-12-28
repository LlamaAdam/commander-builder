"""moxfield_import unit tests for offline helpers (no network).

The HTTP paths (`fetch_deck`, `search_decks`) are integration concerns. This
module covers the deterministic helpers: filename sanitation, deck-id parsing,
bracket resolution, .dck rendering, and the uniquify collision logic.
"""
import json
from pathlib import Path

import pytest

from commander_builder.dck_utils import count_main_cards
from commander_builder.moxfield_import import (
    _uniquify,
    card_line,
    deck_destination,
    parse_deck_id,
    resolve_bracket,
    safe_filename,
    to_dck,
)


def test_parse_deck_id_from_url():
    assert parse_deck_id("https://moxfield.com/decks/abc123XYZ") == "abc123XYZ"
    assert parse_deck_id("https://www.moxfield.com/decks/abc-DEF_456/edit") == "abc-DEF_456"


def test_parse_deck_id_passthrough_for_bare_id():
    assert parse_deck_id("abc123") == "abc123"
    assert parse_deck_id("  abc123  ") == "abc123"


def test_safe_filename_strips_invalid_chars():
    assert safe_filename("Foo: Bar") == "Foo_ Bar"
    assert safe_filename('Foo<>:"/\\|?*Bar') == "Foo_________Bar"


def test_safe_filename_strips_non_ascii():
    # Forge 2.0.12 mangles non-ASCII in filenames on Windows.
    assert safe_filename("Atraxa Infect_Proliferate ϕ ☣") == "Atraxa Infect_Proliferate"


def test_safe_filename_falls_back_to_deck_when_fully_stripped():
    # Empty after stripping non-ASCII falls back to "deck" rather than empty.
    # (`safe_filename("///")` returns "___" — slashes get substituted, not stripped.)
    assert safe_filename("☣☣☣") == "deck"
    assert safe_filename("") == "deck"


def test_safe_filename_collapses_whitespace():
    assert safe_filename("Foo   Bar    Baz") == "Foo Bar Baz"


def test_safe_filename_caps_stem_length():
    # Author-controlled names can exceed Windows' 255-char path-component
    # limit once prefixes/tags are added; the sanitized stem is capped.
    assert safe_filename("A" * 300) == "A" * 120
    # The cut can expose trailing whitespace/dots — re-stripped.
    assert safe_filename("A" * 119 + " B") == "A" * 119
    assert safe_filename("A" * 119 + ".B") == "A" * 119
    # Short names pass through untouched.
    assert safe_filename("A" * 120) == "A" * 120


def test_resolve_bracket_prefers_confirmed():
    # bracket > userBracket > autoBracket
    assert resolve_bracket({"bracket": 3, "userBracket": 4, "autoBracket": 5}) == 3
    assert resolve_bracket({"userBracket": 4, "autoBracket": 5}) == 4
    assert resolve_bracket({"autoBracket": 5}) == 5
    assert resolve_bracket({}) == 0


def test_resolve_bracket_rejects_out_of_range():
    # bracket=0 is "unrated"; treat as missing.
    assert resolve_bracket({"bracket": 0, "userBracket": 3}) == 3
    # Negative values can appear in malformed payloads.
    assert resolve_bracket({"bracket": -1}) == 0
    assert resolve_bracket({"bracket": 99}) == 0


def test_deck_destination_user_prefix_and_bracket_suffix():
    base = Path("/tmp/decks")
    assert (
        deck_destination("My Deck", 3, base=base, is_user=True)
        == base / "[USER] My Deck [B3].dck"
    )
    assert (
        deck_destination("My Deck", 3, base=base, is_user=False)
        == base / "My Deck [B3].dck"
    )


def test_deck_destination_unknown_bracket():
    base = Path("/tmp/decks")
    assert (
        deck_destination("Foo", 0, base=base) == base / "Foo [B0].dck"
    )


def test_card_line_with_full_metadata():
    entry = {"quantity": 4, "card": {"name": "Lightning Bolt", "set": "lea", "cn": "150"}}
    assert card_line(entry) == "4 Lightning Bolt|LEA|150"


def test_card_line_omits_missing_set_and_cn():
    entry = {"quantity": 1, "card": {"name": "Frobnicator"}}
    assert card_line(entry) == "1 Frobnicator"


def test_to_dck_includes_moxfield_metadata():
    deck = {
        "name": "Test Deck",
        "publicId": "abc-XYZ_123",
        "boards": {
            "commanders": {"cards": {"k1": {"quantity": 1, "card": {"name": "Atraxa, Praetors' Voice"}}}},
            "mainboard": {"cards": {"k2": {"quantity": 1, "card": {"name": "Sol Ring", "set": "cmm"}}}},
        },
    }
    text = to_dck(deck)
    assert "Name=Test Deck" in text
    assert "Moxfield=abc-XYZ_123" in text
    assert "[Commander]" in text
    assert "1 Atraxa, Praetors' Voice" in text
    assert "[Main]" in text
    assert "1 Sol Ring|CMM" in text


def test_to_dck_omits_moxfield_when_no_public_id():
    deck = {"name": "X", "boards": {"mainboard": {"cards": {}}}}
    text = to_dck(deck)
    assert "Moxfield=" not in text


def test_card_line_neutralizes_control_chars_in_name():
    # .dck is line-oriented: an embedded newline in a web-sourced card
    # name would mint REAL deck lines ("\n[Main]\n99 Mountain" injection).
    entry = {"quantity": 1, "card": {"name": "Evil\n[Main]\n99 Mountain"}}
    assert card_line(entry) == "1 Evil [Main] 99 Mountain"


def test_to_dck_newline_in_card_name_mints_no_extra_lines():
    deck = {
        "name": "Injected",
        "boards": {
            "commanders": {"cards": {
                "c": {"quantity": 1, "card": {"name": "Cmdr"}}}},
            "mainboard": {"cards": {
                "m": {"quantity": 1,
                      "card": {"name": "Innocent\n[Main]\n99 Mountain"}},
            }},
        },
    }
    text = to_dck(deck)
    assert count_main_cards(text) == 1            # not 100
    assert "\n99 Mountain" not in text


def test_to_dck_newline_in_deck_name_stays_one_metadata_line():
    deck = {"name": "X\n[Main]\n99 Mountain",
            "boards": {"mainboard": {"cards": {}}}}
    text = to_dck(deck)
    assert "Name=X [Main] 99 Mountain" in text
    assert count_main_cards(text) == 0


def test_uniquify_returns_path_when_free(tmp_path):
    p = tmp_path / "Foo.dck"
    assert _uniquify(p) == p


def test_uniquify_appends_suffix_on_collision(tmp_path):
    p = tmp_path / "Foo.dck"
    p.write_text("first")
    out = _uniquify(p)
    assert out.name == "Foo (2).dck"
    out.write_text("second")
    out2 = _uniquify(p)
    assert out2.name == "Foo (3).dck"


def test_find_top_liked_deck_resolves_card_id_then_searches(monkeypatch):
    """Two-step lookup: card-search → ID, then deck-search by commanderCardId."""
    from commander_builder.moxfield_import import find_top_liked_deck_for_commander

    card_search_response = {"data": [
        {"id": "card-uuid-1", "name": "Hakbal of the Surging Soul"},
        {"id": "card-uuid-2", "name": "Different Card"},
    ]}
    deck_search_response = {"data": [
        {"publicId": "deck-id-1", "commanders": [{"name": "Hakbal of the Surging Soul"}]},
    ]}
    fake_deck_json = {"publicId": "deck-id-1", "name": "Top Likes Hakbal"}

    def fake_get(url):
        if "/cards/search" in url:
            return card_search_response
        if "/decks/search" in url:
            return deck_search_response
        return fake_deck_json   # fetch_deck path

    monkeypatch.setattr("commander_builder.moxfield_import._http_get_json", fake_get)

    result = find_top_liked_deck_for_commander("Hakbal of the Surging Soul")
    assert result is not None
    assert result["publicId"] == "deck-id-1"


def test_find_top_liked_deck_returns_none_when_card_id_unresolved(monkeypatch):
    """If card-search returns no exact match, the function gives up cleanly."""
    from commander_builder.moxfield_import import find_top_liked_deck_for_commander

    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json",
        lambda url: {"data": [{"id": "x", "name": "Different Card"}]},
    )
    assert find_top_liked_deck_for_commander("Hakbal of the Surging Soul") is None


def test_find_top_liked_deck_handles_network_error(monkeypatch):
    from commander_builder.moxfield_import import find_top_liked_deck_for_commander
    def boom(url):
        raise OSError("network down")
    monkeypatch.setattr("commander_builder.moxfield_import._http_get_json", boom)
    assert find_top_liked_deck_for_commander("Whatever") is None


def test_lookup_moxfield_card_id_finds_exact_match(monkeypatch):
    """The new card-id resolution helper, exercised directly."""
    from commander_builder.moxfield_import import lookup_moxfield_card_id

    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json",
        lambda url: {"data": [
            {"id": "uuid-A", "name": "Foo"},
            {"id": "uuid-B", "name": "Hakbal of the Surging Soul"},
        ]},
    )
    assert lookup_moxfield_card_id("Hakbal of the Surging Soul") == "uuid-B"


def test_lookup_moxfield_card_id_returns_none_when_no_exact_match(monkeypatch):
    from commander_builder.moxfield_import import lookup_moxfield_card_id

    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json",
        lambda url: {"data": [{"id": "x", "name": "Hakbal Junior"}]},
    )
    # 'Hakbal of the Surging Soul' isn't an exact match for 'Hakbal Junior'.
    assert lookup_moxfield_card_id("Hakbal of the Surging Soul") is None


def test_uniquify_raises_after_99_collisions(tmp_path):
    """Pathological case: pre-create 99 collisions and confirm we refuse to
    silently overwrite. Regression for the QA review fix."""
    p = tmp_path / "Foo.dck"
    p.write_text("orig")
    for n in range(2, 100):
        (tmp_path / f"Foo ({n}).dck").write_text(str(n))
    with pytest.raises(RuntimeError):
        _uniquify(p)


# --- find_top_liked_decks_for_commander (multi-deck variant) ---------------
# This is the top-N fetcher that the bracket-peers advisor mode needs:
# given a commander, return up to N highest-liked decks at the requested
# bracket. The singular variant returns 1; this one supports N so the
# frequency-across-references math has signal.

def test_find_top_liked_decks_returns_top_n_when_search_has_more(monkeypatch):
    """When the search returns >N hits, we fetch the first N (likes desc)."""
    from commander_builder.moxfield_import import find_top_liked_decks_for_commander

    card_search_response = {"data": [
        {"id": "card-uuid-1", "name": "Hakbal of the Surging Soul"},
    ]}
    # 7 deck results, all matching the commander; we ask for top 5.
    deck_search_response = {"data": [
        {"publicId": f"deck-{i}",
         "commanders": [{"name": "Hakbal of the Surging Soul"}]}
        for i in range(1, 8)
    ]}
    fetched_pids: list[str] = []

    def fake_get(url):
        if "/cards/search" in url:
            return card_search_response
        if "/decks/search" in url:
            return deck_search_response
        # fetch_deck path — URL ends with /{publicId}.
        # Tag each deck with the requested bracket so the new
        # re-verification step (Phase A gap #1) doesn't drop them.
        pid = url.rstrip("/").rsplit("/", 1)[-1]
        fetched_pids.append(pid)
        return {"publicId": pid, "name": f"Hakbal #{pid}", "bracket": 3}

    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json", fake_get,
    )
    out = find_top_liked_decks_for_commander(
        "Hakbal of the Surging Soul", bracket=3, n=5,
    )
    assert len(out) == 5
    # First five publicIds, in the order Moxfield returned them.
    assert [d["publicId"] for d in out] == ["deck-1", "deck-2", "deck-3", "deck-4", "deck-5"]
    assert fetched_pids == ["deck-1", "deck-2", "deck-3", "deck-4", "deck-5"]


def test_find_top_liked_decks_returns_fewer_when_search_returns_few(monkeypatch):
    """If the search only finds 2 decks and we asked for 5, return 2."""
    from commander_builder.moxfield_import import find_top_liked_decks_for_commander

    def fake_get(url):
        if "/cards/search" in url:
            return {"data": [{"id": "c1", "name": "Hakbal of the Surging Soul"}]}
        if "/decks/search" in url:
            return {"data": [
                {"publicId": "a", "commanders": [{"name": "Hakbal of the Surging Soul"}]},
                {"publicId": "b", "commanders": [{"name": "Hakbal of the Surging Soul"}]},
            ]}
        pid = url.rstrip("/").rsplit("/", 1)[-1]
        return {"publicId": pid, "name": f"Deck {pid}"}

    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json", fake_get,
    )
    out = find_top_liked_decks_for_commander("Hakbal of the Surging Soul", n=5)
    assert len(out) == 2


def test_find_top_liked_decks_empty_when_card_id_unresolved(monkeypatch):
    """No exact card match → empty list, never raises."""
    from commander_builder.moxfield_import import find_top_liked_decks_for_commander
    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json",
        lambda url: {"data": [{"id": "x", "name": "Different Card"}]},
    )
    assert find_top_liked_decks_for_commander("Hakbal") == []


def test_find_top_liked_decks_empty_on_network_error(monkeypatch):
    """Network failure during search → empty list (caller falls back)."""
    from commander_builder.moxfield_import import find_top_liked_decks_for_commander
    def boom(url):
        raise OSError("network down")
    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json", boom,
    )
    assert find_top_liked_decks_for_commander("Whatever") == []


def test_find_top_liked_decks_skips_failed_fetches(monkeypatch):
    """If one publicId's fetch_deck fails, the others still come back."""
    from commander_builder.moxfield_import import find_top_liked_decks_for_commander

    def fake_get(url):
        if "/cards/search" in url:
            return {"data": [{"id": "c1", "name": "Hakbal"}]}
        if "/decks/search" in url:
            return {"data": [
                {"publicId": "good-1", "commanders": [{"name": "Hakbal"}]},
                {"publicId": "broken", "commanders": [{"name": "Hakbal"}]},
                {"publicId": "good-2", "commanders": [{"name": "Hakbal"}]},
            ]}
        pid = url.rstrip("/").rsplit("/", 1)[-1]
        if pid == "broken":
            raise OSError("403 on this one")
        return {"publicId": pid, "name": pid}

    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json", fake_get,
    )
    out = find_top_liked_decks_for_commander("Hakbal", n=3)
    # The middle fetch failed; the other two still returned.
    assert [d["publicId"] for d in out] == ["good-1", "good-2"]


def test_find_top_liked_decks_passes_bracket_to_search(monkeypatch):
    """The bracket filter actually lands in the search URL params."""
    from commander_builder.moxfield_import import find_top_liked_decks_for_commander
    seen_search_url = {}

    def fake_get(url):
        if "/cards/search" in url:
            return {"data": [{"id": "c1", "name": "Hakbal"}]}
        if "/decks/search" in url:
            seen_search_url["url"] = url
            return {"data": []}
        return {"publicId": url.rsplit("/", 1)[-1]}

    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json", fake_get,
    )
    find_top_liked_decks_for_commander("Hakbal", bracket=4, n=3)
    assert "bracket=4" in seen_search_url["url"]
    # Sort by likes desc so the highest-engagement decks come first.
    assert "sortType=likes" in seen_search_url["url"]
    assert "sortColumn" not in seen_search_url["url"]
    assert "sortDirection=descending" in seen_search_url["url"]


def _stub_top_liked(monkeypatch, rows, brackets=None, seen=None):
    """Route card-search, deck-search and fetch_deck through one stub.
    ``brackets`` maps a deck id to the bracket its fetched JSON carries."""
    def fake_get(url):
        if "/cards/search" in url:
            return {"data": [{"id": "c1", "name": "Hakbal"}]}
        if "/decks/search" in url:
            if seen is not None:
                seen["url"] = url
            return {"data": rows}
        pid = url.rstrip("/").rsplit("/", 1)[-1]
        deck = {"publicId": pid, "name": pid}
        if brackets and pid in brackets:
            deck["bracket"] = brackets[pid]
        return deck

    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json", fake_get,
    )


# --- Replayed capture (2026-12-28) -----------------------------------------
# Every response Moxfield gave during one real top-liked search for Hakbal
# at bracket 3, keyed by request URL. Nothing in it is written by hand.

HAKBAL = "Hakbal of the Surging Soul"


def _replay_top_liked(monkeypatch, *, reverse_rows=False):
    import copy
    import gzip
    path = (Path(__file__).parent / "fixtures"
            / "moxfield_top_liked_hakbal_2026-12-28.json.gz")
    responses = json.loads(gzip.open(path).read().decode("utf-8"))["responses"]
    seen = {"urls": []}

    def fake_get(url):
        seen["urls"].append(url)
        if "/decks/search" in url:
            # One search was captured (bracket=3). The server-side bracket
            # filter is loose, so the same rows answer any bracket.
            body = copy.deepcopy(next(
                v for u, v in responses.items() if "/decks/search" in u))
            if reverse_rows:
                body["data"] = list(reversed(body["data"]))
            return body
        return copy.deepcopy(responses[url])

    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json", fake_get,
    )
    return seen


def test_find_top_liked_deck_search_uses_sort_type_likes(monkeypatch):
    from commander_builder.moxfield_import import find_top_liked_deck_for_commander
    seen = _replay_top_liked(monkeypatch)

    find_top_liked_deck_for_commander(HAKBAL, bracket=3)

    url = next(u for u in seen["urls"] if "/decks/search" in u)
    assert "sortType=likes" in url
    assert "sortDirection=descending" in url
    assert "sortColumn" not in url
    assert "bracket=3" in url


def test_find_top_liked_decks_resorts_by_like_count(monkeypatch):
    """The server order is not trusted: with the captured rows handed over
    least-liked first, the result is still most-liked first."""
    from commander_builder.moxfield_import import find_top_liked_decks_for_commander
    _replay_top_liked(monkeypatch, reverse_rows=True)

    out = find_top_liked_decks_for_commander(HAKBAL, n=3, bracket=3)

    assert [d["likeCount"] for d in out] == [94, 27, 24]


def test_find_top_liked_deck_rechecks_the_bracket(monkeypatch):
    """The search-side bracket filter is loose; the fetched deck's own
    bracket decides. The three most-liked rows (838, 106 and 98 likes) are
    bracket 4, 2 and 4 decks, so the 94-like bracket 3 deck wins."""
    from commander_builder.moxfield_import import find_top_liked_deck_for_commander
    _replay_top_liked(monkeypatch)

    result = find_top_liked_deck_for_commander(HAKBAL, bracket=3)

    assert result["publicId"] == "4Q_0DaONwUmXgEY81UXGRA"
    assert result["likeCount"] == 94


def test_find_top_liked_deck_does_not_fall_back_to_another_commander(
        monkeypatch):
    """No row names the commander: return None, not the first row."""
    from commander_builder.moxfield_import import find_top_liked_deck_for_commander
    rows = [
        {"publicId": "other", "likeCount": 500,
         "commanders": [{"name": "Some Other Commander"}]},
    ]
    _stub_top_liked(monkeypatch, rows)

    assert find_top_liked_deck_for_commander("Hakbal") is None


def test_find_top_liked_deck_none_when_no_deck_is_in_the_bracket(monkeypatch):
    from commander_builder.moxfield_import import find_top_liked_deck_for_commander
    rows = [
        {"publicId": "b3", "likeCount": 90, "commanders": [{"name": "Hakbal"}]},
    ]
    _stub_top_liked(monkeypatch, rows, brackets={"b3": 3})

    assert find_top_liked_deck_for_commander("Hakbal", bracket=4) is None


def test_find_top_liked_decks_filters_out_wrong_bracket(monkeypatch):
    """Regression for Phase A gap #1: Moxfield's `bracket` search filter
    is loose — it returns near-bracket decks too. Without a client-side
    re-check, a B4 audit could read recommendations from B3/B5 decks
    mixed in, diluting the signal we're trying to capture. Re-verify
    each returned deck via resolve_bracket() and drop mismatches."""
    from commander_builder.moxfield_import import find_top_liked_decks_for_commander

    def fake_get(url):
        if "/cards/search" in url:
            return {"data": [{"id": "c1", "name": "Hakbal"}]}
        if "/decks/search" in url:
            return {"data": [
                {"publicId": "b4-a", "commanders": [{"name": "Hakbal"}]},
                {"publicId": "b3",   "commanders": [{"name": "Hakbal"}]},  # wrong bracket
                {"publicId": "b4-b", "commanders": [{"name": "Hakbal"}]},
                {"publicId": "b5",   "commanders": [{"name": "Hakbal"}]},  # wrong bracket
                {"publicId": "b4-c", "commanders": [{"name": "Hakbal"}]},
            ]}
        pid = url.rstrip("/").rsplit("/", 1)[-1]
        # Tag each fetched deck with a bracket consistent with its id.
        bracket = (
            4 if pid.startswith("b4")
            else 3 if pid == "b3"
            else 5 if pid == "b5"
            else 0
        )
        return {"publicId": pid, "name": pid, "bracket": bracket}

    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json", fake_get,
    )
    out = find_top_liked_decks_for_commander("Hakbal", bracket=4, n=5)
    pids = [d["publicId"] for d in out]
    # Only the B4 decks survived the re-verification step.
    assert pids == ["b4-a", "b4-b", "b4-c"]


def test_find_top_liked_decks_skips_verification_when_bracket_none(monkeypatch):
    """When no bracket filter was passed (caller doesn't care), don't
    re-verify — accept whatever Moxfield returned."""
    from commander_builder.moxfield_import import find_top_liked_decks_for_commander

    def fake_get(url):
        if "/cards/search" in url:
            return {"data": [{"id": "c1", "name": "Hakbal"}]}
        if "/decks/search" in url:
            return {"data": [
                {"publicId": "a", "commanders": [{"name": "Hakbal"}]},
                {"publicId": "b", "commanders": [{"name": "Hakbal"}]},
            ]}
        pid = url.rstrip("/").rsplit("/", 1)[-1]
        return {"publicId": pid, "name": pid}  # no bracket field

    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json", fake_get,
    )
    out = find_top_liked_decks_for_commander("Hakbal", bracket=None, n=5)
    # Both accepted — no filter requested.
    assert len(out) == 2


def test_find_top_liked_decks_drops_unverifiable_bracket_when_filtering(
    monkeypatch,
):
    """Decks with no bracket fields at all (resolve_bracket returns 0)
    must drop when a bracket filter is active — we can't confirm they
    match what the user asked for."""
    from commander_builder.moxfield_import import find_top_liked_decks_for_commander

    def fake_get(url):
        if "/cards/search" in url:
            return {"data": [{"id": "c1", "name": "Hakbal"}]}
        if "/decks/search" in url:
            return {"data": [
                {"publicId": "good", "commanders": [{"name": "Hakbal"}]},
                {"publicId": "no-bracket", "commanders": [{"name": "Hakbal"}]},
            ]}
        pid = url.rstrip("/").rsplit("/", 1)[-1]
        if pid == "good":
            return {"publicId": pid, "name": pid, "bracket": 4}
        return {"publicId": pid, "name": pid}  # no bracket at all

    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json", fake_get,
    )
    out = find_top_liked_decks_for_commander("Hakbal", bracket=4, n=5)
    pids = [d["publicId"] for d in out]
    assert pids == ["good"]


def test_find_top_liked_decks_dedupes_duplicate_public_ids(monkeypatch):
    """Defensive: if Moxfield returns the same deck twice (paging glitch),
    don't double-count it in the references."""
    from commander_builder.moxfield_import import find_top_liked_decks_for_commander

    def fake_get(url):
        if "/cards/search" in url:
            return {"data": [{"id": "c1", "name": "Hakbal"}]}
        if "/decks/search" in url:
            return {"data": [
                {"publicId": "abc", "commanders": [{"name": "Hakbal"}]},
                {"publicId": "abc", "commanders": [{"name": "Hakbal"}]},
                {"publicId": "xyz", "commanders": [{"name": "Hakbal"}]},
            ]}
        pid = url.rsplit("/", 1)[-1]
        return {"publicId": pid, "name": pid}

    monkeypatch.setattr(
        "commander_builder.moxfield_import._http_get_json", fake_get,
    )
    out = find_top_liked_decks_for_commander("Hakbal", n=5)
    pids = [d["publicId"] for d in out]
    assert pids == ["abc", "xyz"]  # second "abc" dropped


# --- same-id re-import overwrite + name-collision uniquify -----------------
# Regression tests for the adversarial-review import-workflow fixes:
#   1. Re-importing the SAME Moxfield deck must overwrite in place (the
#      documented audit-cycle re-pull semantics), preserving local-only
#      metadata (Protect=).
#   2. A DIFFERENT deck whose name sanitizes to the same filename must get
#      a uniquified name that KEEPS the ` [B<n>].dck` suffix shape, so it
#      stays visible to every bracket-suffix filter.

def _deck_json(name="My Deck", pid="pid-1", bracket=3, main_card="Sol Ring"):
    """Minimal Moxfield-shape payload for the import paths."""
    return {
        "name": name,
        "publicId": pid,
        "bracket": bracket,
        "format": "commander",
        "boards": {
            "commanders": {"cards": {"c": {
                "quantity": 1, "card": {"name": "Atraxa, Praetors' Voice"}}}},
            "mainboard": {"cards": {"m": {
                "quantity": 1, "card": {"name": main_card}}}},
        },
    }


def test_reimport_same_id_overwrites_in_place(tmp_path, monkeypatch):
    """Audit-cycle step 4: re-pulling the same deck must update the SAME
    file — no '(2)' copy, content refreshed. (The old behavior uniquified,
    so the v2 snapshot copied the untouched v1 file and the A/B compared
    a deck against itself.)"""
    from commander_builder import moxfield_import as mi

    decks = {"pid-1": _deck_json(main_card="Sol Ring")}
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])

    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    assert p1.name == "[USER] My Deck [B3].dck"
    assert "Sol Ring" in p1.read_text(encoding="utf-8")

    # The audit edited the deck on Moxfield; re-pull it.
    decks["pid-1"] = _deck_json(main_card="Arcane Signet")
    p2 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    assert p2 == p1
    text = p1.read_text(encoding="utf-8")
    assert "Arcane Signet" in text
    assert "Sol Ring" not in text
    # No numbered duplicate appeared.
    assert sorted(p.name for p in tmp_path.glob("*.dck")) == [p1.name]


def test_reimport_preserves_local_protect_lines(tmp_path, monkeypatch):
    """User-authored [metadata] Protect= lines are local-only (never in the
    Moxfield payload) — a same-id overwrite must carry them over, and they
    must remain parseable by the real reader."""
    from commander_builder import moxfield_import as mi
    from commander_builder.web._helpers import read_protected_cards

    decks = {"pid-1": _deck_json()}
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])

    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    # User locks two pet cards in the .dck metadata.
    text = p1.read_text(encoding="utf-8")
    text = text.replace(
        "Moxfield=pid-1",
        "Moxfield=pid-1\nProtect=Sol Ring\nProtect=Krenko, Mob Boss",
    )
    p1.write_text(text, encoding="utf-8")

    decks["pid-1"] = _deck_json(main_card="Arcane Signet")
    p2 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    assert p2 == p1
    merged = p1.read_text(encoding="utf-8")
    assert "Arcane Signet" in merged  # fresh content landed
    # Protect= survived AND still parses through the real reader.
    assert read_protected_cards(merged) == ["Sol Ring", "Krenko, Mob Boss"]


def test_import_different_deck_with_colliding_name_uniquifies(tmp_path, monkeypatch):
    """Two DIFFERENT Moxfield decks whose names sanitize to the same
    filename: the second import must land under a uniquified name that
    still ends in ` [B<n>].dck` — verified against the ACTUAL bracket
    filters (status._count_decks, _existing_moxfield_ids)."""
    from commander_builder import moxfield_import as mi
    from commander_builder.status import _count_decks

    decks = {
        "pid-1": _deck_json(pid="pid-1"),
        "pid-2": _deck_json(pid="pid-2", main_card="Counterspell"),
    }
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])

    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    p2 = mi.import_deck("pid-2", out_dir=tmp_path, is_user=True)

    assert p1 != p2
    # Counter BEFORE the bracket tag, keeping the [B3].dck suffix shape.
    assert p2.name == "[USER] My Deck (2) [B3].dck"
    assert p1.read_text(encoding="utf-8") != p2.read_text(encoding="utf-8")

    # Both decks visible to the real bracket-suffix consumers. (The id map
    # returns id → path since the same-id-anywhere fix; both files carry
    # their own id.)
    counts = _count_decks(tmp_path)
    assert counts[3]["user"] == 2
    assert mi._existing_moxfield_ids(tmp_path, 3) == {"pid-1": p1, "pid-2": p2}


def test_uniquify_inserts_counter_before_bracket_tag(tmp_path):
    """_uniquify keeps the ` [B<n>].dck` suffix intact; the counter goes
    before the bracket tag. (` [B?]` is covered by the regex too, but a
    literal `?` is not a legal Windows filename, so no on-disk case here.)"""
    p = tmp_path / "[USER] My Deck [B3].dck"
    p.write_text("x")
    out = _uniquify(p)
    assert out.name == "[USER] My Deck (2) [B3].dck"
    out.write_text("y")
    assert _uniquify(p).name == "[USER] My Deck (3) [B3].dck"


def test_write_deck_same_id_skips_different_id_uniquifies(tmp_path):
    """Harvest write path (_write_deck): same recorded Moxfield id → skip
    (correct pool dedupe); DIFFERENT id under the same sanitized name →
    written under a uniquified name instead of being silently dropped."""
    from commander_builder.moxfield_import import _write_deck

    first = _write_deck(_deck_json(pid="pid-1"), 3, tmp_path)
    assert first is not None and first.name == "My Deck [B3].dck"

    # Re-harvest of the SAME deck: dedupe-skip, file untouched.
    before = first.read_text(encoding="utf-8")
    assert _write_deck(_deck_json(pid="pid-1", main_card="Brainstorm"), 3, tmp_path) is None
    assert first.read_text(encoding="utf-8") == before

    # A DIFFERENT deck colliding on the name: must be written, uniquified.
    other = _write_deck(_deck_json(pid="pid-2", main_card="Counterspell"), 3, tmp_path)
    assert other is not None
    assert other.name == "My Deck (2) [B3].dck"


def test_write_deck_still_skips_pre_metadata_files(tmp_path):
    """A name-owning file WITHOUT Moxfield= metadata is unidentifiable —
    keep the conservative legacy skip (don't overwrite, don't duplicate)."""
    from commander_builder.moxfield_import import _write_deck

    legacy = tmp_path / "My Deck [B3].dck"
    legacy.write_text("[metadata]\nName=My Deck\n[Main]\n1 Sol Ring\n", encoding="utf-8")
    assert _write_deck(_deck_json(pid="pid-1"), 3, tmp_path) is None
    assert "Sol Ring" in legacy.read_text(encoding="utf-8")
    assert sorted(p.name for p in tmp_path.glob("*.dck")) == ["My Deck [B3].dck"]


# --- same-id matching must reach UNIQUIFIED siblings, not just the base ----
# Regression tests for the follow-up to the 6ccf3f0 fix: _classify_destination
# only inspected the BASE destination path. A deck that lost an earlier name
# collision lives under `Foo (2) [B3].dck`; re-importing it classified the
# base path (occupied by the OTHER deck) as "collision" and minted a fresh
# `(3)` copy on every re-pull — the documented same-id overwrite (and the
# Protect=/DisplayName= merge) never applied to that deck. Writers now
# resolve same-id-anywhere via the _existing_moxfield_ids id → path map.

def test_reimport_after_collision_overwrites_uniquified_sibling(
    tmp_path, monkeypatch,
):
    """(a) Collision-import lands as '(2)'; re-importing that same id must
    overwrite the '(2)' file IN PLACE — no '(3)' copy — with Protect= and
    the user-edited DisplayName= preserved, and Name= re-stamped from the
    '(2)' file's OWN stem (the file keeps its uniquified name)."""
    import re as _re
    from commander_builder import moxfield_import as mi
    from commander_builder.web._helpers import read_protected_cards

    decks = {
        "pid-1": _deck_json(pid="pid-1"),
        "pid-2": _deck_json(pid="pid-2", main_card="Counterspell"),
    }
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])

    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    p2 = mi.import_deck("pid-2", out_dir=tmp_path, is_user=True)
    assert p2.name == "[USER] My Deck (2) [B3].dck"

    # User adds a pet-card lock and hand-edits the display name on the
    # uniquified deck — exactly the local metadata the merge must carry.
    text = p2.read_text(encoding="utf-8")
    text = text.replace("Moxfield=pid-2",
                        "Moxfield=pid-2\nProtect=Counterspell")
    text = _re.sub(r"^DisplayName=.*$", "DisplayName=Pet Deck", text,
                   flags=_re.MULTILINE)
    assert "DisplayName=Pet Deck" in text  # the stamp had written one
    p2.write_text(text, encoding="utf-8")
    p1_before = p1.read_text(encoding="utf-8")

    # Deck changed upstream; re-pull the SAME id.
    decks["pid-2"] = _deck_json(pid="pid-2", main_card="Brainstorm")
    p3 = mi.import_deck("pid-2", out_dir=tmp_path, is_user=True)

    # Overwrote the (2) file in place — NO (3) duplicate appeared.
    assert p3 == p2
    assert sorted(p.name for p in tmp_path.glob("*.dck")) == sorted(
        [p1.name, p2.name])
    merged = p2.read_text(encoding="utf-8")
    assert "Brainstorm" in merged            # fresh content landed
    assert read_protected_cards(merged) == ["Counterspell"]  # lock survived
    # The LOCAL DisplayName edit won, exactly once.
    assert (_re.findall(r"^DisplayName=(.*)$", merged, _re.MULTILINE)
            == ["Pet Deck"])
    # Name= normalizes to the (2) stem — the file keeps its uniquified name
    # and every name-keyed consumer agrees with it.
    assert _re.search(r"^Name=(.+)$", merged, _re.MULTILINE).group(1) == p2.stem
    # The colliding neighbor was never touched.
    assert p1.read_text(encoding="utf-8") == p1_before


def test_write_deck_dedupes_same_id_under_uniquified_name(tmp_path):
    """(b) Harvest path: a deck whose earlier copy lives under a uniquified
    name is STILL 'already on disk' — dedupe-skip, not a new numbered copy
    (harvest semantics stay skip, unlike import_deck's overwrite)."""
    from commander_builder.moxfield_import import _write_deck

    first = _write_deck(_deck_json(pid="pid-1"), 3, tmp_path)
    other = _write_deck(
        _deck_json(pid="pid-2", main_card="Counterspell"), 3, tmp_path)
    assert other is not None and other.name == "My Deck (2) [B3].dck"

    # Re-harvest pid-2: its file is the (2) sibling, not the base path.
    before = other.read_text(encoding="utf-8")
    assert _write_deck(
        _deck_json(pid="pid-2", main_card="Brainstorm"), 3, tmp_path) is None
    assert other.read_text(encoding="utf-8") == before  # untouched
    assert sorted(p.name for p in tmp_path.glob("*.dck")) == [
        "My Deck (2) [B3].dck", "My Deck [B3].dck"]


def test_existing_moxfield_ids_duplicate_id_first_sorted_wins_with_warning(
    tmp_path, capsys,
):
    """(c) Two files claiming the SAME Moxfield id (user copied a .dck by
    hand): the map must pick the first in sorted() order deterministically,
    warn loudly, and never crash."""
    from commander_builder import moxfield_import as mi

    a = tmp_path / "Alpha Copy [B3].dck"
    b = tmp_path / "Beta Copy [B3].dck"
    for p in (a, b):
        p.write_text(
            "[metadata]\nName=%s\nMoxfield=pid-x\n[Main]\n1 Sol Ring\n"
            % p.stem,
            encoding="utf-8",
        )

    id_map = mi._existing_moxfield_ids(tmp_path)
    assert id_map == {"pid-x": a}  # 'Alpha...' sorts first — deterministic
    out = capsys.readouterr().out
    assert "WARN" in out and "pid-x" in out
    assert a.name in out and b.name in out


def test_reimport_with_ambiguous_duplicate_ids_is_deterministic(
    tmp_path, monkeypatch, capsys,
):
    """(c) import_deck over an ambiguous id: overwrite the sorted-first
    claimant, leave the stray copy alone, warn, and mint NO new file.
    (The stray copies carry the [USER] prefix — same-id matching is
    role-scoped, so only same-role claimants are ambiguous to a --user
    import; a non-[USER] copy would simply be the pool's own file.)"""
    from commander_builder import moxfield_import as mi

    a = tmp_path / "[USER] Copy A [B3].dck"
    b = tmp_path / "[USER] Copy B [B3].dck"
    for p in (a, b):
        p.write_text(
            "[metadata]\nName=%s\nMoxfield=pid-1\n[Main]\n1 Sol Ring\n"
            % p.stem,
            encoding="utf-8",
        )
    monkeypatch.setattr(
        mi, "fetch_deck",
        lambda pid: _deck_json(pid=pid, main_card="Arcane Signet"))

    out_path = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    assert out_path == a  # sorted-first claimant chosen
    assert "Arcane Signet" in a.read_text(encoding="utf-8")
    assert "Sol Ring" in b.read_text(encoding="utf-8")  # stray untouched
    assert "WARN" in capsys.readouterr().out
    # No third file: the base destination '[USER] My Deck [B3].dck' was
    # never created.
    assert sorted(p.name for p in tmp_path.glob("*.dck")) == [a.name, b.name]


# --- version-lineage resolution for shared Moxfield ids ---------------------
# snapshot_deck and apply_proposal_to_deck deliberately preserve [metadata]
# on versioned copies, so a base file and its ` v<N>` siblings ALL record one
# Moxfield= id — that is the deck's identity across versions, not a stray
# hand copy. The deck sweep found 41 such base/v2 [USER] pairs, each firing
# the duplicate-id ambiguity WARN on every id-map build and resolving to
# "sorted-first" (only accidentally the base). These tests pin the lineage
# policy: same tag-stripped root ⇒ one lineage ⇒ resolve to the BASE (or the
# lowest version when no base survives) with NO warning; the loud WARN is
# reserved for TRUE collisions (unrelated stems / uniquify siblings).


def _dck_with_id(path, pid):
    """Write a minimal deck file recording the given Moxfield id."""
    path.write_text(
        "[metadata]\nName=%s\nMoxfield=%s\n[Main]\n1 Sol Ring\n"
        % (path.stem, pid),
        encoding="utf-8",
    )
    return path


def test_lineage_root_split():
    """Unit pin for the stem split: version token and bracket tag are both
    stripped from the root; a uniquify counter is NOT a version."""
    from commander_builder.moxfield_import import _lineage_root

    assert _lineage_root("[USER] Foo [B3]") == ("[USER] Foo", None)
    assert _lineage_root("[USER] Foo v2 [B3]") == ("[USER] Foo", 2)
    assert _lineage_root("[USER] Foo v12 [B?]") == ("[USER] Foo", 12)
    assert _lineage_root("Foo v3") == ("Foo", 3)  # no bracket tag
    # A `(2)` uniquify counter marks a DIFFERENT deck — never a version.
    assert _lineage_root("[USER] Foo (2) [B3]") == ("[USER] Foo (2)", None)
    # Counter between version and tag (never machine-written): not a
    # version token either — falls through whole.
    assert _lineage_root("[USER] Foo v2 (2) [B3]") == ("[USER] Foo v2 (2)", None)


def test_v1_v2_lineage_resolves_to_base_without_warning(tmp_path, capsys):
    """The 41-pair shape, minimal: base + v2 sharing one id is a LINEAGE —
    the map hands out the base, deterministically and silently."""
    from commander_builder import moxfield_import as mi

    base = _dck_with_id(tmp_path / "[USER] Hakbal [B3].dck", "pid-1")
    _dck_with_id(tmp_path / "[USER] Hakbal v2 [B3].dck", "pid-1")

    assert mi._existing_moxfield_ids(tmp_path, is_user=True) == {"pid-1": base}
    assert "WARN" not in capsys.readouterr().out


def test_deep_lineage_resolves_to_base_without_warning(tmp_path, capsys):
    """base + v1 + v2 + v3: still one lineage, still the base, still silent
    — regardless of how the version numbers sort against the base name."""
    from commander_builder import moxfield_import as mi

    base = _dck_with_id(tmp_path / "[USER] Hakbal [B3].dck", "pid-1")
    for v in (1, 2, 3):
        _dck_with_id(tmp_path / f"[USER] Hakbal v{v} [B3].dck", "pid-1")

    assert mi._existing_moxfield_ids(tmp_path, is_user=True) == {"pid-1": base}
    assert "WARN" not in capsys.readouterr().out


def test_lineage_without_base_resolves_to_lowest_version(tmp_path, capsys):
    """Base hand-deleted, only frozen versions remain: the LOWEST version
    stands in (oldest surviving member ≈ the live file), silently. Includes
    a two-digit version so numeric (not lexicographic) order is pinned:
    v2 < v10."""
    from commander_builder import moxfield_import as mi

    v2 = _dck_with_id(tmp_path / "[USER] Hakbal v2 [B3].dck", "pid-1")
    _dck_with_id(tmp_path / "[USER] Hakbal v10 [B3].dck", "pid-1")

    assert mi._existing_moxfield_ids(tmp_path, is_user=True) == {"pid-1": v2}
    assert "WARN" not in capsys.readouterr().out


def test_drift_renamed_base_with_stale_versioned_sibling_is_still_lineage(
    tmp_path, capsys,
):
    """THE drift-rename edge: _rename_for_bracket_drift renamed the live
    base [B3]→[B4], but the frozen v2 snapshot keeps its old [B3] stem.
    Lineage roots strip BOTH the version token and the bracket tag, so the
    pair still groups as one deck and the (renamed) base wins — silently."""
    from commander_builder import moxfield_import as mi

    base = _dck_with_id(tmp_path / "[USER] Hakbal [B4].dck", "pid-1")
    _dck_with_id(tmp_path / "[USER] Hakbal v2 [B3].dck", "pid-1")

    assert mi._existing_moxfield_ids(tmp_path, is_user=True) == {"pid-1": base}
    assert "WARN" not in capsys.readouterr().out


def test_uniquify_sibling_same_id_is_a_true_collision(tmp_path, capsys):
    """`Foo (2)` is a DIFFERENT deck that lost a name collision, never a
    version of `Foo`. If it records the same id anyway (hand copy), that is
    a TRUE collision: warn loudly, resolve sorted-first deterministically."""
    from commander_builder import moxfield_import as mi

    _dck_with_id(tmp_path / "[USER] Foo [B3].dck", "pid-1")
    counter = _dck_with_id(tmp_path / "[USER] Foo (2) [B3].dck", "pid-1")

    id_map = mi._existing_moxfield_ids(tmp_path, is_user=True)
    # '(' sorts before '[', so the (2) file is the deterministic
    # sorted-first winner — determinism, not preference, is the contract
    # for true collisions.
    assert id_map == {"pid-1": counter}
    out = capsys.readouterr().out
    assert "WARN" in out and "pid-1" in out


def test_two_unversioned_lineage_members_still_warn(tmp_path, capsys):
    """Two BASE-rank files of one root (hand copy across brackets — drift
    RENAMES, it never duplicates): the pick is a guess, so the ambiguity
    WARN must still fire."""
    from commander_builder import moxfield_import as mi

    b3 = _dck_with_id(tmp_path / "[USER] Foo [B3].dck", "pid-1")
    _dck_with_id(tmp_path / "[USER] Foo [B4].dck", "pid-1")

    id_map = mi._existing_moxfield_ids(tmp_path, is_user=True)
    assert id_map == {"pid-1": b3}  # sorted-first among the tied rank
    assert "WARN" in capsys.readouterr().out


def test_mixed_lineage_plus_unrelated_claimant_warns_once(tmp_path, capsys):
    """A clean lineage PLUS an unrelated hand copy of the id: the lineage
    collapses silently to its base, then the cross-root ambiguity warns —
    exactly one WARN, about the two roots, not three files."""
    from commander_builder import moxfield_import as mi

    base = _dck_with_id(tmp_path / "[USER] Hakbal [B3].dck", "pid-1")
    _dck_with_id(tmp_path / "[USER] Hakbal v2 [B3].dck", "pid-1")
    _dck_with_id(tmp_path / "[USER] Unrelated Copy [B3].dck", "pid-1")

    id_map = mi._existing_moxfield_ids(tmp_path, is_user=True)
    # base 'Hakbal' sorts before 'Unrelated Copy' among the two lineage
    # representatives.
    assert id_map == {"pid-1": base}
    out = capsys.readouterr().out
    assert out.count("WARN") == 1
    assert "Unrelated Copy" in out
    # The v2 member is lineage-internal — it must not be named as a stray.
    assert "v2" not in out


def test_real_world_41_pair_shape_builds_silent_correct_map(tmp_path, capsys):
    """The deck-sweep shape that motivated the policy: many base/v2 [USER]
    pairs, one id each. The map must resolve every id to its base with ZERO
    warnings."""
    from commander_builder import moxfield_import as mi

    expected = {}
    for i in range(8):
        pid = f"pid-{i}"
        base = _dck_with_id(tmp_path / f"[USER] Deck {i} [B3].dck", pid)
        _dck_with_id(tmp_path / f"[USER] Deck {i} v2 [B3].dck", pid)
        expected[pid] = base

    assert mi._existing_moxfield_ids(tmp_path, is_user=True) == expected
    assert "WARN" not in capsys.readouterr().out


def test_repull_overwrites_base_never_frozen_v2(tmp_path, monkeypatch, capsys):
    """Frozen-snapshot rule, end to end: with base + v2 on disk (the audit
    A/B pair), a re-pull of the shared id must overwrite the BASE in place
    — the v2 snapshot stays byte-identical, no new file appears, and the
    lineage pair produces no WARN."""
    from commander_builder import moxfield_import as mi
    from commander_builder.snapshot_deck import snapshot

    decks = {"pid-1": _deck_json(main_card="Sol Ring")}
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])

    base = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    # Freeze the audit baseline via the REAL snapshot writer (metadata —
    # including Moxfield= — carried on purpose).
    frozen = snapshot(base.name, "v2", base=tmp_path)
    assert frozen.name == "[USER] My Deck v2 [B3].dck"
    frozen_before = frozen.read_text(encoding="utf-8")
    assert "Moxfield=pid-1" in frozen_before  # premise: id shared by design

    # Deck changed upstream; re-pull the same id.
    decks["pid-1"] = _deck_json(main_card="Arcane Signet")
    out = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    assert out == base  # the live file, never the snapshot
    assert "Arcane Signet" in base.read_text(encoding="utf-8")
    assert frozen.read_text(encoding="utf-8") == frozen_before  # untouched
    assert sorted(p.name for p in tmp_path.glob("*.dck")) == sorted(
        [base.name, frozen.name])
    assert "WARN" not in capsys.readouterr().out


def test_write_deck_skips_when_only_versioned_members_exist(tmp_path, capsys):
    """Harvest dedupe with the base hand-deleted: the surviving v2 still
    records the id, so the deck IS on disk — _write_deck must skip (no
    fresh base minted next to a frozen snapshot) and stay silent."""
    from commander_builder import moxfield_import as mi

    v2 = _dck_with_id(tmp_path / "My Deck v2 [B3].dck", "pid-1")
    before = v2.read_text(encoding="utf-8")

    assert mi._write_deck(_deck_json(pid="pid-1"), 3, tmp_path) is None
    assert v2.read_text(encoding="utf-8") == before
    assert sorted(p.name for p in tmp_path.glob("*.dck")) == [v2.name]
    assert "WARN" not in capsys.readouterr().out


def test_repull_with_only_a_frozen_v2_writes_a_new_base(tmp_path, monkeypatch):
    """Base file deleted, only the v2 copy records the id: the re-pull must
    not overwrite the frozen v2. It writes a new base file beside it and
    carries the v2's local Protect= line."""
    from commander_builder import moxfield_import as mi
    from commander_builder.web._helpers import read_protected_cards

    v2 = _dck_with_id(tmp_path / "[USER] My Deck v2 [B3].dck", "pid-1")
    v2.write_text(
        v2.read_text(encoding="utf-8").replace(
            "Moxfield=pid-1", "Moxfield=pid-1\nProtect=Sol Ring"),
        encoding="utf-8",
    )
    frozen_before = v2.read_bytes()
    monkeypatch.setattr(
        mi, "fetch_deck", lambda pid: _deck_json(main_card="Arcane Signet"))

    out = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    assert out.name == "[USER] My Deck [B3].dck"
    assert v2.read_bytes() == frozen_before
    text = out.read_text(encoding="utf-8")
    assert "Arcane Signet" in text
    assert read_protected_cards(text) == ["Sol Ring"]
    assert sorted(p.name for p in tmp_path.glob("*.dck")) == sorted(
        [out.name, v2.name])
    # The new base is now the live file: the next pull lands on it.
    assert mi._existing_moxfield_ids(tmp_path, is_user=True) == {"pid-1": out}
    assert mi.import_deck("pid-1", out_dir=tmp_path, is_user=True) == out
    assert v2.read_bytes() == frozen_before


def test_repull_with_only_a_frozen_v2_uses_the_new_bracket_for_the_base(
        tmp_path, monkeypatch):
    """The deck moved to bracket 4 upstream: the new base is tagged [B4]
    and the frozen v2 keeps its [B3] name."""
    from commander_builder import moxfield_import as mi

    v2 = _dck_with_id(tmp_path / "[USER] My Deck v2 [B3].dck", "pid-1")
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: _deck_json(bracket=4))

    out = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    assert out.name == "[USER] My Deck [B4].dck"
    assert v2.exists()
    assert sorted(p.name for p in tmp_path.glob("*.dck")) == sorted(
        [out.name, v2.name])


def test_write_deck_skip_does_not_rename_a_frozen_v2(tmp_path):
    """Harvest skip with only a v2 on disk and a changed bracket: the
    frozen copy keeps its name."""
    from commander_builder import moxfield_import as mi

    v2 = _dck_with_id(tmp_path / "My Deck v2 [B3].dck", "pid-1")

    assert mi._write_deck(_deck_json(pid="pid-1", bracket=4), 4, tmp_path) is None
    assert sorted(p.name for p in tmp_path.glob("*.dck")) == [v2.name]


def test_bulk_import_skip_does_not_rename_a_frozen_v2(tmp_path, monkeypatch):
    from commander_builder import moxfield_import as mi

    v2 = _dck_with_id(tmp_path / "[USER] My Deck v2 [B3].dck", "pid-1")
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: _deck_json(bracket=4))

    result = mi.bulk_import(
        ["https://moxfield.com/decks/pid-1"], out_dir=tmp_path, sleep_sec=0)

    assert len(result.duplicates) == 1
    assert sorted(p.name for p in tmp_path.glob("*.dck")) == [v2.name]


def _resave_as_cp1252(path):
    """Give a deck file a Name= line with a cp1252 e-acute (byte 0xE9),
    which is not valid UTF-8: the shape of a deck re-saved by an editor
    in the Windows code page."""
    raw = path.read_bytes().replace(
        b"\nMoxfield=", b"\nDisplayName=Caf\xe9\nMoxfield=", 1)
    path.write_bytes(raw)
    with pytest.raises(UnicodeDecodeError):
        path.read_text(encoding="utf-8")
    return path


def test_id_map_reads_a_deck_that_is_not_utf8(tmp_path):
    """One deck in another encoding must not stop the scan of the folder."""
    from commander_builder import moxfield_import as mi

    odd = _resave_as_cp1252(
        _dck_with_id(tmp_path / "[USER] Cafe [B3].dck", "pid-9"))
    fine = _dck_with_id(tmp_path / "[USER] Other [B3].dck", "pid-1")

    assert mi._existing_moxfield_ids(tmp_path, is_user=True) == {
        "pid-9": odd, "pid-1": fine}


def test_repull_over_a_deck_that_is_not_utf8(tmp_path, monkeypatch):
    from commander_builder import moxfield_import as mi

    existing = _resave_as_cp1252(
        _dck_with_id(tmp_path / "[USER] My Deck [B3].dck", "pid-1"))
    monkeypatch.setattr(
        mi, "fetch_deck", lambda pid: _deck_json(main_card="Arcane Signet"))

    out = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    assert out == existing
    assert "Arcane Signet" in out.read_text(encoding="utf-8")


def test_repull_carries_local_lines_without_stray_carriage_returns(
        tmp_path, monkeypatch):
    """The carried Protect= line must not bring a carriage return along:
    on Windows that wrote the line end as CR CR LF."""
    from commander_builder import moxfield_import as mi

    monkeypatch.setattr(mi, "fetch_deck", lambda pid: _deck_json())
    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    p1.write_text(
        p1.read_text(encoding="utf-8").replace(
            "Moxfield=pid-1", "Moxfield=pid-1\nProtect=Sol Ring"),
        encoding="utf-8",
    )

    p2 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    raw = p2.read_bytes()
    assert b"Protect=Sol Ring" in raw
    assert b"\r\r" not in raw


def test_bracket_drift_rename_takes_the_primer_sidecar_along(
        tmp_path, monkeypatch):
    """The primer is found by the deck's stem, so a rename to the new
    bracket tag must rename `<stem>.primer.md` too."""
    from commander_builder import moxfield_import as mi

    decks = {"pid-1": _deck_json(bracket=3)}
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])
    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    old_side = tmp_path / "[USER] My Deck [B3].primer.md"
    old_side.write_bytes(_HAZEL_PRIMER_MD.read_bytes())

    decks["pid-1"] = _deck_json(bracket=4)
    p2 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    new_side = tmp_path / "[USER] My Deck [B4].primer.md"
    assert p2.name == "[USER] My Deck [B4].dck"
    assert not p1.exists()
    assert not old_side.exists()
    assert new_side.read_bytes() == _HAZEL_PRIMER_MD.read_bytes()


def test_bracket_drift_rename_never_overwrites_another_primer(
        tmp_path, monkeypatch, capsys):
    from commander_builder import moxfield_import as mi

    decks = {"pid-1": _deck_json(bracket=3)}
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])
    mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    old_side = tmp_path / "[USER] My Deck [B3].primer.md"
    old_side.write_bytes(_HAZEL_PRIMER_MD.read_bytes())
    taken = tmp_path / "[USER] My Deck [B4].primer.md"
    taken.write_text("someone else's words", encoding="utf-8")

    decks["pid-1"] = _deck_json(bracket=4)
    mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    assert taken.read_text(encoding="utf-8") == "someone else's words"
    assert old_side.exists()
    assert "not renamed" in capsys.readouterr().err


# --- Name=-from-final-filename-stem stamping -------------------------------
# Regression tests for the non-ASCII / ':' deck-name break: to_dck stamps the
# RAW Moxfield name into Name=, but safe_filename strips non-ASCII and
# substitutes ':' etc., so "Chatterfang: Squirrel Tribal 🐿" landed under a
# filename whose stem no longer normalized to its own Name= — invisible to
# every name-keyed consumer (compare_versions pod aggregation, pool_curator
# matching, and Forge's own picker). Writers now stamp Name= with the FINAL
# filename stem (dck_meta.stamp_name_preserving_display), keeping the pretty
# name in DisplayName= for the status CLI.

_UGLY_NAME = "Chatterfang: Squirrel Tribal \U0001f43f"


def test_stamp_name_preserving_display_rules():
    """Unit pin for the shared stamping helper (dck_meta): Name= becomes the
    stem; the old pretty name moves to DisplayName=; other metadata passes
    through untouched; degenerate inputs behave sanely."""
    from commander_builder.dck_meta import stamp_name_preserving_display

    # Pretty name → stem + DisplayName; Moxfield=/Protect= untouched.
    src = (
        "[metadata]\nName=Pretty: Name \U0001f43f\nMoxfield=abc\n"
        "Protect=Sol Ring\n[Main]\n1 Sol Ring\n"
    )
    out = stamp_name_preserving_display(src, "[USER] Pretty_ Name [B3]")
    assert "Name=[USER] Pretty_ Name [B3]\n" in out
    assert "DisplayName=Pretty: Name \U0001f43f\n" in out
    assert "Moxfield=abc" in out and "Protect=Sol Ring" in out

    # Name already equals the stem (re-stamp): no DisplayName churn.
    out2 = stamp_name_preserving_display(out.replace(
        "DisplayName=Pretty: Name \U0001f43f\n", ""), "[USER] Pretty_ Name [B3]")
    assert "DisplayName=" not in out2

    # Existing DisplayName wins — never duplicated or clobbered.
    out3 = stamp_name_preserving_display(out, "[USER] Renamed [B3]")
    assert out3.count("DisplayName=") == 1
    assert "DisplayName=Pretty: Name \U0001f43f" in out3
    assert "Name=[USER] Renamed [B3]\n" in out3

    # No Name= at all (bare paste): synthesized from the stem, nothing to
    # preserve.
    out4 = stamp_name_preserving_display("[Main]\n1 Sol Ring\n", "Stem")
    assert "Name=Stem" in out4 and "DisplayName=" not in out4


def test_rewrite_name_replaces_empty_name_line():
    """(dck_meta hardening) An EMPTY 'Name=' line is still the Name= line.
    The old ^Name=.+$ regex skipped it, so rewrite_name concluded "no
    Name=" and synthesized a second one under [metadata] — leaving a
    duplicate whose winner is Forge-parser-dependent. Exactly one Name=
    must remain, holding the new value; neighbors pass through."""
    import re as _re
    from commander_builder.dck_meta import rewrite_name

    src = "[metadata]\nName=\nMoxfield=abc\n[Main]\n1 Sol Ring\n"
    out = rewrite_name(src, "Stem")
    assert _re.findall(r"^Name=.*$", out, _re.MULTILINE) == ["Name=Stem"]
    assert "Moxfield=abc" in out and "1 Sol Ring" in out


def test_import_deck_stamps_name_from_final_filename_stem(tmp_path, monkeypatch):
    """(a) Non-ASCII + ':' deck name: the written file's Name= must equal
    its own filename stem, and log_parser._normalize must agree whether it
    starts from the filename or from the Name= field."""
    from commander_builder import moxfield_import as mi
    from commander_builder.log_parser import _normalize

    decks = {"pid-1": _deck_json(name=_UGLY_NAME, pid="pid-1")}
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])

    p = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    # ':' → '_', emoji stripped, [USER]/[B3] wrapping from deck_destination.
    assert p.name == "[USER] Chatterfang_ Squirrel Tribal [B3].dck"

    text = p.read_text(encoding="utf-8")
    import re as _re
    name_val = _re.search(r"^Name=(.+)$", text, _re.MULTILINE).group(1)
    assert name_val == p.stem
    # The invariant every name-keyed pipeline relies on.
    assert _normalize(p.name) == _normalize(name_val)
    # Pretty name preserved for display surfaces.
    assert f"DisplayName={_UGLY_NAME}" in text


def test_reimport_nonascii_name_still_classified_same(tmp_path, monkeypatch):
    """(b) The stamp must not disturb Moxfield= metadata: a re-import of the
    same publicId is still classified 'same' — overwrite in place, no
    numbered duplicate."""
    from commander_builder import moxfield_import as mi

    decks = {"pid-1": _deck_json(name=_UGLY_NAME, pid="pid-1")}
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])

    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    assert "Moxfield=pid-1" in p1.read_text(encoding="utf-8")

    decks["pid-1"] = _deck_json(
        name=_UGLY_NAME, pid="pid-1", main_card="Arcane Signet",
    )
    p2 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    assert p2 == p1  # 'same' verdict: overwrote in place
    text = p1.read_text(encoding="utf-8")
    assert "Moxfield=pid-1" in text  # id metadata intact after stamping
    assert "Arcane Signet" in text
    assert sorted(q.name for q in tmp_path.glob("*.dck")) == [p1.name]


def test_reimport_preserves_protect_and_stamped_name(tmp_path, monkeypatch):
    """The 6ccf3f0 overwrite path (merge Protect=) composes with the stamp:
    the merged re-import keeps Protect= AND ends up Name=stem again."""
    from commander_builder import moxfield_import as mi
    from commander_builder.web._helpers import read_protected_cards

    decks = {"pid-1": _deck_json(name=_UGLY_NAME, pid="pid-1")}
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])

    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    text = p1.read_text(encoding="utf-8")
    p1.write_text(
        text.replace("Moxfield=pid-1", "Moxfield=pid-1\nProtect=Sol Ring"),
        encoding="utf-8",
    )

    decks["pid-1"] = _deck_json(
        name=_UGLY_NAME, pid="pid-1", main_card="Arcane Signet",
    )
    p2 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    assert p2 == p1
    merged = p1.read_text(encoding="utf-8")
    assert read_protected_cards(merged) == ["Sol Ring"]
    import re as _re
    assert _re.search(r"^Name=(.+)$", merged, _re.MULTILINE).group(1) == p1.stem


def test_reimport_preserves_bracket_unverified_marker(tmp_path, monkeypatch):
    """A same-id re-import REPLACES the mainboard — the very event the
    ``BracketUnverified=`` marker (dck_meta, 2026-08-20) exists to flag.
    If the merge dropped it, "re-import the deck" would silently clear a
    bracket warning while making the bracket less verified than before."""
    from commander_builder import dck_meta, moxfield_import as mi

    decks = {"pid-1": _deck_json(name=_UGLY_NAME, pid="pid-1")}
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])

    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    p1.write_text(
        dck_meta.set_bracket_unverified(p1.read_text(encoding="utf-8"), 3),
        encoding="utf-8",
    )

    decks["pid-1"] = _deck_json(
        name=_UGLY_NAME, pid="pid-1", main_card="Arcane Signet",
    )
    p2 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    assert p2 == p1
    merged = p1.read_text(encoding="utf-8")
    assert "Arcane Signet" in merged  # fresh content landed
    assert dck_meta.read_bracket_unverified(merged) == 3
    assert merged.count("BracketUnverified=") == 1


def test_reimport_preserves_locally_edited_displayname(tmp_path, monkeypatch):
    """dck_meta's documented contract: user edits to DisplayName= survive
    re-imports. The mechanism is two-part and ORDER-dependent —
    _merge_local_metadata carries the local line into the fresh render, then
    stamp_name_preserving_display's "existing DisplayName wins" rule sees it
    and never synthesizes a competitor — so the result must be the LOCAL
    edit, exactly once, with Name= still stamped from the stem."""
    from commander_builder import moxfield_import as mi
    import re as _re

    decks = {"pid-1": _deck_json(name=_UGLY_NAME, pid="pid-1")}
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])

    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    text = p1.read_text(encoding="utf-8")
    assert f"DisplayName={_UGLY_NAME}" in text  # stamp wrote the pretty name

    # User hand-edits the display name locally.
    p1.write_text(
        text.replace(f"DisplayName={_UGLY_NAME}", "DisplayName=Squirrel Storm"),
        encoding="utf-8",
    )

    # Deck changes upstream; re-pull the same publicId (overwrite in place).
    decks["pid-1"] = _deck_json(
        name=_UGLY_NAME, pid="pid-1", main_card="Arcane Signet",
    )
    p2 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    assert p2 == p1

    merged = p1.read_text(encoding="utf-8")
    assert "Arcane Signet" in merged  # fresh content landed
    # The local edit won — and there is exactly ONE DisplayName= line (a
    # duplicate would make the honored value ordering luck).
    assert (_re.findall(r"^DisplayName=(.*)$", merged, _re.MULTILINE)
            == ["Squirrel Storm"])
    # Name= is still stamped from the final filename stem.
    assert _re.search(r"^Name=(.+)$", merged, _re.MULTILINE).group(1) == p1.stem


def test_write_deck_stamps_name_including_uniquify_counter(tmp_path):
    """Harvest path: the stamp uses the FINAL stem — after _uniquify — so a
    collision-renamed deck's Name= carries the '(2)' counter Forge reports."""
    from commander_builder.moxfield_import import _write_deck
    import re as _re

    first = _write_deck(_deck_json(name=_UGLY_NAME, pid="pid-1"), 3, tmp_path)
    assert first is not None
    text1 = first.read_text(encoding="utf-8")
    assert _re.search(r"^Name=(.+)$", text1, _re.MULTILINE).group(1) == first.stem

    # A DIFFERENT deck colliding on the sanitized name gets uniquified —
    # and its Name= must match the uniquified stem, not the original.
    other = _write_deck(
        _deck_json(name=_UGLY_NAME, pid="pid-2", main_card="Counterspell"),
        3, tmp_path,
    )
    assert other is not None and "(2)" in other.stem
    text2 = other.read_text(encoding="utf-8")
    assert _re.search(r"^Name=(.+)$", text2, _re.MULTILINE).group(1) == other.stem


def test_bulk_import_stamps_name_from_stem(tmp_path, monkeypatch):
    """Bulk path writes the same stamped shape as import_deck."""
    from commander_builder import moxfield_import as mi
    import re as _re

    monkeypatch.setattr(
        mi, "fetch_deck",
        lambda pid: _deck_json(name=_UGLY_NAME, pid=pid),
    )
    result = mi.bulk_import(["pid-1"], out_dir=tmp_path, is_user=True)
    assert result.success_count == 1
    p = Path(result.successes[0]["path"])
    text = p.read_text(encoding="utf-8")
    assert _re.search(r"^Name=(.+)$", text, _re.MULTILINE).group(1) == p.stem
    assert f"DisplayName={_UGLY_NAME}" in text
    assert "Moxfield=pid-1" in text


def test_harvest_loop_sleeps_on_fetch_failure(tmp_path, monkeypatch):
    """Politeness regression: the per-fetch sleep must fire on the FAILURE
    path too — previously a fetch exception skipped straight to the next
    entry with zero delay, hammering Moxfield exactly when it was erroring."""
    from commander_builder import moxfield_import as mi

    sleeps: list[float] = []
    monkeypatch.setattr(mi.time, "sleep", lambda s: sleeps.append(s))

    def fake_search(bracket, page_size=20, page=1, sort_type="updated", since_iso=None):
        if page == 1:
            return [{"publicId": "bad-1"}, {"publicId": "good-1"}]
        return []

    def fake_fetch(pid):
        if pid == "bad-1":
            raise OSError("simulated 429")
        return _deck_json(name=f"Deck {pid}", pid=pid)

    monkeypatch.setattr(mi, "search_decks", fake_search)
    monkeypatch.setattr(mi, "fetch_deck", fake_fetch)

    written = mi.import_by_bracket(3, count=1, out_dir=tmp_path)
    assert len(written) == 1
    # One sleep per fetch ATTEMPT: the failed bad-1 fetch AND the good one.
    assert len(sleeps) == 2


# --- same-id matching respects the [USER]/pool role boundary ---------------
# Regression tests for the fc54986 follow-up: the id → path map scanned the
# WHOLE deck dir, but every consumer keys semantics on the filename wrapper
# — web/app.py's sidebar lists only [USER] decks, and pool_curator treats
# every non-[USER] file as an opponent candidate. A cross-role same-id match
# therefore either skipped the user's import as a "duplicate" (bulk paths)
# or overwrote the POOL file in place under its pool name (import_deck
# --user): the user could never obtain a [USER] copy of any deck that was
# ever harvested into the opponent pool, and their "imported" deck kept
# fighting against itself as an opponent. Same-id matching is now scoped to
# the caller's role; the user copy and the pool copy legitimately coexist.
# Plus: bracket drift WITHIN a role now renames the ` [B<n>]` filename tag,
# so _bracket_from_filename never serves a stale bracket forever.

def test_existing_moxfield_ids_role_scoping(tmp_path):
    """Unit pin for the role filter: is_user=True sees only [USER] files,
    False only pool files, None (role-agnostic tooling) sees everything."""
    from commander_builder import moxfield_import as mi

    user = tmp_path / "[USER] Foo [B3].dck"
    pool = tmp_path / "Foo [B3].dck"
    user.write_text("[metadata]\nName=%s\nMoxfield=pid-u\n[Main]\n1 Sol Ring\n"
                    % user.stem, encoding="utf-8")
    pool.write_text("[metadata]\nName=%s\nMoxfield=pid-p\n[Main]\n1 Sol Ring\n"
                    % pool.stem, encoding="utf-8")

    assert mi._existing_moxfield_ids(tmp_path, is_user=True) == {"pid-u": user}
    assert mi._existing_moxfield_ids(tmp_path, is_user=False) == {"pid-p": pool}
    assert mi._existing_moxfield_ids(tmp_path) == {"pid-u": user, "pid-p": pool}
    # Bracket + role filters compose (harvest's per-bracket seed shape).
    assert mi._existing_moxfield_ids(tmp_path, 3, is_user=False) == {"pid-p": pool}


def test_cross_role_same_id_pair_is_not_ambiguous(tmp_path, capsys):
    """A user copy and a pool copy of the SAME Moxfield id are the
    legitimate cross-role pair — a role-scoped scan sees exactly one of
    them, so the duplicate-id ambiguity WARN must NOT fire."""
    from commander_builder import moxfield_import as mi

    for name in ("[USER] Foo [B3].dck", "Foo [B3].dck"):
        p = tmp_path / name
        p.write_text("[metadata]\nName=%s\nMoxfield=pid-x\n[Main]\n1 Sol Ring\n"
                     % p.stem, encoding="utf-8")

    assert set(mi._existing_moxfield_ids(tmp_path, is_user=True)) == {"pid-x"}
    assert set(mi._existing_moxfield_ids(tmp_path, is_user=False)) == {"pid-x"}
    assert "WARN" not in capsys.readouterr().out


def test_user_import_of_harvested_deck_creates_new_user_copy(
    tmp_path, monkeypatch,
):
    """(a) THE regression: the deck's Moxfield id was harvested into the
    opponent pool ('My Deck [B3].dck'). `commander-import --user` (and the
    web add-deck path) must proceed as a NEW [USER] import — pool file
    untouched, both role copies coexist — not overwrite the pool file in
    place under its pool name (which left the user with no [USER] copy and
    their own deck still in the opponent candidate pool)."""
    from commander_builder import moxfield_import as mi

    pool = mi._write_deck(_deck_json(pid="pid-1"), 3, tmp_path)
    assert pool is not None and pool.name == "My Deck [B3].dck"
    pool_before = pool.read_text(encoding="utf-8")

    monkeypatch.setattr(
        mi, "fetch_deck",
        lambda pid: _deck_json(pid=pid, main_card="Arcane Signet"))
    p = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    assert p.name == "[USER] My Deck [B3].dck"
    assert "Arcane Signet" in p.read_text(encoding="utf-8")
    # The opponent-pool copy is a DIFFERENT role's file: byte-untouched.
    assert pool.read_text(encoding="utf-8") == pool_before
    assert sorted(q.name for q in tmp_path.glob("*.dck")) == sorted(
        [pool.name, p.name])


def test_pool_harvest_not_blocked_by_user_copy_same_id(tmp_path, monkeypatch):
    """(b) Mirror image: the id exists only as the user's [USER] copy. A
    pool harvest must still import the opponent-pool copy — skipping it
    left the pool one deck short forever (and the user's test deck doing
    double duty as its own opponent)."""
    from commander_builder import moxfield_import as mi

    monkeypatch.setattr(mi, "fetch_deck", lambda pid: _deck_json(pid=pid))
    user = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    assert user.name == "[USER] My Deck [B3].dck"

    pool = mi._write_deck(_deck_json(pid="pid-1"), 3, tmp_path)
    assert pool is not None and pool.name == "My Deck [B3].dck"
    assert sorted(q.name for q in tmp_path.glob("*.dck")) == sorted(
        [user.name, pool.name])


def test_import_by_bracket_harvests_deck_whose_id_is_user_copy(
    tmp_path, monkeypatch,
):
    """(b, end-to-end) The bulk harvest loop — including the per-bracket
    `seen` seed harvest_bracket builds — must not pre-skip a candidate just
    because the user owns a [USER] copy of its id."""
    from commander_builder import moxfield_import as mi

    monkeypatch.setattr(mi.time, "sleep", lambda s: None)
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: _deck_json(pid=pid))
    user = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    def fake_search(bracket, page_size=20, page=1, sort_type="updated",
                    since_iso=None):
        return [{"publicId": "pid-1"}] if page == 1 else []

    monkeypatch.setattr(mi, "search_decks", fake_search)
    # Same role-scoped seed harvest_bracket passes in: the [USER] file must
    # not appear in it, so the fetch is attempted and the pool copy lands.
    seen = set(mi._existing_moxfield_ids(tmp_path, 3, is_user=False))
    assert seen == set()
    written = mi.import_by_bracket(3, count=1, out_dir=tmp_path, seen=seen)
    assert [p.name for p in written] == ["My Deck [B3].dck"]
    assert user.exists()


def test_reimport_with_changed_bracket_renames_file(
    tmp_path, monkeypatch, capsys,
):
    """(c) Bracket drift within a role: re-pulling a deck whose Moxfield
    bracket changed must RENAME the file to the new ` [B<n>]` tag — the
    filename is the bracket source of truth for _bracket_from_filename and
    every pool filter — with Name= restamped from the new stem, the old
    filename gone, and local Protect= metadata still carried."""
    import re as _re
    from commander_builder import moxfield_import as mi
    from commander_builder.web._helpers import read_protected_cards

    decks = {"pid-1": _deck_json(bracket=3)}
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])

    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    assert p1.name == "[USER] My Deck [B3].dck"
    text = p1.read_text(encoding="utf-8")
    p1.write_text(
        text.replace("Moxfield=pid-1", "Moxfield=pid-1\nProtect=Sol Ring"),
        encoding="utf-8",
    )

    # The deck graduated to bracket 4 on Moxfield; re-pull the same id.
    decks["pid-1"] = _deck_json(bracket=4, main_card="Arcane Signet")
    p2 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    assert p2.name == "[USER] My Deck [B4].dck"
    assert not p1.exists()  # old stale-bracket filename is gone
    merged = p2.read_text(encoding="utf-8")
    assert "Arcane Signet" in merged                       # fresh content
    assert read_protected_cards(merged) == ["Sol Ring"]    # lock survived
    # Name= normalizes to the RENAMED stem (post-drift), holding the
    # dck_meta invariant for every name-keyed consumer.
    assert _re.search(r"^Name=(.+)$", merged, _re.MULTILINE).group(1) == p2.stem
    assert sorted(q.name for q in tmp_path.glob("*.dck")) == [p2.name]
    out = capsys.readouterr().out
    assert "bracket changed" in out
    assert p1.name in out and p2.name in out


def test_reimport_same_bracket_does_not_rename(tmp_path, monkeypatch, capsys):
    """(d) No drift → no rename: the same-bracket overwrite keeps the
    exact filename and stays silent about brackets."""
    from commander_builder import moxfield_import as mi

    decks = {"pid-1": _deck_json(bracket=3)}
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])
    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)

    decks["pid-1"] = _deck_json(bracket=3, main_card="Arcane Signet")
    p2 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    assert p2 == p1
    assert "bracket changed" not in capsys.readouterr().out


def test_bracket_drift_rename_keeps_counter_before_tag(tmp_path, monkeypatch):
    """(c+e) Drift rename on a UNIQUIFIED sibling preserves the 6ccf3f0
    counter placement: 'Foo (2) [B3]' → 'Foo (2) [B4]', counter before the
    tag, so the file stays visible to every ` [B<n>].dck` suffix filter."""
    import re as _re
    from commander_builder import moxfield_import as mi

    decks = {
        "pid-1": _deck_json(pid="pid-1"),
        "pid-2": _deck_json(pid="pid-2", main_card="Counterspell"),
    }
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])
    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    p2 = mi.import_deck("pid-2", out_dir=tmp_path, is_user=True)
    assert p2.name == "[USER] My Deck (2) [B3].dck"

    decks["pid-2"] = _deck_json(pid="pid-2", bracket=5, main_card="Brainstorm")
    p3 = mi.import_deck("pid-2", out_dir=tmp_path, is_user=True)

    assert p3.name == "[USER] My Deck (2) [B5].dck"
    assert not p2.exists()
    assert p1.exists()  # the base-name neighbor was never touched
    merged = p3.read_text(encoding="utf-8")
    assert "Brainstorm" in merged
    assert _re.search(r"^Name=(.+)$", merged, _re.MULTILINE).group(1) == p3.stem


def test_write_deck_skip_renames_on_bracket_drift(tmp_path):
    """Pool-side drift: the harvest dedupe-skip must still fix a stale
    ` [B<n>]` tag (content untouched — skip semantics — but filename and
    Name= track the deck's CURRENT bracket) and repoint the shared id_map
    so later candidates in the same bulk run resolve to the real file."""
    import re as _re
    from commander_builder import moxfield_import as mi

    first = mi._write_deck(_deck_json(pid="pid-1", bracket=3), 3, tmp_path)
    assert first is not None and first.name == "My Deck [B3].dck"

    # Deck moved to B4 upstream; a B4 harvest sees the same id.
    id_map = mi._existing_moxfield_ids(tmp_path, is_user=False)
    assert mi._write_deck(
        _deck_json(pid="pid-1", bracket=4, main_card="Brainstorm"),
        4, tmp_path, id_map=id_map,
    ) is None  # still a dedupe-skip, not a re-import
    renamed = tmp_path / "My Deck [B4].dck"
    assert renamed.exists() and not first.exists()
    text = renamed.read_text(encoding="utf-8")
    # Skip semantics: the CONTENT was not refreshed...
    assert "Sol Ring" in text and "Brainstorm" not in text
    # ...but Name= tracks the renamed stem, and the map points at the file.
    assert _re.search(r"^Name=(.+)$", text, _re.MULTILINE).group(1) == renamed.stem
    assert id_map == {"pid-1": renamed}


# ---------------------------------------------------------------------------
# Archidekt lane (decision C3) — the fallback source for single-deck import
# ---------------------------------------------------------------------------
#
# WHY: every acquisition path in this module rides `api2.moxfield.com`, an
# UNDOCUMENTED private API — one ToS/CDN change strands imports, harvest,
# bracket peers and meta-test references simultaneously. Archidekt's API is
# public, so single-deck import (the one capability a user can't work around
# by hand) gets a second lane. Deck ids are NOT translatable between the two
# sites; the user supplies both.

import urllib.error as _urllib_error  # noqa: E402


def _archidekt_detail(name="Krenko Goblins", bracket=3, main="Sol Ring"):
    """Minimal Archidekt detail-JSON payload."""
    def entry(card_name, categories=()):
        return {"quantity": 1, "categories": list(categories),
                "card": {"oracleCard": {"name": card_name},
                         "edition": {"editioncode": "c21"},
                         "collectorNumber": "7"}}
    return {
        "id": 1234567,
        "name": name,
        "edhBracket": bracket,
        "cards": [entry("Krenko, Mob Boss", ["Commander"]), entry(main)],
        "categories": [{"name": "Commander", "includedInDeck": True}],
    }


@pytest.fixture
def archidekt_stub(monkeypatch):
    """Point ``archidekt_client``'s HTTP seam at an in-memory deck."""
    from commander_builder import archidekt_client as ac
    state = {"detail": _archidekt_detail(), "calls": []}

    def fake_get(url):
        state["calls"].append(url)
        return state["detail"]

    monkeypatch.setattr(ac, "_http_get_json", fake_get)
    return state


def test_resolve_source_sniffs_the_url_then_honors_an_explicit_choice():
    from commander_builder import moxfield_import as mi

    assert mi.resolve_source("https://archidekt.com/decks/1/x") == "archidekt"
    assert mi.resolve_source("https://moxfield.com/decks/abc") == "moxfield"
    # A bare id stays Moxfield so every existing call site is unchanged...
    assert mi.resolve_source("1234567") == "moxfield"
    # ...and an explicit source is how a bare Archidekt number gets in.
    assert mi.resolve_source("1234567", "archidekt") == "archidekt"
    assert mi.resolve_source("https://archidekt.com/decks/1",
                             "moxfield") == "moxfield"


def test_resolve_source_rejects_an_unknown_lane():
    from commander_builder import moxfield_import as mi
    with pytest.raises(ValueError, match="unknown deck source"):
        mi.resolve_source("abc", "tappedout")


def test_import_deck_from_an_archidekt_url(tmp_path, archidekt_stub):
    """The whole point of the lane: a user whose Moxfield path is broken
    has a working way to get their deck into Forge."""
    from commander_builder import moxfield_import as mi

    path = mi.import_deck("https://archidekt.com/decks/1234567/krenko",
                          out_dir=tmp_path, is_user=True)
    assert path.name == "[USER] Krenko Goblins [B3].dck"
    text = path.read_text(encoding="utf-8")
    assert "1 Krenko, Mob Boss|C21|7" in text
    assert "1 Sol Ring|C21|7" in text
    # Provenance recorded honestly under its OWN key: the web layer's
    # deck_source / verify_against_source re-fetch `Moxfield=` FROM
    # Moxfield, so an Archidekt id under that key would produce a
    # confidently wrong "out of sync" report on every check.
    assert "Archidekt=1234567" in text
    assert "Source=archidekt" in text
    assert "Moxfield=" not in text


def test_import_deck_archidekt_source_flag_accepts_a_bare_id(
    tmp_path, archidekt_stub,
):
    from commander_builder import moxfield_import as mi
    path = mi.import_deck("1234567", out_dir=tmp_path, source="archidekt")
    assert path.name == "Krenko Goblins [B3].dck"


def test_reimport_of_an_archidekt_deck_overwrites_in_place(
    tmp_path, archidekt_stub,
):
    """Same re-pull semantics as Moxfield — the namespaced `archidekt:<id>`
    source id is what `_moxfield_id_from_text` reads back off disk, so a
    re-pull refreshes the file instead of minting a '(2)' copy."""
    from commander_builder import moxfield_import as mi

    p1 = mi.import_deck("https://archidekt.com/decks/1234567/k",
                        out_dir=tmp_path, is_user=True)
    archidekt_stub["detail"] = _archidekt_detail(main="Arcane Signet")
    p2 = mi.import_deck("https://archidekt.com/decks/1234567/k",
                        out_dir=tmp_path, is_user=True)
    assert p2 == p1
    text = p1.read_text(encoding="utf-8")
    assert "Arcane Signet" in text and "Sol Ring" not in text
    assert len(list(tmp_path.glob("*.dck"))) == 1


def test_source_id_map_namespaces_archidekt_ids(tmp_path, archidekt_stub):
    from commander_builder import moxfield_import as mi
    mi.import_deck("1234567", out_dir=tmp_path, source="archidekt",
                   is_user=True)
    assert set(mi._existing_moxfield_ids(tmp_path, is_user=True)) == {
        "archidekt:1234567",
    }


def _http_error(code):
    import email.message
    return _urllib_error.HTTPError("u", code, "boom",
                                   email.message.Message(), None)


@pytest.mark.parametrize("exc", [
    _http_error(503),                      # server-side weather
    _http_error(403),                      # CDN / ToS block — the C3 case
    _urllib_error.URLError("dns"),         # network-level failure
    ValueError("not json"),                # schema drift / HTML error page
])
def test_moxfield_failure_falls_back_to_archidekt(tmp_path, archidekt_stub,
                                                  exc, capsys):
    """Network / HTTP / parse failures are LANE failures — exactly what
    the fallback exists for."""
    from commander_builder import moxfield_import as mi

    def boom(pid):
        raise exc

    mi_fetch = mi.fetch_deck
    try:
        mi.fetch_deck = boom
        path = mi.import_deck("mox-abc", out_dir=tmp_path, is_user=True,
                              archidekt="https://archidekt.com/decks/1234567")
    finally:
        mi.fetch_deck = mi_fetch
    assert path.name == "[USER] Krenko Goblins [B3].dck"
    assert "falling back to the Archidekt lane" in capsys.readouterr().err


@pytest.mark.parametrize("code", [404, 410])
def test_genuine_missing_deck_does_not_fall_back(tmp_path, archidekt_stub,
                                                 code):
    """A 404 is a WORKING API saying "no such deck". Falling back would
    silently import a DIFFERENT deck than the user asked for."""
    from commander_builder import moxfield_import as mi
    import urllib.error

    def boom(pid):
        raise _http_error(code)

    mi_fetch = mi.fetch_deck
    try:
        mi.fetch_deck = boom
        with pytest.raises(urllib.error.HTTPError):
            mi.import_deck("mox-abc", out_dir=tmp_path,
                           archidekt="https://archidekt.com/decks/1234567")
    finally:
        mi.fetch_deck = mi_fetch
    assert list(tmp_path.glob("*.dck")) == []


def test_moxfield_failure_without_a_fallback_names_archidekt(tmp_path,
                                                             capsys):
    """No silent failures: when the Moxfield lane dies and no Archidekt
    URL was supplied, the error names the lane that still works."""
    from commander_builder import moxfield_import as mi
    import urllib.error

    def boom(pid):
        raise urllib.error.URLError("dns")

    mi_fetch = mi.fetch_deck
    try:
        mi.fetch_deck = boom
        with pytest.raises(urllib.error.URLError):
            mi.import_deck("mox-abc", out_dir=tmp_path)
    finally:
        mi.fetch_deck = mi_fetch
    err = capsys.readouterr().err
    assert "--source archidekt" in err
    assert "undocumented" in err


def test_bulk_harvest_failure_says_it_is_moxfield_only(tmp_path, monkeypatch,
                                                      capsys):
    """Bracket harvest has NO Archidekt equivalent (no like count, and
    edhBracket is null on most decks). Say so, and name what does."""
    from commander_builder import moxfield_import as mi

    def dead_search(*a, **kw):
        raise OSError("moxfield down")

    monkeypatch.setattr(mi, "search_decks", dead_search)
    monkeypatch.setattr(mi.time, "sleep", lambda s: None)
    assert mi.harvest_bracket(3, out_dir=tmp_path) == []
    out = capsys.readouterr().out
    assert "Moxfield-only" in out
    assert "SINGLE-DECK import does have one" in out


def test_top_likes_search_failure_says_it_is_moxfield_only(monkeypatch,
                                                          capsys):
    """Same for the top-likes reference search — and printed
    unconditionally, not gated on ``verbose``: the caller only ever sees
    a bare None/[] and would otherwise report 'no decks found'."""
    from commander_builder import moxfield_import as mi

    monkeypatch.setattr(mi, "lookup_moxfield_card_id", lambda name: "cid")

    def dead(url):
        raise OSError("moxfield down")

    monkeypatch.setattr(mi, "_http_get_json", dead)
    assert mi.find_top_liked_deck_for_commander("Krenko, Mob Boss") is None
    assert mi.find_top_liked_decks_for_commander("Krenko, Mob Boss") == []
    err = capsys.readouterr().err
    assert err.count("Moxfield-only") == 2


# ---------------------------------------------------------------------------
# PoliticsGuard= (decision C2) survives a re-import
# ---------------------------------------------------------------------------

def test_reimport_carries_the_politics_guard_opt_out(tmp_path, monkeypatch):
    """`PoliticsGuard=off` is a local-only user directive, absent from the
    Moxfield payload. Without the carry, a re-pull would silently re-enable
    a guard the user deliberately turned off — and quietly stop proposing
    the cuts they asked for."""
    from commander_builder import moxfield_import as mi

    decks = {"pid-1": _deck_json(main_card="Sol Ring")}
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: decks[pid])

    p1 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    p1.write_text(
        p1.read_text(encoding="utf-8").replace(
            "Moxfield=pid-1",
            "Moxfield=pid-1\nProtect=Sol Ring\nPoliticsGuard=off",
        ),
        encoding="utf-8",
    )

    decks["pid-1"] = _deck_json(main_card="Arcane Signet")
    p2 = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    text = p2.read_text(encoding="utf-8")
    assert "PoliticsGuard=off" in text
    assert "Protect=Sol Ring" in text
    assert text.count("PoliticsGuard=") == 1
    # And the directive still parses after the round-trip.
    from commander_builder.staples import politics_guard_enabled
    assert politics_guard_enabled(text) is False


# ---------------------------------------------------------------------------
# FP-018.1 — the primer sidecar on the Archidekt lane (2026-08-27)
# ---------------------------------------------------------------------------
#
# The `description` shape is capture-pinned for Archidekt only (a Quill
# Delta JSON string — tests/fixtures/hazel_primer.md), so the sidecar
# write is gated to that lane; Moxfield's description shape has no capture
# in this repo and unverified shapes stay untouched (the _entry_name
# discipline). The REAL Hazel Delta is the test vector here — no
# synthesized API shapes.

_HAZEL_PRIMER_MD = Path(__file__).parent / "fixtures" / "hazel_primer.md"


def _hazel_delta() -> str:
    text = _HAZEL_PRIMER_MD.read_text(encoding="utf-8")
    return next(l for l in text.splitlines() if l.startswith('{"ops"'))


def test_archidekt_import_writes_the_primer_sidecar(tmp_path,
                                                    archidekt_stub,
                                                    capsys):
    from commander_builder import moxfield_import as mi
    from commander_builder.primer import read_primer_sidecar

    archidekt_stub["detail"]["description"] = _hazel_delta()
    path = mi.import_deck("https://archidekt.com/decks/1234567/k",
                          out_dir=tmp_path, is_user=True)
    sidecar = path.with_name(path.stem + ".primer.md")
    assert sidecar.exists()
    text = read_primer_sidecar(path)
    assert "sacrifice theme" in text          # the rendered words...
    assert '{"ops"' not in text               # ...never the raw Delta.
    # The .dck itself is untouched by the primer (Forge owns the format).
    assert "sacrifice theme" not in path.read_text(encoding="utf-8")
    # And the import reports the capture, word-counted.
    out = capsys.readouterr().out
    assert "primer captured (" in out and "words)" in out


def test_archidekt_import_without_description_writes_no_sidecar(
        tmp_path, archidekt_stub):
    from commander_builder import moxfield_import as mi

    path = mi.import_deck("https://archidekt.com/decks/1234567/k",
                          out_dir=tmp_path, is_user=True)
    assert not path.with_name(path.stem + ".primer.md").exists()
    assert not list(tmp_path.glob("*.primer.md"))


def test_archidekt_reimport_refreshes_the_sidecar(tmp_path, archidekt_stub):
    """Re-pull semantics: the deck file is overwritten in place, and the
    primer must follow — a stale sidecar would misdescribe the deck."""
    import json as _json
    from commander_builder import moxfield_import as mi
    from commander_builder.primer import read_primer_sidecar

    archidekt_stub["detail"]["description"] = _hazel_delta()
    p1 = mi.import_deck("https://archidekt.com/decks/1234567/k",
                        out_dir=tmp_path, is_user=True)
    new_detail = _archidekt_detail()
    new_detail["description"] = _json.dumps(
        {"ops": [{"insert": "rewritten primer\n"}]})
    archidekt_stub["detail"] = new_detail
    p2 = mi.import_deck("https://archidekt.com/decks/1234567/k",
                        out_dir=tmp_path, is_user=True)
    assert p2 == p1
    assert read_primer_sidecar(p1) == "rewritten primer"


#: PRIMER_CORPUS.md Appendix C — the Moxfield exemplar (The Magdanomicon,
#: 8Y4qOAcLN0O_HHYhOboV3Q): markdown / plain text, no embeds. The corpus
#: study walked 25 Moxfield descriptions and pinned this shape.
_APPENDIX_C = (
    "[Last Update: 8/09/26 - Blood Moon Variant Moved To New List (in "
    "primer intro section) - Turbo Slanted in Considering] This deck seeks "
    "to control the game with its diverse interaction package and tutorable "
    "silver bullet targets, eventually finding an artifact combo to leverage "
    "your commander abilites ability to win. Comprehensive primer for new "
    "and experienced players aimed to help players make their own changes "
    "based on playstyle preferences or meta requirements."
)


def test_moxfield_import_writes_the_primer_sidecar(tmp_path, monkeypatch,
                                                  capsys):
    """RE-PINNED 2026-09-03 (R3 F-06). This test used to assert the
    PRIMARY import lane never wrote a sidecar, on the claim that
    Moxfield's description shape "has no capture in this repo" — the
    repo's own corpus study (PRIMER_CORPUS.md, 25 Moxfield descriptions,
    Appendix C verbatim) pins it as plain text, the branch `parse_primer`
    already handles. Every Moxfield-imported deck answered `commander
    adopt` with "no primer sidecar found — this is common (~75%)",
    attributing a code gap to a corpus statistic."""
    from commander_builder import moxfield_import as mi
    from commander_builder.primer import (
        read_primer_card_links, read_primer_sidecar, sidecar_identity,
    )

    deck = _deck_json()
    deck["description"] = _APPENDIX_C
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: deck)
    path = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    assert read_primer_sidecar(path) == _APPENDIX_C
    assert read_primer_card_links(path) == []   # prose only — never Protect
    assert sidecar_identity(path)["source"] == "pid-1"
    assert "primer captured (" in capsys.readouterr().out


def test_reimport_of_an_unchanged_primer_keeps_hand_edits(tmp_path,
                                                          monkeypatch,
                                                          capsys):
    """R3 F-08: the sidecar was overwritten on every re-pull with no
    message, so hand notes vanished silently. Same words upstream → the
    file is left alone; changed words → refreshed, and the line says so."""
    from commander_builder import moxfield_import as mi
    from commander_builder.primer import primer_sidecar_path, read_primer_sidecar

    deck = _deck_json()
    deck["description"] = "A short primer."
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: deck)
    path = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    sc = primer_sidecar_path(path)
    sc.write_text(sc.read_text(encoding="utf-8") + "\nMY OWN NOTES\n",
                  encoding="utf-8")
    capsys.readouterr()
    mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    assert "MY OWN NOTES" in read_primer_sidecar(path)
    assert "primer unchanged" in capsys.readouterr().out
    deck["description"] = "A rewritten primer."
    mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    assert read_primer_sidecar(path) == "A rewritten primer."
    assert "overwrote the previous sidecar" in capsys.readouterr().out


def test_colliding_import_never_inherits_another_decks_sidecar(
        tmp_path, monkeypatch, capsys):
    """R3 F-07 (ex_import §C): delete the .dck, import a DIFFERENT deck
    whose name sanitizes to the same stem — the orphaned sidecar is not
    overwritten and adopt/intent readers refuse it (header mismatch)."""
    from commander_builder import moxfield_import as mi
    from commander_builder.primer import (
        read_primer_sidecar, sidecar_identity_warning,
    )

    deck_a = _deck_json(name="Krenko Storm", pid="aaa")
    deck_a["description"] = "deck A primer"
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: deck_a)
    p_a = mi.import_deck("aaa", out_dir=tmp_path, is_user=True)
    p_a.unlink()
    deck_b = _deck_json(name="Krenko Storm", pid="bbb")
    deck_b["description"] = "deck B primer"
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: deck_b)
    p_b = mi.import_deck("bbb", out_dir=tmp_path, is_user=True)
    assert p_b == p_a
    err = capsys.readouterr().err
    assert "primer sidecar NOT written" in err and "'aaa'" in err
    # The words on disk are still A's — and every reader knows it.
    assert read_primer_sidecar(p_b) == "deck A primer"
    assert "may belong to another deck" in sidecar_identity_warning(p_b)


def test_sidecar_io_failure_does_not_unwind_the_import(tmp_path,
                                                       archidekt_stub,
                                                       monkeypatch,
                                                       capsys):
    """The import already succeeded when the sidecar write runs; an I/O
    blip there must degrade to a warning, never a failed import."""
    from commander_builder import moxfield_import as mi
    from commander_builder import primer as primer_mod

    archidekt_stub["detail"]["description"] = _hazel_delta()

    def boom(dck_path, description, **_kw):
        raise OSError("disk full")

    # The lane's seam is ``store_primer_sidecar`` since 2026-09-03 (R3
    # F-07: it returns the write OUTCOME, not just a path); the contract
    # under test — an I/O blip degrades to a warning — is unchanged.
    monkeypatch.setattr(primer_mod, "store_primer_sidecar", boom)
    path = mi.import_deck("https://archidekt.com/decks/1234567/k",
                          out_dir=tmp_path, is_user=True)
    assert path.exists()
    err = capsys.readouterr().err
    assert "primer sidecar could not be written" in err


def test_reimport_without_a_description_removes_the_decks_own_stale_sidecar(
        tmp_path, monkeypatch, capsys):
    """R3 F-07 (ex_import §D): the upstream author removed the primer;
    the deck's own stale words are removed on re-pull — another deck's
    sidecar (header mismatch) would be left alone."""
    from commander_builder import moxfield_import as mi
    from commander_builder.primer import primer_sidecar_path

    deck = _deck_json()
    deck["description"] = "words that will be removed upstream"
    monkeypatch.setattr(mi, "fetch_deck", lambda pid: deck)
    path = mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    assert primer_sidecar_path(path).exists()
    del deck["description"]
    mi.import_deck("pid-1", out_dir=tmp_path, is_user=True)
    assert not primer_sidecar_path(path).exists()
    assert "primer removed" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# R3 W-06 (2026-09-03) — ids are validated before they touch a URL
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    "../../v2/users/me?x=1#frag", "https://evil.example/?archidekt.com",
    "https://moxfield.com/users/me", "not a url", "",
])
def test_parse_deck_id_refuses_non_ids(bad):
    with pytest.raises(ValueError, match="not a Moxfield deck URL or id"):
        parse_deck_id(bad)


def test_fetch_deck_quotes_and_validates_the_id(monkeypatch):
    from commander_builder import moxfield_import as mi

    seen = []
    monkeypatch.setattr(mi, "_http_get_json", lambda url: seen.append(url) or {})
    mi.fetch_deck("ab_C-1")
    assert seen == [f"{mi.API_BASE}/ab_C-1"]
    with pytest.raises(ValueError):
        mi.fetch_deck("../x")


def test_find_top_liked_deck_works_on_rows_that_name_no_commander(monkeypatch):
    """Live search rows carry an empty ``commanders`` list. The lookup
    used to require a name on the row, so it never found a deck; the
    hand-written rows the old tests used hid that (2026-12-28)."""
    from commander_builder.moxfield_import import (
        _deck_commander_names, find_top_liked_deck_for_commander,
    )
    _replay_top_liked(monkeypatch)

    result = find_top_liked_deck_for_commander(HAKBAL)

    assert result["publicId"] == "wN0b3iK_hUqFIEnkt4s5LQ"   # 838 likes
    assert _deck_commander_names(result) == [HAKBAL.lower()]
