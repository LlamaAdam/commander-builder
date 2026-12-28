"""Cross-invocation Forge-profile locking (forge_batch, 2026-08-16).

The pool orchestrators always refused to hand one cwd-isolated Forge profile
to two chunks — they'd collide on the deck dir, cache and forge.log — but that
promise was only ever kept WITHIN one invocation: the free-queue is a per-call
local and ``_discover_profiles`` re-enumerates ``vendor/forge*`` every call. The
web UI runs sims on background threads (``/api/propose_swap_async``), so a
second job (or a CLI run started alongside one) could double-book a profile a
live JVM was writing.

These tests pin the advisory-lockfile fence that closes that hole. Everything
here mocks the sim through the ``_sim_fn`` seam — no JVM, no network — and uses
REAL temp dirs as profiles, because the lock is a real file on disk.
"""
import os
import threading
import time
from pathlib import Path

import pytest

from commander_builder.forge_batch import (
    ABJob,
    ABResult,
    ProfileLock,
    ProfileLockError,
    _PROFILE_LOCK_NAME,
    _PROFILE_LOCK_STALE_SEC,
    _try_acquire_profile,
    acquire_profile_pool,
    is_profile_locked,
    release_profile_pool,
    run_ab_batch,
    run_ab_parallel,
)


# --- helpers ---------------------------------------------------------------


def _profiles(tmp_path, n):
    """n REAL profile dirs (the lock is a real file, so these must exist)."""
    out = []
    for i in range(n):
        p = tmp_path / ("forge" if i == 0 else f"forge{i + 1}")
        p.mkdir()
        out.append(p)
    return out


def _lock_file(profile: Path) -> Path:
    return profile / _PROFILE_LOCK_NAME


def _foreign_lock(profile: Path, *, age_sec: float = 0.0) -> Path:
    """Simulate ANOTHER process holding ``profile``, optionally backdated."""
    lp = _lock_file(profile)
    lp.write_text("pid=999999\nhost=other-box\n", encoding="utf-8")
    if age_sec:
        when = time.time() - age_sec
        os.utime(lp, (when, when))
    return lp


def _decks(tmp_path):
    a = tmp_path / "[USER] DeckA [B3].dck"
    b = tmp_path / "[USER] DeckB [B3].dck"
    a.write_text("[Main]\n", encoding="utf-8")
    b.write_text("[Main]\n", encoding="utf-8")
    return a, b


def _stub_runner_for(monkeypatch, seen=None):
    """``run_ab_parallel`` late-binds ``_runner_for`` through forge_runner, so
    that's the name to patch. Records which profile each runner was built for."""
    def _fake(profile):
        if seen is not None:
            seen.append(Path(profile))
        return f"runner:{profile}"

    monkeypatch.setattr("commander_builder.forge_runner._runner_for", _fake)


def _ok_chunk(games):
    return ABResult(wins_a=games, games=games, status="done")


class _ProfileRunner:
    """Minimal ForgeRunner stand-in — only ``forge_dir`` matters to the lock."""

    def __init__(self, forge_dir):
        self.forge_dir = forge_dir


# --- primitive: acquire / release ------------------------------------------


def test_acquire_creates_lockfile_with_pid_and_release_removes_it(tmp_path):
    (profile,) = _profiles(tmp_path, 1)

    lock = _try_acquire_profile(profile)
    assert lock is not None
    assert lock.path == _lock_file(profile)
    assert lock.path.exists()
    body = lock.path.read_text(encoding="utf-8")
    assert f"pid={os.getpid()}" in body          # diagnostics for a human
    assert "acquired_at=" in body
    assert is_profile_locked(profile)

    lock.release()
    assert not lock.path.exists()
    assert not is_profile_locked(profile)
    lock.release()  # idempotent — a double release must not raise


def test_acquire_is_exclusive_across_invocations(tmp_path):
    (profile,) = _profiles(tmp_path, 1)
    first = _try_acquire_profile(profile)
    assert first is not None
    # A "second process" (this call is the moral equivalent) must be refused.
    assert _try_acquire_profile(profile) is None
    first.release()
    second = _try_acquire_profile(profile)
    assert second is not None
    second.release()


def test_missing_profile_dir_gets_a_noop_lock(tmp_path):
    """No dir -> no Forge instance to collide with. Usable, just unfenced —
    this is what keeps every offline fake-pool test working."""
    lock = _try_acquire_profile(tmp_path / "nope")
    assert lock is not None
    assert lock.path is None
    lock.release()


def test_profile_lock_is_a_context_manager(tmp_path):
    (profile,) = _profiles(tmp_path, 1)
    with _try_acquire_profile(profile) as lock:
        assert isinstance(lock, ProfileLock)
        assert _lock_file(profile).exists()
    assert not _lock_file(profile).exists()


# --- stale reclaim ---------------------------------------------------------


def test_backdated_lock_is_reclaimed(tmp_path):
    """A crashed JVM must not brick a profile forever: a lock older than the
    max-sim window is deleted and re-acquired (mtime policy, not pid liveness)."""
    (profile,) = _profiles(tmp_path, 1)
    stale = _foreign_lock(profile, age_sec=_PROFILE_LOCK_STALE_SEC + 60)

    lock = _try_acquire_profile(profile)
    assert lock is not None
    assert lock.reclaimed_stale is True
    # The abandoned payload is gone — this is OUR lock now.
    assert f"pid={os.getpid()}" in stale.read_text(encoding="utf-8")
    lock.release()


