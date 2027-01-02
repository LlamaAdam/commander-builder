"""compare_versions unit tests for offline helpers (no Forge subprocess).

Covers card-diff parsing, filler-pair selection, and the ComparisonReport
property surface. The actual `compare()` loop hits Forge — exercised live, not
in unit tests.
"""
import json
from pathlib import Path

import pytest

from commander_builder.compare_versions import (
    ComparisonReport,
    VersionStats,
    _format_summary,
    _is_decisive,
    _pick_filler_pairs,
    _read_main_section,
    diff_decks,
)


@pytest.fixture
def forge_seats_as_scripted():
    """Opt out of ``_scripted_runners_seat_like_forge``: the test scripts
    the exact seats it means."""


@pytest.fixture(autouse=True)
def _scripted_runners_seat_like_forge(request, monkeypatch):
    """Forge seats decks in command-line order and compare() reads results
    by that seat (2026-12-30). The scripted runners of this file return one
    fixed output whatever order the pod was passed in; renumber it to the
    order of the call, which is what Forge would have printed
    (tests/_forge_seats.py)."""
    if "forge_seats_as_scripted" in request.fixturenames:
        return
    from commander_builder import compare_versions as cv
    from tests._forge_seats import ForgeSeatedRunner

    real = cv._run_pod_games

    def _seated(runner, pod, *args, **kwargs):
        return real(ForgeSeatedRunner(runner), pod, *args, **kwargs)

    monkeypatch.setattr(cv, "_run_pod_games", _seated)


# --- _read_main_section / diff_decks ---------------------------------------

def _write_dck(tmp_path, name, lines):
    p = tmp_path / name
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def test_read_main_section_extracts_card_lines(tmp_path):
    p = _write_dck(tmp_path, "deck.dck", [
        "[metadata]",
        "Name=Test",
        "Moxfield=abc",
        "[Commander]",
        "1 Atraxa, Praetors' Voice|CMM|1",
        "[Main]",
        "1 Sol Ring|CMM|1",
        "1 Mana Crypt|2X2|2",
        "",
        "1 Forest|UNF|451",
    ])
    main = _read_main_section(p)
    assert main == [
        "1 Sol Ring|CMM|1",
        "1 Mana Crypt|2X2|2",
        "1 Forest|UNF|451",
    ]


def test_read_main_section_missing_file():
    from pathlib import Path
    assert _read_main_section(Path("/does/not/exist.dck")) == []


def test_read_main_section_stops_at_next_section(tmp_path):
    p = _write_dck(tmp_path, "deck.dck", [
        "[Main]",
        "1 A",
        "[Sideboard]",
        "1 B",
        "[Main]",
        "1 C",
    ])
    main = _read_main_section(p)
    # Both [Main] blocks contribute; [Sideboard] is excluded.
    assert "1 A" in main
    assert "1 C" in main
    assert "1 B" not in main


def test_diff_decks_added_and_removed(tmp_path):
    old = _write_dck(tmp_path, "old.dck", [
        "[Main]",
        "1 Sol Ring|CMM|1",
        "1 Mana Crypt|2X2|2",
        "1 Forest|UNF|451",
    ])
    new = _write_dck(tmp_path, "new.dck", [
        "[Main]",
        "1 Sol Ring|CMM|1",       # unchanged
        "1 Arcane Signet|CMM|3",  # added
        "1 Forest|UNF|451",       # unchanged
        # Mana Crypt removed
    ])
    diff = diff_decks(old, new)
    assert diff["added"] == ["1 Arcane Signet|CMM|3"]
    assert diff["removed"] == ["1 Mana Crypt|2X2|2"]


def test_diff_decks_quantity_change_shows_as_swap(tmp_path):
    """A quantity change is encoded as remove-old + add-new since the full
    line is the diff key. This is intentional — quantity matters for sims."""
    old = _write_dck(tmp_path, "old.dck", ["[Main]", "1 Foo"])
    new = _write_dck(tmp_path, "new.dck", ["[Main]", "2 Foo"])
    diff = diff_decks(old, new)
    assert "1 Foo" in diff["removed"]
    assert "2 Foo" in diff["added"]


# --- diff_deck_text — string-form diff for in-memory snapshots -------------

def test_diff_deck_text_basic_add_and_remove():
    from commander_builder.compare_versions import diff_deck_text
    old = "[metadata]\nName=A\n\n[Main]\n1 Forest\n1 Cultivate\n"
    new = "[metadata]\nName=B\n\n[Main]\n1 Forest\n1 Lotus Cobra\n"
    diff = diff_deck_text(old, new)
    assert "1 Lotus Cobra" in diff["added"]
    assert "1 Cultivate" in diff["removed"]


def test_diff_deck_text_handles_empty():
    from commander_builder.compare_versions import diff_deck_text
    diff = diff_deck_text("", "")
    assert diff["added"] == []
    assert diff["removed"] == []


def test_diff_deck_text_skips_non_main_sections():
    from commander_builder.compare_versions import diff_deck_text
    old = "[Commander]\n1 Edgar\n[Main]\n1 Forest\n"
    new = "[Commander]\n1 Edgar\n[Main]\n1 Mountain\n"
    diff = diff_deck_text(old, new)
    # Edgar in Commander section is excluded; only [Main] differs.
    assert diff["added"] == ["1 Mountain"]
    assert diff["removed"] == ["1 Forest"]


# --- _pick_filler_pairs ----------------------------------------------------

def test_pick_filler_pairs_uses_pool_when_available(tmp_path, monkeypatch):
    # Fake _load_pool to return a known list, isolating from on-disk state.
    pool = ["a.dck", "b.dck", "c.dck", "d.dck", "e.dck", "f.dck"]
    monkeypatch.setattr(
        "commander_builder.compare_versions._load_pool",
        lambda bracket: list(pool),
    )
    pairs = _pick_filler_pairs(bracket=3, exclude=["x.dck", "y.dck"], num_pairs=2)
    assert len(pairs) == 2
    for pair in pairs:
        assert len(pair) == 2
    # No pair contains the excluded decks.
    flat = [d for pair in pairs for d in pair]
    assert "x.dck" not in flat and "y.dck" not in flat


def test_pick_filler_pairs_excludes_versions_under_test(tmp_path, monkeypatch):
    pool = ["old.dck", "new.dck", "a.dck", "b.dck"]
    monkeypatch.setattr(
        "commander_builder.compare_versions._load_pool",
        lambda bracket: list(pool),
    )
    pairs = _pick_filler_pairs(bracket=3, exclude=["old.dck", "new.dck"], num_pairs=1)
    flat = [d for pair in pairs for d in pair]
    assert "old.dck" not in flat
    assert "new.dck" not in flat


def test_pick_filler_pairs_raises_when_too_few_candidates(monkeypatch):
    monkeypatch.setattr(
        "commander_builder.compare_versions._load_pool",
        lambda bracket: ["only_one.dck"],
    )
    monkeypatch.setattr(
        "commander_builder.compare_versions._fallback_opponents",
        lambda bracket, exclude, n: ["only_one.dck"],
    )
    with pytest.raises(RuntimeError):
        _pick_filler_pairs(bracket=3, exclude=["x.dck"], num_pairs=2)


# --- ComparisonReport.winner / .margin -------------------------------------

def _stats(name: str, wins: int) -> VersionStats:
    return VersionStats(deck_filename=name, wins=wins)


def test_winner_old_when_old_has_more_wins():
    r = ComparisonReport(
        old_deck="o", new_deck="n", bracket=3, timestamp="x",
        mode="pod", games_per_pod=10,
        old_stats=_stats("o", 7), new_stats=_stats("n", 3),
    )
    assert r.winner == "old"
    assert r.margin == 4


def test_winner_new_when_new_has_more_wins():
    r = ComparisonReport(
        old_deck="o", new_deck="n", bracket=3, timestamp="x",
        mode="pod", games_per_pod=10,
        old_stats=_stats("o", 2), new_stats=_stats("n", 8),
    )
    assert r.winner == "new"
    assert r.margin == 6


def test_winner_tie_when_equal():
    r = ComparisonReport(
        old_deck="o", new_deck="n", bracket=3, timestamp="x",
        mode="pod", games_per_pod=10,
        old_stats=_stats("o", 4), new_stats=_stats("n", 4),
    )
    assert r.winner == "tie"
    assert r.margin == 0


def test_to_dict_includes_winner_and_margin():
    r = ComparisonReport(
        old_deck="o", new_deck="n", bracket=3, timestamp="x",
        mode="pod", games_per_pod=10,
        old_stats=_stats("o", 4), new_stats=_stats("n", 6),
    )
    d = r.to_dict()
    assert d["winner"] == "new"
    assert d["margin"] == 2
    # 2026-08-14 additions (ADD-only — the dict is persisted and parsed
    # elsewhere): signed margin + head-to-head decisive count.
    assert d["signed_margin"] == 2
    assert d["h2h_decisive"] == 10
    # Draw-policy label (2026-07-19): compare() counts turn-cap draws as
    # plain draws; downstream analysis uses this to separate compare-shaped
    # reports from the A/B harness's 'resolve_survivor_leader' shape.
    assert d["draw_policy"] == "plain_draw"


def test_to_dict_signed_margin_negative_on_regression():
    """margin is abs() (legacy key, kept); signed_margin carries direction.
    A 3-7 regression must serialize signed_margin=-4 so an LLM (or any
    consumer) reading the dict alone cannot mistake it for a +4 gain."""
    r = ComparisonReport(
        old_deck="o", new_deck="n", bracket=3, timestamp="x",
        mode="pod", games_per_pod=10,
        old_stats=_stats("o", 7), new_stats=_stats("n", 3),
    )
    d = r.to_dict()
    assert d["margin"] == 4            # unchanged legacy abs key
    assert d["signed_margin"] == -4    # direction preserved
    assert d["winner"] == "old"
    assert d["h2h_decisive"] == 10


def test_to_json_round_trips():
    r = ComparisonReport(
        old_deck="o", new_deck="n", bracket=3, timestamp="x",
        mode="pod", games_per_pod=10,
        old_stats=_stats("o", 4), new_stats=_stats("n", 6),
    )
    d = json.loads(r.to_json())
    assert d["old_deck"] == "o"
    assert d["winner"] == "new"


# --- compare() — full integration with mocked Forge runner ---------------

def _staged_deck(path, body: str = "[Commander]\n1 Test\n"):
    """Write a minimal .dck at `path` so file-existence checks pass."""
    path.write_text(body, encoding="utf-8")
    return path


def test_compare_with_mocked_runner(tmp_path, monkeypatch):
    """compare() runs the full path: filler-pair selection → 2 pods → log_parser
    → game_analyzer → aggregation → JSON write. Mock at the runner boundary
    so the test stays offline."""
    from commander_builder import compare_versions
    from commander_builder.forge_runner import SimResult

    # Stage decks under a fake DECK_DIR.
    deck_dir = tmp_path / "decks" / "commander"
    deck_dir.mkdir(parents=True)
    for name in [
        "[USER] Old [B3].dck",
        "[USER] New [B3].dck",
        "FillerA [B3].dck",
        "FillerB [B3].dck",
        "FillerC [B3].dck",
        "FillerD [B3].dck",
    ]:
        _staged_deck(deck_dir / name)
    monkeypatch.setattr(compare_versions, "DECK_DIR", deck_dir)
    monkeypatch.setattr(compare_versions, "COMPARE_OUT_DIR", tmp_path / "_compare")
    # Force fallback opponents to use our deck_dir.
    monkeypatch.setattr(
        "commander_builder.run_match.DECK_DIR", deck_dir,
    )
    # No curated pool present → fallback path picks alphabetical.
    monkeypatch.setattr(
        "commander_builder.compare_versions._load_pool",
        lambda bracket: [],
    )

    # Hand-crafted Forge stdout: New wins both games of pod 1, Old wins pod 2.
    pod1_stdout = (
        "Match Result: Ai(1)-Old: 0 Ai(2)-New: 2 Ai(3)-FillerA: 0 Ai(4)-FillerB: 0\n"
        "Game Result: Game 1 ended in 60000 ms. Ai(2)-New has won!\n"
        "Game Result: Game 2 ended in 60000 ms. Ai(2)-New has won!\n"
    )
    pod2_stdout = (
        "Match Result: Ai(1)-Old: 2 Ai(2)-New: 0 Ai(3)-FillerC: 0 Ai(4)-FillerD: 0\n"
        "Game Result: Game 1 ended in 60000 ms. Ai(1)-Old has won!\n"
        "Game Result: Game 2 ended in 60000 ms. Ai(1)-Old has won!\n"
    )
    pod_results = iter([
        SimResult(cmd=["x"], returncode=0, duration_sec=120,
                  stdout=pod1_stdout, stderr="", timed_out=False, error=None),
        SimResult(cmd=["x"], returncode=0, duration_sec=120,
                  stdout=pod2_stdout, stderr="", timed_out=False, error=None),
    ])

    class FakeRunner:
        def run(self, *args, **kwargs):
            return next(pod_results)

    report = compare_versions.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3,
        games_per_pod=2,
        filler_pairs=2,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
    )

    # Equal wins across the two pods → tie.
    assert report.old_stats.wins == 2
    assert report.new_stats.wins == 2
    assert report.winner == "tie"
    assert report.margin == 0
    assert report.total_games == 4
    assert len(report.pods) == 2
    # JSON was persisted.
    out_files = list((tmp_path / "_compare").glob("*.json"))
    assert len(out_files) == 1


def test_compare_rejects_same_old_and_new(tmp_path, monkeypatch):
    from commander_builder import compare_versions
    monkeypatch.setattr(compare_versions, "DECK_DIR", tmp_path)
    _staged_deck(tmp_path / "Same [B3].dck")

    class FakeRunner:
        def run(self, *a, **kw):
            raise AssertionError("should fail before runner.run")

    with pytest.raises(ValueError):
        compare_versions.compare(
            old_deck="Same [B3].dck",
            new_deck="Same [B3].dck",
            bracket=3,
            runner=FakeRunner(),
        )


def test_compare_rejects_missing_old(tmp_path, monkeypatch):
    from commander_builder import compare_versions
    monkeypatch.setattr(compare_versions, "DECK_DIR", tmp_path)
    _staged_deck(tmp_path / "New [B3].dck")

    class FakeRunner:
        def run(self, *a, **kw):
            raise AssertionError("should fail before runner.run")

    with pytest.raises(FileNotFoundError):
        compare_versions.compare(
            old_deck="DoesNotExist [B3].dck",
            new_deck="New [B3].dck",
            bracket=3,
            runner=FakeRunner(),
        )


def test_compare_rejects_invalid_mode(tmp_path, monkeypatch):
    from commander_builder import compare_versions
    monkeypatch.setattr(compare_versions, "DECK_DIR", tmp_path)
    _staged_deck(tmp_path / "Old [B3].dck")
    _staged_deck(tmp_path / "New [B3].dck")

    class FakeRunner:
        def run(self, *a, **kw):
            raise AssertionError("should fail before runner.run")

    with pytest.raises(ValueError):
        compare_versions.compare(
            old_deck="Old [B3].dck",
            new_deck="New [B3].dck",
            bracket=3,
            mode="invalid",
            runner=FakeRunner(),
        )


def test_format_summary_shows_head_to_head_line():
    r = ComparisonReport(
        old_deck="old.dck", new_deck="new.dck", bracket=3, timestamp="x",
        mode="pod", games_per_pod=10, total_games=20, draws=2,
        old_stats=VersionStats(deck_filename="old.dck", wins=8, avg_ending_life=15.0),
        new_stats=VersionStats(deck_filename="new.dck", wins=10, avg_ending_life=22.0),
    )
    s = _format_summary(r)
    assert "OLD 8 - 10 NEW" in s
    assert "winner: NEW" in s
    assert "margin 2" in s


# ---------------------------------------------------------------------------
# Sprint 1A — parallel pod execution
# ---------------------------------------------------------------------------

