"""Sim guard (2026-12-28): a compared deck with a card line Forge would
drop stops the run before any game; a card Forge did refuse is said and
kept in the result.

Forge output: tests/fixtures/forge_unsupported_dfc_2026-12-28.txt (the
owner's forge0.log, Forge 2.0.16). Deck: the owner's Green Gobby file.
Card data: oracle_forge_names_2026-12-28.json.
"""
from pathlib import Path

import pytest

from commander_builder import forge_names as fn
from commander_builder.forge_runner import SimResult
from commander_builder.log_parser import parse
from commander_builder.oracle_file import lookup_from_files

FIX = Path(__file__).parent / "fixtures"
GOBBY = FIX / "green_gobby_b4_2026-12-28.dck"
FORGE_LOG = (FIX / "forge_unsupported_dfc_2026-12-28.txt").read_text("utf-8")
VIRTUE = "Virtue of Courage // Embereth Blaze"
STUMP = "Stump Stomp // Burnwillow Clearing"
BRIDGE = "Bridgeworks Battle // Tanglespan Bridgeworks"


@pytest.fixture
def cards(monkeypatch):
    lookup = lookup_from_files([FIX / "oracle_forge_names_2026-12-28.json"])
    monkeypatch.setattr(fn, "cache_lookup", lookup)
    return lookup


def _deck(path: Path, *lines: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"[metadata]\nName={path.stem}\n[Commander]\n1 X\n[Main]\n"
        + "".join(f"{ln}\n" for ln in lines), encoding="utf-8")
    return path


# --- the pieces ------------------------------------------------------

def test_real_forge_lines_parse_to_card_names():
    raw = parse(FORGE_LOG).unsupported_cards
    assert len(raw) == 6          # each card twice: with its set, with [N.A.]
    assert raw[0] == f'"{VIRTUE}" from "PWOE".'
    assert sorted({fn.unsupported_name(r) for r in raw}) == \
        sorted([VIRTUE, STUMP, BRIDGE])
    assert fn.unsupported_name("Obscure Legend of Kamigawa") == \
        "Obscure Legend of Kamigawa"


def test_unsupported_report_names_the_decks(tmp_path):
    new = _deck(tmp_path / "[USER] New [B3].dck", f"1 {VIRTUE}|WOE|157")
    old = _deck(tmp_path / "[USER] Old [B3].dck", "1 Forest")
    filler = _deck(tmp_path / "Filler [B3].dck", f"1 {STUMP}|MH3|259")
    rows = fn.unsupported_report(
        parse(FORGE_LOG).unsupported_cards, [old, new, filler],
        compared=[old.name, new.name])
    assert rows == [
        {"card": VIRTUE, "decks": [new.name], "compared": True},
        {"card": STUMP, "decks": [filler.name], "compared": False},
        {"card": BRIDGE, "decks": [], "compared": False},
    ]
    lines = fn.unsupported_lines(rows)
    assert lines[0].startswith("WARNING: Forge refused 1 card(s) of a compared deck")
    assert f"  - {VIRTUE} ({new.name})" in lines
    assert any(fn.REPAIR_COMMAND in ln for ln in lines)
    assert any(ln.startswith("NOTE: Forge refused 2 card(s) of filler decks")
               for ln in lines)
    assert fn.unsupported_lines([]) == []


def test_merge_unsupported_keeps_each_card_once():
    a = [{"card": VIRTUE, "decks": ["a.dck"], "compared": False}]
    b = [{"card": VIRTUE, "decks": ["b.dck"], "compared": True},
         {"card": STUMP, "decks": [], "compared": False}]
    assert fn.merge_unsupported(a, b) == [
        {"card": VIRTUE, "decks": ["a.dck", "b.dck"], "compared": True},
        {"card": STUMP, "decks": [], "compared": False},
    ]


def test_check_sim_decks_refuses_the_real_deck(cards, tmp_path):
    deck = tmp_path / "[USER] Green Gobby [B4].dck"
    deck.write_bytes(GOBBY.read_bytes())
    with pytest.raises(fn.ForgeNameError) as exc:
        fn.check_sim_decks([deck])
    text = str(exc.value)
    assert "Norman Osborn // Green Goblin" in text
    assert "Birgi, God of Storytelling // Harnfel, Horn of Bounty" in text
    assert deck.name in text and f"{fn.REPAIR_COMMAND} --apply" in text
    assert text.isascii()
    # repaired: nothing to refuse
    deck.write_text(fn.forge_deck_text(GOBBY.read_bytes().decode("utf-8")),
                    encoding="utf-8", newline="")
    assert fn.check_sim_decks([deck]) == {"filler_dropped": {}, "unresolved": {}}