def test_lock_just_under_the_stale_window_is_respected(tmp_path):
    """Boundary: a long-but-plausible sim (5h) still owns its profile."""
    (profile,) = _profiles(tmp_path, 1)
    _foreign_lock(profile, age_sec=_PROFILE_LOCK_STALE_SEC - 600)
    assert _try_acquire_profile(profile) is None
    assert is_profile_locked(profile)


def test_stale_lock_is_not_reported_as_locked_by_discovery_peek(tmp_path):
    (profile,) = _profiles(tmp_path, 1)
    _foreign_lock(profile, age_sec=_PROFILE_LOCK_STALE_SEC + 1)
    assert is_profile_locked(profile) is False


# --- reclaim races (round-2 review 2026-08-20, R2-P15) ---------------------
#
# Both windows below are real interleavings of two processes, but neither
# needs threads to reproduce: the whole point is that each step is an
# ordinary filesystem call, so the race is expressed as a SEQUENCE. Driving
# it by hand also makes the test deterministic — a threaded version would
# pass by luck on the buggy code most of the time.


def test_two_reclaimers_cannot_both_win_one_stale_lock(tmp_path):
    """Interleaving A:stat, B:stat, A:reclaim+create, B:reclaim.

    The old code's B did ``os.unlink(lock_path)`` — which by then pointed at
    A's FRESH lock — and then created its own, so both runs believed they
    owned the profile. Renaming to a unique name makes B's arbitration step
    fail (there is no stale file to take), so B reports busy.
    """
    from commander_builder.forge_batch import _reclaim_stale_lock

    (profile,) = _profiles(tmp_path, 1)
    stale = _foreign_lock(profile, age_sec=_PROFILE_LOCK_STALE_SEC + 60)

    # Both reclaimers observe the same stale lock.
    assert _lock_file(profile).exists()

    # A reclaims and takes the profile.
    a = _try_acquire_profile(profile)
    assert a is not None and a.reclaimed_stale is True

    # B's reclaim step, running a moment later against what is now A's live
    # lock, must NOT succeed — and must not destroy A's lock.
    assert _reclaim_stale_lock(_lock_file(profile)) is False
    assert stale.exists()
    assert stale.read_text(encoding="utf-8") == a.payload

    # ...and B's full acquire reports busy.
    assert _try_acquire_profile(profile) is None
    a.release()


def test_reclaimer_restores_a_lock_that_turned_out_to_be_live(tmp_path):
    """The reclaim step re-checks WHAT IT GOT.

    A run can stat a stale lock, then have the holder refresh (or a
    reclaimer replace) it before the rename lands. Renaming a LIVE lock away
    would unfence the profile, so the file is put back and the caller
    reports failure."""
    from commander_builder.forge_batch import _reclaim_stale_lock

    (profile,) = _profiles(tmp_path, 1)
    live = _foreign_lock(profile)  # fresh mtime
    body = live.read_text(encoding="utf-8")

    assert _reclaim_stale_lock(_lock_file(profile)) is False
    assert live.exists()
    assert live.read_text(encoding="utf-8") == body
    assert is_profile_locked(profile)
    # No reclaim temp files left behind.
    assert [p.name for p in profile.iterdir()] == [_PROFILE_LOCK_NAME]


def test_release_refuses_to_delete_a_lock_it_does_not_own(tmp_path):
    """The mirror-image race: a run that outlived the stale window.

    Sequence: A acquires -> A's lock goes stale (A is still running, wedged
    JVM or a 6h serial sim) -> B reclaims it and starts its own sim -> A
    finishes and releases. A's release used to unlink BY PATH, deleting B's
    LIVE lock and letting a third run in. It must now decline.
    """
    (profile,) = _profiles(tmp_path, 1)

    a = _try_acquire_profile(profile)
    assert a is not None and a.path is not None
    # A is still running, but its lock now looks abandoned.
    when = time.time() - (_PROFILE_LOCK_STALE_SEC + 60)
    os.utime(a.path, (when, when))

    b = _try_acquire_profile(profile)
    assert b is not None and b.reclaimed_stale is True

    a.release()  # A finally exits its finally-block.

    assert b.path is not None and b.path.exists(), (
        "A's release deleted the reclaimer's live lock"
    )
    assert b.path.read_text(encoding="utf-8") == b.payload
    assert is_profile_locked(profile)
    # And a third run still can't get in.
    assert _try_acquire_profile(profile) is None

    b.release()
    assert not b.path.exists()


def test_release_still_removes_an_empty_lockfile(tmp_path):
    """The payload write is diagnostics and is allowed to fail. An EMPTY
    lockfile must still count as ours, or a filesystem that refused the
    write would leak the profile for a full stale window."""
    (profile,) = _profiles(tmp_path, 1)
    lock = _try_acquire_profile(profile)
    assert lock is not None and lock.path is not None
    lock.path.write_text("", encoding="utf-8")
    lock.release()
    assert not lock.path.exists()


