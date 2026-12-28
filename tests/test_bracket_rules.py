"""WotC Commander Brackets Beta Update of 2026-12-14 — the rules table and
every surface that reads it (written 2026-12-19).

Pins, in order:
  * ``bracket_rules.BRACKETS`` against BOTH verbatim captures — the
    maintained format page (``wotc_commander_page_2026-12-19.txt``) and the
    announcement article (``wotc_brackets_announcement_2026-12-14.txt``);
  * the Game Changer floor / violation / add-cap helpers;
  * the estimator's new hard floors (Permanent Fast Mana in a would-be B3,
    the B4 caps, and that the four removed cards stopped counting);
  * the deck audit route, the dashboard legality block and the rules
    routes (by-name warnings, categories);
  * deck-builder steering under the fast-mana cap;
  * the UI labels in the static files (no stale bracket name survives).

Offline: the Game Changers list is the bundled one (the WotC scrape is made
to fail), and the category cache path points at a file that does not exist.
"""
from __future__ import annotations

import html
import re
from pathlib import Path

import pytest

from commander_builder import bracket_rules as rules
from commander_builder import deck_builder_personalize as personalize
from commander_builder.bracket_estimator import estimate_bracket

pytestmark = pytest.mark.usefixtures("offline_game_changers")

_FIXTURES = Path(__file__).parent / "fixtures"
_SRC = Path(__file__).resolve().parents[1] / "src" / "commander_builder"

_FAST = ["Ancient Tomb", "Chrome Mox", "Mana Vault", "Grim Monolith"]
_PLAIN = ["Rhystic Study", "Smothering Tithe", "Cyclonic Rift",
          "Demonic Tutor", "Vampiric Tutor", "Mystical Tutor",
          "Force of Will"]


@pytest.fixture(autouse=True)
def _bundled_categories(tmp_path, monkeypatch):
    """Categories come from the bundled map, whatever a developer's real
    ``.cache`` holds."""
    from commander_builder import game_changers as gc
    monkeypatch.setattr(gc, "CACHE_PATH", tmp_path / "no-cache.json")


def _deck(*cards: str, filler: int = 30, lands: int = 35) -> str:
    lines = ["[metadata]", "Name=Test", "[Commander]", "1 Test Commander",
             "[Main]"]
    lines += [f"1 {c}" for c in cards]
    lines += [f"1 Filler Creature {i}" for i in range(filler)]
    lines += [f"{lands} Forest"]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# The table vs. the two captures
# --------------------------------------------------------------------------- #

_NUMBER_WORDS = {"nine": 9, "eight": 8, "seven": 7, "five": 5}


def _page_bracket_entries() -> dict[int, tuple[str, str]]:
    """``{n: (topic, decoded copy)}`` for the five per-bracket entries of
    the maintained format page capture."""
    from commander_builder.game_changers import _decode_js_string
    page = (_FIXTURES / "wotc_commander_page_2026-12-19.txt").read_text(
        encoding="utf-8")
    out: dict[int, tuple[str, str]] = {}
    for m in re.finditer(
            r'entryTitle:"Format \| Commander \| Wiki Entry \| Commander '
            r'Bracket (\d)",topic:"([^"]*)",copy:"((?:[^"\\]|\\.)*)"', page):
        text = re.sub(r"<[^>]+>", "", _decode_js_string(m.group(3)))
        out[int(m.group(1))] = (m.group(2), html.unescape(text))
    assert sorted(out) == [1, 2, 3, 4, 5]
    return out