def _staged_deck_min(path):
    """Lightweight .dck stub used by the parallelism tests."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "[metadata]\nName=" + path.stem + "\n[Commander]\n1 X\n[Main]\n1 Forest\n",
        encoding="utf-8",
    )


def _make_pod_stdout(old_wins: int, new_wins: int) -> str:
    """Build Forge stdout that the log_parser will read as the given W/L."""
    head = (
        f"Match Result: Ai(1)-Old: {old_wins} Ai(2)-New: {new_wins} "
        "Ai(3)-FillerA: 0 Ai(4)-FillerB: 0\n"
    )
    games = []
    for _ in range(old_wins):
        games.append(
            "Game Result: Game ended in 60000 ms. Ai(1)-Old has won!\n"
        )
    for _ in range(new_wins):
        games.append(
            "Game Result: Game ended in 60000 ms. Ai(2)-New has won!\n"
        )
    return head + "".join(games)


def _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2):
    from commander_builder import compare_versions
    deck_dir = tmp_path / "decks" / "commander"
    decks = ["[USER] Old [B3].dck", "[USER] New [B3].dck"]
    for i in range(num_filler_pairs * 2):
        decks.append(f"Filler{i} [B3].dck")
    for n in decks:
        _staged_deck_min(deck_dir / n)
    monkeypatch.setattr(compare_versions, "DECK_DIR", deck_dir)
    monkeypatch.setattr(compare_versions, "COMPARE_OUT_DIR", tmp_path / "_compare")
    monkeypatch.setattr("commander_builder.run_match.DECK_DIR", deck_dir)
    monkeypatch.setattr(
        "commander_builder.compare_versions._load_pool",
        lambda bracket: [],
    )
    return compare_versions, deck_dir


def test_compare_parallel_aggregates_pod_results_in_input_order(
    tmp_path, monkeypatch,
):
    """Parallel pods complete in arbitrary order. The aggregated report
    must still list pods in their original input order so
    `report.pods[i]` lines up with `report.filler_pairs_used[i]`."""
    import time
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)

    # Pod 0 sleeps long, pod 1 sleeps short — pod 1 will FINISH first
    # but must still land in slot 1 of report.pods.
    sleeps = [0.3, 0.05]
    pod_outputs = [_make_pod_stdout(2, 0), _make_pod_stdout(0, 2)]
    call_count = {"n": 0}

    class FakeRunner:
        def run(self, pod, *args, **kwargs):
            # The deck list identifies which pod we're in: pod 0 has
            # Filler0/Filler1, pod 1 has Filler2/Filler3.
            idx = 0 if "Filler0 [B3].dck" in pod else 1
            call_count["n"] += 1
            time.sleep(sleeps[idx])
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=sleeps[idx],
                stdout=pod_outputs[idx], stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3,
        games_per_pod=2,
        filler_pairs=2,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=True,
    )

    assert call_count["n"] == 2
    assert len(report.pods) == 2
    # Pod 0 (Old wins both) and Pod 1 (New wins both) → final tie.
    assert report.old_stats.wins == 2
    assert report.new_stats.wins == 2
    # Order check: pod 0 in report.pods uses Filler0/Filler1.
    assert "Filler0 [B3].dck" in report.pods[0]["pod"]
    assert "Filler2 [B3].dck" in report.pods[1]["pod"]
    # Pod indexes are 1-based and ordered.
    assert report.pods[0]["pod_index"] == 1
    assert report.pods[1]["pod_index"] == 2


def test_compare_parallel_runs_pods_concurrently(tmp_path, monkeypatch):
    """Two pods that each sleep S seconds, on a host with two Forge
    profiles, should complete in roughly S seconds total, not 2S (one
    profile per pod). Use a generous margin (1.6x) to keep this stable
    on slow CI."""
    import time

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)

    SLEEP = 0.4
    monkeypatch.setattr(
        cv, "_discover_profiles",
        lambda **_kw: [Path("vendor/forge"), Path("vendor/forge2")],
    )
    runner_for, tracker = _make_profile_tracking_runner_factory("t", sleep=SLEEP)
    monkeypatch.setattr(cv, "_runner_for", runner_for)

    t0 = time.monotonic()
    cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=_ExplodingRunner(),
        out_dir=tmp_path / "_compare",
        parallel=True,
    )
    elapsed_parallel = time.monotonic() - t0

    # Sequential would be ~2x SLEEP. Parallel should be much closer to SLEEP.
    # Allow generous slack for thread-pool overhead.
    assert len(tracker["profiles_used"]) == 2
    assert elapsed_parallel < SLEEP * 1.6, (
        f"parallel wall-time {elapsed_parallel:.2f}s, expected < "
        f"{SLEEP * 1.6:.2f}s - pods may not be running concurrently"
    )


def _overlap_counting_runner(stdout, tail="", sleep=0.1, forge_dir=None):
    """One runner shared by every pod. It records how many of its run()
    calls were in progress at the same time (two at once means two Forge
    processes in one profile) and every SimResult it hands out."""
    import threading
    import time
    from commander_builder.forge_runner import SimResult

    class Runner:
        def __init__(self):
            self._lock = threading.Lock()
            self._active = 0
            self.max_at_once = 0
            self.sims = []
            self.locked_during = []
            if forge_dir is not None:
                self.forge_dir = forge_dir
                self.forge_jar = Path("pinned-by-caller.jar")
                self.java_path = Path("caller-java")

        def run(self, pod, *args, **kwargs):
            with self._lock:
                self._active += 1
                self.max_at_once = max(self.max_at_once, self._active)
            if forge_dir is not None:
                self.locked_during.append(_lockfile(forge_dir).exists())
            time.sleep(sleep)
            with self._lock:
                self._active -= 1
            sim = SimResult(
                cmd=["x"], returncode=0, duration_sec=sleep,
                stdout=stdout, stderr="", timed_out=False, error=None,
                forge_log_tail=tail,
            )
            self.sims.append(sim)
            return sim

    return Runner()


def test_compare_parallel_with_one_runner_runs_pods_one_after_another(
    tmp_path, monkeypatch,
):
    """parallel=True with a caller-configured runner: there is one runner,
    so one Forge profile, and two Forge processes must never share a
    profile. The pods run one at a time and the report keeps its shape."""
    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=3)
    runner = _overlap_counting_runner(_make_pod_stdout(1, 1))

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=3,
        runner=runner,
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=False, suppress_seat_note=True,
    )

    assert runner.max_at_once == 1
    assert len(runner.sims) == 3
    assert [p["pod_index"] for p in report.pods] == [1, 2, 3]
    assert report.total_games == 6
    assert report.pods_planned == 3 and report.stopped_early is False


def test_compare_parallel_on_a_single_profile_host_runs_pods_one_after_another(
    tmp_path, monkeypatch,
):
    """One Forge profile on the host: its pods run one at a time."""
    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=3)
    monkeypatch.setattr(cv, "_discover_profiles", lambda **_kw: [Path("vendor/forge")])
    runner = _overlap_counting_runner(_make_pod_stdout(1, 1))

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=3,
        runner=runner,
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=False, suppress_seat_note=True,
    )

    assert runner.max_at_once == 1
    assert len(report.pods) == 3 and report.total_games == 6


def test_compare_parallel_with_one_runner_stops_early_without_an_extra_pod(
    tmp_path, monkeypatch,
):
    """The one-runner path stops like the sequential one: once the verdict
    is locked in, no further pod is started."""
    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=5)
    runner = _overlap_counting_runner(_make_pod_stdout(5, 0), sleep=0.01)

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=5, filler_pairs=5,
        runner=runner,
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=True, suppress_seat_note=True,
    )

    # 5-0, 5-0, 5-0: a lead of 15 with 10 games left after the third pod.
    assert len(runner.sims) == 3
    assert report.stopped_early is True
    assert [p["pod_index"] for p in report.pods] == [1, 2, 3]
    assert report.pods_planned == 5


def test_compare_sequential_fallback_used_when_parallel_false(
    tmp_path, monkeypatch,
):
    """parallel=False forces sequential execution; useful for
    deterministic logging / debug. Verify by checking elapsed time
    grows linearly with pod count."""
    import time
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)

    SLEEP = 0.2
    stdout = _make_pod_stdout(1, 1)

    class FakeRunner:
        def run(self, *args, **kwargs):
            time.sleep(SLEEP)
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=SLEEP,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    t0 = time.monotonic()
    cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False,
    )
    elapsed_seq = time.monotonic() - t0
    # Sequential 2 pods × SLEEP each → expect ~2 × SLEEP, allow slop.
    assert elapsed_seq >= SLEEP * 1.8, (
        f"sequential wall-time {elapsed_seq:.2f}s, expected >= "
        f"{SLEEP * 1.8:.2f}s — pods seem to have run concurrently"
    )


# ---------------------------------------------------------------------------
# Sprint 1B — adaptive early-stop
# ---------------------------------------------------------------------------

def test_is_decisive_locks_when_margin_exceeds_remaining_games():
    # 5 wins to 0 with 4 games remaining → can't be flipped → decisive.
    assert _is_decisive(old_wins=5, new_wins=0, games_remaining=4) is True


def test_is_decisive_not_decisive_when_remaining_could_flip():
    # 5 wins to 0 with 5 games remaining → could end 5-5 (tie). Not decisive.
    assert _is_decisive(old_wins=5, new_wins=0, games_remaining=5) is False


def test_is_decisive_close_match_is_not_decisive():
    assert _is_decisive(old_wins=3, new_wins=2, games_remaining=10) is False


def test_is_decisive_zero_remaining_is_always_decisive():
    assert _is_decisive(old_wins=0, new_wins=0, games_remaining=0) is True


def test_compare_early_stops_when_first_two_pods_decisive(tmp_path, monkeypatch):
    """Run 4 pods sequentially. After pod 2, cumulative is 10-0 with 10
    games remaining (2 pods × 5 games) — that's NOT yet decisive
    (margin equals remaining). After pod 3 it would be 15-0 with 5
    remaining, decisive. Test that pod 4 is skipped."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=4)

    # Each pod: Old wins all 5 games. After 3 pods cumulative is 15-0
    # with 5 remaining → margin 15 > 5 → decisive → cancel pod 4.
    stdout = _make_pod_stdout(5, 0)
    calls = {"n": 0}

    class FakeRunner:
        def run(self, *args, **kwargs):
            calls["n"] += 1
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=5, filler_pairs=4,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False,
        early_stop=True,
    )
    # Sequential + early-stop: should stop after pod 3 (not run pod 4).
    assert calls["n"] == 3
    assert report.stopped_early is True
    assert report.pods_planned == 4
    assert len(report.pods) == 3
    assert report.old_stats.wins == 15
    assert report.new_stats.wins == 0


def test_compare_does_not_early_stop_on_close_results(tmp_path, monkeypatch):
    """3-2 split per pod, 4 pods. Margin never exceeds remaining games
    so no early stop fires."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=4)

    stdout = _make_pod_stdout(3, 2)
    calls = {"n": 0}

    class FakeRunner:
        def run(self, *args, **kwargs):
            calls["n"] += 1
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=5, filler_pairs=4,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False,
        early_stop=True,
    )
    # All 4 pods ran.
    assert calls["n"] == 4
    assert report.stopped_early is False
    assert len(report.pods) == 4


def test_compare_early_stop_disabled_runs_all_pods(tmp_path, monkeypatch):
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=4)
    stdout = _make_pod_stdout(5, 0)
    calls = {"n": 0}

    class FakeRunner:
        def run(self, *args, **kwargs):
            calls["n"] += 1
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=5, filler_pairs=4,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False,
        early_stop=False,
    )
    # Even though decisive after pod 3, all 4 pods ran because
    # early_stop=False.
    assert calls["n"] == 4
    assert report.stopped_early is False
    assert len(report.pods) == 4


def test_compare_never_stops_on_first_pod_alone(tmp_path, monkeypatch):
    """Even if pod 1 is 5-0, we don't early-stop after a single pod —
    too noisy to trust without a second sample."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=4)
    # First pod massively decisive (5-0), but 3 pods × 5 = 15 games
    # remaining; margin is 5, so the "can it be flipped" check is True
    # (5 < 15). Even if it weren't, the explicit "skip first-pod" guard
    # in _check_early_stop() would block early-stop. Verify pod 2
    # always runs at minimum.
    stdout = _make_pod_stdout(5, 0)
    calls = {"n": 0}

    class FakeRunner:
        def run(self, *args, **kwargs):
            calls["n"] += 1
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=5, filler_pairs=4,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False,
        early_stop=True,
    )
    assert calls["n"] >= 2


# ---------------------------------------------------------------------------
# Sprint 1C — per-pod adaptive game-stop (intra-pod abort)
# ---------------------------------------------------------------------------

def test_pod_abort_check_fires_when_in_pod_margin_uncatchable():
    """Once in-pod margin > games-remaining, the abort callback returns
    True so the runner can kill the JVM."""
    from commander_builder.compare_versions import _make_pod_abort_check
    pod = ["[USER] Old [B3].dck", "[USER] New [B3].dck",
           "Filler1.dck", "Filler2.dck"]
    abort_check, state = _make_pod_abort_check(
        pod, pod[0], pod[1], games_per_pod=5,
    )
    # Game 1: New wins.
    assert abort_check(
        "Game Result: Game 1 ended in 60000 ms. Ai(2)-New has won!"
    ) is False
    # Game 2: New wins.
    assert abort_check(
        "Game Result: Game 2 ended in 60000 ms. Ai(2)-New has won!"
    ) is False
    # Game 3: New wins. After this margin=3, games_remaining=2 →
    # 3 > 2 → abort.
    assert abort_check(
        "Game Result: Game 3 ended in 60000 ms. Ai(2)-New has won!"
    ) is True
    assert state["new_wins"] == 3
    assert state["old_wins"] == 0
    assert state["aborted"] is True


def test_pod_abort_check_doesnt_fire_when_close():
    from commander_builder.compare_versions import _make_pod_abort_check
    pod = ["[USER] Old [B3].dck", "[USER] New [B3].dck"]
    abort_check, state = _make_pod_abort_check(
        pod, pod[0], pod[1], games_per_pod=5,
    )
    # Three games with 2-1 split → margin 1, remaining 2 → not decisive.
    assert abort_check(
        "Game Result: Game 1 ended in 60000 ms. Ai(1)-Old has won!"
    ) is False
    assert abort_check(
        "Game Result: Game 2 ended in 60000 ms. Ai(2)-New has won!"
    ) is False
    assert abort_check(
        "Game Result: Game 3 ended in 60000 ms. Ai(1)-Old has won!"
    ) is False
    assert state["aborted"] is False


def test_pod_abort_check_ignores_non_game_lines():
    from commander_builder.compare_versions import _make_pod_abort_check
    pod = ["[USER] Old [B3].dck", "[USER] New [B3].dck"]
    abort_check, _ = _make_pod_abort_check(pod, pod[0], pod[1], games_per_pod=5)
    assert abort_check("Phase: Ai(1)-Old A Untap") is False
    assert abort_check("Turn: Turn 5 (Ai(2)-New)") is False
    assert abort_check("") is False


def test_pod_abort_check_handles_filler_wins():
    """Filler wins consume games-remaining but don't shift the
    old-vs-new margin; verify the math stays consistent."""
    from commander_builder.compare_versions import _make_pod_abort_check
    pod = ["[USER] Old [B3].dck", "[USER] New [B3].dck",
           "Filler1.dck", "Filler2.dck"]
    abort_check, state = _make_pod_abort_check(
        pod, pod[0], pod[1], games_per_pod=5,
    )
    # 3 filler wins, 1 New win. Margin 1, remaining 1 → still possible
    # to flip (Old could win the last one) → not aborted.
    abort_check("Game Result: Game 1 ended in 60000 ms. Ai(3)-Filler1 has won!")
    abort_check("Game Result: Game 2 ended in 60000 ms. Ai(3)-Filler1 has won!")
    abort_check("Game Result: Game 3 ended in 60000 ms. Ai(3)-Filler1 has won!")
    res = abort_check("Game Result: Game 4 ended in 60000 ms. Ai(2)-New has won!")
    assert res is False
    assert state["games_seen"] == 4
    assert state["new_wins"] == 1
    assert state["old_wins"] == 0


def test_synthesize_match_result_builds_parseable_line():
    """When abort kills Forge before the trailing Match Result, the
    synthesized one must be in the format log_parser.parse() expects."""
    from commander_builder.compare_versions import _synthesize_match_result
    from commander_builder.log_parser import parse
    state = {
        "wins_by_seat_name": {
            (1, "Old"): 0, (2, "New"): 3,
            (3, "Filler1"): 0, (4, "Filler2"): 0,
        },
    }
    line = _synthesize_match_result(state)
    assert line.startswith("Match Result:")
    parsed = parse(line)
    by_name = {dr.name: dr.wins for dr in parsed.deck_results}
    assert by_name == {"Old": 0, "New": 3, "Filler1": 0, "Filler2": 0}


