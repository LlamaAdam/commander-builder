"""Basic lands added to fill a short list: the write-time limit, the
record in [metadata], and the audit's "possible basic padding" line.

WHY THESE TESTS (2026-12-27). One of the owner's decks exists twice on
his PC: ``[USER] Hakbal of the Surging Soul [B3].dck`` with 18 basics and
33 lands, and ``[USER] Hakbal of the Surging Soul v2 [B3].dck`` with 30
basics and 49 lands. Both are 100 cards, so every size check passed and
nothing said the second list is half lands.

Inputs, all real:

* ``fixtures/hakbal_v2_2026-12-27.dck``: the v2 file as the owner pasted
  it. ``fixtures/hakbal_original_2026-12-27.dck``: the other file, put
  back together from the diff he pasted (the order of its lines is a
  guess; ``hakbal_pair_2026-12-27.provenance.txt``).
* ``fixtures/oracle_hakbal_pair_2026-12-27.json``: the 96 cards of the
  two lists from Scryfall's bulk oracle file, through the CI capture lane.
  Basics are known by name (``build_shape._with_basics``).
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from commander_builder import basic_padding as bp
from commander_builder import bracket_audit as ba
from commander_builder import build_shape as bs
from commander_builder import bracket_estimator as be
from commander_builder.dck_utils import count_main_cards
from commander_builder.proposer import Proposal, apply_proposal_to_deck

FIXTURES = Path(__file__).parent / "fixtures"
CARDS = json.loads(
    (FIXTURES / "oracle_hakbal_pair_2026-12-27.json").read_text("utf-8"))["cards"]
ORIGINAL_TEXT = (FIXTURES / "hakbal_original_2026-12-27.dck").read_text("utf-8")
V2_TEXT = (FIXTURES / "hakbal_v2_2026-12-27.dck").read_text("utf-8")
ORIGINAL = "[USER] Hakbal of the Surging Soul [B3].dck"
V2 = "[USER] Hakbal of the Surging Soul v2 [B3].dck"

SIBLING_LINE = (
    'possible basic padding: 30 basics and 49 lands here, 18 basics and 33 '
    'lands in "[USER] Hakbal of the Surging Soul [B3].dck"; this copy may '
    'have been written from a short list')
ALONE_LINE = (
    "possible basic padding: 49 lands (30 basics), which is 44 or more; no "
    "other copy of this deck is beside it to compare")

look = bs._with_basics(lambda name: CARDS.get(name))
LANDS = {name for name, row in CARDS.items() if "Land" in row["type_line"]}


@pytest.fixture
def pair(tmp_path):
    """The two files side by side under the names they have on the owner's PC."""
    d = tmp_path / "commander"
    d.mkdir()
    (d / ORIGINAL).write_text(ORIGINAL_TEXT, encoding="utf-8")
    (d / V2).write_text(V2_TEXT, encoding="utf-8")
    return d


@pytest.fixture
def snapshots(tmp_path, monkeypatch):
    """A local oracle snapshot store holding the real rows of the two
    lists, so the audit reads them as it does on the owner's PC."""
    import commander_builder.scryfall_client as sc
    store = tmp_path / "oracle_snapshots"
    store.mkdir()
    monkeypatch.setattr(sc, "CACHE_DIR", store)
    monkeypatch.setattr(be, "_SNAPSHOT_VERDICTS", {})
    for name, card in CARDS.items():
        sc._cache_path(name.split(" // ")[0]).write_text(
            json.dumps(card), encoding="utf-8")
    return store


# --------------------------------------------------------------------------- #
# The two lists
# --------------------------------------------------------------------------- #
def test_both_lists_are_100_cards_and_every_card_has_a_real_row():
    for text in (ORIGINAL_TEXT, V2_TEXT):
        assert count_main_cards(text) == 99
        assert "1 Hakbal of the Surging Soul|LCC|3" in text
    assert bp.counts(ORIGINAL_TEXT, look) == {
        "cards": 99, "basics": 18, "basic_types": 2, "lands": 33, "lands_unread": 0}
    assert bp.counts(V2_TEXT, look) == {
        "cards": 99, "basics": 30, "basic_types": 2, "lands": 49, "lands_unread": 0}
    # The numbers the owner counted: 49 lands and 50 nonland cards.
    assert 99 - 49 == 50


