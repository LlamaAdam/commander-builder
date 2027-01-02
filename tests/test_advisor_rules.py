"""The owner's standing rules, enforced in code on every advice source
(2027-01-01), and the advisor's handling of a bad LLM reply.

* never suggest cutting Sol Ring; a land is never a cut candidate;
* never add a card already in the deck; never add and cut the same card;
* a ``Protect=`` card is never cut (card score on or off);
* a truncated or malformed LLM reply falls back with a visible reason;
* all output is plain ASCII.

Real data throughout (``tests/advisor_real_data.py``): the owner's Hakbal
lists, the captured Hakbal and Krenko EDHREC pages, the captured Moxfield
reference decks and Scryfall records for every card they name.
"""

import json

import pytest

from commander_builder import _advisor_heuristic as heuristic
from commander_builder import improvement_advisor as ia
from commander_builder._advisor_bracket_peers import (
    _bracket_peers_recommendations,
)
from commander_builder._advisor_filters import (
    _filter_for_deck_rules,
    _keep_pairs_aligned,
    protected_keys,
)
from commander_builder._advisor_models import SwapRecommendation
from commander_builder._llm_json import LLMJsonError, ascii_fold, string_list
from commander_builder.edhrec_client import CommanderPage
from tests import advisor_real_data as rd

pytestmark = [
    pytest.mark.slow,
    pytest.mark.usefixtures(
        "offline_scryfall", "offline_edhrec", "offline_moxfield",
        "offline_game_changers",
    ),
]

ORIGINAL = "hakbal_original_2026-12-27.dck"
V2 = "hakbal_v2_2026-12-27.dck"
DECK_NAME = "[USER] Hakbal of the Surging Soul [B3].dck"


def _setup(monkeypatch, tmp_path, fixture=ORIGINAL, *, text=None, **kwargs):
    kwargs.setdefault("commander_page", rd.hakbal_page())
    installed = rd.install(monkeypatch, **kwargs)
    deck_dir = tmp_path / "decks"
    deck = rd.write_deck(deck_dir, DECK_NAME,
                         text if text is not None else rd.deck_text(fixture))
    return deck, deck_dir, installed


def _advise(deck, deck_dir, **kwargs):
    return ia.advise(deck, 3, deck_dir=deck_dir,
                     match_dir=deck_dir / "_matches", **kwargs)


def _refused(report) -> dict:
    return {(s["action"], s["card"]): s["reason"]
            for s in report.skipped_for_rules}


# --- model output is validated, not trusted -------------------------------

def test_llm_cuts_and_adds_are_checked_against_the_rules(
        monkeypatch, tmp_path):
    text = rd.with_metadata(rd.deck_text(ORIGINAL), "Protect=Swan Song")
    deck, deck_dir, _ = _setup(monkeypatch, tmp_path, text=text)
    rd.llm_reply(monkeypatch, {
        "rationale": "r",
        "added": [
            "Counterspell",          # already in the deck
            "Quandrix Command",      # fine
            "Mana Leak",             # also cut below
        ],
        "removed": [
            "Sol Ring",              # never cut
            "Breeding Pool",         # a land
            "Forest",                # a basic land
            "Swan Song",             # Protect=
            "Growth Spiral",         # not in the deck
            "Mana Leak",             # also added above
            "Veil of Summer",        # fine
            "Veil of Summer",        # twice
        ],
    })
    report = _advise(deck, deck_dir, source="claude")

    assert report.source == "claude"
    assert rd.cuts(report) == ["Veil of Summer"]
    from_model = [r.card for r in report.recommendations
                  if r.action == "add" and r.evidence.get("source") == "claude"]
    assert from_model == ["Quandrix Command"]
    refused = _refused(report)
    assert refused[("cut", "Sol Ring")].startswith("Sol Ring is never cut")
    assert refused[("cut", "Breeding Pool")] == "lands are never cut candidates"
    assert refused[("cut", "Forest")] == "lands are never cut candidates"
    assert refused[("cut", "Swan Song")] == (
        "protected by Protect= in the deck file")
    assert refused[("cut", "Growth Spiral")] == (
        "not in the deck, so it cannot be cut")
    assert refused[("add", "Counterspell")] == "already in the deck"
    assert refused[("add", "Mana Leak")] == "already in the deck"
    assert refused[("cut", "Mana Leak")] == "suggested as both an add and a cut"

    # Nothing refused reaches the manifest or the web page's proposed deck.
    manifest = report.to_manifest()
    assert manifest["removed"] == ["Veil of Summer"]
    assert "Counterspell" not in manifest["added"]
    from commander_builder.web.deck_text_ops import _apply_swaps_to_dck
    proposed, _adds, removed, _kept = _apply_swaps_to_dck(
        text, report.recommendations)
    assert removed == ["Veil of Summer"]
    for kept_card in ("Sol Ring", "Breeding Pool", "Swan Song", "Mana Leak"):
        assert f"1 {kept_card}" in proposed
    # ... and the report says what was refused.
    printed = ia._format_report_text(report)
    assert "Refused by the deck rules (8):" in printed
    assert "x cut Sol Ring  (Sol Ring is never cut" in printed
    assert printed.isascii()