def test_compare_intra_pod_abort_synthesizes_results_when_killed(
    tmp_path, monkeypatch,
):
    """Full-pod simulation: stub a runner that emits per-game winner
    lines via on_line/abort_check, gets killed mid-pod, and verify
    the report counts the games that were actually played."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=1)

    # Build streaming output that the runner would produce: 3 games
    # where New wins all. After game 3 the abort_check fires (margin
    # 3 > remaining 2 in a 5-game pod).
    per_game_lines = [
        f"Game Result: Game {i} ended in 60000 ms. Ai(2)-New has won!\n"
        for i in (1, 2, 3)
    ]

    class StreamingFakeRunner:
        def run(self, pod, num_games, game_format="commander",
                timeout_sec=None, stream=False, on_line=None,
                abort_check=None):
            # Stream each per-game line through abort_check; stop when
            # it returns True. Don't append a Match Result line —
            # compare_versions._run_one_pod should synthesize one.
            stdout_emitted = ""
            killed = False
            for line in per_game_lines:
                stdout_emitted += line
                if abort_check is not None and abort_check(line.rstrip("\n")):
                    killed = True
                    break
            return SimResult(
                cmd=["x"], returncode=0 if not killed else -9,
                duration_sec=0.5,
                stdout=stdout_emitted, stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=5, filler_pairs=1,
        runner=StreamingFakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False,
    )
    # New won 3 games and the pod was aborted; report should reflect it.
    assert report.pods[0]["intra_pod_aborted"] is True
    assert report.pods[0]["games_actually_played"] == 3
    assert report.new_stats.wins == 3
    assert report.old_stats.wins == 0
    # total_games counts what Forge actually played, not what we
    # asked for.
    assert report.total_games == 3


def test_compare_intra_pod_abort_disabled_runs_full_pod(tmp_path, monkeypatch):
    """When intra-pod abort doesn't fire (close match), the full pod
    runs and the trailing Match Result line is honored."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=1)

    full_stdout = (
        "Game Result: Game 1 ended in 60000 ms. Ai(1)-Old has won!\n"
        "Game Result: Game 2 ended in 60000 ms. Ai(2)-New has won!\n"
        "Game Result: Game 3 ended in 60000 ms. Ai(1)-Old has won!\n"
        "Game Result: Game 4 ended in 60000 ms. Ai(2)-New has won!\n"
        "Game Result: Game 5 ended in 60000 ms. Ai(2)-New has won!\n"
        "Match Result: Ai(1)-Old: 2 Ai(2)-New: 3 Ai(3)-Filler0: 0 Ai(4)-Filler1: 0\n"
    )

    class StreamingFakeRunner:
        def run(self, pod, num_games, game_format="commander",
                timeout_sec=None, stream=False, on_line=None,
                abort_check=None):
            for line in full_stdout.splitlines(True):
                if abort_check is not None:
                    abort_check(line.rstrip("\n"))
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.5,
                stdout=full_stdout, stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=5, filler_pairs=1,
        runner=StreamingFakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False,
    )
    assert report.pods[0]["intra_pod_aborted"] is False
    assert report.pods[0]["games_actually_played"] == 5
    assert report.old_stats.wins == 2
    assert report.new_stats.wins == 3


# ---------------------------------------------------------------------------
# Sprint 1E — auto-tuned filler_pairs by CPU count
# ---------------------------------------------------------------------------

def test_auto_filler_pairs_scales_with_cores(monkeypatch):
    from commander_builder.compare_versions import auto_filler_pairs
    monkeypatch.setattr("commander_builder.compare_versions.os.cpu_count",
                        lambda: 8)
    # 8 cores → cap at 4.
    assert auto_filler_pairs() == 4


def test_auto_filler_pairs_caps_at_four():
    """Capped to avoid spawning more JVMs than reasonable on a beefy box."""
    from commander_builder.compare_versions import auto_filler_pairs
    # 16 cores still returns 4 — pods past the cap just queue up.
    import unittest.mock as _m
    with _m.patch(
        "commander_builder.compare_versions.os.cpu_count", return_value=16,
    ):
        assert auto_filler_pairs() == 4


def test_auto_filler_pairs_floors_at_two(monkeypatch):
    from commander_builder.compare_versions import auto_filler_pairs
    # 1-core box should still get 2 pairs so the filler-pair averaging
    # has something to average. The pods will run sequentially.
    monkeypatch.setattr("commander_builder.compare_versions.os.cpu_count",
                        lambda: 1)
    assert auto_filler_pairs() == 2


def test_auto_filler_pairs_handles_none_cpu_count(monkeypatch):
    """os.cpu_count() returns None on some platforms; we should still
    produce a sane default."""
    from commander_builder.compare_versions import auto_filler_pairs
    monkeypatch.setattr("commander_builder.compare_versions.os.cpu_count",
                        lambda: None)
    assert auto_filler_pairs() == 2


def test_compare_single_pod_skips_threadpool(tmp_path, monkeypatch):
    """1v1 mode runs a single pod. We don't need a threadpool for that;
    verify it still works and the threadpool short-circuits."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch)

    stdout = _make_pod_stdout(2, 0)

    class FakeRunner:
        def __init__(self):
            self.calls = 0
        def run(self, *args, **kwargs):
            self.calls += 1
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    fr = FakeRunner()
    report = cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=2,
        mode="1v1",
        runner=fr,
        out_dir=tmp_path / "_compare",
        parallel=True,
    )
    assert fr.calls == 1
    assert len(report.pods) == 1
    assert report.old_stats.wins == 2
    assert report.new_stats.wins == 0


# ---------------------------------------------------------------------------
# End-to-end Name= alignment — snapshot writer -> Forge names -> attribution
# ---------------------------------------------------------------------------

def test_compare_attributes_wins_from_snapshot_decks_internal_names(
    tmp_path, monkeypatch,
):
    """Regression for the snapshot-Name= misattribution.

    Real Forge reports each seat's [metadata] Name= field in its Match
    Result lines — NOT the filename. snapshot() used to be a plain copy,
    so '[USER] My Deck v1 [B3].dck' and '... v2 ...' both reported the
    SOURCE deck's 'Name=My Deck'; _aggregate_pod (which keys on the
    normalized filenames 'My Deck v1' / 'My Deck v2') matched neither and
    every snapshot A/B scored 0-0.

    This test drives the REAL snapshot writer, then fakes only the Forge
    boundary: the fake runner reads each pod deck's Name= from disk (as
    Forge would) and reports those names. With the plain-copy writer the
    assertions below read 0-0; with the Name=-stamping writer the wins
    land on the correct versions.
    """
    import re as _re

    from commander_builder import compare_versions as cv
    from commander_builder.forge_runner import SimResult
    from commander_builder.snapshot_deck import snapshot

    deck_dir = tmp_path / "decks" / "commander"
    deck_dir.mkdir(parents=True)
    src = deck_dir / "[USER] My Deck [B3].dck"
    # Name= as moxfield_import writes it: the RAW deck name, not the stem.
    src.write_text(
        "[metadata]\nName=My Deck\n[Commander]\n1 Cmdr\n[Main]\n1 Forest\n",
        encoding="utf-8",
    )
    for f in ("Filler0 [B3].dck", "Filler1 [B3].dck"):
        p = deck_dir / f
        p.write_text(
            f"[metadata]\nName={p.stem}\n[Commander]\n1 X\n[Main]\n1 Forest\n",
            encoding="utf-8",
        )

    # Stage v1/v2 through the real writer under test.
    v1 = snapshot("[USER] My Deck [B3].dck", "v1", base=deck_dir)
    v2 = snapshot("[USER] My Deck [B3].dck", "v2", base=deck_dir)
    assert v1.name == "[USER] My Deck v1 [B3].dck"
    assert v2.name == "[USER] My Deck v2 [B3].dck"

    monkeypatch.setattr(cv, "DECK_DIR", deck_dir)
    monkeypatch.setattr(
        cv, "_load_pool",
        lambda bracket: ["Filler0 [B3].dck", "Filler1 [B3].dck"],
    )

    def _name_of(deck_filename: str) -> str:
        """What Forge would report for this seat: the internal Name=."""
        text = (deck_dir / deck_filename).read_text(encoding="utf-8")
        m = _re.search(r"^Name=(.+)$", text, _re.MULTILINE)
        assert m, f"{deck_filename} has no Name= line"
        return m.group(1)

    class FakeRunner:
        """Replays a fixed 2-1-0-0 pod using the decks' INTERNAL names."""

        def run(self, pod, num_games=0, **kwargs):
            names = [_name_of(f) for f in pod]
            wins = [2, 1, 0, 0]
            match = " ".join(
                f"Ai({i + 1})-{n}: {w}"
                for i, (n, w) in enumerate(zip(names, wins))
            )
            games = "".join(
                f"Game Result: Game ended in 60000 ms. "
                f"Ai({i + 1})-{n} has won!\n"
                for i, (n, w) in enumerate(zip(names, wins))
                for _ in range(w)
            )
            return SimResult(
                cmd=["fake"], returncode=0, duration_sec=0.01,
                stdout=f"Match Result: {match}\n{games}",
                stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck=v1.name,
        new_deck=v2.name,
        bracket=3,
        games_per_pod=3,
        filler_pairs=1,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False,
    )

    # Seat 1 (v1) won 2, seat 2 (v2) won 1. Pre-fix both stats read 0
    # because 'My Deck' normalized to neither 'My Deck v1' nor 'My Deck v2'.
    assert report.old_stats.wins == 2
    assert report.new_stats.wins == 1


# ---------------------------------------------------------------------------
# Pod-failure surfacing — crashed / timed-out pods must not dilute stats
# ---------------------------------------------------------------------------

def test_salvage_wins_from_stdout_parses_per_game_lines():
    """Post-hoc salvage must recover the same per-game winner tallies the
    streaming abort-check would have accumulated."""
    from commander_builder.compare_versions import (
        _salvage_wins_from_stdout,
        _synthesize_match_result,
    )
    from commander_builder.log_parser import parse

    stdout = (
        "Turn: Turn 3 (Ai(1)-Old)\n"
        "Game Result: Game 1 ended in 60000 ms. Ai(2)-New has won!\n"
        "Game Result: Game 2 ended in 60000 ms. Ai(1)-Old has won!\n"
        "Game Result: Game 3 ended in 60000 ms. Ai(2)-New has won!\n"
    )
    state = _salvage_wins_from_stdout(stdout)
    assert state["games_seen"] == 3
    line = _synthesize_match_result(state)
    parsed = parse(line)
    by_name = {dr.name: dr.wins for dr in parsed.deck_results}
    assert by_name == {"Old": 1, "New": 2}


def test_compare_excludes_crashed_pod_and_flags_report(
    tmp_path, monkeypatch, capsys,
):
    """A pod whose JVM died at startup (nonzero rc, no games) used to
    contribute 0 games with no warning; a pod that crashed mid-run with
    per-game lines but no Match Result silently DILUTED win rates. Both
    must now be excluded and surfaced."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    good_stdout = _make_pod_stdout(2, 0)

    class FakeRunner:
        def run(self, pod, *args, **kwargs):
            if "Filler0 [B3].dck" in pod:
                return SimResult(
                    cmd=["x"], returncode=0, duration_sec=1.0,
                    stdout=good_stdout, stderr="", timed_out=False, error=None,
                )
            # Pod 2: JVM crash — nonzero rc, nothing usable on stdout.
            return SimResult(
                cmd=["x"], returncode=1, duration_sec=0.1,
                stdout="", stderr="java.lang.NoClassDefFoundError",
                timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False,
        early_stop=False,
    )

    # Only the healthy pod's games count.
    assert report.total_games == 2
    assert report.old_stats.wins == 2
    assert report.new_stats.wins == 0
    # The failure is flagged everywhere a consumer might look.
    assert report.failed_pods == 1
    assert len(report.pod_failures) == 1
    assert report.pod_failures[0]["reason"] == "Forge exited with code 1"
    # The failed pod still appears in the pods list (post-mortem data)
    # with its failure flag set.
    assert len(report.pods) == 2
    failed_entries = [p for p in report.pods if p["pod_failed"]]
    assert len(failed_entries) == 1
    assert failed_entries[0]["failure_reason"] == "Forge exited with code 1"
    # to_dict carries the new fields for the web dashboard / analyst.
    d = report.to_dict()
    assert d["failed_pods"] == 1
    assert d["pod_failures"][0]["returncode"] == 1
    # Loud warning on the console.
    out = capsys.readouterr().out
    assert "FAILED" in out and "EXCLUDED" in out


def test_compare_crashed_pod_partial_games_not_counted_as_dilution(
    tmp_path, monkeypatch,
):
    """The exact dilution vector from the bug report: a killed pod streamed
    N per-game winner lines but no trailing Match Result. parse() yields
    games_completed=N with deck_results=[] — pre-fix those N games entered
    total_games with 0 wins for both sides. Crashes are NOT salvaged
    (consistent with forge_runner's A/B policy) so the games must be
    excluded entirely."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=1)
    partial = (
        "Game Result: Game 1 ended in 60000 ms. Ai(2)-New has won!\n"
        "Game Result: Game 2 ended in 60000 ms. Ai(2)-New has won!\n"
    )

    class FakeRunner:
        def run(self, *args, **kwargs):
            return SimResult(
                cmd=["x"], returncode=137, duration_sec=5.0,
                stdout=partial, stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=5, filler_pairs=1,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False,
    )
    # Pre-fix: total_games == 2 with 0 wins each (silent dilution).
    assert report.total_games == 0
    assert report.failed_pods == 1
    assert report.excluded_games == 2
    assert report.pod_failures[0]["unattributed_games"] == 2


def test_compare_timeout_salvages_partial_games_via_synthesis(
    tmp_path, monkeypatch, capsys,
):
    """A timed-out pod that streamed per-game winner lines but was killed
    before the trailing Match Result gets a synthesized one (same as the
    intra-pod abort path): the finished games are attributed and counted,
    the truncation is flagged, and nothing is booked as a phantom loss."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=1)
    partial = (
        "Game Result: Game 1 ended in 60000 ms. Ai(2)-New has won!\n"
        "Game Result: Game 2 ended in 60000 ms. Ai(1)-Old has won!\n"
    )

    class FakeRunner:
        calls = 0

        def run(self, *args, **kwargs):
            # The first Forge call finishes two games and hangs in the
            # third; the follow-up calls for the remaining games (the pod
            # goes on after a timeout) hang with nothing finished.
            FakeRunner.calls += 1
            return SimResult(
                cmd=["x"], returncode=None, duration_sec=600.0,
                stdout=partial if FakeRunner.calls == 1 else "", stderr="",
                timed_out=True, error="Timed out after 600s",
            )

    report = cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=5, filler_pairs=1,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False,
    )
    # Pre-fix: total_games == 2 with 0 wins for both sides. Post-fix the
    # two finished games are attributed 1-1 via the synthesized summary.
    assert report.failed_pods == 0
    assert report.timed_out_pods == 1
    assert report.old_stats.wins == 1
    assert report.new_stats.wins == 1
    assert report.total_games == 2
    assert report.pods[0]["timeout_salvaged"] is True
    out = capsys.readouterr().out
    assert "TIMED OUT" in out


def test_compare_timeout_with_nothing_salvageable_is_excluded(
    tmp_path, monkeypatch, capsys,
):
    """A pod that hung before ANY game finished (no per-game winner lines)
    has nothing to salvage: it is a failed pod, excluded and warned."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=1)

    class FakeRunner:
        def run(self, *args, **kwargs):
            return SimResult(
                cmd=["x"], returncode=None, duration_sec=600.0,
                stdout="Turn: Turn 12 (Ai(1)-Old)\n", stderr="",
                timed_out=True, error="Timed out after 600s",
            )

    report = cv.compare(
        old_deck="[USER] Old [B3].dck",
        new_deck="[USER] New [B3].dck",
        bracket=3, games_per_pod=5, filler_pairs=1,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False,
    )
    assert report.total_games == 0
    assert report.failed_pods == 1
    assert report.timed_out_pods == 0
    assert report.pod_failures[0]["timed_out"] is True
    assert "Timed out" in report.pod_failures[0]["reason"]
    out = capsys.readouterr().out
    assert "FAILED" in out and "EXCLUDED" in out


# ---------------------------------------------------------------------------
# Seat-order alternation — first-player-bias fix
#
# Forge keeps seat 1 on the play for every game of an invocation, and
# compare() used to build EVERY pod as [old, new, *fillers] — so the old
# deck was on the play for every game of every pod, tilting verdicts
# toward "reverted". compare() now alternates the head-to-head pair's
# seat order by pod index parity (run_ab_simulation's per-game
# alternation, at pod granularity).
# ---------------------------------------------------------------------------

OLD = "[USER] Old [B3].dck"
NEW = "[USER] New [B3].dck"


def test_compare_alternates_h2h_seat_order_across_pods(
    tmp_path, monkeypatch, capsys,
):
    """Even pod index seats OLD first, odd seats NEW first; fillers stay
    in seats 3+4 either way. The runner receives the flipped order and
    the report records it truthfully."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    stdout = _make_pod_stdout(1, 1)
    captured: list[list[str]] = []

    class FakeRunner:
        def run(self, pod, *args, **kwargs):
            captured.append(list(pod))
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False, early_stop=False,
    )

    # Pod 0: old-first. Pod 1: new-first.
    assert captured[0][:2] == [OLD, NEW]
    assert captured[1][:2] == [NEW, OLD]
    # Only the head-to-head pair flips; fillers keep seats 3+4.
    assert captured[0][2:] == ["Filler0 [B3].dck", "Filler1 [B3].dck"]
    assert captured[1][2:] == ["Filler2 [B3].dck", "Filler3 [B3].dck"]
    # Report provenance reads true: pod list is the actual seat order and
    # the explicit orientation field matches.
    assert report.pods[0]["pod"][0] == OLD
    assert report.pods[1]["pod"][0] == NEW
    assert report.pods[0]["h2h_seat_order"] == "old_first"
    assert report.pods[1]["h2h_seat_order"] == "new_first"
    # Even pod count → no residual-imbalance note.
    assert "odd pod count" not in capsys.readouterr().out


def test_compare_attribution_seat_agnostic_when_pod_flipped(
    tmp_path, monkeypatch,
):
    """A flipped pod's Forge stdout lists the NEW deck's Match Result
    first (it sits in seat 1). Attribution keys on normalized deck NAMES
    (_aggregate_pod), never seat, so wins must land on the right version
    regardless of orientation."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)

    # Pod 0 (old-first): Old wins both from seat 1.
    pod0_stdout = _make_pod_stdout(2, 0)
    # Pod 1 (new-first): New wins both from seat 1 — names appear in
    # FLIPPED order, exactly as real Forge would print them.
    pod1_stdout = (
        "Match Result: Ai(1)-New: 2 Ai(2)-Old: 0 "
        "Ai(3)-Filler2: 0 Ai(4)-Filler3: 0\n"
        "Game Result: Game 1 ended in 60000 ms. Ai(1)-New has won!\n"
        "Game Result: Game 2 ended in 60000 ms. Ai(1)-New has won!\n"
    )

    class FakeRunner:
        def run(self, pod, *args, **kwargs):
            # Filler membership identifies the pod (stable regardless of
            # the head-to-head flip).
            stdout = pod0_stdout if "Filler0 [B3].dck" in pod else pod1_stdout
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False, early_stop=False,
    )

    # 2 wins each — the flipped pod's wins credited to NEW, not OLD.
    assert report.old_stats.wins == 2
    assert report.new_stats.wins == 2
    assert report.winner == "tie"
    assert report.total_games == 4