@pytest.mark.parametrize("number", [1, 2, 3, 4, 5])
def test_table_matches_the_maintained_format_page(number):
    topic, copy = _page_bracket_entries()[number]
    rule = rules.BRACKETS[number]
    assert topic == f"Bracket {number}: {rule.name}"

    turns = re.search(r"Around (\w+) turns of setup before losing", copy)
    if rule.turns is None:
        assert turns is None and "Games could end on any turn" in copy
    else:
        assert _NUMBER_WORDS[turns.group(1)] == rule.turns

    if rule.max_game_changers is None:
        assert "No deck restrictions." in copy
        assert "Game Changers" not in copy
    elif rule.max_game_changers == 0:
        assert "No Game Changers" in copy
    else:
        assert f"0 - {rule.max_game_changers} Game Changers" in copy
        if rule.max_permanent_fast_mana == 0:
            assert "none from the Permanent Fast Mana category" in copy
        else:
            assert rule.max_permanent_fast_mana == 3
            assert "up to three from the Permanent Fast Mana category" in copy

    # A restriction line is present exactly when the table says "barred".
    assert ("No two-card combos that create a loop, lock, or win" in copy) \
        is (not rule.two_card_combos)
    assert ("0 - 1 intentional extra turns" in copy) \
        is (not rule.multiple_extra_turns)
    assert ("No mass land denial" in copy) is (not rule.mass_land_denial)


def _announcement() -> list[str]:
    text = (_FIXTURES / "wotc_brackets_announcement_2026-12-14.txt").read_text(
        encoding="utf-8")
    segments = text.split("\n=====\n")
    assert len(segments) == 3
    return segments


def _announcement_bracket_sections() -> dict[int, tuple[str, list[str]]]:
    """``{n: (name, bullet lines)}`` from the article's per-bracket <h3>
    sections (each bracket's FIRST <ul> is its expectations list)."""
    body = _announcement()[2]
    out: dict[int, tuple[str, list[str]]] = {}
    parts = re.split(r"<h3>Bracket (\d): ([^<]+)</h3>", body)
    for i in range(1, len(parts), 3):
        ul = re.search(r"<ul>(.*?)</ul>", parts[i + 2], re.DOTALL)
        bullets = ([html.unescape(re.sub(r"<[^>]+>", "", li)).strip()
                    for li in re.findall(r"<li>(.*?)</li>", ul.group(1),
                                         re.DOTALL)] if ul else [])
        out[int(parts[i])] = (parts[i + 1], bullets)
    assert sorted(out) == [1, 2, 3, 4, 5]
    return out


def test_table_matches_the_announcement_article():
    sections = _announcement_bracket_sections()
    assert {n: name for n, (name, _b) in sections.items()} == rules.BRACKET_NAMES
    assert sections[1][1] == [
        "Around nine turns of setup before losing", "No Game Changers",
        "No intent to take multiple extra turns", "No two-card combos",
        "No mass land denial",
    ]
    assert sections[2][1] == [
        "Around eight turns of setup before losing", "No Game Changers",
        "No intent to take multiple extra turns", "No two-card combos",
        "No mass land denial",
    ]
    assert sections[3][1] == [
        "Around seven turns of setup before losing",
        "Up to three Game Changers", "No fast-mana Game Changers",
        "No intent to take multiple extra turns", "No two-card combos",
        "No mass land denial",
    ]
    assert sections[4][1] == [
        "Around five turns of setup before losing",
        "Up to six Game Changers, and up to three of them can be fast mana",
        "No mass land denial",
    ]
    # Bracket 5's first list is the article's recap, not restrictions:
    # the section itself says there are none.
    assert "there are no restrictions whatsoever" in _announcement()[2]


def test_announcement_states_the_rule_changes_this_repo_acted_on():
    """The sentences the dated WHY comments cite, verbatim."""
    clarifications, brackets = _announcement()[1], _announcement()[2]
    assert ("Gone is the \"before turn six\" phrasing" in brackets
            or "Gone is the &quot;before turn six&quot; phrasing" in brackets)
    assert "If you want two-card combos, you need to move up to Bracket 4." in brackets
    assert "Do you intend to take more than one additional turn?" in clarifications
    assert ("following the rule of no more than one extra-turn card per deck"
            in clarifications)
    assert "you intended for those combos to happen" in clarifications
    assert "The current Brackets 4 and 5 have been combined into a new Bracket 5." in brackets
    assert "not all Bracket 5 play is cEDH" in brackets