# --------------------------------------------------------------------------- #
# (a) a sibling file with clearly fewer basics
# --------------------------------------------------------------------------- #
def test_the_v2_copy_is_flagged_against_its_sibling(pair):
    out = bp.check(V2_TEXT, look, pair / V2)
    assert out["flagged"] and out["signal"] == "sibling"
    assert out["line"] == SIBLING_LINE
    assert out["sibling"] == {"deck": ORIGINAL, "basics": 18, "lands": 33,
                              "lands_unread": 0, "cards": 99}
    assert (out["basics"], out["lands"], out["cards"]) == (30, 49, 99)


def test_the_copy_with_fewer_basics_is_not_flagged(pair):
    out = bp.check(ORIGINAL_TEXT, look, pair / ORIGINAL)
    assert not out["flagged"] and out["line"] is None and out["sibling"] is None


def test_only_the_version_token_may_differ_between_siblings(tmp_path):
    names = [
        "[USER] Foo [B3].dck", "[USER] Foo v2 [B3].dck", "[USER] Foo v3 [B3].dck",
        "[USER] Foo [B4].dck",          # another bracket tag
        "[USER] Foo POP [B3].dck",      # another deck
        "[USER] Foo POP v2 [B3].dck",
        "[USER] Foo (2) [B3].dck",      # a uniquify counter is not a version
        "Foo v2 [B3].dck",              # another prefix
        "[USER] Foo v2 [B3]__tier3_a.dck",
        "[USER] Foo v2 [B3].txt",
    ]
    for name in names:
        (tmp_path / name).write_text("[Main]\n1 Sol Ring\n", encoding="utf-8")
    sib = lambda name: [p.name for p in bp.version_siblings(tmp_path / name)]  # noqa: E731
    assert sib("[USER] Foo v2 [B3].dck") == ["[USER] Foo [B3].dck", "[USER] Foo v3 [B3].dck"]
    assert sib("[USER] Foo [B3].dck") == ["[USER] Foo v2 [B3].dck", "[USER] Foo v3 [B3].dck"]
    assert sib("[USER] Foo POP [B3].dck") == ["[USER] Foo POP v2 [B3].dck"]
    assert sib("[USER] Foo [B4].dck") == []
    assert sib("[USER] Foo (2) [B3].dck") == []


def test_a_copy_that_swapped_other_lands_for_basics_is_not_flagged(tmp_path):
    """More basics but the same number of lands: a cheaper manabase, not a
    filled list. Six of the original's nonbasic lands become basics."""
    text = ORIGINAL_TEXT
    for land in ("Cavern of Souls|UMA|237", "Mutavault|M14|228", "City of Brass|MD1|15",
                 "Mana Confluence|EOS|25", "Tropical Island|3ED|288",
                 "Breeding Pool|PRNA|246p"):
        assert f"1 {land}\n" in text
        text = text.replace(f"1 {land}\n", "")
    text = text.replace("9 Island|J25|86", "12 Island|J25|86").replace(
        "9 Forest|J25|95", "12 Forest|J25|95")
    assert bp.counts(text, look)["lands"] == 33 and bp.counts(text, look)["basics"] == 24
    (tmp_path / ORIGINAL).write_text(ORIGINAL_TEXT, encoding="utf-8")
    (tmp_path / V2).write_text(text, encoding="utf-8")
    assert not bp.check(text, look, tmp_path / V2)["flagged"]


def test_three_more_basics_is_not_enough(tmp_path):
    text = V2_TEXT.replace("15 Forest|J25|95", "10 Forest|J25|95").replace(
        "15 Island|J25|86", "11 Island|J25|86")
    (tmp_path / ORIGINAL).write_text(ORIGINAL_TEXT, encoding="utf-8")
    (tmp_path / V2).write_text(text, encoding="utf-8")
    assert bp.counts(text, look)["basics"] == 21
    assert not bp.check(text, look, tmp_path / V2)["flagged"]
    text = text.replace("11 Island|J25|86", "12 Island|J25|86")
    assert bp.check(text, look, tmp_path / V2)["signal"] == "sibling"


def test_without_card_rows_the_sibling_is_compared_on_basics_alone(pair):
    out = bp.check(V2_TEXT, lambda name: None, pair / V2)
    assert out["signal"] == "sibling" and out["lands"] is None
    assert out["line"] == (
        'possible basic padding: 30 basics here, 18 basics in '
        '"[USER] Hakbal of the Surging Soul [B3].dck" (land counts not '
        'checked: card rows missing); this copy may have been written from '
        'a short list')