def test_release_is_still_idempotent_with_payload_checking(tmp_path):
    (profile,) = _profiles(tmp_path, 1)
    lock = _try_acquire_profile(profile)
    assert lock is not None
    lock.release()
    lock.release()  # must not raise


# --- pool acquisition ------------------------------------------------------


def test_pool_skips_a_locked_profile_and_takes_the_next_free_one(tmp_path):
    p1, p2, p3 = _profiles(tmp_path, 3)
    _foreign_lock(p1)

    locks = acquire_profile_pool([p1, p2, p3], 2)
    try:
        assert [lk.profile for lk in locks] == [p2, p3]
    finally:
        release_profile_pool(locks)
    assert not _lock_file(p2).exists()
    assert not _lock_file(p3).exists()
    assert _lock_file(p1).exists()  # somebody else's lock, left alone


def test_pool_all_locked_raises_actionable_error(tmp_path):
    p1, p2 = _profiles(tmp_path, 2)
    _foreign_lock(p1)
    older = _foreign_lock(p2, age_sec=1800)

    with pytest.raises(ProfileLockError) as exc:
        acquire_profile_pool([p1, p2])
    msg = str(exc.value)
    assert "2 Forge profile(s), all locked" in msg
    assert "another sim running?" in msg
    assert str(older) in msg                 # names the file to inspect
    assert "delete if no sim is active" in msg
    assert "6h" in msg                       # the reclaim window, stated


def test_pool_count_caps_how_many_locks_are_taken(tmp_path):
    p1, p2, p3 = _profiles(tmp_path, 3)
    locks = acquire_profile_pool([p1, p2, p3], 2)
    try:
        assert len(locks) == 2
        assert not _lock_file(p3).exists()   # untouched, still free
    finally:
        release_profile_pool(locks)


# --- run_ab_parallel -------------------------------------------------------


def test_run_ab_parallel_holds_the_lock_during_the_run_and_releases_after(
    tmp_path, monkeypatch,
):
    deck_a, deck_b = _decks(tmp_path)
    (profile,) = _profiles(tmp_path, 1)
    _stub_runner_for(monkeypatch)

    held = []

    def fake_sim(da, db, *, games, runner, fillers, game_format, timeout_per_game):
        held.append(_lock_file(profile).exists())
        return _ok_chunk(games)

    result = run_ab_parallel(
        deck_a, deck_b, games=4, fillers=["f1.dck", "f2.dck"],
        profiles=[profile], max_workers=1, _sim_fn=fake_sim,
    )

    assert result.status == "done"
    assert result.games == 4
    assert held == [True]                      # locked for the whole sim
    assert not _lock_file(profile).exists()    # released on the way out


def test_run_ab_parallel_skips_a_profile_locked_by_another_run(
    tmp_path, monkeypatch,
):
    """The busy profile is passed over; the chunk lands on the next free one."""
    deck_a, deck_b = _decks(tmp_path)
    p1, p2 = _profiles(tmp_path, 2)
    _foreign_lock(p1)
    seen = []
    _stub_runner_for(monkeypatch, seen)

    def fake_sim(da, db, *, games, runner, fillers, game_format, timeout_per_game):
        return _ok_chunk(games)

    result = run_ab_parallel(
        deck_a, deck_b, games=4, fillers=["f1.dck", "f2.dck"],
        profiles=[p1, p2], max_workers=2, _sim_fn=fake_sim,
    )

    assert result.status == "done"
    assert seen == [p2]                        # never built a runner for p1
    assert _lock_file(p1).exists()             # the other run still owns it


def test_run_ab_parallel_all_locked_fails_fast_with_actionable_error(
    tmp_path, monkeypatch,
):
    """Fail fast rather than queue forever behind a multi-hour soak."""
    deck_a, deck_b = _decks(tmp_path)
    p1, p2 = _profiles(tmp_path, 2)
    _foreign_lock(p1)
    _foreign_lock(p2)
    _stub_runner_for(monkeypatch)

    def boom_sim(*a, **k):
        raise AssertionError("no sim may run while every profile is locked")

    result = run_ab_parallel(
        deck_a, deck_b, games=4, fillers=["f1.dck", "f2.dck"],
        profiles=[p1, p2], max_workers=2, _sim_fn=boom_sim,
    )

    assert result.status == "failed"
    assert "all locked" in (result.error or "")
    assert "delete if no sim is active" in (result.error or "")


def test_run_ab_parallel_reclaims_a_stale_lock(tmp_path, monkeypatch):
    """A profile left locked by a crashed JVM is reclaimed, not abandoned."""
    deck_a, deck_b = _decks(tmp_path)
    (profile,) = _profiles(tmp_path, 1)
    _foreign_lock(profile, age_sec=_PROFILE_LOCK_STALE_SEC + 60)
    seen = []
    _stub_runner_for(monkeypatch, seen)

    def fake_sim(da, db, *, games, runner, fillers, game_format, timeout_per_game):
        return _ok_chunk(games)

    result = run_ab_parallel(
        deck_a, deck_b, games=2, fillers=["f1.dck", "f2.dck"],
        profiles=[profile], max_workers=1, _sim_fn=fake_sim,
    )

    assert result.status == "done"
    assert seen == [profile]
    assert not _lock_file(profile).exists()


