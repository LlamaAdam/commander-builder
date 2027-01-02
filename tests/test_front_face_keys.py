"""One card, two spellings (2027-01-01).

EDHREC and Moxfield name a double-faced card ``A // B``; a ``.dck`` names
it ``A``. Every deck-versus-reference comparison must use
``collection.match_key`` (the case-folded front face), or a card the deck
holds is offered as an add and ranked as a cut. Also here: lands and Sol
Ring are never "bubble" (easy-replacement) cards.

Real data only: the captured Moxfield reference decks for Hakbal and the
owner's Hakbal list (``tests/advisor_real_data.py``), and the captured
EDHREC card pages of ``edhrec_card_pages_fp021_2026-12-20.json.xz``.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from commander_builder import bubble_analysis as bubble
from commander_builder import build_assist as ba
from commander_builder import card_score
from commander_builder import edhrec_client
from commander_builder._advisor_bracket_peers import (
    _extract_main_cards_from_moxfield_json,
)
from commander_builder.collection import match_key
from tests import advisor_real_data as rd

pytestmark = pytest.mark.usefixtures(
    "offline_scryfall", "offline_edhrec", "offline_moxfield",
    "offline_game_changers",
)

FIXTURES = Path(__file__).parent / "fixtures"
V2 = "hakbal_v2_2026-12-27.dck"
DFC = "Hadana's Climb // Winged Temple of Orazca"
FRONT = "Hadana's Climb"


def _peer_corpus() -> bubble.ReferenceCorpus:
    corpus = bubble.build_reference_corpus(
        rd.HAKBAL, bracket=3, cache=False,
        fetch_decks=lambda commander, bracket, n: rd.hakbal_peer_decks(),
        fetch_average=lambda commander: [],
        fetch_salt=lambda: {},
        fetch_extra_lists=lambda commander, bracket, n: [],
        fetch_tournament_lists=lambda commander, bracket, n: [],
    )
    assert corpus is not None
    return corpus


def _context(monkeypatch, text):
    table = rd.install(monkeypatch)["records"]
    return card_score.deck_context(
        deck_text=text, lookup=lambda name: table.get(match_key(name)),
        combos=[], game_changers=[], salt_scores={})


# --- reference corpus -----------------------------------------------------

def test_reference_support_is_the_same_for_both_spellings():
    decks = rd.hakbal_peer_decks()
    running = sum(1 for d in decks
                  if DFC in _extract_main_cards_from_moxfield_json(d))
    assert running >= 1, "the captured references run the card"
    corpus = _peer_corpus()
    assert corpus.n_decks >= bubble.MIN_REFERENCE_DECKS
    assert corpus.support(FRONT) == corpus.support(DFC) == (
        running / corpus.n_decks)
    assert corpus.support(FRONT) > 0.0


def test_a_held_double_faced_card_is_not_its_own_replacement():
    corpus = _peer_corpus()
    offered = corpus.replacement_pool(frozenset(), min_support=0.0)
    assert DFC in offered
    held = corpus.replacement_pool(frozenset({match_key(FRONT)}),
                                   min_support=0.0)
    assert DFC not in held and FRONT not in held


def test_a_corpus_cached_with_full_name_keys_is_rekeyed_on_load():
    old_key = DFC.lower()
    payload = {
        "commander": rd.HAKBAL, "bracket": 3,
        "decks": [[old_key, "sol ring"]] * bubble.MIN_REFERENCE_DECKS,
        "display_names": {old_key: DFC, "sol ring": "Sol Ring"},
        "average_deck": [old_key], "salt_map": {old_key: 1.5},
    }
    corpus = bubble.ReferenceCorpus.from_dict(payload)
    assert corpus.support(FRONT) == 1.0
    assert corpus.in_average_deck(FRONT)
    assert corpus.display_names[match_key(FRONT)] == DFC
    # written back out and read again: unchanged
    again = bubble.ReferenceCorpus.from_dict(corpus.to_dict())
    assert again.deck_card_keys == corpus.deck_card_keys


# --- bubble cards ---------------------------------------------------------

def test_bubble_cards_are_never_lands_or_sol_ring(monkeypatch):
    """Every card scored as the weakest possible cut: the list may then
    hold any spell, but never a land (basic or not) and never Sol Ring."""
    text = rd.deck_text(V2)
    ctx = _context(monkeypatch, text)
    assert "Sol Ring" in ctx.deck_cards and "Forest" in ctx.deck_cards
    weakest = lambda card, _ctx: SimpleNamespace(score=100.0, blocked=False)

    found = bubble.find_bubble_cards(
        ctx=ctx, corpus=None, cutter=weakest, max_results=500)

    names = [b.card for b in found]
    assert names and len(names) == len(set(names))
    assert "Sol Ring" not in names
    records = rd.card_records()
    lands = [n for n in names
             if "Land" in records[match_key(n)]["type_line"].split("//")[0]]
    assert lands == []
    assert "Counterspell" in names


def test_two_printings_of_a_basic_are_one_card(monkeypatch):
    text = rd.deck_text(V2).replace(
        "[Main]\n", "[Main]\n3 Forest|J25|95\n3 Forest|LCC|999\n", 1)
    ctx = _context(monkeypatch, text)
    weakest = lambda card, _ctx: SimpleNamespace(score=100.0, blocked=False)
    names = [b.card for b in bubble.find_bubble_cards(
        ctx=ctx, corpus=None, cutter=weakest, max_results=500)]
    assert len(names) == len(set(names)) and "Forest" not in names


def test_sol_ring_cut_is_blocked_by_the_card_score_rails(monkeypatch):
    ctx = _context(monkeypatch, rd.deck_text(V2))
    scored = card_score.cut_score("Sol Ring", ctx)
    assert scored.blocked and "Sol Ring is never cut" in scored.block_reason
    assert "Sol Ring" not in card_score.cut_order(list(ctx.deck_cards), ctx)


def test_verdict_trim_ranks_bubble_cuts_by_front_face():
    from commander_builder._advisor_models import (
        AdviceReport, SwapRecommendation)
    report = AdviceReport(
        deck_filename="x.dck", deck_id=None, bracket=3,
        recommendations=[
            SwapRecommendation("Counterspell", "cut", "r"),
            SwapRecommendation(FRONT, "cut", "r"),
        ])
    out = bubble.apply_verdict_to_report(
        report, ctx=SimpleNamespace(),
        score_fn=lambda **kw: {"verdict": "keep", "change_budget": [0, 1]},
        bubble_fn=lambda **kw: [{"card": DFC}])
    assert [r.card for r in out.recommendations] == [FRONT]


# --- card score -----------------------------------------------------------

def test_singleton_gate_sees_a_held_double_faced_card(monkeypatch):
    text = rd.deck_text(V2).replace("[Main]\n", f"[Main]\n1 {FRONT}\n", 1)
    ctx = _context(monkeypatch, text)
    held = card_score.score_card(DFC, ctx)
    assert held.total == 0.0
    assert any(g.name == "singleton" and not g.passed for g in held.gates)
    fresh = card_score.score_card(DFC, _context(monkeypatch, rd.deck_text(V2)))
    assert fresh.total > 0.0


def test_protect_line_matches_a_differently_spelled_name(monkeypatch):
    text = rd.with_metadata(rd.deck_text(V2), "Protect=COUNTERSPELL // x")
    ctx = _context(monkeypatch, text)
    assert card_score.cut_score("Counterspell", ctx).blocked


# --- build_assist ---------------------------------------------------------

@pytest.fixture(scope="module")
def bundle():
    return ba.load_bundle(FIXTURES / "edhrec_card_pages_fp021_2026-12-20.json.xz")


def _pages_listing(bundle, full_name, limit=12):
    """Captured card pages (pick name -> CardPage) that list ``full_name``."""
    out = {}
    for key, payload in bundle.items():
        if not key.startswith("cards/"):
            continue
        page = edhrec_client.card_page_from_payload(
            key.split("/", 1)[1], key.split("/", 1)[1], payload)
        if full_name.lower() in page.co_cards():
            out[page.card_name] = page
        if len(out) >= limit:
            break
    return out


def test_build_assist_does_not_offer_or_cut_a_held_double_faced_card(bundle):
    full, front = "Dusk // Dawn", "Dusk"
    pages = _pages_listing(bundle, full)
    assert len(pages) >= 3
    fetch_commander, _fetch_card = ba.bundle_sources(bundle)
    commander_page = fetch_commander("Trostani, Selesnya's Voice")
    picks = list(pages)

    wanted = ba.score_adds(commander_page, pages, picks,
                           off_page_ok=lambda name: True)
    assert full in {r.name for r in wanted}, "offered when the deck lacks it"

    held = ba.score_adds(commander_page, pages, picks + [front],
                         off_page_ok=lambda name: True)
    assert full not in {r.name for r in held}

    cut = next(r for r in ba.score_cuts(commander_page, pages,
                                        picks + [front])
               if r.name == front)
    assert cut.fit_pct > 0.0 and cut.support == len(pages)


def test_build_assist_never_lists_sol_ring_as_a_cut(bundle):
    pages = _pages_listing(bundle, "Sol Ring", limit=4)
    cuts = ba.score_cuts(None, pages, list(pages) + ["Sol Ring"])
    assert "Sol Ring" not in {r.name for r in cuts}
    assert len(cuts) == len(pages)


# --- web average-deck preview ---------------------------------------------

def test_average_deck_preview_sees_a_held_double_faced_card():
    from commander_builder.web.deck_insights import (
        project_average_deck_preview)
    sample = edhrec_client.AverageDeck(
        commander_name=rd.HAKBAL, slug="hakbal", url="",
        bracket_slug="upgraded", budget_slug=None,
        cards=[edhrec_client.CardEntry(DFC),
               edhrec_client.CardEntry("Counterspell"),
               edhrec_client.CardEntry("Beast Within")])
    deck = f"[Commander]\n1 {rd.HAKBAL}\n[Main]\n1 {FRONT}|XLN|1\n1 counterspell\n"
    preview = project_average_deck_preview(sample, {}, deck)
    assert [c["in_user_deck"] for c in preview["cards"]] == [True, True, False]