# --------------------------------------------------------------------------- #
# (b) no sibling: the list's own numbers
# --------------------------------------------------------------------------- #
def test_49_lands_alone_in_a_directory_is_flagged(tmp_path):
    (tmp_path / V2).write_text(V2_TEXT, encoding="utf-8")
    out = bp.check(V2_TEXT, look, tmp_path / V2)
    assert out["signal"] == "absolute" and out["line"] == ALONE_LINE
    assert bp.check(V2_TEXT, look)["line"] == ALONE_LINE  # no path at all


def test_33_lands_alone_is_not_flagged(tmp_path):
    (tmp_path / ORIGINAL).write_text(ORIGINAL_TEXT, encoding="utf-8")
    assert not bp.check(ORIGINAL_TEXT, look, tmp_path / ORIGINAL)["flagged"]


def test_43_lands_is_under_the_bar_and_44_is_on_it():
    text = V2_TEXT.replace("15 Forest|J25|95", "9 Forest|J25|95")
    assert bp.counts(text, look)["lands"] == 43
    assert not bp.check(text, look)["flagged"]
    text = V2_TEXT.replace("15 Forest|J25|95", "10 Forest|J25|95")
    assert bp.check(text, look)["line"].startswith(
        "possible basic padding: 44 lands (25 basics), which is 44 or more")


def test_basics_making_up_half_a_two_colour_list_are_flagged_without_card_rows():
    """No card rows at all (no land count): the basics are still known by
    name. 50 of the 99 [Main] cards."""
    text = V2_TEXT.replace("15 Forest|J25|95", "25 Forest|J25|95").replace(
        "15 Island|J25|86", "25 Island|J25|86")
    singles = [l for l in text.split("[Main]\n")[1].splitlines()
               if l.startswith("1 ") and l.split("|")[0][2:] not in LANDS]
    for line in singles[:20]:  # 20 nonland cards out, 20 basics in
        text = text.replace(line + "\n", "", 1)
    assert count_main_cards(text) == 99
    out = bp.check(text, lambda name: None)
    assert out["line"] == (
        "possible basic padding: 50 basics of 2 types in a 99-card [Main], "
        "which is half the list or more; no other copy of this deck is "
        "beside it to compare")
    # One basic type (a one-colour deck) is not read this way.
    mono = text.replace("25 Island|J25|86", "25 Forest|J25|86")
    assert not bp.check(mono, lambda name: None)["flagged"]


# --------------------------------------------------------------------------- #
# (c) the record in [metadata]
# --------------------------------------------------------------------------- #
def test_the_record_is_written_below_name_and_read_back():
    text = bp.stamp_record(ORIGINAL_TEXT, 12, {"Island": 6, "Forest": 6})
    assert text.startswith(
        "[metadata]\nName=Hakbal of the Surging Soul\n"
        "BasicsPadded=12 (Forest 6, Island 6)\nMoxfield=wfWOfj2sMU6FTaXco2D2wQ\n"
        "[Commander]\n")
    assert bp.read_record(text) == {
        "count": 12, "breakdown": {"Forest": 6, "Island": 6},
        "value": "12 (Forest 6, Island 6)"}
    # Every other line is untouched, and the card readers see the same list.
    assert text.replace("BasicsPadded=12 (Forest 6, Island 6)\n", "") == ORIGINAL_TEXT
    assert bp.counts(text, look) == bp.counts(ORIGINAL_TEXT, look)
    assert bp.read_record(ORIGINAL_TEXT) is None
    assert bp.stamp_record(ORIGINAL_TEXT, 0, {}) == ORIGINAL_TEXT


def test_a_second_padding_adds_to_the_record():
    once = bp.stamp_record(ORIGINAL_TEXT, 12, {"Island": 6, "Forest": 6})
    twice = bp.stamp_record(once, 3, {"Forest": 2, "Wastes": 1})
    assert twice.count("BasicsPadded=") == 1
    assert "BasicsPadded=15 (Forest 8, Island 6, Wastes 1)\n" in twice


