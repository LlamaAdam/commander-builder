"""run_match unit tests for the pure-Python helpers.

The actual matchup loop hits Forge subprocess, so we test only the deterministic
helpers here: pod construction, fallback opponent selection, summary formatting,
and the win-rate property.
"""
import json
from pathlib import Path

import pytest

from commander_builder.run_match import (
    MatchupReport,
    _build_pods,
    _format_summary,
    _load_pool,
)


def test_build_pods_each_has_user_plus_three_opponents():
    pods = _build_pods("U.dck", [f"o{i}" for i in range(6)], num_pods=2)
    for pod in pods:
        assert len(pod) == 4
        assert pod[0] == "U.dck"
        # No duplicates within a pod (user can't share a slot with itself).
        assert len(set(pod)) == 4


def test_build_pods_rotates_opponents_across_pods():
    pods = _build_pods("U.dck", [f"o{i}" for i in range(6)], num_pods=2)
    seen: set[str] = set()
    for pod in pods:
        seen.update(pod[1:])
    # With 6 opponents and 2 pods (3 slots each), we should reach all 6.
    assert seen == {f"o{i}" for i in range(6)}


def test_build_pods_handles_fewer_opponents_than_3x_pods():
    # 3 opponents, 3 pods — each pod must repeat the same trio rather than crash.
    pods = _build_pods("U.dck", ["o1", "o2", "o3"], num_pods=3)
    assert len(pods) == 3
    for pod in pods:
        assert set(pod[1:]) == {"o1", "o2", "o3"}


def test_build_pods_rejects_too_few_opponents():
    with pytest.raises(ValueError):
        _build_pods("U.dck", ["o1", "o2"], num_pods=1)


def test_load_pool_returns_empty_when_missing(tmp_path):
    assert _load_pool(99, pool_dir=tmp_path) == []


def test_load_pool_concatenates_pool_a_and_b(tmp_path):
    payload = {
        "bracket": 3,
        "pool_a": ["a1", "a2", "a3"],
        "pool_b": ["b1", "b2", "b3"],
    }
    (tmp_path / "B3.json").write_text(json.dumps(payload), encoding="utf-8")
    assert _load_pool(3, pool_dir=tmp_path) == ["a1", "a2", "a3", "b1", "b2", "b3"]


def test_win_rate_excludes_draws():
    r = MatchupReport(
        user_deck="U.dck", bracket=3, timestamp="x",
        games_played=10, user_wins=4, user_losses=4, draws=2,
    )
    # Decisive = 8, wins = 4 → 0.5
    assert r.win_rate == 0.5


def test_win_rate_zero_when_all_draws():
    r = MatchupReport(
        user_deck="U.dck", bracket=3, timestamp="x",
        games_played=3, user_wins=0, user_losses=0, draws=3,
    )
    assert r.win_rate == 0.0


def test_to_dict_includes_win_rate():
    r = MatchupReport(
        user_deck="U.dck", bracket=3, timestamp="x",
        games_played=4, user_wins=3, user_losses=1, draws=0,
    )
    d = r.to_dict()
    assert d["win_rate"] == 0.75
    # Draw-policy label (2026-07-19): run_match counts turn-cap draws as
    # plain draws (vs the A/B harness's 'resolve_survivor_leader').
    assert d["draw_policy"] == "plain_draw"


def test_format_summary_includes_record_line():
    r = MatchupReport(
        user_deck="U.dck", bracket=3, timestamp="x",
        games_played=6, user_wins=4, user_losses=2, draws=0,
        avg_user_ending_life=22.0, avg_user_damage_taken=18.0,
        avg_turns_when_won=12.5, avg_turns_when_lost=14.0,
    )
    s = _format_summary(r)
    assert "U.dck" in s
    assert "4W" in s and "2L" in s
    assert "win rate 66.7%" in s


# ---------------------------------------------------------------------------
# Pod-failure surfacing — failed pods must be reported, NOT counted as losses
# ---------------------------------------------------------------------------