def test_dropping_one_side_of_a_pair_keeps_the_other_pairs_in_line(
        monkeypatch, tmp_path):
    """The model pairs add i with cut i. Its first cut is Sol Ring
    (refused); its second and third pairs must still be applied as
    written, and the orphaned first add goes after them."""
    deck, deck_dir, _ = _setup(monkeypatch, tmp_path)
    rd.llm_reply(monkeypatch, {
        "rationale": "r",
        "added": ["Quandrix Command", "Growth Spiral", "Beast Within"],
        "removed": ["Sol Ring", "Mana Leak", "Veil of Summer"],
        "swaps": [{"card_in": "Growth Spiral", "card_out": "Mana Leak",
                   "role": "draw", "checklist": {"confidence": "High"}}],
    })
    report = _advise(deck, deck_dir, source="claude")
    assert rd.adds(report)[:3] == [
        "Growth Spiral", "Beast Within", "Quandrix Command"]
    assert rd.cuts(report) == ["Mana Leak", "Veil of Summer"]
    spiral = next(r for r in report.recommendations
                  if r.card == "Growth Spiral")
    assert spiral.evidence["checklist"]["card_out"] == "Mana Leak"

    from commander_builder.web.deck_text_ops import _apply_swaps_to_dck
    _t, applied_adds, applied_cuts, _k = _apply_swaps_to_dck(
        rd.deck_text(ORIGINAL), report.recommendations)
    assert list(zip(applied_adds, applied_cuts)) == [
        ("Growth Spiral", "Mana Leak"), ("Beast Within", "Veil of Summer")]


def test_pair_alignment_leaves_other_sources_alone():
    recs = [SwapRecommendation("A", "add", "r"),
            SwapRecommendation("X", "cut", "r"),
            SwapRecommendation("B", "add", "r")]
    assert _keep_pairs_aligned(recs) is recs


def test_rule_filter_covers_heuristic_and_peer_shaped_recs(monkeypatch):
    rd.install(monkeypatch)
    main = ["Sol Ring", "Command Tower", "Counterspell", "Mana Leak"]
    recs = [
        SwapRecommendation("Sol Ring", "cut", "r", {"source": "bracket_peers"}),
        SwapRecommendation("Command Tower", "cut", "r", {"source": "x"}),
        SwapRecommendation("Arcane Signet", "cut", "r", {"source": "x"}),
        SwapRecommendation("Mana Leak", "cut", "r", {"source": "x"}),
        SwapRecommendation("Forest", "add", "r", {"source": "manabase"}),
        SwapRecommendation("counterspell", "add", "r", {"source": "x"}),
        SwapRecommendation(rd.HAKBAL, "add", "r", {"source": "x"}),
    ]
    kept, dropped = _filter_for_deck_rules(
        recs, main + ["Forest"], [rd.HAKBAL], "")
    assert [(r.action, r.card) for r in kept] == [
        ("cut", "Mana Leak"), ("add", "Forest")]   # a basic may be added again
    assert {d["card"] for d in dropped} == {
        "Sol Ring", "Command Tower", "Arcane Signet", "counterspell",
        rd.HAKBAL}
    assert all(set(d) == {"card", "action", "reason", "source"}
               for d in dropped)