def test_the_record_keeps_crlf_and_makes_a_metadata_section_when_there_is_none():
    crlf = ORIGINAL_TEXT.replace("\n", "\r\n")
    out = bp.stamp_record(crlf, 3, {"Forest": 3})
    assert "\r\nBasicsPadded=3 (Forest 3)\r\n" in out
    assert out.replace("\r\n", "") == out.replace("\r", "").replace("\n", "")
    assert bp.read_record(out)["count"] == 3
    bare = "[Commander]\n1 Hakbal of the Surging Soul\n[Main]\n1 Sol Ring\n"
    assert bp.stamp_record(bare, 3, {"Forest": 3}) == (
        "[metadata]\nBasicsPadded=3 (Forest 3)\n" + bare)


def test_a_recorded_padding_is_flagged_whatever_the_counts(pair):
    text = bp.stamp_record(ORIGINAL_TEXT, 12, {"Island": 6, "Forest": 6})
    out = bp.check(text, look, pair / ORIGINAL)
    assert out["signal"] == "recorded"
    assert out["line"] == (
        "possible basic padding: the file records 12 basic lands added to "
        "fill a short list (BasicsPadded=12 (Forest 6, Island 6)); it has "
        "18 basics and 33 lands now")


# --------------------------------------------------------------------------- #
# (d) basics on lines with no printing: what the padding itself writes
# --------------------------------------------------------------------------- #
def test_the_padders_own_lines_are_recognised_in_a_file_with_no_record(tmp_path):
    """A file padded before the record existed. The padder appends bare
    ``<n> <basic>`` lines and leaves ``9 Forest|J25|95`` as it was."""
    from commander_builder.web.deck_text_ops import _pad_main_to_target
    short = ORIGINAL_TEXT
    for line in ("The Great Henge|PELD|161p", "Swan Song|LTC|197", "Mana Leak|2X2|58",
                 "Rhystic Study|J22|114", "Force of Will|2XM|51", "Mystic Remora|ICE|87"):
        short = short.replace(f"1 {line}\n", "")
    padded, added, breakdown = _pad_main_to_target(short, count_main_cards(short))
    assert (added, breakdown) == (6, {"Island": 3, "Forest": 3})
    assert padded.endswith("1 Wave Goodbye|TMC|46\n3 Forest\n3 Island\n")
    assert "9 Forest|J25|95\n" in padded and "BasicsPadded" not in padded
    out = bp.check(padded, look)
    assert out["signal"] == "bare_lines"
    assert out["bare_basic_lines"] == {"count": 6, "breakdown": {"Island": 3, "Forest": 3}}
    assert out["line"] == (
        "possible basic padding: 6 basics on lines with no printing (Forest 3, "
        "Island 3) in a list whose other lines have one, the form this tool's "
        "padding writes; it has 24 basics and 39 lands")


def test_the_owners_v2_file_has_no_such_lines_and_a_pasted_list_is_not_read_so():
    """The v2 file's basics are one line each with a printing
    (``15 Forest|J25|95``): not what the padder writes. And a list with no
    printings at all (a paste) has nothing for a bare line to stand out
    against."""
    assert bp.bare_basic_lines(V2_TEXT) == {"count": 0, "breakdown": {}}
    pasted = "\n".join(line.split("|")[0] for line in V2_TEXT.splitlines()) + "\n"
    assert "15 Forest\n" in pasted
    assert bp.bare_basic_lines(pasted) == {"count": 0, "breakdown": {}}
    assert bp.check(pasted, look)["signal"] == "absolute"  # 49 lands all the same


# --------------------------------------------------------------------------- #
# Write time: more than two added basics is refused
# --------------------------------------------------------------------------- #
def _short_source(tmp_path, missing: int) -> Path:
    """The original list with ``missing`` nonland cards taken out: what an
    import that dropped cards leaves on disk."""
    text = ORIGINAL_TEXT
    dropped = ["The Great Henge|PELD|161p", "Swan Song|LTC|197", "Mana Leak|2X2|58",
               "Rhystic Study|J22|114", "Triumph of the Hordes|PLST|NPH-123",
               "Heroic Intervention|WHO|476", "Veil of Summer|M20|198",
               "Force of Will|2XM|51", "Mystic Remora|ICE|87",
               "Doubling Season|PZA|11", "Aetherize|SCD|42",
               "Rapid Hybridization|C21|126"][:missing]
    for line in dropped:
        assert f"1 {line}\n" in text
        text = text.replace(f"1 {line}\n", "")
    path = tmp_path / ORIGINAL
    path.write_text(text, encoding="utf-8")
    assert count_main_cards(text) == 99 - missing
    return path