def test_check_sim_decks_only_warns_for_fillers_and_split_cards_pass(
        cards, tmp_path):
    filler = tmp_path / "Filler [B4].dck"
    filler.write_bytes(GOBBY.read_bytes())
    fine = _deck(tmp_path / "Fine [B4].dck", "1 Fire // Ice", "1 Sol Ring")
    said = []
    out = fn.check_sim_decks([fine], [filler], say=said.append)
    assert list(out["filler_dropped"]) == [filler.name]
    assert out["unresolved"] == {}
    assert len(said) == 1 and said[0].startswith(
        f"WARNING: filler deck {filler.name} will play without 2 card(s)")


def test_check_sim_decks_without_card_data_warns_and_goes_on(tmp_path):
    deck = tmp_path / "[USER] Green Gobby [B4].dck"
    deck.write_bytes(GOBBY.read_bytes())
    said = []
    out = fn.check_sim_decks([deck], say=said.append)   # empty card cache
    assert out["filler_dropped"] == {}
    assert out["unresolved"][deck.name] == [
        "Norman Osborn // Green Goblin",
        "Birgi, God of Storytelling // Harnfel, Horn of Bounty"]
    assert len(said) == 1 and "no card data for 2 two-part name(s)" in said[0]


# --- compare() -------------------------------------------------------

def _compare_world(tmp_path, monkeypatch, new_lines=("1 Forest",),
                   filler_lines=("1 Forest",)):
    from commander_builder import compare_versions
    deck_dir = tmp_path / "decks" / "commander"
    _deck(deck_dir / "[USER] Old [B3].dck", "1 Forest")
    _deck(deck_dir / "[USER] New [B3].dck", *new_lines)
    _deck(deck_dir / "Filler0 [B3].dck", *filler_lines)
    _deck(deck_dir / "Filler1 [B3].dck", "1 Forest")
    monkeypatch.setattr(compare_versions, "DECK_DIR", deck_dir)
    monkeypatch.setattr(compare_versions, "COMPARE_OUT_DIR", tmp_path / "_compare")
    monkeypatch.setattr("commander_builder.run_match.DECK_DIR", deck_dir)
    monkeypatch.setattr("commander_builder.compare_versions._load_pool",
                        lambda bracket: [])
    return compare_versions


_POD = ("Match Result: Ai(1)-Old: 1 Ai(2)-New: 1 Ai(3)-Filler0: 0 "
        "Ai(4)-Filler1: 0\n"
        "Game Result: Game ended in 60000 ms. Ai(1)-Old has won!\n"
        "Game Result: Game ended in 60000 ms. Ai(2)-New has won!\n")


class _Runner:
    def __init__(self, stdout=_POD):
        self.calls = 0
        self.stdout = stdout

    def run(self, pod, *args, **kwargs):
        self.calls += 1
        return SimResult(cmd=["x"], returncode=0, duration_sec=0.1,
                         stdout=self.stdout, stderr="", timed_out=False,
                         error=None)


def _run_compare(cv, tmp_path, runner):
    return cv.compare(
        old_deck="[USER] Old [B3].dck", new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=2, filler_pairs=1, runner=runner,
        out_dir=tmp_path / "_compare", parallel=False)


def test_compare_fails_fast_on_a_name_forge_would_drop(
        cards, tmp_path, monkeypatch):
    cv = _compare_world(tmp_path, monkeypatch,
                        new_lines=(f"1 {VIRTUE}|WOE|157",))
    runner = _Runner()
    with pytest.raises(fn.ForgeNameError) as exc:
        _run_compare(cv, tmp_path, runner)
    assert runner.calls == 0
    assert VIRTUE in str(exc.value) and fn.REPAIR_COMMAND in str(exc.value)
    assert not (tmp_path / "_compare").exists()


def test_compare_runs_with_front_faces_and_split_cards(
        cards, tmp_path, monkeypatch):
    cv = _compare_world(tmp_path, monkeypatch,
                        new_lines=("1 Virtue of Courage|WOE|157", "1 Fire // Ice"))
    runner = _Runner()
    report = _run_compare(cv, tmp_path, runner)
    assert runner.calls == 1
    assert report.unsupported_cards == []
    assert report.forge_name_check == {"filler_dropped": {}, "unresolved": {}}
    assert report.to_dict()["unsupported_cards"] == []