def test_protect_lines_in_both_spellings():
    text = ('[metadata]\nProtect=Krenko, Mob Boss\n'
            'Protect="Sol Ring", "Mana Leak"\nProtect=Jeska\u2019s Will\n')
    assert protected_keys(text) == {
        "krenko, mob boss", "sol ring", "mana leak", "jeska's will"}
    assert protected_keys("") == set()


# --- a bad reply falls back, loudly ---------------------------------------

TRUNCATED = (
    '{"rationale":"why","added":["Quandrix Command","Growth Spiral"],'
    '"removed":["Mana Leak","Veil of Summer"],"swaps":[{"card_in":'
    '"Quandrix Command","card_out":"Mana Leak","role":"r","checklist":'
    '{"confidence":"High"}},{"card_in":"Growth Spiral","card_out":"Veil')


@pytest.mark.parametrize("reply, stop_reason, needle", [
    (TRUNCATED, None, "no list under 'added'"),
    ('{"rationale":"w","added":["Quandrix Command"],"removed":["Mana Leak"]}',
     "max_tokens", "cut off at max_tokens"),
    ('{"rationale":"w","added":"Rhystic Study","removed":[]}', None,
     "no list under 'added'"),
    ('{"rationale":"w","added":["Quandrix Command"]}', None,
     "no list under 'removed'"),
    ('{"rationale":"w","added":null,"removed":null}', None,
     "no list under 'added'"),
    ("The deck looks fine to me.", None, "could not extract a JSON object"),
])
def test_bad_llm_reply_falls_back_with_a_visible_reason(
        monkeypatch, tmp_path, capsys, reply, stop_reason, needle):
    deck, deck_dir, _ = _setup(monkeypatch, tmp_path)
    rd.llm_reply(monkeypatch, reply, stop_reason=stop_reason)

    report = _advise(deck, deck_dir, source="claude")

    assert report.source == "heuristic"
    assert report.fallback_reason and needle in report.fallback_reason
    assert "LLMJsonError" in report.fallback_reason
    assert "falling back to heuristic" in capsys.readouterr().out
    assert not [r for r in report.recommendations
                if r.evidence.get("source") == "claude"]
    assert rd.adds(report) and rd.cuts(report)      # real heuristic advice
    assert not [c for c in rd.adds(report) + rd.cuts(report) if len(c) == 1]


def test_reply_entries_that_are_not_strings_are_dropped(monkeypatch, tmp_path):
    deck, deck_dir, _ = _setup(monkeypatch, tmp_path)
    rd.llm_reply(monkeypatch, {
        "rationale": "r",
        "added": [{"name": "Growth Spiral"}, "Quandrix Command", 7, "  "],
        "removed": ["Mana Leak", None],
    })
    report = _advise(deck, deck_dir, source="claude")
    assert report.source == "claude"
    from_model = [r.card for r in report.recommendations
                  if r.evidence.get("source") == "claude"]
    assert from_model == ["Quandrix Command", "Mana Leak"]


def test_string_list_helper():
    assert string_list([" A ", "", 3, "B"], context="c", key="k") == ["A", "B"]
    for bad in ("Rhystic Study", None, {"a": 1}, 4):
        with pytest.raises(LLMJsonError):
            string_list(bad, context="c", key="added")


def test_llm_source_works_when_edhrec_has_no_page(monkeypatch, tmp_path):
    """An unknown commander used to raise AttributeError before the model
    was called. The request now goes out with empty EDHREC signals."""
    deck, deck_dir, _ = _setup(monkeypatch, tmp_path, commander_page=None,
                               peer_decks=rd.hakbal_peer_decks())
    calls = rd.llm_reply(monkeypatch, {
        "rationale": "r", "added": ["Quandrix Command"],
        "removed": ["Mana Leak"]})
    report = _advise(deck, deck_dir, source="claude")
    assert report.source == "claude" and report.fallback_reason is None
    assert len(calls) == 1
    sent = json.loads(calls[0]["messages"][0]["content"])
    assert sent["edhrec_signals"] == {
        "commander": rd.HAKBAL, "deck_count": None,
        "top_cards": [], "high_synergy_cards": []}
    assert sent["bracket_peer_references"]["ref_count"] == len(
        rd.hakbal_peer_decks())
    assert rd.adds(report)[0] == "Quandrix Command"
    assert report.popular_missing == []