def test_run_ab_parallel_releases_the_lock_when_a_chunk_explodes(
    tmp_path, monkeypatch,
):
    """An unexpected (non-ABResult) exception still propagates — but it must
    never leave the profile fenced for the next six hours."""
    deck_a, deck_b = _decks(tmp_path)
    (profile,) = _profiles(tmp_path, 1)
    _stub_runner_for(monkeypatch)

    def blowing_sim(*a, **k):
        raise RuntimeError("JVM went sideways")

    with pytest.raises(RuntimeError):
        run_ab_parallel(
            deck_a, deck_b, games=2, fillers=["f1.dck", "f2.dck"],
            profiles=[profile], max_workers=1, _sim_fn=blowing_sim,
        )

    assert not _lock_file(profile).exists()


def test_run_ab_parallel_releases_the_lock_when_runner_construction_fails(
    tmp_path, monkeypatch,
):
    """Same guarantee one step earlier: _runner_for raising (no Forge jar)
    happens AFTER checkout, so the finally still has to fire."""
    deck_a, deck_b = _decks(tmp_path)
    (profile,) = _profiles(tmp_path, 1)

    def _boom(profile_dir):
        raise FileNotFoundError("forge jar missing")

    monkeypatch.setattr("commander_builder.forge_runner._runner_for", _boom)

    with pytest.raises(FileNotFoundError):
        run_ab_parallel(
            deck_a, deck_b, games=2, fillers=["f1.dck", "f2.dck"],
            profiles=[profile], max_workers=1, _sim_fn=_ok_chunk,
        )

    assert not _lock_file(profile).exists()


def test_run_ab_parallel_fake_profiles_stay_unfenced(tmp_path, monkeypatch):
    """Regression guard for every existing offline test: profile dirs that
    don't exist can't host a JVM, so they're usable without a lockfile."""
    deck_a, deck_b = _decks(tmp_path)
    profiles = [tmp_path / "ghost1", tmp_path / "ghost2"]
    seen = []
    _stub_runner_for(monkeypatch, seen)

    def fake_sim(da, db, *, games, runner, fillers, game_format, timeout_per_game):
        return _ok_chunk(games)

    result = run_ab_parallel(
        deck_a, deck_b, games=4, fillers=["f1.dck", "f2.dck"],
        profiles=profiles, max_workers=2, _sim_fn=fake_sim,
    )

    assert result.status == "done"
    assert seen == profiles
    assert not any(_lock_file(p).exists() for p in profiles)


# --- discovery -------------------------------------------------------------


def test_discover_profiles_hides_locked_ones(tmp_path, monkeypatch):
    p1, p2 = _profiles(tmp_path, 2)
    monkeypatch.setattr("commander_builder.forge_runner.VENDOR_FORGE", p1)
    from commander_builder import forge_batch as fb

    assert fb._discover_profiles() == [p1, p2]
    _foreign_lock(p1)
    assert fb._discover_profiles() == [p2]
    # …but the raw layout is still inspectable, which is how run_ab_parallel
    # tells "no Forge installed" apart from "everything is busy".
    assert fb._discover_profiles(skip_locked=False) == [p1, p2]


def test_run_ab_parallel_discovery_all_locked_reports_busy_not_missing(
    tmp_path, monkeypatch,
):
    deck_a, deck_b = _decks(tmp_path)
    p1, p2 = _profiles(tmp_path, 2)
    _foreign_lock(p1)
    _foreign_lock(p2)
    monkeypatch.setattr("commander_builder.forge_runner.VENDOR_FORGE", p1)
    _stub_runner_for(monkeypatch)

    result = run_ab_parallel(
        deck_a, deck_b, games=4, fillers=["f1.dck", "f2.dck"],
        _sim_fn=_ok_chunk,
    )

    assert result.status == "failed"
    assert "all locked" in (result.error or "")
    assert "no Forge profiles found" not in (result.error or "")


# --- run_ab_batch ----------------------------------------------------------


def _batch_sim(da, db, *, games, runner, fillers, game_format):
    return ABResult(deck_a=da.name, deck_b=db.name, games=games, status="done")


def test_run_ab_batch_locks_each_runner_profile_and_releases(tmp_path):
    p1, p2 = _profiles(tmp_path, 2)
    deck_a, deck_b = _decks(tmp_path)
    jobs = [ABJob(deck_a=deck_a, deck_b=deck_b)] * 2

    locked_during = []

    def sim(da, db, *, games, runner, fillers, game_format):
        locked_during.append(_lock_file(Path(runner.forge_dir)).exists())
        return ABResult(games=games, status="done")

    results = run_ab_batch(
        jobs, [_ProfileRunner(p1), _ProfileRunner(p2)], _sim_fn=sim,
    )

    assert len(results) == 2
    assert all(locked_during)
    assert not _lock_file(p1).exists()
    assert not _lock_file(p2).exists()