def test_legacy_names_are_kept_for_explaining_old_labels_only():
    assert rules.LEGACY_BRACKET_NAMES == {
        1: "Exhibition", 2: "Core", 3: "Upgraded", 4: "Optimized", 5: "cEDH",
    }
    assert rules.BRACKET_NAMES == {
        1: "Exhibition", 2: "Battlecruiser", 3: "Clash", 4: "High-Power",
        5: "Unlimited",
    }
    assert rules.bracket_name(3) == "Clash"
    assert rules.bracket_name(None) == "?" and rules.bracket_name(9, "x") == "x"
    assert rules.RULES_AS_OF == "2026-12-14"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def test_caps():
    assert [rules.game_changer_cap(b) for b in (1, 2, 3, 4, 5)] == [
        0, 0, 3, 6, None]
    assert [rules.permanent_fast_mana_cap(b) for b in (1, 2, 3, 4, 5)] == [
        0, 0, 0, 3, None]


@pytest.mark.parametrize("n_gc, n_fast, expected", [
    (0, 0, 1),
    (1, 0, 3), (3, 0, 3),
    (4, 0, 4), (6, 0, 4),
    (1, 1, 4), (3, 3, 4), (6, 3, 4),
    (7, 0, 5), (4, 4, 5), (20, 12, 5),
])
def test_lowest_bracket_for(n_gc, n_fast, expected):
    assert rules.lowest_bracket_for(n_gc, n_fast) == expected


def test_permanent_fast_mana_membership():
    assert rules.is_permanent_fast_mana("gaea's cradle")      # case-folded
    assert rules.is_permanent_fast_mana("Mox Opal")
    assert not rules.is_permanent_fast_mana("Sol Ring")       # not a GC at all
    assert not rules.is_permanent_fast_mana("Rhystic Study")  # other category
    assert rules.fast_mana_among(
        ["Rhystic Study", "Mana Vault", "Sol Ring", "Chrome Mox"]
    ) == ["Mana Vault", "Chrome Mox"]
    assert rules.category_of("TAINTED PACT") == "Tutors"
    assert rules.category_of("Coalition Victory") is None


def test_game_changer_floor_reasons_name_the_fast_mana():
    floor, reasons = rules.game_changer_floor(["Rhystic Study", "Gaea's Cradle"])
    assert floor == 4
    assert any("Gaea's Cradle" in r and "not allowed in Bracket 3 since "
               "2026-12-14" in r for r in reasons)
    assert rules.game_changer_floor([]) == (1, [])
    assert rules.game_changer_floor(_PLAIN[:3])[0] == 3
    floor, reasons = rules.game_changer_floor(_PLAIN)
    assert floor == 5 and any("exceeds B4's max of 6" in r for r in reasons)
    floor, reasons = rules.game_changer_floor(_FAST)
    assert floor == 5
    assert any("exceeds B4's max of 3" in r for r in reasons)


def test_bracket_3_fast_mana_is_flagged_by_name():
    """The line a deck owner acts on, exactly as specified."""
    out = rules.game_changer_violations(3, ["Rhystic Study", "Gaea's Cradle"])
    assert out == [
        "Gaea's Cradle is Permanent Fast Mana - not allowed in Bracket 3 "
        "since 2026-12-14",
    ]
    out = rules.game_changer_violations(3, ["Gaea's Cradle", "Mox Opal"])
    assert [w.split(" is ")[0] for w in out] == ["Gaea's Cradle", "Mox Opal"]


def test_violations_per_bracket():
    assert rules.game_changer_violations(3, _PLAIN[:3]) == []
    assert rules.game_changer_violations(3, _PLAIN[:4]) == [
        "Bracket 3 (Clash) allows up to 3 Game Changers; deck contains 4.",
    ]
    assert rules.game_changer_violations(2, ["Rhystic Study"]) == [
        "Bracket 2 (Battlecruiser) allows no Game Changers; deck contains 1.",
    ]
    # B1/B2 bar every Game Changer; the count line is enough — no second
    # line per fast-mana card.
    assert len(rules.game_changer_violations(1, ["Gaea's Cradle"])) == 1
    assert rules.game_changer_violations(4, _PLAIN[:6]) == []
    assert rules.game_changer_violations(4, _FAST[:3]) == []
    assert rules.game_changer_violations(4, _PLAIN) == [
        "Bracket 4 (High-Power) allows up to 6 Game Changers; deck contains 7.",
    ]
    over = rules.game_changer_violations(4, _FAST)
    assert len(over) == 1 and "up to 3 Permanent Fast Mana" in over[0]
    assert all(card in over[0] for card in _FAST)
    assert rules.game_changer_violations(5, _PLAIN + _FAST) == []
    assert rules.game_changer_violations(None, _PLAIN + _FAST) == []