def test_model_prose_is_folded_to_ascii(monkeypatch, tmp_path):
    deck, deck_dir, _ = _setup(monkeypatch, tmp_path)
    rd.llm_reply(monkeypatch, {
        "rationale": "Add ramp \u2014 it\u2019s slow\u2026 \u201cfix\u201d it",
        "added": ["Growth Spiral"], "removed": ["Mana Leak"],
        "swaps": [{"card_in": "Growth Spiral", "card_out": "Mana Leak",
                   "role": "draw \u2192 draw",
                   "checklist": {"known_gaps": "none \u2013 yet",
                                 "confidence": "High"}}],
    })
    report = _advise(deck, deck_dir, source="claude")
    assert report.diagnosis.pattern_summary == (
        'Add ramp - it\'s slow... "fix" it')
    checklist = next(r for r in report.recommendations
                     if r.card == "Growth Spiral").evidence["checklist"]
    assert checklist["role"] == "draw -> draw"
    assert checklist["known_gaps"] == "none - yet"
    assert json.dumps(report.to_manifest(), ensure_ascii=False).isascii()
    assert ia._format_report_text(report).isascii()


def test_ascii_fold():
    assert ascii_fold("Lim-D\u00fbl\u2019s \u2014 \u00c6ther") == "Lim-Dul's - AEther"
    assert ascii_fold("\u6f22") == "?"
    assert ascii_fold(None) == "" and ascii_fold(5) == ""


# --- Protect= with card score off and on ----------------------------------

@pytest.mark.parametrize("card_score", ["", "1"])
def test_protected_card_is_never_cut(monkeypatch, tmp_path, card_score):
    deck, deck_dir, _ = _setup(monkeypatch, tmp_path)
    if card_score:
        monkeypatch.setenv("COMMANDER_BUILDER_CARD_SCORE", card_score)
    baseline = rd.cuts(_advise(deck, deck_dir))
    assert baseline, "the list has off-theme cards to cut"
    target = baseline[0]

    text = rd.with_metadata(rd.deck_text(ORIGINAL), f"Protect={target}")
    rd.write_deck(deck_dir, DECK_NAME, text)
    report = _advise(deck, deck_dir)

    assert target not in rd.cuts(report)
    from commander_builder.web.deck_text_ops import _apply_swaps_to_dck
    proposed, _a, removed, _k = _apply_swaps_to_dck(
        text, report.recommendations)
    assert target not in removed and f"1 {target}" in proposed


def test_protected_card_takes_no_cut_slot():
    page = rd.hakbal_page()
    main = set(ia.dck_utils.main_card_names(rd.deck_text(ORIGINAL)))
    plain = [r.card for r in heuristic._heuristic_swap_recommendations(
        main, page, cut_limit=2) if r.action == "cut"]
    text = rd.with_metadata(rd.deck_text(ORIGINAL), f"Protect={plain[0]}")
    guarded = [r.card for r in heuristic._heuristic_swap_recommendations(
        main, page, cut_limit=2, deck_text=text) if r.action == "cut"]
    assert len(plain) == len(guarded) == 2
    assert plain[0] not in guarded and plain[1] == guarded[0]


def test_heuristic_never_cuts_sol_ring_or_a_land_on_real_data(
        monkeypatch, tmp_path):
    deck, deck_dir, installed = _setup(monkeypatch, tmp_path,
                                       peer_decks=rd.hakbal_peer_decks())
    records = installed["records"]
    for source in ("heuristic", "bracket_peers"):
        for cut in rd.cuts(_advise(deck, deck_dir, source=source)):
            assert cut != "Sol Ring"
            assert "Land" not in records[cut.lower()]["type_line"]


def test_cut_limit_zero_means_no_cuts():
    main = set(ia.dck_utils.main_card_names(rd.deck_text(ORIGINAL)))
    recs = heuristic._heuristic_swap_recommendations(
        main, rd.hakbal_page(), cut_limit=0)
    assert [r for r in recs if r.action == "cut"] == []
    assert [r for r in recs if r.action == "add"]


# --- weak signal produces no cuts -----------------------------------------