def _setup_match_world(tmp_path, monkeypatch):
    """Stage a user deck + 3 opponents in a fake DECK_DIR and route
    run_matchup's pool lookup at them. Mirrors compare_versions'
    _setup_compare_world pattern — mock at the runner boundary only."""
    from commander_builder import run_match as rm

    deck_dir = tmp_path / "decks" / "commander"
    deck_dir.mkdir(parents=True)
    for name in [
        "[USER] Hero [B3].dck",
        "OppA [B3].dck",
        "OppB [B3].dck",
        "OppC [B3].dck",
    ]:
        (deck_dir / name).write_text(
            "[metadata]\nName=" + Path(name).stem + "\n[Main]\n1 Forest\n",
            encoding="utf-8",
        )
    monkeypatch.setattr(rm, "DECK_DIR", deck_dir)
    monkeypatch.setattr(
        rm, "_load_pool",
        lambda bracket: ["OppA [B3].dck", "OppB [B3].dck", "OppC [B3].dck"],
    )
    return rm


def test_run_matchup_excludes_crashed_pod_from_losses(
    tmp_path, monkeypatch, capsys,
):
    """The bug: games from crashed pods (partial per-game lines, no Match
    Result, nonzero rc) entered games_played unattributed and user_losses
    = decisive - wins booked every one of them as a user LOSS. They must
    be excluded and surfaced instead."""
    from commander_builder.forge_runner import SimResult

    rm = _setup_match_world(tmp_path, monkeypatch)

    # Pod 1: healthy — user ("Hero") wins 1 of 3 attributed games.
    good_stdout = (
        "Match Result: Ai(1)-Hero: 1 Ai(2)-OppA [B3]: 2 "
        "Ai(3)-OppB [B3]: 0 Ai(4)-OppC [B3]: 0\n"
        "Game Result: Game 1 ended in 60000 ms. Ai(1)-Hero has won!\n"
        "Game Result: Game 2 ended in 60000 ms. Ai(2)-OppA [B3] has won!\n"
        "Game Result: Game 3 ended in 60000 ms. Ai(2)-OppA [B3] has won!\n"
    )
    # Pod 2: JVM crashed mid-run after 2 games — per-game lines but no
    # trailing Match Result, nonzero exit code.
    crashed_stdout = (
        "Game Result: Game 1 ended in 60000 ms. Ai(2)-OppA [B3] has won!\n"
        "Game Result: Game 2 ended in 60000 ms. Ai(3)-OppB [B3] has won!\n"
    )
    results = iter([
        SimResult(cmd=["x"], returncode=0, duration_sec=1.0,
                  stdout=good_stdout, stderr="", timed_out=False, error=None),
        SimResult(cmd=["x"], returncode=1, duration_sec=0.5,
                  stdout=crashed_stdout, stderr="NPE", timed_out=False,
                  error=None),
    ])

    class FakeRunner:
        def run(self, *args, **kwargs):
            return next(results)

    report = rm.run_matchup(
        user_deck="[USER] Hero [B3].dck",
        bracket=3, games_per_pod=3, num_pods=2,
        runner=FakeRunner(),
        out_dir=tmp_path / "_matches",
    )

    # Only pod 1's attributed games count: 1W / 2L, NOT 1W / 4L.
    assert report.games_played == 3
    assert report.user_wins == 1
    assert report.user_losses == 2
    # The failure is flagged, not silently dropped.
    assert report.failed_pods == 1
    assert report.excluded_games == 2
    assert report.pod_failures[0]["reason"] == "Forge exited with code 1"
    assert report.pod_failures[0]["unattributed_games"] == 2
    # Both pods stay in the report (post-mortem data) with flags.
    assert len(report.pods) == 2
    assert report.pods[1]["pod_failed"] is True
    # to_dict carries the failure fields for status.py / report.py readers.
    d = report.to_dict()
    assert d["failed_pods"] == 1
    # Loud console warning + summary line.
    out = capsys.readouterr().out
    assert "FAILED" in out and "EXCLUDED" in out
    s = _format_summary(report)
    assert "1 failed pod(s) EXCLUDED" in s