def _swap() -> Proposal:
    return Proposal(adds=["Beast Within"], cuts=["Mist Dancer"], rationale="t",
                    source="manual")


@pytest.fixture(autouse=True)
def real_rows_only(monkeypatch):
    """The write path asks Scryfall for an added card's printing; here it
    gets the real row from the fixture (which has no printing, so the
    added line is written by name)."""
    import commander_builder.scryfall_client as sc
    monkeypatch.setattr(sc, "lookup_card",
                        lambda name, *a, **k: CARDS.get(name.split(" // ")[0]))


@pytest.fixture
def no_override(monkeypatch):
    """conftest sets the override for the suite's short test decks."""
    monkeypatch.delenv(bp.ALLOW_ENV, raising=False)


def test_a_write_that_needs_12_basics_is_refused(tmp_path, no_override):
    src = _short_source(tmp_path, 12)
    for dry_run in (True, False):
        with pytest.raises(bp.BasicPaddingRefused) as err:
            apply_proposal_to_deck(src, _swap(), dry_run=dry_run)
        assert not (tmp_path / V2).exists()
    message = str(err.value)
    assert message.startswith(
        "refusing to write [USER] Hakbal of the Surging Soul v2 [B3].dck: it "
        "would be filled with 12 basic lands (Forest 6, Island 6) to reach a "
        "legal size. The list it is written from has 87 cards in [Main], not 99.")
    assert "--allow-basic-padding" in message
    assert "COMMANDER_BUILDER_ALLOW_BASIC_PADDING=1" in message
    assert message.isascii()
    assert isinstance(err.value, RuntimeError)  # callers catching the size guard


def test_with_the_override_the_write_lands_and_the_file_says_so(tmp_path, no_override):
    src = _short_source(tmp_path, 12)
    proposal = _swap()
    out = apply_proposal_to_deck(src, proposal, allow_basic_padding=True)
    assert out.name == V2
    text = out.read_text("utf-8")
    assert count_main_cards(text) == 99
    assert (proposal.padded_count, proposal.padded_breakdown) == (
        12, {"Island": 6, "Forest": 6})
    assert "BasicsPadded=12 (Forest 6, Island 6)\n" in text
    assert text.startswith(
        "[metadata]\nName=[USER] Hakbal of the Surging Soul v2 [B3]\n"
        "BasicsPadded=12 (Forest 6, Island 6)\nMoxfield=wfWOfj2sMU6FTaXco2D2wQ\n")
    # The audit then reads the record from the file itself.
    assert bp.check(text, look, out)["signal"] == "recorded"
    # The source file is untouched.
    assert "BasicsPadded" not in src.read_text("utf-8")


def test_the_environment_variable_is_the_same_override(tmp_path, monkeypatch):
    monkeypatch.setenv(bp.ALLOW_ENV, "1")
    out = apply_proposal_to_deck(_short_source(tmp_path, 12), _swap())
    assert "BasicsPadded=12 (Forest 6, Island 6)\n" in out.read_text("utf-8")


def test_two_basics_are_written_without_an_override_and_recorded(tmp_path, no_override):
    out = apply_proposal_to_deck(_short_source(tmp_path, 2), _swap())
    text = out.read_text("utf-8")
    assert count_main_cards(text) == 99
    assert "BasicsPadded=2 (Forest 1, Island 1)\n" in text


def test_three_basics_are_refused_without_an_override(tmp_path, no_override):
    with pytest.raises(bp.BasicPaddingRefused, match="filled with 3 basic lands"):
        apply_proposal_to_deck(_short_source(tmp_path, 3), _swap())


def test_a_full_list_is_written_with_no_basics_and_no_record(tmp_path, no_override):
    """The write path cannot pad a full list: a swap pair lands whole or
    is dropped whole, so the size never changes."""
    src = _short_source(tmp_path, 0)
    proposal = Proposal(
        adds=["Beast Within", "Kodama's Reach", "Sol Ring", "Seafloor Oracle"],
        cuts=["Mist Dancer", "No Such Card", "Swan Song", "Mana Leak", "Aetherize"],
        rationale="t", source="manual")
    out = apply_proposal_to_deck(src, proposal)
    text = out.read_text("utf-8")
    assert proposal.padded_count == 0 and "BasicsPadded" not in text
    assert count_main_cards(text) == 99
    # One pair landed; the unmatched cut and the card already in the deck
    # took their partners with them, and the surplus cut was dropped.
    assert sorted(proposal.applied_adds) == ["Beast Within", "Seafloor Oracle"]
    assert sorted(proposal.applied_cuts) == ["Mana Leak", "Mist Dancer"]
    assert bp.counts(text, look)["basics"] == 18