def test_compare_odd_pod_count_prints_residual_imbalance_note(
    tmp_path, monkeypatch, capsys,
):
    """With an odd pod count the alternation can't cancel exactly — OLD
    (parity 0) gets ceil(n/2) seat-1 pods. A one-line note must surface
    the residual."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=3)
    stdout = _make_pod_stdout(1, 1)
    captured: list[list[str]] = []

    class FakeRunner:
        def run(self, pod, *args, **kwargs):
            captured.append(list(pod))
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=3,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False, early_stop=False,
    )

    # Pods alternate O, N, O — OLD holds 2 of 3 seat-1 pods.
    assert [p[0] for p in captured] == [OLD, NEW, OLD]
    out = capsys.readouterr().out
    assert "odd pod count (3)" in out
    assert "OLD" in out and "extra seat-1" in out


def test_compare_seat_parity_shifts_alternation_phase(
    tmp_path, monkeypatch, capsys,
):
    """seat_parity=1 inverts the phase: pod 0 seats NEW first. Used by
    meta_test to balance the user deck's seat across single-pod
    comparisons. The odd-count note then names NEW as the beneficiary."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=3)
    stdout = _make_pod_stdout(1, 1)
    captured: list[list[str]] = []

    class FakeRunner:
        def run(self, pod, *args, **kwargs):
            captured.append(list(pod))
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=3,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False, early_stop=False,
        seat_parity=1,
    )

    assert [p[0] for p in captured] == [NEW, OLD, NEW]
    out = capsys.readouterr().out
    assert "odd pod count (3)" in out
    assert "NEW" in out


def test_compare_absorbed_seat_balance_field_and_note_under_early_stop(
    tmp_path, monkeypatch, capsys,
):
    """The odd-pod-count note reasons about PLANNED pods; early-stop can
    leave the ABSORBED set imbalanced with an even plan and no warning.
    4 pods planned (2 old-first / 2 new-first); OLD sweeps every game so
    the sequential loop stops after 3 absorbed pods — 2 old-first vs 1
    new-first. The report must carry the absorbed split and a note must
    surface that it differs from the planned parity."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=4)
    stdout = _make_pod_stdout(2, 0)  # OLD sweeps → margin grows fast

    class FakeRunner:
        def run(self, pod, *args, **kwargs):
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=4,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False, early_stop=True,
    )

    # Early stop fired after 3 of 4 planned pods (margin 6 > 2 remaining).
    assert report.stopped_early is True
    assert report.pods_planned == 4
    assert len(report.pods) == 3
    # Absorbed set: pods 0,1,2 alternate old/new/old-first → 2/1.
    assert report.h2h_seat_balance == {"old_first": 2, "new_first": 1}
    # The split rides into the persisted dict shape.
    assert report.to_dict()["h2h_seat_balance"] == {
        "old_first": 2, "new_first": 1,
    }
    out = capsys.readouterr().out
    assert "absorbed-pod seat balance" in out
    assert "OLD on the play in 2 pod(s), NEW in 1" in out
    assert "planned 2/2" in out


def test_compare_full_even_run_populates_balance_without_note(
    tmp_path, monkeypatch, capsys,
):
    """A full even-count run is exactly balanced: the field is populated
    (1/1) but no absorbed-balance note prints — it would be pure noise."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    stdout = _make_pod_stdout(1, 1)

    class FakeRunner:
        def run(self, pod, *args, **kwargs):
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False, early_stop=False,
    )

    assert report.h2h_seat_balance == {"old_first": 1, "new_first": 1}
    assert "absorbed-pod seat balance" not in capsys.readouterr().out


def test_compare_suppress_seat_note_silences_prints_keeps_fields(
    tmp_path, monkeypatch, capsys,
):
    """suppress_seat_note=True (meta_test's batch mode) silences BOTH seat
    notes — the odd-pod residual and the absorbed-balance line — but the
    h2h_seat_balance field still populates so the caller can build its own
    aggregate line."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=3)
    stdout = _make_pod_stdout(1, 1)

    class FakeRunner:
        def run(self, pod, *args, **kwargs):
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=3,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=False, early_stop=False,
        suppress_seat_note=True,
    )

    out = capsys.readouterr().out
    assert "odd pod count" not in out
    assert "absorbed-pod seat balance" not in out
    # Telemetry survives suppression: 3 pods alternate O/N/O.
    assert report.h2h_seat_balance == {"old_first": 2, "new_first": 1}


def test_compare_parallel_pods_alternate_by_stable_index(
    tmp_path, monkeypatch,
):
    """The parallel path must key the flip on the pod's ORIGINAL index,
    not thread completion order. Pod 1 finishes before pod 0 here; the
    orientation must still follow input order (pod 0 old-first, pod 1
    new-first)."""
    import time
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    stdout = _make_pod_stdout(1, 1)
    captured: list[list[str]] = []

    class FakeRunner:
        def run(self, pod, *args, **kwargs):
            captured.append(list(pod))
            # Pod 0 (Filler0/Filler1) sleeps longer so pod 1 completes
            # first — orientation must not depend on completion order.
            time.sleep(0.3 if "Filler0 [B3].dck" in pod else 0.05)
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
            )

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=FakeRunner(),
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=False,
    )

    # Identify each dispatched pod by its filler pair.
    by_filler = {p[2]: p for p in captured}
    assert by_filler["Filler0 [B3].dck"][:2] == [OLD, NEW]
    assert by_filler["Filler2 [B3].dck"][:2] == [NEW, OLD]
    # Report lists pods in input order with truthful orientation.
    assert report.pods[0]["h2h_seat_order"] == "old_first"
    assert report.pods[1]["h2h_seat_order"] == "new_first"


# ---------------------------------------------------------------------------
# Early-stop x parallel dispatch — in-flight pods are absorbed, not dropped
# ---------------------------------------------------------------------------

def _make_scripted_executor():
    """Fake ThreadPoolExecutor for the early-stop drain test.

    Real threads make "one pod still running at decision time"
    unforceable, so this executor pins the states by hand:
      - pods 0..3 are marked RUNNING at submit (cancel() must fail on
        them, exactly like a pod whose Forge JVM is already up);
      - pod 4 stays PENDING (cancel() succeeds — the never-started pod);
      - a controller thread resolves pods 0..2 immediately, then holds
        pod 3 until compare() has TRIED to cancel it (observed via a
        cancel()-signalling Future subclass) — i.e. until the early-stop
        decision has fired — and only then lets pod 3 "finish".
    The futures are real concurrent.futures.Future objects, so the
    production as_completed() loop is exercised unmodified.
    """
    import threading
    from concurrent.futures import Future

    class SignalingFuture(Future):
        """Future whose cancel() attempt is observable by the test."""
        def __init__(self):
            super().__init__()
            self.cancel_attempted = threading.Event()

        def cancel(self):
            self.cancel_attempted.set()
            return super().cancel()

    class FakeExecutor:
        created = []

        def __init__(self, max_workers=None):
            self.submitted = {}  # pod index -> (future, fn, args, kwargs)
            self._controller = None
            FakeExecutor.created.append(self)

        def __enter__(self):
            return self

        def submit(self, fn, *args, **kwargs):
            pod_index = args[0]  # _run_pod_isolated(i, pod)
            fut = SignalingFuture() if pod_index == 3 else Future()
            if pod_index != 4:
                # Pods 0-3 are "in flight": RUNNING futures reject cancel().
                fut.set_running_or_notify_cancel()
            self.submitted[pod_index] = (fut, fn, args, kwargs)
            if len(self.submitted) == 5:
                self._controller = threading.Thread(target=self._drive, daemon=True)
                self._controller.start()
            return fut

        def _drive(self):
            # Fast pods land first; each is computed synchronously with the
            # REAL _run_one_pod so absorption exercises production code.
            for i in (0, 1, 2):
                fut, fn, args, kwargs = self.submitted[i]
                fut.set_result(fn(*args, **kwargs))
            # Pod 3 "finishes" only after the early-stop decision tried to
            # cancel it — guaranteeing the decision fired while it ran.
            f3, fn3, args3, kwargs3 = self.submitted[3]
            if not f3.cancel_attempted.wait(timeout=10):
                # Fail fast instead of hanging as_completed forever.
                f3.set_exception(AssertionError("early stop never attempted cancel"))
                f4 = self.submitted[4][0]
                if not f4.cancelled():
                    f4.set_exception(AssertionError("pod 4 never cancelled"))
                return
            f3.set_result(fn3(*args3, **kwargs3))
            # Pod 4 must have been cancelled by the sweep; if a regression
            # leaves it pending, unblock as_completed with a failure.
            import time as _t
            f4 = self.submitted[4][0]
            for _ in range(500):
                if f4.cancelled():
                    # Mimic the real executor's worker thread: cancel() on a
                    # PENDING future only flips its state to CANCELLED — the
                    # as_completed() waiters are woken later, when the worker
                    # dequeues the dead work item and calls
                    # set_running_or_notify_cancel() (CANCELLED →
                    # CANCELLED_AND_NOTIFIED). Skipping this step leaves the
                    # production drain loop blocked forever on a future
                    # nobody will ever notify — which is a fake-executor
                    # artifact, not a production bug.
                    f4.set_running_or_notify_cancel()
                    return
                if f4.done():
                    return
                _t.sleep(0.01)
            f4.set_exception(AssertionError("pod 4 neither cancelled nor run"))

        def __exit__(self, *exc):
            if self._controller is not None:
                self._controller.join(timeout=10)
            return False

    return FakeExecutor


def test_compare_parallel_early_stop_absorbs_in_flight_pod(tmp_path, monkeypatch):
    """Early stop under parallel dispatch must NOT throw away pods that
    are already running: their JVM cost is paid either way, so their
    games count. 5 pods x 5 games; pods 0-2 land 5-0 OLD (decision fires
    after the third: margin 15 > 10 remaining) while pod 3 is mid-run
    and pod 4 is still queued. Pod 3's 0-5 result must be absorbed —
    with correct index/seat bookkeeping — and pod 4 stays excluded."""
    from commander_builder.forge_runner import SimResult

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=5)

    # Pod i carries Filler{2i}/Filler{2i+1}; key results off that.
    outputs = {
        0: _make_pod_stdout(5, 0),
        1: _make_pod_stdout(5, 0),
        2: _make_pod_stdout(5, 0),
        3: _make_pod_stdout(0, 5),   # the in-flight pod: NEW sweeps it
        4: _make_pod_stdout(5, 0),   # must never run
    }
    ran: list[int] = []

    class FakeRunner:
        # Bound to the first discovered profile, so the profile pool takes
        # over (pods only run at the same time with a profile each).
        forge_dir = Path("vendor/forge")

        def run(self, pod, *args, **kwargs):
            idx = next(
                i for i in range(5) if f"Filler{2 * i} [B3].dck" in pod
            )
            ran.append(idx)
            return SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=outputs[idx], stderr="", timed_out=False, error=None,
            )

    fake_runner = FakeRunner()
    monkeypatch.setattr(
        cv, "_discover_profiles",
        lambda **_kw: [Path("vendor/forge")] + [
            Path(f"vendor/forge{n}") for n in range(2, 6)
        ],
    )
    monkeypatch.setattr(cv, "_runner_for", lambda _profile: fake_runner)
    monkeypatch.setattr(cv, "ThreadPoolExecutor", _make_scripted_executor())

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=5, filler_pairs=5,
        runner=fake_runner,
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=True,
    )

    # Pod 4 was cancelled before starting — its runner call never happened.
    assert sorted(ran) == [0, 1, 2, 3]
    assert report.stopped_early is True
    assert report.pods_planned == 5
    # The in-flight pod's games ARE in the totals: 15-0 + 0-5 = 20 games.
    assert report.old_stats.wins == 15
    assert report.new_stats.wins == 5
    assert report.total_games == 20
    # No misalignment: pods listed in original order, 1-based, pod 5 absent.
    assert [p["pod_index"] for p in report.pods] == [1, 2, 3, 4]
    # Seat bookkeeping survives late absorption: pod index 3 is odd →
    # seat alternation put NEW first, and the absorbed record says so.
    assert report.pods[3]["h2h_seat_order"] == "new_first"
    assert report.pods[3]["pod"][0] == NEW
    # Late absorption is a clean success — not misclassified as a failure.
    assert report.failed_pods == 0
    assert report.pod_failures == []


# ---------------------------------------------------------------------------
# forge_log_tail: every pod has its profile to itself, so the tail is its own
# ---------------------------------------------------------------------------

def _tail_capturing_runner(stdout, tail):
    """FakeRunner that records every SimResult it hands out, so tests can
    check whether compare() replaced forge_log_tail post-hoc."""
    from commander_builder.forge_runner import SimResult

    class FakeRunner:
        def __init__(self):
            self.sims = []

        def run(self, pod, *args, **kwargs):
            sim = SimResult(
                cmd=["x"], returncode=0, duration_sec=0.01,
                stdout=stdout, stderr="", timed_out=False, error=None,
                forge_log_tail=tail,
            )
            self.sims.append(sim)
            return sim

    return FakeRunner()


def test_compare_parallel_with_one_runner_keeps_real_forge_log_tail(
    tmp_path, monkeypatch,
):
    """parallel=True with one runner runs its pods one after another in
    that runner's profile, so each pod's forge.log tail is its own and is
    kept for post-mortems (it used to be replaced by a marker, when the
    pods ran at the same time in one profile)."""
    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    fr = _tail_capturing_runner(
        _make_pod_stdout(1, 1), "java.lang.NullPointerException in this pod",
    )

    cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=fr,
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=False,
    )

    assert len(fr.sims) == 2
    for sim in fr.sims:
        assert sim.forge_log_tail == "java.lang.NullPointerException in this pod"


def test_compare_sequential_keeps_real_forge_log_tail(tmp_path, monkeypatch):
    """Sequential pods have the profile to themselves — the tail IS this
    pod's log, so it must be preserved for post-mortems."""
    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    fr = _tail_capturing_runner(
        _make_pod_stdout(1, 1), "this pod's very own stack trace",
    )

    cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=fr,
        out_dir=tmp_path / "_compare",
        parallel=False, early_stop=False,
    )

    assert len(fr.sims) == 2
    for sim in fr.sims:
        assert sim.forge_log_tail == "this pod's very own stack trace"