def test_run_ab_batch_drops_a_runner_whose_profile_is_busy(tmp_path):
    """Rather than double-booking, the batch runs narrower — every job still
    completes, just serialized over the profiles that were actually free."""
    p1, p2 = _profiles(tmp_path, 2)
    _foreign_lock(p1)
    deck_a, deck_b = _decks(tmp_path)
    jobs = [ABJob(deck_a=deck_a, deck_b=deck_b) for _ in range(3)]

    used = []

    def sim(da, db, *, games, runner, fillers, game_format):
        used.append(Path(runner.forge_dir))
        return ABResult(games=games, status="done")

    results = run_ab_batch(
        jobs, [_ProfileRunner(p1), _ProfileRunner(p2)], _sim_fn=sim,
    )

    assert len(results) == 3
    assert set(used) == {p2}
    assert _lock_file(p1).exists()             # the other run keeps its lock


def test_run_ab_batch_all_profiles_locked_raises(tmp_path):
    p1, p2 = _profiles(tmp_path, 2)
    _foreign_lock(p1)
    _foreign_lock(p2)
    deck_a, deck_b = _decks(tmp_path)

    def boom(*a, **k):
        raise AssertionError("no sim may run while every profile is locked")

    with pytest.raises(ProfileLockError) as exc:
        run_ab_batch(
            [ABJob(deck_a=deck_a, deck_b=deck_b)],
            [_ProfileRunner(p1), _ProfileRunner(p2)],
            _sim_fn=boom,
        )
    assert "all locked" in str(exc.value)


def test_run_ab_batch_releases_locks_when_a_job_explodes(tmp_path):
    (p1,) = _profiles(tmp_path, 1)
    deck_a, deck_b = _decks(tmp_path)

    def blowing(*a, **k):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        run_ab_batch(
            [ABJob(deck_a=deck_a, deck_b=deck_b)], [_ProfileRunner(p1)],
            _sim_fn=blowing,
        )
    assert not _lock_file(p1).exists()


def test_run_ab_batch_runners_without_forge_dir_are_unfenced(tmp_path):
    """Test doubles (and any runner not bound to a vendor profile) keep
    working exactly as before — nothing to lock, nothing to skip."""
    deck_a, deck_b = _decks(tmp_path)
    jobs = [ABJob(deck_a=deck_a, deck_b=deck_b)]
    results = run_ab_batch(jobs, [object(), object()], _sim_fn=_batch_sim)
    assert len(results) == 1
    assert results[0].status == "done"


from commander_builder import forge_batch as fb  # noqa: E402

# --- heartbeat: a live holder keeps its lock fresh --------------------------
# The Forge game clock is 300 s (360 s wall per game) and a lock is held
# across every pod or chunk that reuses the profile, so a fixed stale window
# cannot be "longer than the longest run". The holder refreshes the mtime.

def test_refresh_makes_an_old_lock_fresh_again(tmp_path):
    (profile,) = _profiles(tmp_path, 1)
    lock = _try_acquire_profile(profile)
    when = time.time() - (_PROFILE_LOCK_STALE_SEC + 60)
    os.utime(lock.path, (when, when))
    assert not is_profile_locked(profile)        # looks abandoned
    assert lock.refresh() is True
    assert is_profile_locked(profile)
    assert _try_acquire_profile(profile) is None  # nobody can reclaim it
    lock.release()
    assert lock.refresh() is False               # nothing left to refresh


def test_heartbeat_refreshes_held_locks_and_forgets_released_ones(tmp_path):
    p1, p2 = _profiles(tmp_path, 2)
    a, b = acquire_profile_pool([p1, p2])
    assert {id(a), id(b)} <= {id(lk) for lk in fb._LOCK_HEARTBEAT.tracked()}
    when = time.time() - (_PROFILE_LOCK_STALE_SEC + 60)
    for lk in (a, b):
        os.utime(lk.path, (when, when))
    b.release()
    assert id(b) not in {id(lk) for lk in fb._LOCK_HEARTBEAT.tracked()}
    fb._LOCK_HEARTBEAT.refresh_all()             # one beat
    assert is_profile_locked(p1)
    a.release()
    assert id(a) not in {id(lk) for lk in fb._LOCK_HEARTBEAT.tracked()}


def test_heartbeat_does_not_refresh_a_lock_that_was_reclaimed(tmp_path):
    """A's lock went stale and B reclaimed it: A's beat must not touch B's
    file, and A drops out of the heartbeat."""
    (profile,) = _profiles(tmp_path, 1)
    a = _try_acquire_profile(profile)
    when = time.time() - (_PROFILE_LOCK_STALE_SEC + 60)
    os.utime(a.path, (when, when))
    b = _try_acquire_profile(profile)
    assert b is not None and b.reclaimed_stale
    assert a.refresh() is False
    fb._LOCK_HEARTBEAT.refresh_all()
    tracked = {id(lk) for lk in fb._LOCK_HEARTBEAT.tracked()}
    assert id(a) not in tracked and id(b) in tracked
    a.release()
    b.release()


def test_refresh_interval_is_far_below_the_stale_window():
    assert fb._PROFILE_LOCK_REFRESH_SEC * 10 <= _PROFILE_LOCK_STALE_SEC