def test_run_matchup_salvages_timed_out_pod_not_counted_as_losses(
    tmp_path, monkeypatch, capsys,
):
    """A timed-out pod with partial per-game lines but no Match Result gets
    a synthesized summary: finished games are attributed (user's win is
    kept as a WIN, not lost to dilution) and the truncation is flagged."""
    from commander_builder.forge_runner import SimResult

    rm = _setup_match_world(tmp_path, monkeypatch)

    partial = (
        "Game Result: Game 1 ended in 60000 ms. Ai(1)-Hero has won!\n"
        "Game Result: Game 2 ended in 60000 ms. Ai(2)-OppA [B3] has won!\n"
    )

    class FakeRunner:
        def run(self, *args, **kwargs):
            return SimResult(
                cmd=["x"], returncode=None, duration_sec=600.0,
                stdout=partial, stderr="", timed_out=True,
                error="Timed out after 600s",
            )

    report = rm.run_matchup(
        user_deck="[USER] Hero [B3].dck",
        bracket=3, games_per_pod=5, num_pods=1,
        runner=FakeRunner(),
        out_dir=tmp_path / "_matches",
    )
    # Pre-fix: games_played=2 with 0 attributed wins → 2 phantom losses.
    assert report.failed_pods == 0
    assert report.timed_out_pods == 1
    assert report.games_played == 2
    assert report.user_wins == 1
    assert report.user_losses == 1
    out = capsys.readouterr().out
    assert "TIMED OUT" in out


def test_run_matchup_draw_end_turn_not_counted_in_loss_turn_stats(
    tmp_path, monkeypatch,
):
    """The bug: a drawn game has winner_normalized None, which satisfied the
    old `winner_normalized != user_norm` loss branch, so the draw's end_turn
    (the turn cap — huge) was averaged into avg_turns_when_lost. Here the
    user wins game 1 (turn 10) and game 2 is a turn-cap draw (turn 50): with
    no actual losses, avg_turns_when_lost must be 0.0, not 50.0."""
    from commander_builder.forge_runner import SimResult

    rm = _setup_match_world(tmp_path, monkeypatch)

    stdout = (
        # Game 1 — Hero wins decisively at turn 10.
        "Turn: Turn 1 (Ai(1)-Hero)\n"
        "Life: Life: Ai(2)-OppA [B3] 40 > 0\n"
        "Game Outcome: Turn 10\n"
        "Game Result: Game 1 ended in 60000 ms. Ai(1)-Hero has won!\n"
        # Game 2 — turn-cap draw at turn 50, no winner attributed.
        "Turn: Turn 1 (Ai(1)-Hero)\n"
        "Life: Life: Ai(1)-Hero 40 > 20\n"
        "Stopping slow match as draw\n"
        "Game Outcome: Turn 50\n"
        "Game Result: Game 2 ended in 240000 ms\n"
        "Match Result: Ai(1)-Hero: 1 Ai(2)-OppA [B3]: 0 "
        "Ai(3)-OppB [B3]: 0 Ai(4)-OppC [B3]: 0\n"
    )

    class FakeRunner:
        def run(self, *args, **kwargs):
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=1.0,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    report = rm.run_matchup(
        user_deck="[USER] Hero [B3].dck",
        bracket=3, games_per_pod=2, num_pods=1,
        runner=FakeRunner(),
        out_dir=tmp_path / "_matches",
    )
    assert report.games_played == 2
    assert report.user_wins == 1
    assert report.draws == 1
    assert report.user_losses == 0          # decisive(1) - wins(1)
    assert report.avg_turns_when_won == 10.0
    # Pre-fix this was 50.0 — the draw's turn-cap end_turn booked as a loss.
    assert report.avg_turns_when_lost == 0.0


def test_run_matchup_timeout_with_nothing_salvageable_is_excluded(
    tmp_path, monkeypatch,
):
    """A pod that hung before any game finished contributes nothing —
    and, critically, no losses."""
    from commander_builder.forge_runner import SimResult

    rm = _setup_match_world(tmp_path, monkeypatch)

    class FakeRunner:
        def run(self, *args, **kwargs):
            return SimResult(
                cmd=["x"], returncode=None, duration_sec=600.0,
                stdout="Turn: Turn 9 (Ai(1)-Hero)\n", stderr="",
                timed_out=True, error="Timed out after 600s",
            )

    report = rm.run_matchup(
        user_deck="[USER] Hero [B3].dck",
        bracket=3, games_per_pod=3, num_pods=1,
        runner=FakeRunner(),
        out_dir=tmp_path / "_matches",
    )
    assert report.games_played == 0
    assert report.user_wins == 0
    assert report.user_losses == 0
    assert report.failed_pods == 1
    assert report.pod_failures[0]["timed_out"] is True