# --------------------------------------------------------------------------- #
# commander-bracket-audit
# --------------------------------------------------------------------------- #
def test_the_audit_prints_the_line_and_a_count(pair, snapshots, capsys):
    assert ba.main(["--deck-dir", str(pair)]) == 0
    text = capsys.readouterr().out
    assert text.isascii()
    lines = text.splitlines()
    at = lines.index(f"  {V2}")
    assert lines[at + 1] == "      - lands: 49 (comparison 37-38, 36 fine)"
    assert lines[at + 5] == f"      - {SIBLING_LINE}"
    assert f"  possible basic padding: 1 of 2 deck(s): {V2}" in lines
    # The other copy carries no such line.
    assert text.count("- possible basic padding:") == 1
    assert ("  build shape: 1 of 2 deck(s) shown (the decks listed above, and "
            "the decks with possible basic padding); --shape prints every deck") in lines


def test_the_audit_json_carries_it(pair, snapshots, capsys):
    assert ba.main(["--deck-dir", str(pair), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["possible_basic_padding"] == [V2]
    by_name = {f["deck"]: f["build_shape"] for f in report["findings"]}
    padded = by_name[V2]["basic_padding"]
    assert padded["flagged"] and padded["signal"] == "sibling"
    assert padded["line"] == SIBLING_LINE == by_name[V2]["lines"][4]
    assert padded["sibling"]["deck"] == ORIGINAL
    assert by_name[ORIGINAL]["basic_padding"]["flagged"] is False
    assert len(by_name[ORIGINAL]["lines"]) == 4


def test_the_warning_changes_no_verdict(pair, snapshots, monkeypatch):
    with_it = ba.audit_dir([pair])
    monkeypatch.setattr(ba, "_basic_padding", lambda *a, **k: None)
    without = ba.audit_dir([pair])
    for a, b in zip(with_it["findings"], without["findings"]):
        assert {k: v for k, v in a.items() if k != "build_shape"} == \
               {k: v for k, v in b.items() if k != "build_shape"}
    assert without["possible_basic_padding"] == []
    assert "  possible basic padding: none of 2 deck(s)" in ba.format_text(without).splitlines()


def test_mine_keeps_the_warning_for_the_owners_decks_only(pair, snapshots, capsys):
    """A pool copy (no ``[USER]`` prefix) of the padded list is not read
    with ``--mine``; the owner's v2 still is, and still finds its sibling."""
    shutil.copy(pair / V2, pair / "Hakbal pool copy [B3].dck")
    assert ba.main(["--deck-dir", str(pair), "--mine"]) == 0
    text = capsys.readouterr().out
    assert f"  possible basic padding: 1 of 2 deck(s): {V2}" in text.splitlines()
    assert "Hakbal pool copy" not in text
    assert ba.main(["--deck-dir", str(pair)]) == 0
    text = capsys.readouterr().out
    assert (f"  possible basic padding: 2 of 3 deck(s): Hakbal pool copy [B3].dck; "
            f"{V2}") in text.splitlines()
    assert "      - " + ALONE_LINE in text.splitlines()


def test_wastes_only_fill_is_refused_even_when_small(monkeypatch):
    """Two of the owner's decks were filled with 12 Wastes (2026-12-27):
    the padder's fallback for a list with no basic land. Refused at any
    size; a small fill that copies real basics still passes."""
    from commander_builder import basic_padding as bp
    monkeypatch.delenv(bp.ALLOW_ENV, raising=False)
    with pytest.raises(bp.BasicPaddingRefused) as exc:
        bp.check_write(1, {"Wastes": 1}, deck_name="x.dck")
    assert "Wastes" in str(exc.value)
    bp.check_write(2, {"Forest": 1, "Island": 1}, deck_name="x.dck")
    bp.check_write(2, {"Forest": 1, "Wastes": 1}, deck_name="x.dck")
    bp.check_write(1, {"Wastes": 1}, deck_name="x.dck", allow=True)