def test_all_locked_message_has_no_dashes_or_curly_quotes(tmp_path):
    p1, p2 = _profiles(tmp_path, 2)
    _foreign_lock(p1)
    _foreign_lock(p2)
    with pytest.raises(ProfileLockError) as exc:
        acquire_profile_pool([p1, p2])
    assert not set(str(exc.value)) & set("\u2014\u2013\u2018\u2019\u201c\u201d")


# --- run_ab_simulation takes the parallel path by itself (round 2) ----------
# The game played is the captured log tests/fixtures/replays/complete_game.log
# (seat 1 wins), so with the seats alternating A wins the even games.

_COMPLETE_GAME = (Path(__file__).parent / "fixtures" / "replays"
                  / "complete_game.log").read_text(encoding="utf-8")


def _routing_world(tmp_path, monkeypatch, n_profiles, *, locate_real=True):
    """n real profile dirs under a patched VENDOR_FORGE, a located default
    runner for the first one, and a ``_runner_for`` that hands out
    recording runners. Returns ``(profiles, calls)``; ``calls`` is the list
    of ``(profile or 'located', deck order)`` per Forge call."""
    from commander_builder import forge_runner as fr

    profiles = _profiles(tmp_path, n_profiles)
    monkeypatch.setattr(fr, "VENDOR_FORGE", profiles[0])
    monkeypatch.delenv("COMMANDER_BUILDER_AB_SERIAL", raising=False)
    calls = []
    lock = threading.Lock()

    def _result(tag, order):
        with lock:
            calls.append((tag, list(order)))
        return fr.SimResult(cmd=["x"], returncode=0, duration_sec=0.01,
                            stdout=_COMPLETE_GAME, stderr="", timed_out=False,
                            error=None)

    class Located(fr.ForgeRunner):
        def run(self, deck_filenames, num_games, **kw):
            return _result("located", deck_filenames)

    class Pooled:
        def __init__(self, profile):
            self.forge_dir = Path(profile)

        def run(self, deck_filenames, num_games, **kw):
            assert _lock_file(self.forge_dir).exists()   # fenced while it runs
            return _result(self.forge_dir, deck_filenames)

    located = (Located(java_path=Path("java"), forge_jar=Path("forge.jar"),
                       forge_dir=profiles[0])
               if locate_real else type("Stub", (), {"run": Located.run})())
    monkeypatch.setattr(fr.ForgeRunner, "locate", classmethod(lambda cls: located))
    monkeypatch.setattr(fr, "_runner_for", Pooled)
    return profiles, calls


def test_run_ab_simulation_without_a_runner_spreads_games_over_free_profiles(
        tmp_path, monkeypatch):
    from commander_builder.forge_batch import run_ab_simulation

    deck_a, deck_b = _decks(tmp_path)
    profiles, calls = _routing_world(tmp_path, monkeypatch, 2)
    result = run_ab_simulation(deck_a, deck_b, games=4, fillers=["f1.dck", "f2.dck"])

    assert result.status == "done" and result.error is None
    assert (result.games, result.games_requested) == (4, 4)
    assert (result.wins_a, result.wins_b) == (2, 2)
    assert len(result.seat_orders) == 4
    # Two games in each profile, never the unlocked located runner.
    assert sorted(str(tag) for tag, _ in calls) == sorted(
        [str(profiles[0])] * 2 + [str(profiles[1])] * 2)
    assert not any(_lock_file(p).exists() for p in profiles)
    # Same keys as a serial result.
    serial = run_ab_simulation(deck_a, deck_b, games=2, fillers=["f1.dck", "f2.dck"],
                               parallel=False)
    assert set(result.to_dict()) == set(serial.to_dict())


def test_run_ab_simulation_with_a_runner_stays_serial(tmp_path, monkeypatch):
    from commander_builder.forge_batch import run_ab_simulation

    deck_a, deck_b = _decks(tmp_path)
    profiles, calls = _routing_world(tmp_path, monkeypatch, 3)
    mine = []

    class Mine:
        def run(self, deck_filenames, num_games, **kw):
            mine.append(list(deck_filenames))
            from commander_builder.forge_runner import SimResult
            return SimResult(cmd=["x"], returncode=0, duration_sec=0.01,
                             stdout=_COMPLETE_GAME, stderr="", timed_out=False,
                             error=None)

    result = run_ab_simulation(deck_a, deck_b, games=4, runner=Mine(),
                               fillers=["f1.dck", "f2.dck"])
    assert result.games == 4 and len(mine) == 4 and calls == []


def test_run_ab_simulation_with_one_free_profile_plays_serially_in_it(
        tmp_path, monkeypatch):
    """One free profile: the games run one after another in THAT profile,
    under its lock, not in vendor/forge whoever holds it."""
    from commander_builder.forge_batch import run_ab_simulation

    deck_a, deck_b = _decks(tmp_path)
    profiles, calls = _routing_world(tmp_path, monkeypatch, 3)
    _foreign_lock(profiles[0])
    _foreign_lock(profiles[1])
    result = run_ab_simulation(deck_a, deck_b, games=4, fillers=["f1.dck", "f2.dck"])
    assert result.status == "done" and result.games == 4
    assert [tag for tag, _ in calls] == [profiles[2]] * 4
    assert not _lock_file(profiles[2]).exists()
    assert _lock_file(profiles[0]).exists() and _lock_file(profiles[1]).exists()