def test_adding_breaks_cap():
    assert rules.adding_breaks_cap("Rhystic Study", 3, _PLAIN[1:3]) is None
    assert "allows 3" in rules.adding_breaks_cap("Rhystic Study", 3, _PLAIN[1:4])
    why = rules.adding_breaks_cap("Gaea's Cradle", 3, [])
    assert "Permanent Fast Mana" in why and "allows 0" in why
    assert rules.adding_breaks_cap("Gaea's Cradle", 4, _FAST[:2]) is None
    assert "allows 3" in rules.adding_breaks_cap("Gaea's Cradle", 4, _FAST[:3])
    assert rules.adding_breaks_cap("Gaea's Cradle", 5, _FAST + _PLAIN) is None


def test_rules_table_rows():
    rows = rules.rules_table()
    assert [r["bracket"] for r in rows] == [1, 2, 3, 4, 5]
    assert [r["game_changers"] for r in rows] == [
        "None", "None", "0-3, none from Permanent Fast Mana",
        "0-6, up to 3 from Permanent Fast Mana", "No restrictions",
    ]
    assert rows[3]["legacy_name"] == "Optimized" and rows[3]["name"] == "High-Power"
    assert [r["mass_land_denial"] for r in rows] == [False] * 4 + [True]
    assert [r["two_card_combos"] for r in rows] == [False] * 3 + [True] * 2


# --------------------------------------------------------------------------- #
# Estimator floors
# --------------------------------------------------------------------------- #

def test_estimator_floors_a_would_be_b3_deck_holding_fast_mana():
    """Two Game Changers is a legal Bracket 3 count — but one of them is
    Gaea's Cradle, so the deck floors at B4 and the reason names it."""
    r = estimate_bracket(_deck("Rhystic Study", "Gaea's Cradle"), declared=3)
    assert r["floor"] == 4
    assert r["signals"]["permanent_fast_mana"] == ["Gaea's Cradle"]
    assert any("Gaea's Cradle" in reason and "not allowed in Bracket 3"
               in reason for reason in r["reasons"])
    plain = estimate_bracket(_deck("Rhystic Study", "Smothering Tithe"))
    assert plain["floor"] == 3 and plain["signals"]["permanent_fast_mana"] == []


def test_estimator_floors_at_b5_past_bracket_4s_limits():
    assert estimate_bracket(_deck(*_PLAIN[:6]))["floor"] == 4
    seven = estimate_bracket(_deck(*_PLAIN))
    assert seven["floor"] == 5 and seven["estimate"] == 5
    four_fast = estimate_bracket(_deck(*_FAST))
    assert four_fast["floor"] == 5
    assert estimate_bracket(_deck(*_FAST[:3]))["floor"] == 4


def test_estimator_no_longer_counts_the_removed_cards():
    r = estimate_bracket(_deck("Coalition Victory", "Biorhythm",
                               "Consecrated Sphinx", "Panoptic Mirror"))
    assert r["signals"]["n_game_changers"] == 0
    assert r["floor"] == 1


def test_new_fast_mana_game_changers_are_charged_once_not_twice():
    """Mox Opal and Mox Amber became Game Changers; they left the NON-GC
    fast-mana list so one card is not charged by two signals."""
    from commander_builder.bracket_estimator import _FAST_MANA_CARDS
    from commander_builder.game_changers import _FALLBACK
    assert not ({g.lower() for g in _FALLBACK} & set(_FAST_MANA_CARDS))
    r = estimate_bracket(_deck("Mox Opal"))
    assert r["signals"]["game_changers"] == ["Mox Opal"]
    assert r["signals"]["fast_mana"] == []
    assert r["floor"] == 4


def test_sol_ring_is_not_fast_mana_for_the_rules():
    r = estimate_bracket(_deck("Sol Ring"))
    assert r["floor"] == 1 and r["signals"]["n_game_changers"] == 0