def test_compare_single_pod_parallel_flag_keeps_real_tail(
    tmp_path, monkeypatch,
):
    """parallel=True with ONE pod short-circuits to the sequential path
    (use_parallel requires >1 pod) — no concurrency, no interleaving, so
    the real tail survives."""
    cv, _ = _setup_compare_world(tmp_path, monkeypatch)
    fr = _tail_capturing_runner(_make_pod_stdout(2, 0), "solo pod tail")

    cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, mode="1v1",
        runner=fr,
        out_dir=tmp_path / "_compare",
        parallel=True,
    )

    assert len(fr.sims) == 1
    assert fr.sims[0].forge_log_tail == "solo pod tail"


def test_format_summary_surfaces_pod_failures():
    r = ComparisonReport(
        old_deck="old.dck", new_deck="new.dck", bracket=3, timestamp="x",
        mode="pod", games_per_pod=10, total_games=10, draws=0,
        old_stats=VersionStats(deck_filename="old.dck", wins=6),
        new_stats=VersionStats(deck_filename="new.dck", wins=4),
        failed_pods=1, excluded_games=3,
        pod_failures=[{
            "pod_index": 2, "pod": ["a", "b", "c", "d"],
            "reason": "Forge exited with code 1",
            "returncode": 1, "timed_out": False, "unattributed_games": 3,
        }],
    )
    s = _format_summary(r)
    assert "1 failed pod(s) EXCLUDED" in s
    assert "Forge exited with code 1" in s


# ---------------------------------------------------------------------------
# Recommendation #3 — per-worker Forge profiles for compare()'s parallel
# dispatch. When >= 2 cwd-isolated profiles exist each worker gets its own,
# so forge.log no longer collides and the REAL per-pod tail survives; with a
# single profile the pods run one after another in it. These tests exercise the profile-ASSIGNMENT logic with fakes
# (this worktree has no vendor/forge install, so end-to-end parallel sims
# can't run here — that needs the sim box).
# ---------------------------------------------------------------------------


def _make_profile_tracking_runner_factory(tail, sleep=0.15):
    """Build a ``_runner_for`` replacement + a shared tracker.

    Each returned fake runner is bound to a profile dir. On run() it records,
    under a lock, how many pods are CONCURRENTLY holding that same profile —
    the exclusivity invariant we care about is that this never exceeds 1 (two
    pods writing one profile's forge.log at once is exactly the collision the
    feature removes). It also records the distinct profiles used, the profile
    per run, and the SimResult objects handed out (so a test can check whether
    compare() replaced forge_log_tail post-hoc)."""
    import threading
    import time

    from commander_builder.forge_runner import SimResult

    lock = threading.Lock()
    tracker = {
        "active": {},                      # profile str -> pods running now
        "max_concurrent_per_profile": 0,
        "violation": None,                 # set to a profile if 2 pods shared it
        "distinct_profiles": set(),
        "profiles_used": [],               # one entry per completed run
        "sims": [],                        # SimResults handed out
    }

    class ProfileRunner:
        def __init__(self, profile):
            self.profile = str(profile)

        def run(self, pod, *args, **kwargs):
            with lock:
                cur = tracker["active"].get(self.profile, 0) + 1
                tracker["active"][self.profile] = cur
                if cur > 1:
                    tracker["violation"] = self.profile
                tracker["max_concurrent_per_profile"] = max(
                    tracker["max_concurrent_per_profile"], cur
                )
                tracker["distinct_profiles"].add(self.profile)
            # Hold the profile long enough to widen the concurrency window so a
            # genuine two-pods-one-profile bug would actually overlap.
            time.sleep(sleep)
            with lock:
                tracker["active"][self.profile] -= 1
                tracker["profiles_used"].append(self.profile)
            sim = SimResult(
                cmd=["x"], returncode=0, duration_sec=sleep,
                stdout=_make_pod_stdout(1, 1), stderr="", timed_out=False,
                error=None, forge_log_tail=tail,
            )
            tracker["sims"].append(sim)
            return sim

    def runner_for(profile):
        return ProfileRunner(profile)

    return runner_for, tracker


class _ExplodingRunner:
    """Shared runner that must NEVER be used on the isolated path — proves the
    isolated dispatch binds each pod to a pooled profile runner instead.

    ``forge_dir`` marks it as bound to the primary discovered profile: the
    pool may only supersede an injected runner that it can reproduce (see
    compare()'s ``runner_is_pool_covered``), so without this attribute the
    dispatch would — correctly — honor the injection and take the
    one-runner fallback instead of building the pool under test."""

    forge_dir = Path("vendor/forge")

    def run(self, *a, **k):
        raise AssertionError(
            "shared runner must not be used when isolated profiles exist"
        )


def test_compare_parallel_isolated_assigns_distinct_profile_per_worker(
    tmp_path, monkeypatch,
):
    """Two profiles, two pods: each concurrent worker must get its OWN
    profile (never share), and — because the profile is isolated — the REAL
    forge_log_tail must survive."""
    from pathlib import Path

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    monkeypatch.setattr(
        cv, "_discover_profiles",
        lambda **_kw: [Path("vendor/forge"), Path("vendor/forge2")],
    )
    runner_for, tracker = _make_profile_tracking_runner_factory("real pod tail")
    monkeypatch.setattr(cv, "_runner_for", runner_for)

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=_ExplodingRunner(),
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=False,
    )

    # No two pods ever held the same profile at once.
    assert tracker["violation"] is None
    assert tracker["max_concurrent_per_profile"] == 1
    # Both profiles were actually used (distinct per concurrent worker).
    assert tracker["distinct_profiles"] == {
        str(Path("vendor/forge")), str(Path("vendor/forge2")),
    }
    assert len(report.pods) == 2
    assert report.total_games == 4
    # Real tail preserved on every pod.
    assert len(tracker["sims"]) == 2
    for sim in tracker["sims"]:
        assert sim.forge_log_tail == "real pod tail"


def test_compare_parallel_isolated_pods_exceed_profiles_reuse_serially(
    tmp_path, monkeypatch,
):
    """Three pods, two profiles: concurrency caps at the profile count and the
    surplus pod REUSES a freed profile — safe because the prior pod's Forge
    process has exited. The one-pod-per-profile-at-a-time invariant must hold
    throughout, and all three pods must still run."""
    from pathlib import Path

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=3)
    monkeypatch.setattr(
        cv, "_discover_profiles",
        lambda **_kw: [Path("vendor/forge"), Path("vendor/forge2")],
    )
    runner_for, tracker = _make_profile_tracking_runner_factory("t")
    monkeypatch.setattr(cv, "_runner_for", runner_for)

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=3,
        runner=_ExplodingRunner(),
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=False,
        suppress_seat_note=True,
    )

    # Exclusivity held even though pods (3) > profiles (2).
    assert tracker["violation"] is None
    assert tracker["max_concurrent_per_profile"] == 1
    # Only two profiles existed, but all three pods ran (serial reuse).
    assert tracker["distinct_profiles"] == {
        str(Path("vendor/forge")), str(Path("vendor/forge2")),
    }
    assert len(tracker["profiles_used"]) == 3
    assert len(report.pods) == 3
    assert report.total_games == 6


def test_compare_single_profile_fallback_keeps_tail_and_uses_shared_runner(
    tmp_path, monkeypatch,
):
    """One profile on the host: every pod uses the passed-in ``runner``, one
    after another, and keeps its own forge_log_tail. _runner_for must NOT be
    consulted (no isolated pool built)."""
    from pathlib import Path

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    monkeypatch.setattr(cv, "_discover_profiles", lambda **_kw: [Path("vendor/forge")])

    def _boom(_profile):
        raise AssertionError("fallback path must not provision isolated profiles")

    monkeypatch.setattr(cv, "_runner_for", _boom)
    fr = _overlap_counting_runner(_make_pod_stdout(1, 1), tail="this pod's tail")

    cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=fr,
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=False,
    )

    # The shared runner served both pods, never two at once; real tails kept.
    assert len(fr.sims) == 2
    assert fr.max_at_once == 1
    for sim in fr.sims:
        assert sim.forge_log_tail == "this pod's tail"


def test_compare_multi_profile_host_honors_foreign_injected_runner(
    tmp_path, monkeypatch,
):
    """Multiple profiles on the host, but the injected runner is NOT bound to
    any discovered profile (no matching ``forge_dir`` — e.g. a test double):
    the pool cannot reproduce it, so compare() must take the one-runner
    fallback and route EVERY pod through the injection, one after another,
    instead of silently provisioning real profile runners. _runner_for must
    never be consulted."""
    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    monkeypatch.setattr(
        cv, "_discover_profiles",
        lambda **_kw: [Path("vendor/forge"), Path("vendor/forge2")],
    )

    def _boom(_profile):
        raise AssertionError(
            "a foreign injected runner must suppress the isolated pool"
        )

    monkeypatch.setattr(cv, "_runner_for", _boom)
    fr = _overlap_counting_runner(_make_pod_stdout(1, 1), tail="own tail")

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=fr,
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=False,
    )

    # The injected runner served both pods (nothing was discarded)...
    assert len(fr.sims) == 2
    assert report.total_games == 4
    # ...one at a time, so each pod keeps its own tail.
    assert fr.max_at_once == 1
    for sim in fr.sims:
        assert sim.forge_log_tail == "own tail"


def test_compare_customized_runner_on_pool_profile_is_not_superseded(
    tmp_path, monkeypatch,
):
    """The injected runner's forge_dir IS a discovered profile, but it
    carries a caller-pinned jar — NOT what locate()/for_profile would build
    for that profile. Coverage must fail on the jar mismatch: compare()
    takes the one-runner fallback and routes every pod through the
    injection, so the caller's explicit jar/java choice is never silently
    replaced by default pool runners."""
    from pathlib import Path

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    monkeypatch.setattr(
        cv, "_discover_profiles",
        lambda **_kw: [Path("vendor/forge"), Path("vendor/forge2")],
    )
    # The pool's would-be runners (java_path/forge_jar unset on the fakes)
    # differ from the injection's pinned jar, so coverage must not hold.
    runner_for, tracker = _make_profile_tracking_runner_factory("pool tail")
    monkeypatch.setattr(cv, "_runner_for", runner_for)

    fr = _overlap_counting_runner(_make_pod_stdout(1, 1), tail="own tail")
    fr.forge_dir = Path("vendor/forge")
    fr.forge_jar = Path("vendor/forge/forge-gui-desktop-1.6.50-pinned.jar")
    fr.java_path = Path("C:/custom/jdk/bin/java.exe")

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=fr,
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=False,
    )

    # Every pod ran through the injected instance...
    assert len(fr.sims) == 2
    assert report.total_games == 4
    # ...and no pool runner ever ran a pod (the coverage probe may build
    # one to compare against, but it must never be dispatched).
    assert tracker["profiles_used"] == []
    assert tracker["distinct_profiles"] == set()
    # One pod at a time in the caller's profile: each tail is the pod's own.
    assert fr.max_at_once == 1
    for sim in fr.sims:
        assert sim.forge_log_tail == "own tail"


def test_compare_default_runner_for_secondary_profile_rotates_pool(
    tmp_path, monkeypatch,
):
    """The injected runner is a DEFAULT runner for vendor/forge3 (same
    java/jar as the pool would build — the for_profile(vendor/forge3) case,
    e.g. deliberately steering clear of vendor/forge while a soak occupies
    it). The pool must supersede it AND respect the profile choice: rotate
    so the pool starts at forge3, leaving vendor/forge untouched when
    enough other profiles exist for the concurrent workers."""
    from pathlib import Path

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    monkeypatch.setattr(
        cv, "_discover_profiles",
        lambda **_kw: [
            Path("vendor/forge"), Path("vendor/forge2"),
            Path("vendor/forge3"), Path("vendor/forge4"),
        ],
    )
    runner_for, tracker = _make_profile_tracking_runner_factory("real pod tail")
    monkeypatch.setattr(cv, "_runner_for", runner_for)

    injected = _ExplodingRunner()
    injected.forge_dir = Path("vendor/forge3")

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=injected,
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=False,
    )

    # Two pods, two workers: the rotated pool is [forge3, forge4] — the
    # caller's profile leads, and the soak-occupied vendor/forge (plus
    # forge2) is never touched.
    assert tracker["violation"] is None
    assert tracker["distinct_profiles"] == {
        str(Path("vendor/forge3")), str(Path("vendor/forge4")),
    }
    assert str(Path("vendor/forge")) not in tracker["profiles_used"]
    assert len(report.pods) == 2
    assert report.total_games == 4
    # Isolated path: the real tail survives on every pod.
    for sim in tracker["sims"]:
        assert sim.forge_log_tail == "real pod tail"


# ---------------------------------------------------------------------------
# Cross-invocation profile locking (2026-08-16). compare()'s isolated pool is
# a profile CHECKOUT just like run_ab_parallel's, and the web UI runs compare()
# on a background thread (/api/propose_swap_async) — so a second job must not
# be handed a profile this one is already simulating in. The lockfile mechanics
# themselves are pinned in tests/test_forge_batch.py; these tests only pin
# compare()'s use of them, and therefore need REAL profile dirs on disk (a
# lock is a real file).
# ---------------------------------------------------------------------------


def _real_profiles(tmp_path, n):
    from commander_builder.forge_batch import _PROFILE_LOCK_NAME  # noqa: F401

    out = []
    for i in range(n):
        p = tmp_path / "profiles" / ("forge" if i == 0 else f"forge{i + 1}")
        p.mkdir(parents=True)
        out.append(p)
    return out


def _lockfile(profile):
    from commander_builder.forge_batch import _PROFILE_LOCK_NAME

    return profile / _PROFILE_LOCK_NAME


def _hold_profile(profile):
    """Simulate ANOTHER live sim owning ``profile``."""
    lp = _lockfile(profile)
    lp.write_text("pid=999999\nhost=other-box\n", encoding="utf-8")
    return lp


def _injected_for(profile):
    """An ``_ExplodingRunner`` bound to ``profile``.

    compare() only lets the per-worker pool supersede an injected runner it can
    REPRODUCE (``runner_is_pool_covered``), so the injection has to name a
    discovered profile — otherwise these tests would silently take the
    one-runner fallback and never build the pool under test.
    """
    r = _ExplodingRunner()
    r.forge_dir = profile
    return r


def test_compare_parallel_locks_pooled_profiles_and_releases_them(
    tmp_path, monkeypatch,
):
    """Every pooled profile is fenced for the whole dispatch, then freed."""
    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    profiles = _real_profiles(tmp_path, 2)
    monkeypatch.setattr(cv, "_discover_profiles", lambda **_kw: list(profiles))
    runner_for, tracker = _make_profile_tracking_runner_factory("real pod tail")

    locked_during = []

    def tracking_runner_for(profile):
        r = runner_for(profile)
        inner_run = r.run

        def run(*a, **k):
            locked_during.append(_lockfile(Path(r.profile)).exists())
            return inner_run(*a, **k)

        r.run = run
        return r

    monkeypatch.setattr(cv, "_runner_for", tracking_runner_for)

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=_injected_for(profiles[0]),
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=False,
    )

    assert len(report.pods) == 2
    assert locked_during and all(locked_during)   # fenced while simulating
    for p in profiles:
        assert not _lockfile(p).exists()          # released on the way out


