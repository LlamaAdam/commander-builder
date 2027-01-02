"""Real data for the advisor's end-to-end tests. Nothing here is written
by hand: every EDHREC page, reference deck, deck file and card record is
a capture already in ``tests/fixtures`` (see each file's ``_provenance``).

* ``edhrec_commander_page_hakbal_2026-12-29.json`` and
  ``edhrec_commander_page_krenko_2026-10-02.json``: whole commander pages.
* ``hakbal_original_2026-12-27.dck`` / ``hakbal_v2_2026-12-27.dck``: the
  owner's two Hakbal lists.
* ``moxfield_top_liked_hakbal_2026-12-28.json.gz``: the top-liked Moxfield
  decks for Hakbal at bracket 3, as the API returned them.
* ``oracle_hakbal_pair_2026-12-27.json`` and
  ``oracle_advisor_pages_2027-01-01.json``: Scryfall card records for
  every card those files name.

``install`` points every lookup seam the advisor reads at those records
and every fetcher at those captures, so a test drives the real
``advise()`` pipeline with no network.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Optional

from commander_builder import edhrec_client
from commander_builder.collection import match_key

FIXTURES = Path(__file__).parent / "fixtures"
HAKBAL = "Hakbal of the Surging Soul"
KRENKO = "Krenko, Mob Boss"


def page(filename: str, commander: str) -> edhrec_client.CommanderPage:
    payload = json.loads((FIXTURES / filename).read_text(encoding="utf-8"))
    return edhrec_client._page_from_payload(commander, "fixture", payload)


def hakbal_page() -> edhrec_client.CommanderPage:
    return page("edhrec_commander_page_hakbal_2026-12-29.json", HAKBAL)


def krenko_page() -> edhrec_client.CommanderPage:
    return page("edhrec_commander_page_krenko_2026-10-02.json", KRENKO)


def card_records() -> dict[str, dict]:
    """``match_key`` -> Scryfall record, from the two oracle fixtures."""
    out: dict[str, dict] = {}
    for name in ("oracle_hakbal_pair_2026-12-27.json",
                 "oracle_advisor_pages_2027-01-01.json"):
        cards = json.loads(
            (FIXTURES / name).read_text(encoding="utf-8"))["cards"]
        for card_name, record in cards.items():
            out.setdefault(match_key(card_name), record)
    return out


def hakbal_peer_decks() -> list[dict]:
    """The captured Moxfield deck documents (the ones with a card list)."""
    path = FIXTURES / "moxfield_top_liked_hakbal_2026-12-28.json.gz"
    responses = json.loads(gzip.open(path).read().decode("utf-8"))["responses"]
    return [body for url, body in responses.items()
            if "/v3/decks/all/" in url and body.get("boards")]


def deck_text(filename: str) -> str:
    return (FIXTURES / filename).read_text(encoding="utf-8")


def write_deck(deck_dir: Path, name: str, text: str) -> Path:
    deck_dir.mkdir(parents=True, exist_ok=True)
    path = deck_dir / name
    path.write_text(text, encoding="utf-8")
    return path


def with_commanders(text: str, commanders: list[str]) -> str:
    """``text`` with its ``[Commander]`` section replaced."""
    head, rest = text.split("[Commander]", 1)
    _old, main = rest.split("[Main]", 1)
    block = "".join(f"1 {name}\n" for name in commanders)
    return f"{head}[Commander]\n{block}[Main]{main}"


def without_cards(text: str, names: list[str]) -> str:
    """``text`` minus the ``[Main]`` lines of ``names``."""
    drop = {match_key(n) for n in names}
    kept = []
    for line in text.splitlines():
        body = line.split("|", 1)[0].strip()
        parts = body.split(" ", 1)
        if (len(parts) == 2 and parts[0].isdigit()
                and match_key(parts[1]) in drop):
            continue
        kept.append(line)
    return "\n".join(kept) + "\n"


def with_metadata(text: str, line: str) -> str:
    return text.replace("[metadata]\n", f"[metadata]\n{line}\n", 1)


def install(monkeypatch, *, commander_page=None, average_deck=None,
            peer_decks=None, records: Optional[dict] = None) -> dict:
    """Point the advisor at the captured data. Returns the record table
    (a test may add to it or read from it)."""
    from commander_builder import _advisor_heuristic, lift_analysis
    from commander_builder import improvement_advisor as ia
    from commander_builder import scryfall_client, staples

    table = records if records is not None else card_records()

    def lookup(name, *args, **kwargs):
        return table.get(match_key(name))

    for module in (ia, staples, scryfall_client):
        monkeypatch.setattr(module, "lookup_card", lookup)
    monkeypatch.setattr(_advisor_heuristic, "_cached_scryfall", lookup)
    requested: list[str] = []

    def fetch_page(name, **kwargs):
        requested.append(name)
        if callable(commander_page):
            return commander_page(name)
        return commander_page

    monkeypatch.setattr(ia, "fetch_commander_page", fetch_page)
    monkeypatch.setattr(ia, "fetch_average_deck",
                        lambda *a, **k: average_deck)
    monkeypatch.setattr(ia, "fetch_tag_page", lambda *a, **k: None)
    monkeypatch.setattr(ia, "find_top_liked_decks_for_commander",
                        lambda *a, **k: list(peer_decks or []))
    monkeypatch.setattr(edhrec_client, "fetch_top_cards",
                        lambda *a, **k: [])
    monkeypatch.setattr(lift_analysis, "lift_recommendations",
                        lambda *a, **k: [])
    monkeypatch.setenv("COMMANDER_BUILDER_COLLECTION",
                       str(FIXTURES / "_no_such_collection.txt"))
    return {"records": table, "requested_pages": requested}


def llm_reply(monkeypatch, reply, *, stop_reason: Optional[str] = None):
    """Make the LLM source answer ``reply`` (a dict is sent as JSON, a
    string as written). Returns the list of requests the client saw."""
    import sys
    import types

    text = reply if isinstance(reply, str) else json.dumps(reply)
    calls: list[dict] = []

    class _Client:
        def __init__(self, **kwargs):
            pass

        @property
        def messages(self):
            def create(**kwargs):
                calls.append(kwargs)
                return types.SimpleNamespace(
                    content=[types.SimpleNamespace(text=text)],
                    stop_reason=stop_reason,
                )
            return types.SimpleNamespace(create=create)

    module = types.ModuleType("anthropic")
    module.Anthropic = _Client
    monkeypatch.setitem(sys.modules, "anthropic", module)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    return calls


def adds(report) -> list[str]:
    return [r.card for r in report.recommendations if r.action == "add"]


def cuts(report) -> list[str]:
    return [r.card for r in report.recommendations if r.action == "cut"]