def test_two_card_combo_floors_at_4_at_any_speed(monkeypatch):
    """The late-game Bracket 3 allowance is gone (2026-12-14)."""
    from commander_builder import combo_detection as cd
    combo = {"cards": ["Sanguine Bond", "Exquisite Blood"],
             "produces": "Infinite life drain"}
    slow = lambda name: {"cmc": 6.0}            # noqa: E731 — 12 mana total
    assert cd.combo_bracket_floor(combo, lookup=slow) == 4
    assert cd.combo_bracket_floor(combo, lookup=lambda n: None) == 4
    monkeypatch.setattr(cd, "load_combos", lambda **_kw: [combo])
    r = estimate_bracket(_deck("Sanguine Bond", "Exquisite Blood"), declared=3)
    assert r["floor"] == 4
    assessed = cd.assess_deck_brackets(
        _deck("Sanguine Bond", "Exquisite Blood"), 3, combos=[combo])
    assert assessed["recommended_bracket"] == 4
    assert not assessed["within_bracket"]


def test_three_card_combo_keeps_the_heuristic_floor_of_3():
    """The announcement bars only TWO-card combos; the 3+-card floor is
    the repo's unchanged heuristic."""
    from commander_builder import combo_detection as cd
    combo = {"cards": ["A", "B", "C"], "produces": "Win the game"}
    assert cd.combo_bracket_floor(combo) == rules.MULTI_CARD_COMBO_FLOOR == 3


# --------------------------------------------------------------------------- #
# Deck-builder steering
# --------------------------------------------------------------------------- #

def test_steer_never_adds_fast_mana_to_a_bracket_3_deck():
    """Under target, with only fast-mana Game Changers on offer: none may
    be added at B3 (one Gaea's Cradle would floor the deck at B4)."""
    pool = ["Gaea's Cradle", "Mana Vault", "Rhystic Study"]
    is_gc = lambda nm: nm in pool                       # noqa: E731
    out, notes, _est = personalize.steer_bracket(
        [f"Filler {i}" for i in range(10)], target=3,
        render_fn=lambda nl: "\n".join(nl),
        estimate_fn=lambda text: {"estimate": 2},        # stuck below target
        is_game_changer=is_gc, is_fast_mana=lambda nm: False,
        candidate_pool=pool, reserved_keys=set(), ci_ok=lambda nm: True,
        gc_cap=personalize.GC_CAP_BY_BRACKET[3], max_iters=10,
    )
    assert [n for n in out if is_gc(n)] == ["Rhystic Study"]
    assert any("no in-cap power" in note for note in notes)


def test_steer_caps_fast_mana_at_three_in_bracket_4():
    pool = _FAST + ["Mox Diamond"]
    is_gc = lambda nm: nm in pool                       # noqa: E731
    out, _notes, _est = personalize.steer_bracket(
        [f"Filler {i}" for i in range(10)], target=4,
        render_fn=lambda nl: "\n".join(nl),
        estimate_fn=lambda text: {"estimate": 2},
        is_game_changer=is_gc, is_fast_mana=lambda nm: False,
        candidate_pool=pool, reserved_keys=set(), ci_ok=lambda nm: True,
        gc_cap=personalize.GC_CAP_BY_BRACKET[4], max_iters=10,
    )
    assert sum(1 for n in out if is_gc(n)) == 3


def test_steer_caps_read_the_rules_table():
    assert personalize.GC_CAP_BY_BRACKET[3] == 3
    assert personalize.GC_CAP_BY_BRACKET[4] == 6
    assert personalize.GC_CAP_BY_BRACKET[5] > 1000
    assert personalize.FAST_MANA_GC_CAP_BY_BRACKET[3] == 0
    assert personalize.FAST_MANA_GC_CAP_BY_BRACKET[4] == 3


# --------------------------------------------------------------------------- #
# Dashboard guess
# --------------------------------------------------------------------------- #

def test_dashboard_guess_follows_the_table():
    from commander_builder.deck_dashboard import BRACKET_NAMES, _power_bracket
    assert BRACKET_NAMES == rules.BRACKET_NAMES
    assert _power_bracket(3.0, 3, None) == 3          # three is a legal B3
    assert _power_bracket(3.0, 4, None) == 4
    assert _power_bracket(3.0, 1, None, n_fast_mana=1) == 4
    assert _power_bracket(3.0, 7, None) == 5
    assert _power_bracket(3.0, 7, 3) == 3             # declared still wins