# --- opponents whose normalised name equals the deck under test ------------

def test_drop_name_collisions_splits_on_the_normalised_name():
    from commander_builder import run_match as rm
    kept, dropped = rm.drop_name_collisions(
        ["Hero [B3].dck", "OppA [B3].dck", "[USER] Hero [B4].dck", "OppB [B3].dck"],
        ["[USER] Hero [B3].dck"])
    assert kept == ["OppA [B3].dck", "OppB [B3].dck"]
    assert dropped == ["Hero [B3].dck", "[USER] Hero [B4].dck"]


def test_assert_no_name_collision_names_both_decks():
    from commander_builder import run_match as rm
    user = "[USER] Hero [B3].dck"
    rm.assert_no_name_collision([user, "OppA [B3].dck"], [user])   # fine
    with pytest.raises(RuntimeError) as exc:
        rm.assert_no_name_collision([user, "Hero [B3].dck"], [user])
    assert "'Hero [B3].dck'" in str(exc.value) and repr(user) in str(exc.value)


def test_run_matchup_leaves_out_an_opponent_named_like_the_user_deck(
        tmp_path, monkeypatch, capsys):
    """'Hero [B3].dck' in the pool would have its wins credited to
    '[USER] Hero [B3].dck'; it is left out and that is said."""
    rm = _setup_match_world(tmp_path, monkeypatch)
    monkeypatch.setattr(
        rm, "_load_pool",
        lambda bracket: ["Hero [B3].dck", "OppA [B3].dck", "OppB [B3].dck"],
    )

    class NeverRun:
        def run(self, *a, **k):
            raise AssertionError("no pod should run")

    with pytest.raises(RuntimeError, match="not enough B3 opponents"):
        rm.run_matchup("[USER] Hero [B3].dck", bracket=3, runner=NeverRun(),
                       out_dir=tmp_path / "out")
    assert "left out" in capsys.readouterr().out


def test_fallback_opponents_skip_a_deck_named_like_the_excluded_one(
        tmp_path, monkeypatch):
    rm = _setup_match_world(tmp_path, monkeypatch)
    (rm.DECK_DIR / "Hero [B3].dck").write_text(
        (rm.DECK_DIR / "OppA [B3].dck").read_text(encoding="utf-8"),
        encoding="utf-8")
    got = rm._fallback_opponents(3, exclude="[USER] Hero [B3].dck", n=10)
    assert got == ["OppA [B3].dck", "OppB [B3].dck", "OppC [B3].dck"]


# --- a salvaged pod lists every opponent seated in it (round 2) -------------
# Forge lines come from the captured log tests/fixtures/replays/multi_game.log.

def test_run_matchup_salvaged_pod_counts_winless_opponents(tmp_path, monkeypatch):
    """A rebuilt Match Result names only the seats that won. The opponents
    that won nothing still played the pod's games against the user."""
    from commander_builder import run_match as rm
    from commander_builder.forge_runner import SimResult

    decks = ["Beta Control [B3].dck", "Alpha Ramp [B3].dck",
             "Gamma Aggro [B3].dck", "Delta Combo [B3].dck"]
    deck_dir = tmp_path / "decks" / "commander"
    deck_dir.mkdir(parents=True)
    for name in decks:
        (deck_dir / name).write_text(
            "[metadata]\nName=" + Path(name).stem + "\n[Main]\n1 Forest\n",
            encoding="utf-8")
    monkeypatch.setattr(rm, "DECK_DIR", deck_dir)
    monkeypatch.setattr(rm, "_load_pool", lambda bracket: decks[1:])
    killed = (Path(__file__).parent / "fixtures" / "replays"
              / "multi_game.log").read_text(encoding="utf-8")
    assert "Match Result:" not in killed

    from tests._forge_seats import seat_like_forge

    class FakeRunner:
        def run(self, pod, *args, **kwargs):
            # Forge seats decks in command-line order and results are read
            # by seat: renumber the capture (Alpha Ramp was Ai(1) there)
            # to the order of this pod.
            return SimResult(cmd=["x"], returncode=None, duration_sec=600.0,
                             stdout=seat_like_forge(killed, pod), stderr="",
                             timed_out=True, error="Timed out after 600s")

    report = rm.run_matchup(user_deck=decks[0], bracket=3, games_per_pod=3,
                            num_pods=1, runner=FakeRunner(),
                            out_dir=tmp_path / "_matches")
    assert report.games_played == 2 and report.user_wins == 0
    assert report.per_opponent_record == {
        "Alpha Ramp": {"games": 2, "wins_vs_user": 1},
        "Gamma Aggro": {"games": 2, "wins_vs_user": 0},
        "Delta Combo": {"games": 2, "wins_vs_user": 0},
    }