def test_run_ab_simulation_with_every_profile_busy_fails_instead_of_sharing(
        tmp_path, monkeypatch):
    from commander_builder.forge_batch import run_ab_simulation

    deck_a, deck_b = _decks(tmp_path)
    profiles, calls = _routing_world(tmp_path, monkeypatch, 2)
    for p in profiles:
        _foreign_lock(p)
    result = run_ab_simulation(deck_a, deck_b, games=4, fillers=["f1.dck", "f2.dck"])
    assert result.status == "failed" and "all locked" in result.error
    assert calls == [] and result.games == 0


@pytest.mark.parametrize("how", ["env", "kwarg", "one_game", "stub_locate",
                                 "no_fillers"])
def test_run_ab_simulation_serial_cases(tmp_path, monkeypatch, how):
    """The switch (environment or keyword) and a one-game run play one
    game after another in ONE locked profile. A located runner that is not
    a real ForgeRunner (a test or e2e stand-in) and a run that is going to
    be skipped keep the old path through the located runner."""
    from commander_builder.forge_batch import run_ab_simulation

    deck_a, deck_b = _decks(tmp_path)
    _profiles_, calls = _routing_world(
        tmp_path, monkeypatch, 3, locate_real=(how != "stub_locate"))
    kwargs = {"games": 4, "fillers": ["f1.dck", "f2.dck"]}
    if how == "env":
        monkeypatch.setenv("COMMANDER_BUILDER_AB_SERIAL", "1")
    elif how == "kwarg":
        kwargs["parallel"] = False
    elif how == "one_game":
        kwargs["games"] = 1
    elif how == "no_fillers":
        kwargs["fillers"] = []
    result = run_ab_simulation(deck_a, deck_b, **kwargs)
    if how == "no_fillers":
        assert result.status == "skipped" and calls == []
        assert result.error.startswith("commander A/B sim needs")
    else:
        assert result.status == "done"
        where = "located" if how == "stub_locate" else _profiles_[0]
        assert [tag for tag, _ in calls] == [where] * kwargs["games"]
        assert not any(_lock_file(p).exists() for p in _profiles_)


# --- independent runs over the free profiles (round 2) ----------------------

class _BusyTracker:
    """fn for map_over_runners: records which runner served which item and
    the most items ever running at once (overall and per runner)."""

    def __init__(self, sleep=0.05):
        self.sleep = sleep
        self.mu = threading.Lock()
        self.active = {}
        self.max_overall = 0
        self.max_per_runner = 0
        self.served = []

    def __call__(self, runner, item):
        key = str(getattr(runner, "forge_dir", runner))
        with self.mu:
            self.active[key] = self.active.get(key, 0) + 1
            self.max_per_runner = max(self.max_per_runner, self.active[key])
            self.max_overall = max(self.max_overall, sum(self.active.values()))
        time.sleep(self.sleep)
        with self.mu:
            self.active[key] -= 1
            self.served.append((key, item))
        return item * 10


def test_map_over_runners_keeps_order_and_never_shares_a_runner():
    fn = _BusyTracker()
    out = fb.map_over_runners(list(range(7)), fn, ["r1", "r2", "r3"])
    assert out == [i * 10 for i in range(7)]
    assert fn.max_per_runner == 1          # one item per profile at a time
    assert 2 <= fn.max_overall <= 3        # never more workers than runners
    assert {key for key, _ in fn.served} == {"r1", "r2", "r3"}


def test_map_over_runners_with_one_runner_runs_in_the_calling_thread():
    threads = []

    def fn(runner, item):
        threads.append(threading.current_thread())
        return item

    assert fb.map_over_runners([1, 2, 3], fn, ["only"]) == [1, 2, 3]
    assert set(threads) == {threading.current_thread()}


def test_map_over_runners_raises_what_fn_raised():
    def fn(runner, item):
        if item == 2:
            raise OSError("pod blew up")
        return item

    with pytest.raises(OSError, match="pod blew up"):
        fb.map_over_runners([1, 2, 3], fn, ["r1", "r2"])


def test_checked_out_profile_runners_locks_free_profiles_and_releases(
        tmp_path, monkeypatch):
    p1, p2, p3 = _profiles(tmp_path, 3)
    monkeypatch.setattr("commander_builder.forge_runner.VENDOR_FORGE", p1)
    monkeypatch.setattr("commander_builder.forge_runner._runner_for", _ProfileRunner)
    _foreign_lock(p2)
    with fb.checked_out_profile_runners(5, max_workers=8) as runners:
        assert [r.forge_dir for r in runners] == [p1, p3]     # busy one skipped
        assert _lock_file(p1).exists() and _lock_file(p3).exists()
    assert not _lock_file(p1).exists() and not _lock_file(p3).exists()
    assert _lock_file(p2).exists()                            # not ours
    # Never more than asked for, never more than max_workers.
    with fb.checked_out_profile_runners(1, max_workers=8) as runners:
        assert [r.forge_dir for r in runners] == [p1]
    with fb.checked_out_profile_runners(5, max_workers=1) as runners:
        assert [r.forge_dir for r in runners] == [p1]