def test_compare_reports_a_filler_but_runs(cards, tmp_path, monkeypatch, capsys):
    cv = _compare_world(tmp_path, monkeypatch,
                        filler_lines=(f"1 {VIRTUE}|WOE|157",))
    runner = _Runner()
    report = _run_compare(cv, tmp_path, runner)
    assert runner.calls == 1
    assert report.forge_name_check["filler_dropped"] == {
        "Filler0 [B3].dck": [VIRTUE]}
    assert "WARNING: filler deck Filler0 [B3].dck will play without 1 card(s)" \
        in capsys.readouterr().out


def test_compare_refuses_a_run_in_which_forge_dropped_a_compared_card(
        tmp_path, monkeypatch, capsys):
    """No card data (so the pre-run check cannot tell), and Forge's own
    output says it dropped a card of the NEW list: the pod played another
    list than the one on disk. Until 2026-12-30 the report was written
    with a "suspect" note; now the run is refused like the pre-run check
    refuses (ForgeNameError), with the warning printed and no report."""
    cv = _compare_world(tmp_path, monkeypatch,
                        new_lines=(f"1 {VIRTUE}|PWOE|157",),
                        filler_lines=(f"1 {STUMP}|MH3|259",))
    with pytest.raises(fn.ForgeNameError) as exc:
        _run_compare(cv, tmp_path, _Runner(stdout=FORGE_LOG + _POD))
    assert "not comparable" in str(exc.value) and VIRTUE in str(exc.value)
    out = capsys.readouterr().out
    assert "WARNING: Forge refused 1 card(s) of a compared deck" in out
    assert f"  - {VIRTUE} ([USER] New [B3].dck)" in out
    assert not list((tmp_path / "_compare").glob("*.json"))


def test_compare_keeps_a_card_forge_refused_in_a_filler_deck(
        tmp_path, monkeypatch, capsys):
    """A refused card of a FILLER deck does not stop the run: it is said
    and kept in the report."""
    cv = _compare_world(tmp_path, monkeypatch,
                        filler_lines=(f"1 {STUMP}|MH3|259",))
    report = _run_compare(cv, tmp_path, _Runner(stdout=FORGE_LOG + _POD))
    assert {"card": STUMP, "decks": ["Filler0 [B3].dck"],
            "compared": False} in report.unsupported_cards
    assert not any(row["compared"] for row in report.unsupported_cards)
    assert "NOTE: Forge refused" in capsys.readouterr().out
    assert report.old_stats.wins == 1 and report.new_stats.wins == 1


# --- run_ab_simulation ----------------------------------------------

def _ab_stdout(seats):
    turns = "\n".join(f"Turn: Turn 1 (Ai({i + 1})-{n})" for i, n in enumerate(seats))
    match = " ".join(f"Ai({i + 1})-{n}: {1 if i == 0 else 0}"
                     for i, n in enumerate(seats))
    return (f"{turns}\nGame Outcome: Turn 9\n"
            f"Game Result: Game 1 ended in 540000 ms. Ai(1)-{seats[0]} has won!\n"
            f"Match Result: {match}\n")


class _AbRunner:
    def __init__(self, prefix=""):
        self.calls = 0
        self.prefix = prefix

    def run(self, deck_filenames, num_games, **kwargs):
        self.calls += 1
        seats = [Path(n).stem for n in deck_filenames]
        return SimResult(cmd=["x"], returncode=0, duration_sec=0.1,
                         stdout=self.prefix + _ab_stdout(seats), stderr="",
                         timed_out=False, error=None)


def test_ab_sim_fails_before_any_game(cards, tmp_path, capsys):
    from commander_builder.forge_runner import run_ab_simulation
    a = _deck(tmp_path / "DeckA.dck", "1 Forest")
    b = tmp_path / "DeckB.dck"
    b.write_bytes(GOBBY.read_bytes())
    runner = _AbRunner()
    result = run_ab_simulation(a, b, games=2, runner=runner,
                               fillers=["f1.dck", "f2.dck"])
    assert runner.calls == 0
    assert result.status == "failed" and result.games == 0
    assert "Norman Osborn // Green Goblin" in result.error
    assert fn.REPAIR_COMMAND in result.error
    assert "ERROR: Forge would drop 2 card(s)" in capsys.readouterr().out