# --- pods spread over the free Forge profiles (round 2) ---------------------

def test_run_matchup_without_a_runner_uses_the_free_profiles(tmp_path, monkeypatch):
    """No runner injected: one locked profile per worker, and the same
    report as the pods played one after another through one runner."""
    import threading
    import time

    from commander_builder import forge_runner as fr
    from commander_builder import run_match as rm
    from commander_builder.forge_batch import _PROFILE_LOCK_NAME

    decks = ["Alpha Ramp [B3].dck", "Beta Control [B3].dck",
             "Gamma Aggro [B3].dck", "Delta Combo [B3].dck"]
    deck_dir = tmp_path / "decks" / "commander"
    deck_dir.mkdir(parents=True)
    for name in decks:
        (deck_dir / name).write_text(
            "[metadata]\nName=" + Path(name).stem + "\n[Main]\n1 Forest\n",
            encoding="utf-8")
    monkeypatch.setattr(rm, "DECK_DIR", deck_dir)
    monkeypatch.setattr(rm, "_load_pool", lambda bracket: decks[1:])
    game = (Path(__file__).parent / "fixtures" / "replays"
            / "complete_game.log").read_text(encoding="utf-8")
    profiles = []
    for name in ("forge", "forge2"):
        (tmp_path / "vendor" / name).mkdir(parents=True)
        profiles.append(tmp_path / "vendor" / name)
    monkeypatch.setattr(fr, "VENDOR_FORGE", profiles[0])
    mu = threading.Lock()
    seen = {"profiles": set(), "active": {}, "shared": False, "unlocked": False,
            "kwargs": []}

    class ProfileRunner:
        def __init__(self, profile=None):
            self.forge_dir = profile

        def run(self, pod, num_games, **kwargs):
            key = str(self.forge_dir)
            with mu:
                seen["kwargs"].append(kwargs)
                if self.forge_dir is not None:
                    seen["profiles"].add(key)
                    if not (self.forge_dir / _PROFILE_LOCK_NAME).exists():
                        seen["unlocked"] = True
                seen["active"][key] = seen["active"].get(key, 0) + 1
                if seen["active"][key] > 1:
                    seen["shared"] = True
            time.sleep(0.05)
            with mu:
                seen["active"][key] -= 1
            return fr.SimResult(cmd=["x"], returncode=0, duration_sec=1.0,
                                stdout=game, stderr="", timed_out=False, error=None)

    monkeypatch.setattr(fr, "_runner_for", ProfileRunner)

    def play(**kw):
        d = rm.run_matchup(user_deck=decks[0], bracket=3, games_per_pod=1,
                           num_pods=4, out_dir=tmp_path / "_matches", **kw).to_dict()
        d.pop("timestamp")
        return d

    pooled = play()
    assert seen["profiles"] == {str(p) for p in profiles}
    assert not seen["shared"] and not seen["unlocked"]
    assert not any((p / _PROFILE_LOCK_NAME).exists() for p in profiles)
    # The decks are not in the profiles' own Forge folders, so every call
    # also names the deck folder (passed to Forge as -D).
    assert all(kw == {"keep_partial_output": True, "deck_dir": rm.DECK_DIR}
               for kw in seen["kwargs"])
    assert (pooled["games_played"], pooled["user_wins"]) == (4, 4)
    assert [pod["pod_index"] for pod in pooled["pods"]] == [1, 2, 3, 4]
    assert pooled == play(runner=ProfileRunner())


@pytest.fixture(autouse=True)
def _no_jar_override(monkeypatch):
    """The pooled paths treat a jar override specially; a developer's own
    COMMANDER_BUILDER_FORGE_JAR must not steer these tests."""
    monkeypatch.delenv("COMMANDER_BUILDER_FORGE_JAR", raising=False)
