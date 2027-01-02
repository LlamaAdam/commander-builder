"""FP-021 build assist, pinned on REAL EDHREC pages.

Every page here comes from tests/fixtures/edhrec_card_pages_fp021_2026-12-20
.json.xz: 218 card pages and 3 commander pages captured verbatim through the
CI capture lane and trimmed (keys dropped, no value changed) by
scripts/trim_edhrec_pages.py. The decks are the real lists already in the
repo. Nothing in EDHREC's shape is hand-written.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from commander_builder import build_assist as ba
from commander_builder import cli, edhrec_client as e

FIXTURES = Path(__file__).parent / "fixtures"
BUNDLE = FIXTURES / "edhrec_card_pages_fp021_2026-12-20.json.xz"
MIKU = FIXTURES / "miku_current_2026-12-19.dck"
MIKU_BATCH1 = FIXTURES / "miku_batch1_2026-12-19.dck"
MUXUS = FIXTURES / "e2e_walkthrough_muxus.dck"
EZURI = FIXTURES / "e2e_walkthrough_green.dck"
TROSTANI_REF = (Path(__file__).parents[1] / "sims" / "miku"
                / "[REF] Trostani Big Token Target [B3].dck")
CORPUS = [MUXUS, EZURI, MIKU, MIKU_BATCH1, TROSTANI_REF]


@pytest.fixture(scope="module")
def pages():
    return ba.load_bundle(BUNDLE)


@pytest.fixture(scope="module")
def krenko(pages):
    return e.card_page_from_payload("Krenko, Mob Boss", "krenko-mob-boss",
                                    pages["cards/krenko-mob-boss"])


def _no_oracle(_name):
    return False


# --------------------------------------------------------------------------- #
# The captured shape, and the parser on it
# --------------------------------------------------------------------------- #
def test_bundle_holds_the_captured_pages(pages):
    cards = [k for k in pages if k.startswith("cards/")]
    assert len(cards) == 218
    assert {k for k in pages if k.startswith("commanders/")} == {
        "commanders/muxus-goblin-grandee", "commanders/ezuri-renegade-leader",
        "commanders/trostani-selesnyas-voice"}


def test_card_page_shape_as_served(pages):
    json_dict = pages["cards/krenko-mob-boss"]["container"]["json_dict"]
    tags = [cl["tag"] for cl in json_dict["cardlists"]]
    assert {"topcommanders", "newcommanders", "creatures", "lands", "highliftcards"} <= set(tags)
    views = [cv for cl in json_dict["cardlists"] for cv in cl["cardviews"]]
    assert all({"name", "num_decks", "potential_decks"} <= set(cv) for cv in views)
    assert all("inclusion" not in cv for cv in views)
    assert json_dict["card"]["type_line"] == "Legendary Creature — Goblin Warrior"


def test_parser_keeps_co_cards_and_drops_commander_lists(pages, krenko):
    assert krenko.card_name == "Krenko, Mob Boss"
    assert krenko.deck_count == pages["cards/krenko-mob-boss"]["container"]["json_dict"]["card"]["num_decks"]
    assert "Top Commanders" not in krenko.lists and "New Commanders" not in krenko.lists
    co = krenko.co_cards()
    assert len(co) > 400
    # Zada is a COMMANDER that runs Krenko, listed under Top Commanders: its
    # counts are not "decks holding both cards", so it is not a co-card.
    assert "zada, hedron grinder" not in co


def test_conditional_inclusion_is_num_over_potential(pages, krenko):
    cv = next(cv for cl in pages["cards/krenko-mob-boss"]["container"]["json_dict"]["cardlists"]
              for cv in cl["cardviews"] if cv["name"] == "Swords to Plowshares")
    got = e.conditional_inclusion(krenko, "swords to plowshares")
    assert got == pytest.approx(100.0 * cv["num_decks"] / cv["potential_decks"])
    # The potential differs per co-card (only the white-legal Krenko decks
    # count for Swords), which is why a mono-red card "recommends" it.
    assert cv["potential_decks"] < krenko.deck_count
    assert e.conditional_inclusion(krenko, "No Such Card") == 0.0


def test_card_page_lands_come_from_edhrec_headers(krenko):
    lands = krenko.land_names()
    assert "command tower" in lands and "sol ring" not in lands


def test_card_slug_matches_the_slugs_edhrec_served(pages):
    assert e.card_slug("Krenko, Mob Boss") == "krenko-mob-boss"
    assert e.card_slug("Emeria's Call // Emeria, Shattered Skyclave") == "emerias-call"
    assert "cards/emerias-call" in pages
    # every non-basic nonland card of the Miku list resolved to a captured page
    _, main = ba.read_deck(MIKU)
    hits = [n for n in main if f"cards/{e.card_slug(n)}" in pages]
    assert len(hits) == 61
    assert e.card_slug("Lim-Dûl's Vault") == "lim-duls-vault"


# --------------------------------------------------------------------------- #
# fetch_card_page: cache, politeness seam, no caching of an empty parse
# --------------------------------------------------------------------------- #
def test_fetch_card_page_uses_the_shared_fetch_and_caches(pages, tmp_path, monkeypatch):
    monkeypatch.setattr(e, "CACHE_DIR", tmp_path)
    calls = []

    def fake(path):
        calls.append(path)
        doc = pages.get(path)
        return (doc, 1234) if doc is not None else None

    monkeypatch.setattr(e, "_try_fetch_page_payload", fake)
    assert not e.card_page_is_cached("Krenko, Mob Boss")
    page = e.fetch_card_page("Krenko, Mob Boss")
    assert calls == ["cards/krenko-mob-boss"] and page.raw_size_bytes == 1234
    assert e.card_page_is_cached("Krenko, Mob Boss")
    again = e.fetch_card_page("Krenko, Mob Boss")
    assert calls == ["cards/krenko-mob-boss"]              # served from disk
    assert again.co_cards().keys() == page.co_cards().keys()
    assert again.type_line == page.type_line
    # the card cache does not collide with the commander cache for the slug
    assert (tmp_path / "cards" / "krenko-mob-boss.json").exists()
    assert not (tmp_path / "krenko-mob-boss.json").exists()


def test_fetch_card_page_missing_or_empty_is_none_and_uncached(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(e, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(e, "_try_fetch_page_payload", lambda path: None)
    assert e.fetch_card_page("Nonexistent Card") is None
    monkeypatch.setattr(e, "_try_fetch_page_payload", lambda path: ({"container": {}}, 10))
    assert e.fetch_card_page("Nonexistent Card") is None
    assert not e.card_page_is_cached("Nonexistent Card")
    assert "card page" in capsys.readouterr().err


def test_fetch_card_page_requests_the_json_card_url(monkeypatch, tmp_path, pages):
    monkeypatch.setattr(e, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(e.time, "sleep", lambda _s: None)
    urls = []

    def fake_get(url):
        urls.append(url)
        return json.dumps(pages["cards/soul-warden"])

    monkeypatch.setattr(e, "_http_get_text", fake_get)
    assert e.fetch_card_page("Soul Warden").card_name == "Soul Warden"
    assert urls == ["https://json.edhrec.com/pages/cards/soul-warden.json"]


# --------------------------------------------------------------------------- #
# The fetch budget (FP21-D3)
# --------------------------------------------------------------------------- #
def test_cap_limits_cold_fetches_and_counts_are_reported(pages):
    _, main = ba.read_deck(MIKU)
    _, fetch_card = ba.bundle_sources(pages)
    fetched = []

    def fetch(name):
        fetched.append(name)
        return fetch_card(name)

    lands = ba.commander_land_names(ba.bundle_sources(pages)[0]("Trostani, Selesnya's Voice"))
    got, report = ba.collect_card_pages(
        main, fetch=fetch, is_cached=lambda n: False, max_fetches=40,
        is_land=lambda n: n.lower() in lands)
    assert len(fetched) == 40 == report.fetched
    assert report.picks == 61 and len(report.skipped_cap) == 21 and report.cached == 0
    assert len(got) == 40
    assert "40 fetched this run (cap 40)" in report.line()
    assert "21 not fetched: cap reached" in report.line()
    assert ba.MAX_FETCHES_PER_SESSION == 40


def test_cached_pages_are_free_so_a_second_run_finishes(pages):
    _, main = ba.read_deck(MIKU)
    _, fetch_card = ba.bundle_sources(pages)
    warm: set[str] = set()

    def fetch(name):
        warm.add(name)
        return fetch_card(name)

    lands = ba.commander_land_names(ba.bundle_sources(pages)[0]("Trostani, Selesnya's Voice"))
    kwargs = dict(fetch=fetch, is_cached=lambda n: n in warm, max_fetches=40,
                  is_land=lambda n: n.lower() in lands)
    ba.collect_card_pages(main, **kwargs)
    got, report = ba.collect_card_pages(main, **kwargs)
    assert report.cached == 40 and report.fetched == 21 and not report.skipped_cap
    assert len(got) == 61


def test_a_land_is_dropped_by_its_own_page_type_line():
    land = e.CardPage("Command Tower", "command-tower", "", type_line="Land",
                      lists={"Creatures": [e.CardEntry("Llanowar Elves", 50.0)]})
    got, report = ba.collect_card_pages(
        ["Command Tower", "Forest"], fetch=lambda n: land, is_cached=lambda n: True)
    assert got == {} and report.picks == 0 and report.cached == 0


def test_cli_rejects_a_fetch_budget_over_the_cap(capsys):
    with pytest.raises(SystemExit):
        ba.main([str(MIKU), "--max-fetches", "41"])
    assert "--max-fetches must be 0..40" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# Scoring on the real Miku list
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def miku(pages):
    return ba.recommend(MIKU, pages=pages, role_of=None, is_land=_no_oracle)


def test_fit_is_the_mean_conditional_inclusion_over_the_picks(pages, miku):
    _, fetch_card = ba.bundle_sources(pages)
    _, main = ba.read_deck(MIKU)
    picks = [n for n in main if f"cards/{e.card_slug(n)}" in pages]
    assert miku["fetch"].picks == 61 and miku["fetch"].cached == 61
    assert not miku["fetch"].missing
    rec = next(r for r in miku["adds"] if r.name == "Essence Warden")
    shares = [e.conditional_inclusion(fetch_card(p), "Essence Warden") for p in picks]
    assert rec.picks == 61
    assert rec.fit_pct == pytest.approx(sum(shares) / 61)
    assert rec.support == sum(1 for s in shares if s > 0)
    assert 0.0 < rec.fit_pct < 100.0
    # the supporters are the picks with the highest share, named with it
    assert rec.supporters[0][1] == pytest.approx(max(shares))
    assert rec.supporters[0][0] in picks


def test_adds_exclude_the_deck_the_commander_and_lands(miku):
    _, main = ba.read_deck(MIKU)
    owned = {n.lower() for n in main} | {"trostani, selesnya's voice"}
    names = {r.name.lower() for r in miku["adds"]}
    assert not names & owned
    assert "command tower" not in names and not any(r.is_land for r in miku["adds"])


def test_lands_flag_admits_land_candidates(pages):
    with_lands = ba.recommend(MIKU, pages=pages, include_lands=True,
                              role_of=None, is_land=_no_oracle)
    assert any(r.is_land for r in with_lands["adds"])


def test_candidates_stay_on_the_commander_page_so_they_are_colour_legal(pages, miku):
    """Measured 2026-12-20: card pages report off-colour cards (the share is
    over decks where the card is legal). Counterspell reaches 41% fit for
    this green-white deck if every co-card is a candidate."""
    assert all(r.inclusion_pct is not None for r in miku["adds"])
    assert "Counterspell" not in {r.name for r in miku["adds"]}
    fetch_commander, fetch_card = ba.bundle_sources(pages)
    commanders, main = ba.read_deck(MIKU)
    card_pages = {n: fetch_card(n) for n in main if fetch_card(n)}
    opened = ba.score_adds(fetch_commander(commanders[0]), card_pages, main,
                           commander_names=commanders, off_page_ok=lambda n: True)
    counterspell = next(r for r in opened if r.name == "Counterspell")
    assert counterspell.fit_pct > 35 and counterspell.inclusion_pct is None


def test_fit_alone_ranks_generic_staples_first(miku):
    """The honest finding: by fit, the top of the list is what every deck in
    these colours runs. over_base says so (about x1)."""
    top = miku["adds"][:5]
    assert top[0].name == "Arcane Signet"
    assert top[0].over_base == pytest.approx(1.0, abs=0.1)
    assert all(r.over_base < 1.5 for r in top)


def test_specific_sort_surfaces_what_this_deck_wants_more_than_most(pages):
    result = ba.recommend(MIKU, pages=pages, sort="specific", role_of=None,
                          is_land=_no_oracle)
    top = result["adds"][:8]
    assert all(r.fit_pct >= ba.SPECIFIC_MIN_FIT_PCT for r in top)
    assert [r.over_base for r in top] == sorted((r.over_base for r in top), reverse=True)
    assert top[0].over_base > 10
    # the lifegain deck's missing "soul sisters"
    assert {"Essence Warden", "Soul's Attendant"} <= {r.name for r in top}
    assert "Arcane Signet" not in {r.name for r in top}
    with pytest.raises(ValueError):
        ba.sort_recs([], "score")


def test_cuts_score_each_card_against_the_other_picks_only(pages, miku):
    cuts = miku["cuts"]
    # 61 picks with pages; Sol Ring is one of them and is never a cut
    # candidate (the owner's standing rule), so 60 rows.
    assert len(cuts) == 60
    assert "Sol Ring" not in {r.name for r in cuts}
    assert [r.fit_pct for r in cuts] == sorted(r.fit_pct for r in cuts)
    assert all(r.picks == 60 for r in cuts)          # never against its own page
    # The two cards EDHREC has on no Trostani page (the swap-ledger capture
    # noted the same) are the ones nothing in the deck vouches for.
    assert {r.name for r in cuts[:2]} == {"Black Panther, Wakandan King", "Omnipresence"}
    assert cuts[0].fit_pct == 0.0 and cuts[0].support == 0


def test_render_text_shows_counts_units_and_sources(miku):
    text = ba.render_text(miku, top=5, cuts=3)
    assert "conditioned on 61 of 61 nonland cards" in text
    assert "0 fetched this run (cap 40)" in text
    assert "fit    = mean share" in text and "x base" in text and "incl" in text
    assert "Arcane Signet" in text and "%" in text
    assert text.count("\n") < 25


def test_no_commander_page_means_no_candidates_but_a_clear_message(pages):
    trimmed = {k: v for k, v in pages.items() if not k.startswith("commanders/")}
    result = ba.recommend(MIKU, pages=trimmed, role_of=None, is_land=_no_oracle)
    assert result["commander_page"] is False and result["adds"] == []
    assert "commander page unavailable" in ba.render_text(result)


# --------------------------------------------------------------------------- #
# G1 (FP21-D4): measured, on the real corpus in the repo
# --------------------------------------------------------------------------- #
def test_g1_on_the_repo_corpus(pages):
    report = ba.g1_report(CORPUS, pages)
    assert len(report["decks"]) == 5 and not report["skipped"]
    fit = report["verdict"]["fit"]
    assert (fit["differing"], fit["decks"], fit["passes"]) == (5, 5, True)
    assert fit["mean_shared_of_top_k"] == pytest.approx(3.0)
    assert [d["fit"]["shared"] for d in report["decks"].values()] == [7, 2, 2, 2, 2]
    specific = report["verdict"]["specific"]
    assert specific["passes"] and specific["mean_shared_of_top_k"] == pytest.approx(2.2)
    # both lists rank the same pool: every name is on the commander page
    fetch_commander, _ = ba.bundle_sources(pages)
    vocab = set(ba.commander_entries(fetch_commander("Muxus, Goblin Grandee")))
    d = report["decks"][MUXUS.name]
    assert {n.lower() for n in d["fit"]["top"] + d["top_by_inclusion"]} <= vocab
    text = ba.render_g1(report)
    assert "PASS" in text and "n = 5 decks: a small sample" in text


def test_g1_gate_arithmetic():
    same = {"fit": {"differs": False, "shared": 10}}
    diff = {"fit": {"differs": True, "shared": 4}}
    assert ba.g1_verdict({"a": same, "b": diff})["passes"] is True       # 1 of 2
    assert ba.g1_verdict({"a": same, "b": same, "c": diff})["passes"] is False
    assert ba.g1_verdict({})["passes"] is False


def test_fit_does_not_feed_the_heuristic_advisor():
    """FP21-D4: build-time only. The advisor modules must not import it."""
    src = Path(e.__file__).parent
    for module in ("_advisor_heuristic.py", "improvement_advisor.py", "improve.py"):
        assert "build_assist" not in (src / module).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_cli_offline_on_the_bundle(capsys):
    assert ba.main([str(MIKU), "--pages", str(BUNDLE), "--top", "3", "--cuts", "2"]) == 0
    out = capsys.readouterr().out
    assert "Build assist for miku_current_2026-12-19.dck" in out and "Arcane Signet" in out


def test_cli_json_and_g1(capsys):
    assert ba.main([str(MUXUS), "--pages", str(BUNDLE), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["commander"] == "Muxus, Goblin Grandee" and data["fetch"]["cap"] == 40
    assert {"name", "fit_pct", "over_base", "inclusion_pct", "lift", "support"} <= set(data["adds"][0])
    assert ba.main(["--g1", str(MUXUS), str(EZURI), "--pages", str(BUNDLE)]) == 0
    assert "lists differ in 2 of 2 decks" in capsys.readouterr().out


def test_cli_errors(tmp_path, capsys):
    assert ba.main([str(tmp_path / "nope.dck")]) == 2
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert ba.main([str(MIKU), "--pages", str(bad)]) == 2
    empty = tmp_path / "empty.dck"
    empty.write_text("[metadata]\nName=x\n[Main]\n1 Sol Ring\n", encoding="utf-8")
    assert ba.main([str(empty), "--pages", str(BUNDLE)]) == 1
    assert "no [Commander] section" in capsys.readouterr().err


def test_recs_is_registered_as_a_subcommand():
    assert cli.BY_NAME["recs"].target == "build_assist:main"
    assert cli.resolve("recs") is ba.main