# --------------------------------------------------------------------------- #
# Web: audit route, dashboard legality, rules routes
# --------------------------------------------------------------------------- #

flask = pytest.importorskip("flask")


@pytest.fixture
def client(tmp_path, monkeypatch):
    from commander_builder.web.app import create_app
    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    (deck_dir / "[USER] Cradle [B3].dck").write_text(
        _deck("Gaea's Cradle", "Rhystic Study", "Coalition Victory",
              "Sol Ring", filler=0, lands=94), encoding="utf-8")
    (deck_dir / "[USER] Clean [B3].dck").write_text(
        _deck("Rhystic Study", "Smothering Tithe", "Cyclonic Rift",
              filler=0, lands=96), encoding="utf-8")
    (deck_dir / "[USER] Fast [B4].dck").write_text(
        _deck(*_FAST, filler=0, lands=95), encoding="utf-8")
    # Snapshot-only Scryfall: nothing cached -> ban status "unverified",
    # never a network call.
    monkeypatch.setattr(
        "commander_builder.scryfall_client.lookup_card",
        lambda name, **_kw: None,
    )
    app = create_app(deck_dir=deck_dir)
    app.config["TESTING"] = True
    return app.test_client()


def test_deck_audit_flags_fast_mana_in_a_b3_deck_by_name(client):
    body = client.get("/api/deck_audit?deck=[USER] Cradle [B3]").get_json()
    assert body["bracket"] == 3
    # Coalition Victory left the list on 2026-12-14; Sol Ring never was on it.
    assert body["in_deck_game_changers"] == ["Gaea's Cradle", "Rhystic Study"]
    assert body["game_changer_categories"] == {
        "Gaea's Cradle": "Permanent Fast Mana",
        "Rhystic Study": "Resource Advantage",
    }
    expected = ("Gaea's Cradle is Permanent Fast Mana - not allowed in "
                "Bracket 3 since 2026-12-14")
    assert expected in body["warnings"]
    assert body["bracket_warnings"] == [expected]


def test_deck_audit_allows_three_game_changers_in_b3(client):
    """The old warning said Bracket <= 3 "expects 0 Game Changers" — wrong
    for Bracket 3 even before the update."""
    body = client.get("/api/deck_audit?deck=[USER] Clean [B3]").get_json()
    assert len(body["in_deck_game_changers"]) == 3
    assert body["bracket_warnings"] == []
    assert not any("Game Changer" in w for w in body["warnings"])
    # The same deck declared B2 is over the (zero) cap.
    body = client.get(
        "/api/deck_audit?deck=[USER] Clean [B3]&bracket=2").get_json()
    assert body["bracket_warnings"] == [
        "Bracket 2 (Battlecruiser) allows no Game Changers; deck contains 3.",
    ]


def test_deck_audit_flags_a_fourth_fast_mana_in_b4(client):
    body = client.get("/api/deck_audit?deck=[USER] Fast [B4]").get_json()
    assert len(body["bracket_warnings"]) == 1
    assert "up to 3 Permanent Fast Mana" in body["bracket_warnings"][0]
    body = client.get(
        "/api/deck_audit?deck=[USER] Fast [B4]&bracket=5").get_json()
    assert body["bracket_warnings"] == []


def test_game_changers_route_carries_categories(client):
    body = client.get("/api/game_changers").get_json()
    assert body["count"] == 59
    assert body["categories"]["Mox Amber"] == "Permanent Fast Mana"
    assert set(body["categories"]) == set(body["cards"])
    assert "Coalition Victory" not in body["cards"]


def test_rules_routes(client):
    body = client.get("/api/rules/game_changers").get_json()
    assert body["count"] == 59
    assert body["category_order"] == [
        "Disruption", "Tutors", "Resource Advantage", "Permanent Fast Mana",
        "Combo Pieces",
    ]
    assert body["categories"]["Thassa's Oracle"] == "Combo Pieces"
    table = client.get("/api/rules/brackets").get_json()
    assert table["rules_as_of"] == "2026-12-14"
    assert table["source_url"].endswith(
        "commander-brackets-beta-update-december-14-2026")
    assert [r["name"] for r in table["brackets"]] == [
        "Exhibition", "Battlecruiser", "Clash", "High-Power", "Unlimited"]
    assert table["brackets"] == rules.rules_table()