def test_empty_commander_page_plus_another_page_gives_no_cuts():
    """A commander page that came back empty (a 200-OK challenge page)
    used to borrow its cut signal from whatever tag page was merged in."""
    main = set(ia.dck_utils.main_card_names(rd.deck_text(ORIGINAL)))
    empty = CommanderPage(commander_name=rd.HAKBAL, slug="hakbal", fetched_at="")
    other = rd.hakbal_page()      # stands in for a merfolk tag page
    assert len(other.all_known_cards()) >= heuristic.MIN_EDHREC_SIGNAL_FOR_CUTS
    recs = heuristic._heuristic_swap_recommendations(
        main, empty, tag_pages=[other])
    assert [r for r in recs if r.action == "cut"] == []
    # with the commander page itself present, the same deck does get cuts
    assert [r for r in heuristic._heuristic_swap_recommendations(main, other)
            if r.action == "cut"]


def test_one_reference_deck_is_not_enough_for_bracket_peers(
        monkeypatch, tmp_path, capsys):
    peers = rd.hakbal_peer_decks()
    deck, deck_dir, _ = _setup(monkeypatch, tmp_path, peer_decks=peers[:1])
    main = set(ia.dck_utils.main_card_names(rd.deck_text(ORIGINAL)))
    assert _bracket_peers_recommendations(rd.HAKBAL, 3, main) == ([], 1)

    report = _advise(deck, deck_dir, source="bracket_peers")
    assert report.source == "heuristic"
    assert "1 usable bracket-peer reference deck(s) gave no recommendations" \
        in report.fallback_reason
    assert not [r for r in report.recommendations
                if "absent from all" in r.reason]


def test_references_without_card_lists_are_not_counted(monkeypatch, tmp_path):
    hollow = [{"publicId": d.get("publicId"), "name": d.get("name"),
               "boards": {}} for d in rd.hakbal_peer_decks()]
    deck, deck_dir, _ = _setup(monkeypatch, tmp_path, peer_decks=hollow)
    main = set(ia.dck_utils.main_card_names(rd.deck_text(ORIGINAL)))
    assert _bracket_peers_recommendations(rd.HAKBAL, 3, main) == ([], 0)
    report = _advise(deck, deck_dir, source="bracket_peers")
    assert report.source == "heuristic"
    assert "no bracket-peer references found" in report.fallback_reason


def test_two_real_references_still_advise(monkeypatch):
    rd.install(monkeypatch, peer_decks=rd.hakbal_peer_decks()[:2])
    main = set(ia.dck_utils.main_card_names(rd.deck_text(ORIGINAL)))
    recs, refs = _bracket_peers_recommendations(rd.HAKBAL, 3, main)
    assert refs == 2 and [r for r in recs if r.action == "add"]


# --- partner pairs --------------------------------------------------------

PAIR = [rd.HAKBAL, "Kopala, Warden of Waves"]


def test_pair_page_is_asked_for_first_and_keeps_a_real_commander_name(
        monkeypatch, tmp_path):
    text = rd.with_commanders(rd.deck_text(V2), PAIR)
    seen = []

    def pages(name):
        seen.append(name)
        if name == "kopala-warden-of-waves-hakbal-of-the-surging-soul":
            import dataclasses
            return dataclasses.replace(rd.hakbal_page(), commander_name=name)
        return None

    deck, deck_dir, _ = _setup(monkeypatch, tmp_path, text=text,
                               commander_page=pages)
    report = _advise(deck, deck_dir)
    assert seen == ["hakbal-of-the-surging-soul-kopala-warden-of-waves",
                    "kopala-warden-of-waves-hakbal-of-the-surging-soul"]
    assert report.edhrec_page_scope == "pair"
    assert report.popular_missing     # read from the pair's page
    page, scope, source = ia._fetch_page_for_commanders(PAIR)
    assert page.commander_name == rd.HAKBAL and scope == "pair"
    assert source == "kopala-warden-of-waves-hakbal-of-the-surging-soul"


def test_pair_falls_back_to_the_first_commanders_page(monkeypatch, tmp_path):
    text = rd.with_commanders(rd.deck_text(V2), PAIR)
    deck, deck_dir, installed = _setup(
        monkeypatch, tmp_path, text=text,
        commander_page=lambda n: rd.hakbal_page() if n == rd.HAKBAL else None)
    report = _advise(deck, deck_dir)
    assert installed["requested_pages"][-1] == rd.HAKBAL
    assert len(installed["requested_pages"]) == 3     # asked once each
    assert report.edhrec_page_scope == "solo (no EDHREC page for the pair)"
    assert report.popular_missing