def test_compare_parallel_skips_a_profile_another_sim_holds(
    tmp_path, monkeypatch,
):
    """A profile locked by a concurrent sim job is passed over — compare()
    runs narrower rather than double-booking a live JVM's forge.log."""
    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    p1, p2 = _real_profiles(tmp_path, 2)
    _hold_profile(p1)
    monkeypatch.setattr(cv, "_discover_profiles", lambda **_kw: [p1, p2])
    runner_for, tracker = _make_profile_tracking_runner_factory("t")
    monkeypatch.setattr(cv, "_runner_for", runner_for)

    report = cv.compare(
        old_deck=OLD, new_deck=NEW,
        bracket=3, games_per_pod=2, filler_pairs=2,
        runner=_injected_for(p1),
        out_dir=tmp_path / "_compare",
        parallel=True, early_stop=False,
    )

    # Both pods still ran, serialized over the one free profile.
    assert len(report.pods) == 2
    assert tracker["violation"] is None
    assert tracker["distinct_profiles"] == {str(p2)}
    assert _lockfile(p1).exists()                 # the other run keeps its lock
    assert not _lockfile(p2).exists()


def test_compare_parallel_all_profiles_locked_fails_fast(tmp_path, monkeypatch):
    """Fail fast with an actionable message instead of colliding (or queueing
    behind a multi-hour soak that owns every profile)."""
    from commander_builder.forge_batch import ProfileLockError

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    p1, p2 = _real_profiles(tmp_path, 2)
    _hold_profile(p1)
    _hold_profile(p2)
    monkeypatch.setattr(cv, "_discover_profiles", lambda **_kw: [p1, p2])
    runner_for, _tracker = _make_profile_tracking_runner_factory("t")
    monkeypatch.setattr(cv, "_runner_for", runner_for)

    with pytest.raises(ProfileLockError) as exc:
        cv.compare(
            old_deck=OLD, new_deck=NEW,
            bracket=3, games_per_pod=2, filler_pairs=2,
            runner=_injected_for(p1),
            out_dir=tmp_path / "_compare",
            parallel=True, early_stop=False,
        )
    msg = str(exc.value)
    assert "all locked" in msg
    assert "delete if no sim is active" in msg


def test_compare_parallel_releases_locks_when_a_pod_explodes(
    tmp_path, monkeypatch,
):
    """An exception escaping the dispatch must not leave profiles fenced."""
    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    profiles = _real_profiles(tmp_path, 2)
    monkeypatch.setattr(cv, "_discover_profiles", lambda **_kw: list(profiles))
    runner_for, _tracker = _make_profile_tracking_runner_factory("t")

    # The FIRST _runner_for call is compare()'s coverage probe (it must
    # succeed, or the dispatch takes the one-runner fallback and never
    # builds the pool). The pool build that follows — after the locks are
    # already held — is what blows up here.
    calls = {"n": 0}

    def _boom_after_probe(profile):
        calls["n"] += 1
        if calls["n"] == 1:
            return runner_for(profile)
        raise FileNotFoundError("forge jar missing")

    monkeypatch.setattr(cv, "_runner_for", _boom_after_probe)

    with pytest.raises(FileNotFoundError):
        cv.compare(
            old_deck=OLD, new_deck=NEW,
            bracket=3, games_per_pod=2, filler_pairs=2,
            runner=_injected_for(profiles[0]),
            out_dir=tmp_path / "_compare",
            parallel=True, early_stop=False,
        )

    for p in profiles:
        assert not _lockfile(p).exists()


# --- R3 C-03 (2026-09-03): decision C1 on compare()'s filler path ----------
#
# _pick_filler_pairs seated _load_pool() verbatim. The curator keeps [REF]
# decks as ranked CANDIDATES, so any [REF] deck that ranked top-6 became a
# filler for every compare() caller; a hand-edited pool JSON could seat a
# do-nothing [CONTROL] deck. Now the shared filler_policy list applies here
# too, and a pool that cannot seat a pod after exclusion refuses loudly.

def test_pick_filler_pairs_never_seats_c1_excluded_prefixes(monkeypatch, capsys):
    pool = ["[REF] Top Likes [B3].dck", "[CONTROL] Calib [B3].dck",
            "[PREMADE] Precon [B3].dck", "Plain [B3].dck",
            "[USER] Mine [B3].dck", "Other [B3].dck", "Third [B3].dck",
            "Fourth [B3].dck"]
    monkeypatch.setattr(
        "commander_builder.compare_versions._load_pool", lambda bracket: list(pool),
    )
    pairs = _pick_filler_pairs(bracket=3, exclude=["x.dck", "y.dck"], num_pairs=2)
    flat = [d for pair in pairs for d in pair]
    assert flat == ["Plain [B3].dck", "Other [B3].dck", "Third [B3].dck", "Fourth [B3].dck"]
    out = capsys.readouterr().out
    assert "excluded from filler seats" in out
    assert "[REF] 1" in out and "[CONTROL] 1" in out and "[PREMADE] 1" in out
    assert "[USER] 1" in out


def test_pick_filler_pairs_refuses_loudly_when_only_excluded_decks_remain(monkeypatch):
    """No silent seat: a pool of one plain deck plus a [CONTROL] deck used
    to seat the control deck; now it raises naming what was excluded."""
    monkeypatch.setattr(
        "commander_builder.compare_versions._load_pool",
        lambda bracket: ["Plain [B3].dck", "[CONTROL] Calib [B3].dck", "[REF] R [B3].dck"],
    )
    with pytest.raises(RuntimeError) as exc:
        _pick_filler_pairs(bracket=3, exclude=["x.dck"], num_pairs=1)
    msg = str(exc.value)
    assert "got 1" in msg and "[CONTROL] 1" in msg and "[REF] 1" in msg


def test_pick_filler_pairs_fallback_path_shares_the_policy(monkeypatch, tmp_path):
    """The no-pool fallback (run_match._fallback_opponents) used to skip
    only [USER]/[PREMADE]; it applies the same list now."""
    for n in ("Alpha [B3].dck", "Beta [B3].dck", "[REF] R [B3].dck",
              "[CONTROL] C [B3].dck"):
        (tmp_path / n).write_text("[Main]\n1 Forest\n", encoding="utf-8")
    monkeypatch.setattr("commander_builder.run_match.DECK_DIR", tmp_path)
    monkeypatch.setattr(
        "commander_builder.compare_versions._load_pool", lambda bracket: [],
    )
    pairs = _pick_filler_pairs(bracket=3, exclude=["x.dck"], num_pairs=1)
    assert pairs == [["Alpha [B3].dck", "Beta [B3].dck"]]


def test_proposer_sim_and_compare_share_one_exclusion_tuple():
    from commander_builder import _proposer_sim, filler_policy
    assert _proposer_sim._FILLER_EXCLUDED_PREFIXES is filler_policy.FILLER_EXCLUDED_PREFIXES
    assert set(filler_policy.FILLER_EXCLUDED_PREFIXES) == {
        "[USER]", "[CONTROL]", "[PREMADE]", "[REF]",
    }


# --- R3 C-04 (2026-09-03): sim-time guard on the Name=/stem invariant -----
#
# compare() attributes wins by normalized NAME, relying on every writer
# having restamped Name=. A hand-copied pair (cp v1.dck v2.dck) shares one
# Name= and used to spend the whole run printing OLD 0 - 0 NEW (TIE).

def _pair_with_names(tmp_path, monkeypatch, old_name, new_name):
    from commander_builder import compare_versions as cv
    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    old = deck_dir / "[USER] Foo v1 [B3].dck"
    new = deck_dir / "[USER] Foo v2 [B3].dck"
    for p, name in ((old, old_name), (new, new_name)):
        meta = f"[metadata]\nName={name}\n" if name is not None else ""
        p.write_text(f"{meta}[Commander]\n1 Cmdr\n[Main]\n1 Forest\n", encoding="utf-8")
    monkeypatch.setattr(cv, "DECK_DIR", deck_dir)

    class _NeverRun:
        def __getattr__(self, item):
            raise AssertionError("runner must not be touched before the preflight")

    return cv, old.name, new.name, _NeverRun()


def _seat_scripted_compare(cv, tmp_path, monkeypatch, old, new, stdout):
    """compare() over one pod whose Forge output is ``stdout`` exactly."""
    from commander_builder.forge_runner import SimResult

    deck_dir = cv.DECK_DIR
    for name in ("Gamma [B3].dck", "Delta [B3].dck"):
        (deck_dir / name).write_text(
            f"[metadata]\nName={name[:-4]}\n[Main]\n1 Forest\n", encoding="utf-8")
    monkeypatch.setattr(
        cv, "_pick_filler_pairs",
        lambda bracket, exclude, num_pairs: [["Gamma [B3].dck", "Delta [B3].dck"]])
    seen = {}

    class _Runner:
        def run(self, pod, *args, **kwargs):
            seen["pod"] = list(pod)
            return SimResult(cmd=["x"], returncode=0, duration_sec=1.0,
                             stdout=stdout, stderr="", timed_out=False, error=None)

    report = cv.compare(old_deck=old, new_deck=new, bracket=3, games_per_pod=2,
                        filler_pairs=1, runner=_Runner(),
                        out_dir=tmp_path / "_compare", parallel=False,
                        suppress_seat_note=True)
    return report, seen["pod"]


def test_compare_scores_a_hand_copied_pair_by_seat(
        tmp_path, monkeypatch, capsys, forge_seats_as_scripted):
    """cp v1.dck v2.dck: both files carry Name=Foo v1, so Forge prints one
    name for both seats. Until 2026-12-30 that was refused (by name neither
    side could be told apart); by seat it is an ordinary run. Seat 1 is the
    old deck (pod order), seat 2 the new one.

    The Game Result / Match Result shapes are Forge's (tests/fixtures/
    forge_cut_off_game_2026-12-20.txt lines 58-59) with this pair's names.
    """
    cv, old, new, _ = _pair_with_names(tmp_path, monkeypatch, "Foo v1", "Foo v1")
    stdout = (
        "Match Result: Ai(1)-Foo v1: 0 Ai(2)-Foo v1: 1 Ai(3)-Gamma [B3]: 0 Ai(4)-Delta [B3]: 0\n"
        "Game Result: Game 1 ended in 41022 ms. Ai(2)-Foo v1 has won!\n"
        "Match Result: Ai(1)-Foo v1: 0 Ai(2)-Foo v1: 2 Ai(3)-Gamma [B3]: 0 Ai(4)-Delta [B3]: 0\n"
        "Game Result: Game 2 ended in 39000 ms. Ai(2)-Foo v1 has won!\n"
    )
    report, pod = _seat_scripted_compare(cv, tmp_path, monkeypatch, old, new, stdout)
    assert pod[:2] == [old, new]
    assert (report.old_stats.wins, report.new_stats.wins) == (0, 2)
    assert (report.old_stats.games, report.new_stats.games) == (2, 2)
    assert "wins are attributed by seat" in capsys.readouterr().out.lower()


def test_compare_scores_a_deck_whose_name_matches_no_filename(
        tmp_path, monkeypatch, forge_seats_as_scripted):
    """Name=My Deck in '[USER] Foo v1 [B3].dck' (128 of the owner's 506
    decks are like this): its wins used to go to nobody and the run was
    refused. By seat the file works unchanged."""
    cv, old, new, _ = _pair_with_names(tmp_path, monkeypatch, "My Deck", "Foo v2")
    stdout = (
        "Match Result: Ai(1)-My Deck: 1 Ai(2)-Foo v2: 0 Ai(3)-Gamma [B3]: 0 Ai(4)-Delta [B3]: 0\n"
        "Game Result: Game 1 ended in 41022 ms. Ai(1)-My Deck has won!\n"
        "Match Result: Ai(1)-My Deck: 2 Ai(2)-Foo v2: 0 Ai(3)-Gamma [B3]: 0 Ai(4)-Delta [B3]: 0\n"
        "Game Result: Game 2 ended in 39000 ms. Ai(1)-My Deck has won!\n"
    )
    report, _pod = _seat_scripted_compare(cv, tmp_path, monkeypatch, old, new, stdout)
    assert (report.old_stats.wins, report.new_stats.wins) == (2, 0)


def test_compare_does_not_credit_a_filler_that_carries_the_new_decks_name(
        tmp_path, monkeypatch, forge_seats_as_scripted):
    """A filler FILE named differently whose Name= equals the new deck's:
    the file-name collision guards do not see it, and by name its wins were
    added to the new deck. By seat (seat 3 is the filler) they are not."""
    cv, old, new, _ = _pair_with_names(tmp_path, monkeypatch, "Foo v1", "Foo v2")
    stdout = (
        "Match Result: Ai(1)-Foo v1: 0 Ai(2)-Foo v2: 0 Ai(3)-Foo v2: 1 Ai(4)-Delta [B3]: 0\n"
        "Game Result: Game 1 ended in 41022 ms. Ai(3)-Foo v2 has won!\n"
        "Match Result: Ai(1)-Foo v1: 0 Ai(2)-Foo v2: 0 Ai(3)-Foo v2: 2 Ai(4)-Delta [B3]: 0\n"
        "Game Result: Game 2 ended in 39000 ms. Ai(3)-Foo v2 has won!\n"
    )
    report, _pod = _seat_scripted_compare(cv, tmp_path, monkeypatch, old, new, stdout)
    assert (report.old_stats.wins, report.new_stats.wins) == (0, 0)
    assert report.total_games == 2


def test_compare_only_warns_when_a_deck_has_no_name_line(tmp_path, monkeypatch, capsys):
    """Nameless decks cannot be checked; that is a warning, not a refusal
    — the guard must not break the existing nameless-fixture tests."""
    cv, old, new, runner = _pair_with_names(tmp_path, monkeypatch, None, "Foo v2")
    monkeypatch.setattr(cv, "_load_pool", lambda bracket: [])
    monkeypatch.setattr(cv, "_fallback_opponents", lambda bracket, exclude, n: [])
    # Past the preflight the (empty) filler pick is the next thing that
    # fails, and it fails with RuntimeError, not the guard's ValueError.
    with pytest.raises(RuntimeError):
        cv.compare(old_deck=old, new_deck=new, bracket=3, runner=runner)
    assert "has no Name= line" in capsys.readouterr().out


def test_read_main_section_tolerates_a_cp1252_deck(tmp_path, capsys):
    """R4-FU B-02 sweep (2026-10-02): the compare lane's main-section
    reader was a strict UTF-8 read."""
    from commander_builder.compare_versions import _read_main_section
    p = tmp_path / "x.dck"
    p.write_bytes("[Main]\n1 Sol Ring\n1 Jötun Grunt\n".encode("cp1252"))
    lines = _read_main_section(p)
    assert len(lines) == 2 and lines[0].endswith("Sol Ring")
    assert "not valid UTF-8" in capsys.readouterr().err


# --- jar override refusal wording -------------------------------------------

def test_jar_override_refusal_says_keep_the_variable_set(tmp_path, monkeypatch):
    """The README says to keep the jar variable pointed at the jar inside
    vendor/forge (it stamps the rows); the refusal must not say unset it."""
    from commander_builder import compare_versions as cv
    vendor = tmp_path / "vendor" / "forge"
    vendor.mkdir(parents=True)
    monkeypatch.setattr(cv, "VENDOR_FORGE", vendor)
    monkeypatch.setenv(cv.FORGE_JAR_ENV, str(tmp_path / "elsewhere" / "forge.jar"))
    with pytest.raises(RuntimeError) as exc:
        cv._refuse_jar_override_outside_vendor()
    msg = str(exc.value)
    assert "unset" not in msg
    assert f"keep {cv.FORGE_JAR_ENV} pointed at the jar inside" in msg


# --- intra-pod abort: clock-stopped games and the cross-pod rule -----------
# Every Forge line below is read from a captured log under tests/fixtures.

_FIXTURES = Path(__file__).parent / "fixtures"