def test_ab_sim_keeps_what_forge_refused(tmp_path, capsys):
    from commander_builder.forge_runner import run_ab_simulation
    a = _deck(tmp_path / "DeckA.dck", "1 Forest")
    b = _deck(tmp_path / "DeckB.dck", f"1 {VIRTUE}|PWOE|157")
    _deck(tmp_path / "f1.dck", f"1 {STUMP}")
    _deck(tmp_path / "f2.dck", "1 Forest")
    runner = _AbRunner(prefix=FORGE_LOG)
    result = run_ab_simulation(a, b, games=2, runner=runner,
                               fillers=["f1.dck", "f2.dck"])
    # Deck B was played without a card: not comparable. The batch stops
    # after the game that showed it and is failed (no verdict).
    assert runner.calls == 1 and result.games == 1
    assert result.status == "failed" and "not comparable" in result.error
    assert result.unsupported_cards == [
        {"card": VIRTUE, "decks": ["DeckB.dck"], "compared": True},
        {"card": STUMP, "decks": ["f1.dck"], "compared": False},
        {"card": BRIDGE, "decks": [], "compared": False},
    ]
    assert result.to_dict()["unsupported_cards"][0]["card"] == VIRTUE
    assert "WARNING: Forge refused 1 card(s) of a compared deck" in \
        capsys.readouterr().out


def test_ab_sim_clean_run_has_an_empty_list(tmp_path):
    from commander_builder.forge_runner import run_ab_simulation
    a = _deck(tmp_path / "DeckA.dck", "1 Forest")
    b = _deck(tmp_path / "DeckB.dck", "1 Fire // Ice")
    result = run_ab_simulation(a, b, games=2, runner=_AbRunner(),
                               fillers=["f1.dck", "f2.dck"])
    assert result.games == 2 and result.unsupported_cards == []


# --- run_matchup ------------------------------------------------------

def test_run_matchup_fails_fast(cards, tmp_path, monkeypatch):
    from commander_builder import run_match
    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    (deck_dir / "[USER] Green Gobby [B4].dck").write_bytes(GOBBY.read_bytes())
    monkeypatch.setattr(run_match, "DECK_DIR", deck_dir)
    runner = _Runner()
    with pytest.raises(fn.ForgeNameError):
        run_match.run_matchup("[USER] Green Gobby [B4].dck", 4, runner=runner,
                              out_dir=tmp_path / "_m")
    assert runner.calls == 0


def test_gauntlet_fails_before_any_game(cards, tmp_path):
    from commander_builder.forge_batch import run_gauntlet_simulation
    deck = tmp_path / "[USER] Green Gobby [B4].dck"
    deck.write_bytes(GOBBY.read_bytes())
    runner = _AbRunner()
    result = run_gauntlet_simulation(
        deck, ["g1.dck", "g2.dck", "g3.dck"], games=4, runner=runner)
    assert runner.calls == 0 and result.status == "failed"
    assert fn.REPAIR_COMMAND in result.error


def test_auto_iterate_refuses_before_proposing_or_writing(
        cards, tmp_path, monkeypatch):
    from commander_builder import iteration_loop
    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    (deck_dir / "[USER] Green Gobby [B4].dck").write_bytes(GOBBY.read_bytes())
    monkeypatch.setattr(iteration_loop, "DECK_DIR", deck_dir)

    def no_proposal(*args, **kwargs):
        raise AssertionError("the proposer must not be called")
    monkeypatch.setattr(iteration_loop, "propose", no_proposal)
    with pytest.raises(fn.ForgeNameError):
        iteration_loop.propose_then_iterate(
            deck_filename="[USER] Green Gobby [B4].dck",
            new_deck_filename="[USER] Green Gobby v2 [B4].dck", bracket=4)
    assert sorted(p.name for p in deck_dir.iterdir()) == \
        ["[USER] Green Gobby [B4].dck"]


def test_compare_cli_exits_2_with_the_repair_command(
        cards, tmp_path, monkeypatch, capsys):
    cv = _compare_world(tmp_path, monkeypatch,
                        new_lines=(f"1 {VIRTUE}|WOE|157",))
    monkeypatch.setattr(cv, "_refuse_jar_override_outside_vendor", lambda: None)
    monkeypatch.setattr(cv.ForgeRunner, "locate",
                        classmethod(lambda cls: _Runner()))
    rc = cv.main(["--old", "[USER] Old [B3].dck", "--new",
                  "[USER] New [B3].dck", "--bracket", "3"])
    assert rc == 2
    out = capsys.readouterr().out
    assert "ERROR: Forge would drop 1 card(s)" in out and fn.REPAIR_COMMAND in out