def test_single_commander_asks_for_its_own_page_once(monkeypatch, tmp_path):
    deck, deck_dir, installed = _setup(monkeypatch, tmp_path,
                                       commander_page=None)
    report = _advise(deck, deck_dir)
    assert installed["requested_pages"] == [rd.HAKBAL]
    assert report.edhrec_page_scope == "solo"
    assert report.recommendations == [] or not rd.cuts(report)


def test_card_score_context_knows_both_commanders(monkeypatch):
    """Hakbal (green-blue) beside Krenko (red): a red card from Krenko's
    own page must not be gated out as off-colour."""
    from commander_builder import card_score
    installed = rd.install(monkeypatch)
    records = installed["records"]
    assert records["goblin chieftain"]["color_identity"] == ["R"]
    main = set(ia.dck_utils.main_card_names(rd.deck_text(V2)))
    text = rd.with_commanders(rd.deck_text(V2), [rd.HAKBAL, rd.KRENKO])

    alone = heuristic._card_score_context(
        main, rd.hakbal_page(), None, deck_text=rd.deck_text(V2))
    both = heuristic._card_score_context(
        main, rd.hakbal_page(), None, deck_text=text,
        commander_names=[rd.HAKBAL, rd.KRENKO])

    assert card_score.score_card("Goblin Chieftain", alone).total == 0.0
    assert card_score.score_card("Goblin Chieftain", both).total > 0.0


def test_average_deck_entries_are_scored_as_unmeasured(monkeypatch):
    """EDHREC's average deck gives names only; 0.0 / 0.0 there means "no
    figure", and must reach the scorer as None."""
    from commander_builder import card_score
    seen = {}

    def fake_score(card, ctx, **kwargs):
        seen[card] = kwargs
        return card_score.CardScore(card=card, total=1.0, base=1.0,
                                    components={})

    monkeypatch.setattr(card_score, "score_card", fake_score)
    for source, inclusion, synergy in [
            ("edhrec.average_deck", 0.0, 0.0),
            ("edhrec.top_cards", 66.9, 12.0),
            ("edhrec.tag_top_cards", 0.0, 0.0)]:
        rec = SwapRecommendation(source, "add", "r", {
            "source": source, "inclusion_pct": inclusion,
            "synergy_pct": synergy, "role": "removal"})
        heuristic._score_add(rec, ctx=None)
    assert seen["edhrec.average_deck"]["inclusion_pct"] is None
    assert seen["edhrec.average_deck"]["synergy_pct"] is None
    assert seen["edhrec.tag_top_cards"]["synergy_pct"] is None
    assert seen["edhrec.top_cards"]["inclusion_pct"] == 66.9
    assert seen["edhrec.top_cards"]["synergy_pct"] == 12.0


def test_average_deck_basics_are_not_suggested(monkeypatch):
    """The sample deck lists its basics; they are not card suggestions."""
    from commander_builder.edhrec_client import AverageDeck, CardEntry
    rd.install(monkeypatch)
    names = sorted(set(ia.dck_utils.main_card_names(rd.deck_text(V2))))
    assert "Forest" in names and "Island" in names
    sample = AverageDeck(
        commander_name=rd.HAKBAL, slug="hakbal", url="",
        bracket_slug="upgraded", budget_slug=None,
        cards=[CardEntry(n) for n in names])
    recs = heuristic._heuristic_swap_recommendations(
        {"Sol Ring"}, rd.hakbal_page(), average_deck=sample, cut_limit=0)
    added = {r.card for r in recs if r.action == "add"}
    assert not {"Forest", "Island"} & added
    assert "Counterspell" in added      # the sample deck's spells still are


# --- the CLI reads the deck it was given ----------------------------------

def test_cli_with_a_bare_filename_prints_the_deck_header(
        monkeypatch, tmp_path, capsys):
    deck, deck_dir, _ = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(ia, "DECK_DIR", deck_dir)
    monkeypatch.setattr(ia, "MATCH_DIR", deck_dir / "_matches")

    assert ia.main(["--user", DECK_NAME, "--bracket", "3",
                    "--mode", "auto"]) == 0

    out = capsys.readouterr().out
    assert "Health grade: " in out
    assert "Estimated bracket: " in out
    assert "auto mode: " in out
    assert "health score unavailable" not in out
    assert out.isascii()