def _fixture_lines(rel):
    return (_FIXTURES / rel).read_text(encoding="utf-8").splitlines()


def test_pod_abort_check_does_not_count_a_clock_stopped_named_winner():
    """Forge names a winner for a game its clock stopped; the parser
    discards it, so the abort margin must not count it either."""
    from commander_builder.compare_versions import (
        _make_pod_abort_check, _synthesize_match_result,
    )
    from commander_builder.log_parser import parse
    lines = _fixture_lines("forge_cut_off_game_2026-12-20.txt")
    assert any(l.startswith("Stopping slow match as draw") for l in lines)
    old, new = "[USER] Miku Current [B3].dck", "[USER] Miku Batch1 [B3].dck"
    check, state = _make_pod_abort_check([old, new], old, new, games_per_pod=2)
    assert not any(check(l) for l in lines)
    assert state["games_seen"] == 1 and state["clock_draws"] == 1
    assert (state["old_wins"], state["new_wins"]) == (0, 0)
    assert state["aborted"] is False
    # The named win stays in the synthesis data: the parser takes it back
    # out exactly as it does from Forge's own Match Result line.
    assert state["wins_by_seat_name"] == {(2, "[USER] Miku Batch1 [B3]"): 1}
    game_only = [l for l in lines if not l.startswith("Match Result:")]
    parsed = parse("\n".join(game_only) + "\n" + _synthesize_match_result(state))
    assert parsed.clock_draws == 1
    assert all(d.wins == 0 for d in parsed.deck_results)


def test_pod_abort_check_counts_a_clock_stopped_game_with_no_named_winner():
    from commander_builder.compare_versions import _make_pod_abort_check
    lines = _fixture_lines("replays/multi_game.log")
    old, new = "Alpha Ramp [B3].dck", "Beta Control [B3].dck"
    check, state = _make_pod_abort_check([old, new], old, new, games_per_pod=10)
    for line in lines:
        check(line)
    # Game 1 is a played win for seat 1; game 2 was stopped by the clock
    # and its result line names nobody. Both are games seen.
    assert state["games_seen"] == 2 and state["clock_draws"] == 1
    assert (state["old_wins"], state["new_wins"]) == (1, 0)


def _alpha_win_line():
    (line,) = [l for l in _fixture_lines("replays/multi_game.log")
               if l.startswith("Game Result: Game 1")]
    return line


def test_pod_abort_waits_for_games_unplayed_in_other_pods():
    """The verdict sums every pod, so a pod whose own margin is locked
    must keep playing while another pod could still change the winner."""
    from commander_builder.compare_versions import (
        _CrossPodLead, _make_pod_abort_check,
    )
    old, new = "Beta Control [B3].dck", "Alpha Ramp [B3].dck"
    win = _alpha_win_line()           # a win for NEW (Alpha Ramp)
    lead = _CrossPodLead(2, 5, old, new)
    check, state = _make_pod_abort_check(
        [new, old], old, new, games_per_pod=5, lead=lead)
    # 3-0 in this pod locks the pod (3 > 2 left) but not the run: the
    # other pod still has 5 unplayed games.
    assert [check(win) for _ in range(3)] == [False, False, False]
    assert state["new_wins"] == 3 and state["aborted"] is False
    # Alone, the same stream aborts at game 3 (one-pod run: same rule).
    solo, solo_state = _make_pod_abort_check([new, old], old, new, games_per_pod=5)
    assert [solo(win) for _ in range(3)] == [False, False, True]


def test_pod_abort_fires_once_the_lead_across_pods_is_out_of_reach():
    from commander_builder.compare_versions import (
        _CrossPodLead, _make_pod_abort_check,
    )
    old, new = "Beta Control [B3].dck", "Alpha Ramp [B3].dck"
    win = _alpha_win_line()
    lead = _CrossPodLead(2, 5, old, new)
    lead.update(0, 4, 1)              # pod 1 absorbed: NEW 4, OLD 0
    # The captured line has Alpha Ramp in seat 1, so this pod seated it
    # first (results are read by seat).
    check, state = _make_pod_abort_check(
        [new, old], old, new, games_per_pod=5, lead=lead)
    # After game 1: lead 5, unplayed 4 (this pod only) -> locked.
    assert check(win) is True and state["aborted"] is True


def test_pod_abort_uses_the_signed_lead_across_pods():
    """A pod that goes the other way from the finished pods must not be
    read as widening the lead."""
    from commander_builder.compare_versions import (
        _CrossPodLead, _make_pod_abort_check,
    )
    old, new = "Beta Control [B3].dck", "Alpha Ramp [B3].dck"
    win = _alpha_win_line()
    lead = _CrossPodLead(2, 5, old, new)
    lead.update(3, 0, 1)              # pod 1 absorbed: OLD 3, NEW 0
    check, state = _make_pod_abort_check(
        [new, old], old, new, games_per_pod=5, lead=lead)
    # NEW wins 3 here: this pod alone would abort, the run is 3-3.
    assert [check(win) for _ in range(4)] == [False, False, False, False]
    assert state["aborted"] is False


# --- fillers whose normalised name equals a compared deck's ----------------

def test_pick_filler_pairs_drops_a_filler_named_like_a_compared_deck(
        monkeypatch, capsys):
    """Wins are attributed by normalised name: 'Old [B3].dck' seated as a
    filler would have its wins credited to '[USER] Old [B3].dck'."""
    monkeypatch.setattr(
        "commander_builder.compare_versions._load_pool",
        lambda bracket: ["Old [B3].dck", "f1 [B3].dck", "New [B3].dck",
                         "f2 [B3].dck", "f3 [B3].dck", "f4 [B3].dck"],
    )
    pairs = _pick_filler_pairs(
        bracket=3, exclude=["[USER] Old [B3].dck", "[USER] New [B3].dck"],
        num_pairs=2)
    assert pairs == [["f1 [B3].dck", "f2 [B3].dck"],
                     ["f3 [B3].dck", "f4 [B3].dck"]]
    out = capsys.readouterr().out
    assert "Old [B3].dck, New [B3].dck" in out and "credited" in out


def test_compare_fails_loudly_when_a_colliding_filler_is_seated(
        tmp_path, monkeypatch):
    cv, deck_dir = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=1)
    # Something upstream hands back a pair the picker would have dropped.
    monkeypatch.setattr(
        cv, "_pick_filler_pairs",
        lambda bracket, exclude, num_pairs: [["Old [B3].dck", "Filler0 [B3].dck"]],
    )

    class NeverRun:
        def run(self, *a, **k):
            raise AssertionError("a pod that cannot be scored must not run")

    with pytest.raises(RuntimeError, match="credited to"):
        cv.compare(old_deck="[USER] Old [B3].dck", new_deck="[USER] New [B3].dck",
                   bracket=3, games_per_pod=2, filler_pairs=1, runner=NeverRun(),
                   out_dir=tmp_path / "_compare", parallel=False)


# --- compare() discovery must not hide the busy profiles -------------------

def _discovery_like_production(profiles):
    """Stand-in for forge_batch._discover_profiles over ``profiles`` that
    honors ``skip_locked`` exactly as the real one does (default: hide the
    profiles another process holds)."""
    from commander_builder.forge_batch import is_profile_locked

    def discover(max_n=64, *, skip_locked=True):
        return [p for p in profiles
                if not (skip_locked and is_profile_locked(p))]
    return discover


def test_compare_takes_a_free_profile_when_the_runners_own_is_busy(
        tmp_path, monkeypatch):
    """The injected default runner's profile is held by another job. With
    discovery hiding busy profiles the runner was 'not in the list' and
    every pod ran UNLOCKED in that busy profile; now the free one is used."""
    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    p1, p2 = _real_profiles(tmp_path, 2)
    _hold_profile(p1)
    monkeypatch.setattr(cv, "_discover_profiles", _discovery_like_production([p1, p2]))
    runner_for, tracker = _make_profile_tracking_runner_factory("t")
    monkeypatch.setattr(cv, "_runner_for", runner_for)

    report = cv.compare(
        old_deck=OLD, new_deck=NEW, bracket=3, games_per_pod=2, filler_pairs=2,
        runner=_injected_for(p1),     # explodes if a pod runs through it
        out_dir=tmp_path / "_compare", parallel=True, early_stop=False,
    )
    assert len(report.pods) == 2
    assert tracker["distinct_profiles"] == {str(p2)}
    assert _lockfile(p1).exists() and not _lockfile(p2).exists()


def test_compare_all_profiles_busy_is_reachable_through_real_discovery(
        tmp_path, monkeypatch):
    from commander_builder.forge_batch import ProfileLockError

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    p1, p2 = _real_profiles(tmp_path, 2)
    _hold_profile(p1)
    _hold_profile(p2)
    monkeypatch.setattr(cv, "_discover_profiles", _discovery_like_production([p1, p2]))
    runner_for, _tracker = _make_profile_tracking_runner_factory("t")
    monkeypatch.setattr(cv, "_runner_for", runner_for)
    with pytest.raises(ProfileLockError, match="all locked"):
        cv.compare(
            old_deck=OLD, new_deck=NEW, bracket=3, games_per_pod=2,
            filler_pairs=2, runner=_injected_for(p1),
            out_dir=tmp_path / "_compare", parallel=True, early_stop=False,
        )


def test_compare_single_busy_profile_fails_instead_of_sharing_it(
        tmp_path, monkeypatch):
    """One profile on the host, held by another sim: the run must not
    start there."""
    from commander_builder.forge_batch import ProfileLockError

    cv, _ = _setup_compare_world(tmp_path, monkeypatch, num_filler_pairs=2)
    (p1,) = _real_profiles(tmp_path, 1)
    _hold_profile(p1)
    monkeypatch.setattr(cv, "_discover_profiles", _discovery_like_production([p1]))
    runner_for, _tracker = _make_profile_tracking_runner_factory("t")
    monkeypatch.setattr(cv, "_runner_for", runner_for)
    with pytest.raises(ProfileLockError, match="1 Forge profile"):
        cv.compare(
            old_deck=OLD, new_deck=NEW, bracket=3, games_per_pod=2,
            filler_pairs=2, runner=_injected_for(p1),
            out_dir=tmp_path / "_compare", parallel=True, early_stop=False,
        )


# --- a salvaged pod counts every seated deck's games (round 2) --------------
# Forge lines come from the captured logs under tests/fixtures/replays.

ALPHA = "Alpha Ramp [B3].dck"
BETA = "Beta Control [B3].dck"
GAMMA = "Gamma Aggro [B3].dck"
DELTA = "Delta Combo [B3].dck"


def _fixture_text(rel):
    return (_FIXTURES / rel).read_text(encoding="utf-8")


def _fixture_world(tmp_path, monkeypatch):
    """A compare world whose four decks are the ones seated in the
    captured replay logs (one filler pair: Gamma + Delta)."""
    from commander_builder import compare_versions as cv
    deck_dir = tmp_path / "decks" / "commander"
    for name in (ALPHA, BETA, GAMMA, DELTA):
        _staged_deck_min(deck_dir / name)
    monkeypatch.setattr(cv, "DECK_DIR", deck_dir)
    monkeypatch.setattr(cv, "COMPARE_OUT_DIR", tmp_path / "_compare")
    monkeypatch.setattr(
        cv, "_pick_filler_pairs",
        lambda bracket, exclude, num_pairs: [[GAMMA, DELTA]
                                             for _ in range(num_pairs)])
    return cv


def _sim(stdout, *, timed_out=False, returncode=0, error=None):
    from commander_builder.forge_runner import SimResult
    return SimResult(cmd=["x"], returncode=returncode, duration_sec=1.0,
                     stdout=stdout, stderr="", timed_out=timed_out, error=error)


def test_aggregate_pod_counts_games_for_a_seated_deck_with_no_wins():
    """A rebuilt Match Result names only the seats that won a game. The
    deck that won nothing still played those games."""
    from commander_builder.compare_versions import (
        _aggregate_pod, _salvage_wins_from_stdout, _synthesize_match_result,
    )
    from commander_builder.game_analyzer import analyze
    from commander_builder.log_parser import _normalize, parse

    killed = _fixture_text("replays/multi_game.log")
    assert "Match Result:" not in killed
    stdout = killed + _synthesize_match_result(_salvage_wins_from_stdout(killed))
    parsed = parse(stdout)
    assert [d.name for d in parsed.deck_results] == ["Alpha Ramp [B3]"]
    old_stats, new_stats = VersionStats(BETA), VersionStats(ALPHA)
    buckets = [{"old": [], "new": []} for _ in range(4)]
    _aggregate_pod(old_stats, new_stats, parsed, analyze(stdout),
                   _normalize(BETA), _normalize(ALPHA), *buckets,
                   # Seat order of the capture: Alpha Ramp is Ai(1).
                   pod=[ALPHA, BETA, GAMMA, DELTA])
    assert (new_stats.wins, new_stats.games) == (1, 2)
    assert (old_stats.wins, old_stats.games) == (0, 2)


def test_aggregate_pod_does_not_count_games_for_a_deck_not_seated():
    from commander_builder.compare_versions import _aggregate_pod
    from commander_builder.game_analyzer import analyze
    from commander_builder.log_parser import _normalize, parse

    stdout = _fixture_text("replays/complete_game.log")
    old_stats, new_stats = VersionStats("Nobody [B3].dck"), VersionStats(ALPHA)
    buckets = [{"old": [], "new": []} for _ in range(4)]
    _aggregate_pod(old_stats, new_stats, parse(stdout), analyze(stdout),
                   _normalize("Nobody [B3].dck"), _normalize(ALPHA), *buckets,
                   pod=[ALPHA, BETA, GAMMA, DELTA])
    assert new_stats.games == 1 and old_stats.games == 0


def test_compare_timed_out_pod_counts_the_winless_decks_games(
        tmp_path, monkeypatch):
    cv = _fixture_world(tmp_path, monkeypatch)
    killed = _fixture_text("replays/multi_game.log")

    class FakeRunner:
        def run(self, pod, *args, **kwargs):
            return _sim(killed, timed_out=True, returncode=None,
                        error="Timed out after 600s")

    report = cv.compare(
        old_deck=BETA, new_deck=ALPHA, bracket=3, games_per_pod=2,
        filler_pairs=1, runner=FakeRunner(), out_dir=tmp_path / "_compare",
        parallel=False, suppress_seat_note=True)
    assert report.total_games == 2 and report.timed_out_pods == 1
    assert (report.new_stats.wins, report.new_stats.games) == (1, 2)
    assert (report.old_stats.wins, report.old_stats.games) == (0, 2)


# --- the sequential and one-runner paths take the profile lock --------------

def _lock_watching_runner(profile, stdout, *, explode=False):
    """A caller-configured runner bound to ``profile`` (a real dir). Each
    run() records whether the profile's lockfile exists at that moment."""
    class Runner:
        forge_dir = profile
        forge_jar = Path("pinned-by-caller.jar")
        java_path = Path("caller-java")

        def __init__(self):
            self.locked_during = []

        def run(self, pod, *args, **kwargs):
            self.locked_during.append(_lockfile(profile).exists())
            if explode:
                raise OSError("disk went away")
            return _sim(stdout)

    return Runner()


def test_compare_sequential_holds_the_profile_lock_and_releases_it(
        tmp_path, monkeypatch):
    cv = _fixture_world(tmp_path, monkeypatch)
    (p1,) = _real_profiles(tmp_path, 1)
    runner = _lock_watching_runner(p1, _fixture_text("replays/complete_game.log"))
    report = cv.compare(
        old_deck=BETA, new_deck=ALPHA, bracket=3, games_per_pod=1,
        filler_pairs=2, runner=runner, out_dir=tmp_path / "_compare",
        parallel=False, early_stop=False)
    assert len(report.pods) == 2
    assert runner.locked_during == [True, True]
    assert not _lockfile(p1).exists()


def test_compare_sequential_refuses_a_profile_another_sim_holds(
        tmp_path, monkeypatch):
    from commander_builder.forge_batch import ProfileLockError

    cv = _fixture_world(tmp_path, monkeypatch)
    (p1,) = _real_profiles(tmp_path, 1)
    _hold_profile(p1)
    runner = _lock_watching_runner(p1, _fixture_text("replays/complete_game.log"))
    with pytest.raises(ProfileLockError, match="all locked"):
        cv.compare(
            old_deck=BETA, new_deck=ALPHA, bracket=3, games_per_pod=1,
            filler_pairs=1, runner=runner, out_dir=tmp_path / "_compare",
            parallel=False, suppress_seat_note=True)
    assert runner.locked_during == []          # no pod ran in the busy profile
    assert _lockfile(p1).exists()              # the other sim keeps its lock