def test_checked_out_profile_runners_all_busy_raises_and_bad_runner_releases(
        tmp_path, monkeypatch):
    p1, p2 = _profiles(tmp_path, 2)
    monkeypatch.setattr("commander_builder.forge_runner.VENDOR_FORGE", p1)

    def _boom(profile):
        raise FileNotFoundError("Forge jar not found")

    monkeypatch.setattr("commander_builder.forge_runner._runner_for", _boom)
    with pytest.raises(FileNotFoundError):
        with fb.checked_out_profile_runners(2, max_workers=8):
            raise AssertionError("must not get here")
    assert not _lock_file(p1).exists() and not _lock_file(p2).exists()
    _foreign_lock(p1)
    _foreign_lock(p2)
    with pytest.raises(ProfileLockError, match="all locked"):
        with fb.checked_out_profile_runners(2, max_workers=8):
            raise AssertionError("must not get here")


def test_run_over_profiles_with_a_runner_is_sequential_and_locked(tmp_path):
    (p1,) = _profiles(tmp_path, 1)
    runner = _ProfileRunner(p1)
    seen = []

    def fn(r, item):
        seen.append((r is runner, _lock_file(p1).exists(),
                     threading.current_thread() is threading.main_thread()))
        return item + 1

    assert fb.run_over_profiles([1, 2], fn, runner=runner) == [2, 3]
    assert seen == [(True, True, True)] * 2
    assert not _lock_file(p1).exists()
    _foreign_lock(p1)
    with pytest.raises(ProfileLockError):
        fb.run_over_profiles([1], fn, runner=runner)


def test_run_over_profiles_without_a_runner_spreads_over_free_profiles(
        tmp_path, monkeypatch):
    p1, p2, p3 = _profiles(tmp_path, 3)
    monkeypatch.setattr("commander_builder.forge_runner.VENDOR_FORGE", p1)
    monkeypatch.setattr("commander_builder.forge_runner._runner_for", _ProfileRunner)
    fn = _BusyTracker()
    out = fb.run_over_profiles(list(range(6)), fn, max_workers=8)
    assert out == [i * 10 for i in range(6)]
    assert fn.max_per_runner == 1 and fn.max_overall <= 3
    assert {key for key, _ in fn.served} == {str(p1), str(p2), str(p3)}
    assert not any(_lock_file(p).exists() for p in (p1, p2, p3))


def test_checked_out_profile_runners_keeps_to_a_jar_override_outside_vendor(
        tmp_path, monkeypatch):
    """The located runner works in a folder that is none of the profiles
    (a jar override): that one runner is used, locked on its own folder,
    and vendor/forge* is left alone."""
    from commander_builder import forge_runner as fr

    p1, p2 = _profiles(tmp_path, 2)
    patched = tmp_path / "forge-patched"
    patched.mkdir()
    monkeypatch.setattr(fr, "VENDOR_FORGE", p1)
    monkeypatch.setenv(fr.FORGE_JAR_ENV, str(patched / "f.jar"))
    located = fr.ForgeRunner(java_path=Path("java"), forge_jar=patched / "f.jar",
                             forge_dir=patched)
    monkeypatch.setattr(fr.ForgeRunner, "locate", classmethod(lambda cls: located))

    def _never(profile):
        raise AssertionError("vendor profiles must not be pooled")

    monkeypatch.setattr(fr, "_runner_for", _never)
    with fb.checked_out_profile_runners(4, max_workers=8) as runners:
        assert runners == [located]
        assert _lock_file(patched).exists()
        assert not _lock_file(p1).exists() and not _lock_file(p2).exists()
    assert not _lock_file(patched).exists()


def test_profile_runner_pool_holds_one_checkout_for_the_whole_block(
        tmp_path, monkeypatch):
    p1, p2 = _profiles(tmp_path, 2)
    monkeypatch.setattr("commander_builder.forge_runner.VENDOR_FORGE", p1)
    monkeypatch.setattr("commander_builder.forge_runner._runner_for", _ProfileRunner)
    with fb.profile_runner_pool(2, max_workers=8) as runners:
        first = fb.map_over_runners([1, 2], lambda r, i: r.forge_dir, runners)
        assert _lock_file(p1).exists() and _lock_file(p2).exists()   # between stages
        second = fb.map_over_runners([1, 2], lambda r, i: r.forge_dir, runners)
    assert set(first) | set(second) == {p1, p2}
    assert not _lock_file(p1).exists() and not _lock_file(p2).exists()
    mine = _ProfileRunner(p1)
    with fb.profile_runner_pool(5, runner=mine) as runners:
        assert runners == [mine] and _lock_file(p1).exists()
    assert not _lock_file(p1).exists()


@pytest.fixture(autouse=True)
def _no_jar_override(monkeypatch):
    """The pooled paths treat a jar override specially; a developer's own
    COMMANDER_BUILDER_FORGE_JAR must not steer these tests."""
    monkeypatch.delenv("COMMANDER_BUILDER_FORGE_JAR", raising=False)