def test_legality_fields_shape():
    fields = rules.legality_fields(3, ["Gaea's Cradle", "Rhystic Study"])
    assert fields == {
        "game_changer_categories": {
            "Gaea's Cradle": "Permanent Fast Mana",
            "Rhystic Study": "Resource Advantage",
        },
        "permanent_fast_mana": ["Gaea's Cradle"],
        "bracket_warnings": [
            "Gaea's Cradle is Permanent Fast Mana - not allowed in Bracket "
            "3 since 2026-12-14",
        ],
    }
    assert rules.legality_fields(None, [])["bracket_warnings"] == []


def test_dashboard_legality_names_the_fast_mana(tmp_path, monkeypatch):
    from commander_builder.deck_dashboard import build_dashboard
    deck = tmp_path / "[USER] Cradle [B3].dck"
    deck.write_text(_deck("Gaea's Cradle", "Rhystic Study", filler=0,
                          lands=96), encoding="utf-8")
    monkeypatch.setattr("commander_builder.deck_dashboard.lookup_card",
                        lambda name, **_kw: None)
    monkeypatch.setattr("commander_builder.edhrec_client.fetch_salt_list",
                        lambda *a, **kw: {})
    data = build_dashboard(deck, bracket=3).to_dict()
    legality = data["legality"]
    assert legality["permanent_fast_mana"] == ["Gaea's Cradle"]
    assert legality["bracket_warnings"] == [
        "Gaea's Cradle is Permanent Fast Mana - not allowed in Bracket 3 "
        "since 2026-12-14",
    ]
    assert data["stat_tiles"]["bracket_name"] == "Clash"
    assert data["stat_tiles"]["inferred_bracket"] >= 4


# --------------------------------------------------------------------------- #
# UI labels — the static files carry no stale bracket name
# --------------------------------------------------------------------------- #

def test_ui_labels_use_the_current_names():
    app_js = (_SRC / "web" / "static" / "app.js").read_text(encoding="utf-8")
    for number, name in rules.BRACKET_NAMES.items():
        assert f'[{number}, "{number} {name}"]' in app_js
    index = (_SRC / "web" / "templates" / "index.html").read_text(
        encoding="utf-8")
    for number, name in rules.BRACKET_NAMES.items():
        assert index.count(f">{number} - {name}</option>") == 3
    assert "\u2014" not in "".join(
        line for line in index.splitlines() if "<option" in line)
    for stale in ("- Core<", "- Upgraded<", "- Optimized<", "- cEDH<"):
        assert stale not in index
    assert '"2 Core"' not in app_js and '"4 Optimized"' not in app_js


def test_game_changer_modal_renders_categories_from_the_sibling_script():
    """The modal shows each in-deck card's category and the by-name
    breaches; the rendering lives in bracket_rules_ui.js (app.js is over
    the module ceiling) and index.html loads it before app.js."""
    static = _SRC / "web" / "static"
    ui = (static / "bracket_rules_ui.js").read_text(encoding="utf-8")
    for fn in ("gameChangersBlurb", "gameChangerItem",
               "renderGameChangersByCategory", "renderBracketWarnings",
               "gameChangerPillTitle"):
        assert f"function {fn}(" in ui
    app_js = (static / "app.js").read_text(encoding="utf-8")
    assert "gameChangerItem(c, audit.game_changer_categories)" in app_js
    assert "renderBracketWarnings(audit.bracket_warnings)" in app_js
    assert "renderGameChangersByCategory(list.cards, list.categories)" in app_js
    assert "legality.bracket_warnings" in app_js
    assert "expect zero of these" not in app_js       # the pre-update copy
    index = (_SRC / "web" / "templates" / "index.html").read_text(
        encoding="utf-8")
    assert index.index("bracket_rules_ui.js") < index.index("filename='app.js'")