def test_compare_sequential_releases_the_lock_when_a_pod_raises(
        tmp_path, monkeypatch):
    cv = _fixture_world(tmp_path, monkeypatch)
    (p1,) = _real_profiles(tmp_path, 1)
    runner = _lock_watching_runner(p1, "", explode=True)
    with pytest.raises(OSError):
        cv.compare(
            old_deck=BETA, new_deck=ALPHA, bracket=3, games_per_pod=1,
            filler_pairs=1, runner=runner, out_dir=tmp_path / "_compare",
            parallel=False, suppress_seat_note=True)
    assert runner.locked_during == [True]
    assert not _lockfile(p1).exists()


def test_compare_shared_profile_path_holds_the_profile_lock(
        tmp_path, monkeypatch):
    """A caller-configured runner makes parallel compare() run its pods one
    after another on that runner. The profile is fenced against OTHER
    runs for the whole dispatch."""
    cv = _fixture_world(tmp_path, monkeypatch)
    p1, p2 = _real_profiles(tmp_path, 2)
    monkeypatch.setattr(cv, "_discover_profiles", lambda **_kw: [p1, p2])
    runner_for, tracker = _make_profile_tracking_runner_factory("t")
    monkeypatch.setattr(cv, "_runner_for", runner_for)
    runner = _lock_watching_runner(p1, _fixture_text("replays/complete_game.log"))
    report = cv.compare(
        old_deck=BETA, new_deck=ALPHA, bracket=3, games_per_pod=1,
        filler_pairs=2, runner=runner, out_dir=tmp_path / "_compare",
        parallel=True, early_stop=False)
    assert len(report.pods) == 2 and tracker["profiles_used"] == []
    assert runner.locked_during == [True, True]
    assert not _lockfile(p1).exists() and not _lockfile(p2).exists()


def test_compare_shared_profile_path_refuses_a_busy_profile(
        tmp_path, monkeypatch):
    from commander_builder.forge_batch import ProfileLockError

    cv = _fixture_world(tmp_path, monkeypatch)
    p1, p2 = _real_profiles(tmp_path, 2)
    _hold_profile(p1)
    monkeypatch.setattr(cv, "_discover_profiles", lambda **_kw: [p1, p2])
    runner_for, _tracker = _make_profile_tracking_runner_factory("t")
    monkeypatch.setattr(cv, "_runner_for", runner_for)
    runner = _lock_watching_runner(p1, _fixture_text("replays/complete_game.log"))
    with pytest.raises(ProfileLockError, match="all locked"):
        cv.compare(
            old_deck=BETA, new_deck=ALPHA, bracket=3, games_per_pod=1,
            filler_pairs=2, runner=runner, out_dir=tmp_path / "_compare",
            parallel=True, early_stop=False)
    assert runner.locked_during == []


def test_compare_default_runner_sequential_takes_a_free_profile(
        tmp_path, monkeypatch):
    """No runner injected, one pod, and vendor/forge is busy: the run moves
    to a free profile instead of sharing the busy one."""
    cv = _fixture_world(tmp_path, monkeypatch)
    p1, p2 = _real_profiles(tmp_path, 2)
    _hold_profile(p1)
    monkeypatch.setattr(cv, "_discover_profiles", lambda **_kw: [p1, p2])
    used = []

    def runner_for(profile):
        r = _lock_watching_runner(profile, _fixture_text("replays/complete_game.log"))
        used.append(r)
        return r

    monkeypatch.setattr(cv, "_runner_for", runner_for)
    monkeypatch.setattr(cv.ForgeRunner, "locate", classmethod(lambda cls: runner_for(p1)))
    report = cv.compare(
        old_deck=BETA, new_deck=ALPHA, bracket=3, games_per_pod=1,
        filler_pairs=1, out_dir=tmp_path / "_compare", suppress_seat_note=True)
    assert report.total_games == 1
    ran = [r for r in used if r.locked_during]
    assert [r.forge_dir for r in ran] == [p2] and ran[0].locked_during == [True]
    assert _lockfile(p1).exists() and not _lockfile(p2).exists()


def test_compare_runner_profile_locked_skips_the_lock_the_caller_holds(
        tmp_path, monkeypatch):
    """A batch driver that already holds the runner's profile lock says so;
    compare() must not try to take it a second time (not re-entrant)."""
    from commander_builder.forge_batch import acquire_profile_pool, release_profile_pool

    cv = _fixture_world(tmp_path, monkeypatch)
    (p1,) = _real_profiles(tmp_path, 1)
    held = acquire_profile_pool([p1], 1)
    try:
        runner = _lock_watching_runner(p1, _fixture_text("replays/complete_game.log"))
        report = cv.compare(
            old_deck=BETA, new_deck=ALPHA, bracket=3, games_per_pod=1,
            filler_pairs=1, runner=runner, out_dir=tmp_path / "_compare",
            suppress_seat_note=True, runner_profile_locked=True)
        assert report.total_games == 1
        assert _lockfile(p1).exists()          # still the caller's to release
    finally:
        release_profile_pool(held)


# --- owner style rule: no em dash, en dash or curly quote in tool output ----

@pytest.mark.parametrize("module", [
    "compare_versions", "forge_batch", "run_match", "meta_test",
    "pool_curator", "forge_runner",
])
def test_sim_modules_have_no_banned_glyph_in_a_string_literal(module):
    """Every string literal of the sim modules (docstrings aside: they are
    never printed) is plain: these strings are what the tools print."""
    import ast

    from commander_builder.swap_process import breaks_style

    src_dir = Path(__file__).resolve().parents[1] / "src" / "commander_builder"
    tree = ast.parse((src_dir / f"{module}.py").read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            body = node.body
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                docstrings.add(id(body[0].value))
    offenders = [
        (node.lineno, breaks_style(node.value))
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and id(node) not in docstrings and breaks_style(node.value)
    ]
    assert offenders == []


# --- a pod goes on after a game that timed out (round 2) --------------------
# All games of a pod used to be one Forge call: the first hang ended the pod
# and the games not yet started were never played. Forge output below is the
# captured logs: multi_game.log (two finished games, no Match Result: what a
# killed pod leaves), truncated_game.log (killed inside its first game) and
# complete_game.log (one finished game with its Match Result).

class _ScriptedPodRunner:
    """Returns the scripted SimResults in order (the last one repeats) and
    records the ``num_games`` of every Forge call."""

    def __init__(self, *sims):
        self.sims = list(sims)
        self.num_games = []

    def run(self, pod, *args, num_games=None, **kwargs):
        self.num_games.append(num_games)
        return self.sims[min(len(self.num_games), len(self.sims)) - 1]


def _killed(rel):
    return _sim(_fixture_text(rel), timed_out=True, returncode=None,
                error="Timed out after 600s")


def _one_pod_compare(cv, tmp_path, runner, games):
    return cv.compare(
        old_deck=BETA, new_deck=ALPHA, bracket=3, games_per_pod=games,
        filler_pairs=1, runner=runner, out_dir=tmp_path / "_compare",
        parallel=False, suppress_seat_note=True)


def test_compare_pod_plays_its_remaining_games_after_a_timeout(
        tmp_path, monkeypatch, capsys):
    cv = _fixture_world(tmp_path, monkeypatch)
    runner = _ScriptedPodRunner(_killed("replays/multi_game.log"),
                                _sim(_fixture_text("replays/complete_game.log")))
    report = _one_pod_compare(cv, tmp_path, runner, games=4)

    # 4 asked: 2 finished, the third hung (dropped), 1 left to play.
    assert runner.num_games == [4, 1]
    assert report.total_games == 3
    assert (report.new_stats.wins, report.new_stats.games) == (2, 3)
    assert (report.old_stats.wins, report.old_stats.games) == (0, 3)
    # The clock-stopped game stays a draw with no credit.
    assert report.clock_draws == 1 and report.draws == 1
    assert (report.failed_pods, report.timed_out_pods) == (0, 1)
    (pod,) = report.pods
    assert pod["timed_out"] is True and pod["timeout_salvaged"] is True
    assert (pod["games_requested"], pod["timeouts"], pod["forge_calls"]) == (4, 1, 2)
    assert pod["stopped_on_timeouts"] is False
    assert pod["match"]["total_games"] == 3
    assert "salvaged 3 finished game(s) of 4 requested" in capsys.readouterr().out


def test_compare_pod_whose_first_game_hangs_still_plays_the_rest(
        tmp_path, monkeypatch):
    """Before: the pod failed and was excluded with nothing played."""
    cv = _fixture_world(tmp_path, monkeypatch)
    runner = _ScriptedPodRunner(_killed("replays/truncated_game.log"),
                                _sim(_fixture_text("replays/complete_game.log")))
    report = _one_pod_compare(cv, tmp_path, runner, games=2)
    assert runner.num_games == [2, 1]
    assert report.total_games == 1 and report.new_stats.wins == 1
    assert (report.failed_pods, report.timed_out_pods) == (0, 1)
    assert report.pods[0]["timeouts"] == 1


def test_compare_pod_stops_after_three_timeouts_in_a_row(tmp_path, monkeypatch):
    from commander_builder.forge_batch import _AB_MAX_CONSECUTIVE_TIMEOUTS

    cv = _fixture_world(tmp_path, monkeypatch)
    runner = _ScriptedPodRunner(_killed("replays/truncated_game.log"))
    report = _one_pod_compare(cv, tmp_path, runner, games=6)
    assert _AB_MAX_CONSECUTIVE_TIMEOUTS == 3
    assert runner.num_games == [6, 5, 4]
    assert report.total_games == 0 and report.failed_pods == 1
    (pod,) = report.pods
    assert pod["stopped_on_timeouts"] is True and pod["timeouts"] == 3
    assert "Timed out" in report.pod_failures[0]["reason"]


def test_compare_pod_timeout_streak_restarts_after_a_finished_game(
        tmp_path, monkeypatch):
    """Each call below finishes games before it hangs, so no two timeouts
    are in a row: the pod goes on until its games are used up."""
    cv = _fixture_world(tmp_path, monkeypatch)
    runner = _ScriptedPodRunner(_killed("replays/multi_game.log"))
    report = _one_pod_compare(cv, tmp_path, runner, games=10)
    # 10 -> (2 finished + 1 hung) -> 7 -> 4 -> 1 -> done.
    assert runner.num_games == [10, 7, 4, 1]
    assert report.total_games == 8 and report.new_stats.wins == 4
    assert report.clock_draws == 4
    assert report.pods[0]["timeouts"] == 4
    assert report.pods[0]["stopped_on_timeouts"] is False


def test_compare_pod_keeps_the_salvaged_games_when_the_follow_up_call_crashes(
        tmp_path, monkeypatch, capsys):
    """A crash is never salvaged: the crashed call adds nothing, and the
    games finished before the timeout count exactly as they did before."""
    cv = _fixture_world(tmp_path, monkeypatch)
    crashed = _sim(_fixture_text("replays/multi_game.log"), returncode=1)
    runner = _ScriptedPodRunner(_killed("replays/multi_game.log"), crashed)
    report = _one_pod_compare(cv, tmp_path, runner, games=6)
    assert runner.num_games == [6, 3]
    assert report.total_games == 2 and report.new_stats.wins == 1
    assert (report.failed_pods, report.timed_out_pods) == (0, 1)
    assert report.pods[0]["continuation_error"] == "Forge exited with code 1"
    assert "Forge exited with code 1" in capsys.readouterr().out


def test_compare_pod_with_no_timeout_is_one_forge_call(tmp_path, monkeypatch):
    cv = _fixture_world(tmp_path, monkeypatch)
    runner = _ScriptedPodRunner(_sim(_fixture_text("replays/complete_game.log")))
    report = _one_pod_compare(cv, tmp_path, runner, games=1)
    assert runner.num_games == [1]
    (pod,) = report.pods
    assert (pod["games_requested"], pod["timeouts"], pod["forge_calls"]) == (1, 0, 1)
    assert pod["stopped_on_timeouts"] is False and pod["continuation_error"] is None


def test_pod_abort_check_counts_a_dropped_game_as_no_longer_to_play():
    """A game that timed out will not be played: the abort rule must not
    wait for it."""
    from commander_builder.compare_versions import _make_pod_abort_check
    old, new = "Beta Control [B3].dck", "Alpha Ramp [B3].dck"
    win = _alpha_win_line()
    check, state = _make_pod_abort_check([old, new], old, new, games_per_pod=5)
    assert [check(win), check(win)] == [False, False]      # 2-0, 3 left
    check2, state2 = _make_pod_abort_check([old, new], old, new, games_per_pod=5)
    state2["games_dropped"] = 2
    assert [check2(win), check2(win)] == [False, True]     # 2-0, 1 left


def test_pod_merge_drops_the_unfinished_game_of_a_killed_call():
    """A call killed inside a game leaves that game's start in its output:
    here the captured clock-stopped game cut off before its result lines,
    'Stopping slow match as draw' included. None of it may be read as part
    of the first game of the follow-up call (the captured stock game)."""
    from commander_builder.compare_versions import _run_pod_games
    from commander_builder.game_analyzer import analyze
    from commander_builder.log_parser import parse

    cut_off = _fixture_lines("forge_cut_off_game_2026-12-20.txt")
    first_result = min(i for i, l in enumerate(cut_off)
                       if l.startswith(("Match Result:", "Game Result:")))
    hung = "\n".join(cut_off[:first_result]) + "\n"
    assert "Stopping slow match as draw" in hung and "Game Result:" not in hung
    stock = _fixture_text("forge_stock_game_2026-12-19.txt")

    state = {"aborted": False, "games_dropped": 0, "clock_stop_pending": False}

    class Runner:
        calls = 0

        def run(self, pod, num_games, **kwargs):
            Runner.calls += 1
            if Runner.calls == 1:
                state["clock_stop_pending"] = True    # the check saw the stop line
                return _sim(hung, timed_out=True, returncode=None,
                            error="Timed out after 600s")
            assert state["clock_stop_pending"] is False
            return _sim(stock)

    result, info = _run_pod_games(Runner(), ["a", "b", "c", "d"], 2, {}, state)
    assert (info["forge_calls"], info["timeouts"]) == (2, 1)
    parsed = parse(result.stdout)
    assert (parsed.games_completed, parsed.clock_draws) == (1, 0)
    assert {d.name: d.wins for d in parsed.deck_results}[
        "[USER] Miku Current [B3]"] == 1
    merged_game, = analyze(result.stdout).games
    stock_game, = analyze(stock).games
    assert merged_game.is_draw is False
    assert merged_game.end_turn == stock_game.end_turn
    assert "Stopping slow match as draw" not in result.stdout


def test_compare_runner_profile_locked_keeps_every_pod_on_that_runner(
        tmp_path, monkeypatch):
    """parallel=True and other free profiles do not matter: the caller
    checked out ONE profile for this comparison, so the pods run in it one
    after another and no other profile is touched."""
    import threading

    from commander_builder.forge_batch import acquire_profile_pool, release_profile_pool

    cv = _fixture_world(tmp_path, monkeypatch)
    p1, p2 = _real_profiles(tmp_path, 2)
    monkeypatch.setattr(cv, "_discover_profiles", lambda **_kw: [p1, p2])

    def _never(profile):
        raise AssertionError("no other profile may be checked out")

    monkeypatch.setattr(cv, "_runner_for", _never)
    held = acquire_profile_pool([p1], 1)
    try:
        runner = _lock_watching_runner(p1, _fixture_text("replays/complete_game.log"))
        threads = []
        inner = runner.run

        def run(pod, *a, **k):
            threads.append(threading.current_thread())
            return inner(pod, *a, **k)

        runner.run = run
        report = cv.compare(
            old_deck=BETA, new_deck=ALPHA, bracket=3, games_per_pod=1,
            filler_pairs=2, runner=runner, out_dir=tmp_path / "_compare",
            parallel=True, early_stop=False, runner_profile_locked=True)
        assert len(report.pods) == 2
        assert set(threads) == {threading.current_thread()}
        assert _lockfile(p1).exists() and not _lockfile(p2).exists()
    finally:
        release_profile_pool(held)
