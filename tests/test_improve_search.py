"""Tests for the FP-012 full slice — budget-bounded UCB1 swap search
inside the improve loop (``improve_search.py`` + the ``--search-budget``
CLI wiring in ``improve.py``).

Everything is deterministic and driven through the injected seams
(``arm_builder``, ``sim_fn``, scripted ``evaluate`` callables): no test
touches Forge, Anthropic, or the network. The UCB1 selection order is
pinned on a HAND-COMPUTED scenario so a silent change to the policy
math (or the exploration constant plumbing) trips a test rather than
quietly reshaping search behavior.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

import pytest

from commander_builder import improve, improve_search
from commander_builder.forge_batch import ABResult
from commander_builder.improve import improve_main, run_improve_loop
from commander_builder.improve_search import (
    BREAK_EVEN_REWARD,
    MAX_APPLIED_SWAPS,
    SearchArm,
    build_swap_arms,
    make_search_round_fn,
    margin_reward,
    run_swap_search,
)

# Offline at the module seams (audit open bug 3, 2026-09-09): under the suite-
# wide network block the pipelines these tests drive were reaching Scryfall
# behind degrade guards. The shared fixtures make those upstreams miss
# instantly; a test wanting a specific answer patches over them.
pytestmark = pytest.mark.usefixtures("offline_scryfall")


# --- helpers ----------------------------------------------------------------

def _scripted_evaluate(rewards: dict):
    """Per-arm-key FIFO reward script. ``None`` entries model a
    no-signal pull. Records the pull order on ``.calls``."""
    queues = {k: list(v) for k, v in rewards.items()}
    calls: list[str] = []

    def evaluate(arm):
        calls.append(arm.key)
        q = queues[arm.key]
        if not q:
            raise AssertionError(f"reward script exhausted for arm {arm.key}")
        return q.pop(0)

    evaluate.calls = calls  # type: ignore[attr-defined]
    return evaluate


def _make_dck(tmp_path, name: str, main_cards: list[str]) -> Path:
    """Small legal-enough .dck; apply_proposal_to_deck pads to 99 with
    basics (fixture includes Forests so padding has a color to match),
    same shape as tests/test_proposer_auto.py's fixture."""
    body = (
        "[metadata]\nName=Test\n"
        "[Commander]\n1 Test Commander\n[Main]\n"
    )
    body += "\n".join(f"1 {c}" for c in main_cards) + "\n"
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    return p


_FIXTURE_MAIN = ["Sol Ring", "OldCard A", "OldCard B",
                 "Forest", "Forest", "Forest"]


def _search_args(tmp_path, **overrides) -> argparse.Namespace:
    """The argparse-namespace shape make_search_round_fn's round reads."""
    base = dict(
        search_budget=5, search_min_pulls=2, ucb_c=1.4,
        bracket=3, source="heuristic",
        sim_games=45, sim_margin=1, sim_fillers="F1.dck,F2.dck",
        db_path=str(tmp_path / "kl.sqlite"),
        protect=[], protect_from=None, intent=None, json=True,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


# --- margin_reward: decisive-margin -> [0,1] mapping ------------------------

def test_margin_reward_is_new_deck_decisive_share():
    # (m+1)/2 with m=(wins_b-wins_a)/decisive collapses to wins_b/decisive.
    assert margin_reward(10, 15) == pytest.approx(0.6)
    assert margin_reward(0, 20) == pytest.approx(1.0)
    assert margin_reward(20, 0) == pytest.approx(0.0)


def test_margin_reward_break_even_is_half():
    # Equal decisive wins = zero margin = exactly the break-even reward,
    # which winners must STRICTLY exceed.
    assert margin_reward(5, 5) == pytest.approx(BREAK_EVEN_REWARD)


def test_margin_reward_equals_affine_map_of_signed_margin():
    for wa, wb in [(3, 7), (12, 8), (1, 1), (0, 4), (9, 0)]:
        d = wa + wb
        m = (wb - wa) / d
        assert margin_reward(wa, wb) == pytest.approx((m + 1) / 2)


def test_margin_reward_zero_decisive_is_none():
    # All games to fillers/draws: NO margin exists. Returning 0.5 here
    # would launder "no signal" into break-even evidence.
    assert margin_reward(0, 0) is None


# --- run_swap_search: UCB1 selection order pinned (hand-computed) -----------

def test_ucb1_pull_sequence_pinned_hand_computed():
    """3 arms, c=1.0, budget 6. Hand-computed sequence:

    Pulls 1-3: cold start in list order -> A(0.8), B(0.4), C(0.6).
    Pull 4: N=3, bonus sqrt(ln3/1)=1.0482 equal for all -> argmax mean
            -> A. A gets 0.2 -> mean 0.5.
    Pull 5: N=4, ln4=1.3863:
            A: 0.5 + sqrt(1.3863/2) = 1.3326
            B: 0.4 + sqrt(1.3863/1) = 1.5774
            C: 0.6 + sqrt(1.3863/1) = 1.7774  -> C. C gets 0.6.
    Pull 6: N=5, ln5=1.6094:
            A: 0.5 + sqrt(1.6094/2) = 1.3972
            B: 0.4 + sqrt(1.6094/1) = 1.6686  -> B
            C: 0.6 + sqrt(1.6094/2) = 1.4972
    Sequence: A B C A C B. Winners (min_pulls=2, mean > 0.5): only C
    (A's mean is exactly break-even 0.5 -> excluded by the STRICT >).
    """
    arms = [SearchArm(key="A", add="a"), SearchArm(key="B", add="b"),
            SearchArm(key="C", add="c")]
    ev = _scripted_evaluate({"A": [0.8, 0.2], "B": [0.4, 0.4],
                             "C": [0.6, 0.6]})
    res = run_swap_search(arms, 6, ev, ucb_c=1.0, min_pulls=2)

    assert ev.calls == ["A", "B", "C", "A", "C", "B"]
    assert res.pulls_used == 6
    assert [w["key"] for w in res.chosen] == ["C"]
    assert res.chosen[0]["mean"] == pytest.approx(0.6)
    # A tied break-even exactly -> not applied.
    a = next(s for s in res.arm_stats if s["key"] == "A")
    assert a["mean"] == pytest.approx(0.5)


def test_zero_decisive_marks_arm_no_update_no_repull():
    """A None reward (zero-decisive sim) must NOT touch the arm's
    stats, must mark it, and must remove it from future selection."""
    arms = [SearchArm(key="A", add="a"), SearchArm(key="B", add="b")]
    ev = _scripted_evaluate({"A": [0.7, 0.7, 0.7], "B": [None]})
    res = run_swap_search(arms, 4, ev, min_pulls=2)

    # B died on its cold-start pull; A absorbed the rest of the budget.
    assert ev.calls == ["A", "B", "A", "A"]
    b = arms[1]
    assert b.dead is True
    assert b.death_reason == "no_signal"
    assert b.pulls == 0 and b.total_reward == 0.0  # marked, NOT updated
    assert [w["key"] for w in res.chosen] == ["A"]
    # History records the no-signal pull honestly.
    assert [(h.arm_key, h.no_signal) for h in res.history] == [
        ("A", False), ("B", True), ("A", False), ("A", False)]


def test_all_arms_dead_stops_early_budget_unspent():
    arms = [SearchArm(key="A", add="a"), SearchArm(key="B", add="b")]
    ev = _scripted_evaluate({"A": [None], "B": [None]})
    res = run_swap_search(arms, 10, ev, min_pulls=1)
    assert res.pulls_used == 2  # not 10 — nothing left to measure
    assert res.chosen == []


def test_budget_exhaustion_min_pulls_respected():
    """Budget 4 over 3 arms: only ONE arm can reach 2 pulls, so even
    though B and C have means above break-even they lack the evidence
    floor and must not be applied."""
    arms = [SearchArm(key="A", add="a"), SearchArm(key="B", add="b"),
            SearchArm(key="C", add="c")]
    ev = _scripted_evaluate({"A": [0.9, 0.9], "B": [0.55], "C": [0.52]})
    res = run_swap_search(arms, 4, ev, ucb_c=1.0, min_pulls=2)

    # Cold start A,B,C then the equal-bonus argmax-mean pull -> A.
    assert ev.calls == ["A", "B", "C", "A"]
    assert [w["key"] for w in res.chosen] == ["A"]


def test_winner_cap_and_ordering():
    """More than MAX_APPLIED_SWAPS qualifying arms: chosen is the top
    MAX_APPLIED_SWAPS by mean, best first (see the module's rationale
    for why the cap exists: individually-measured swaps compound
    extrapolation error when stacked)."""
    arms = []
    for i, mean in enumerate([0.6, 0.9, 0.7, 0.8, 0.65]):
        a = SearchArm(key=f"arm{i}", add=f"c{i}")
        a.pulls = 2
        a.total_reward = mean * 2
        arms.append(a)
    # Budget 0: no pulls — winner selection runs on existing stats.
    res = run_swap_search(arms, 0, lambda arm: None, min_pulls=2)
    assert len(res.chosen) == MAX_APPLIED_SWAPS == 3
    assert [w["key"] for w in res.chosen] == ["arm1", "arm3", "arm2"]


def test_negative_budget_rejected():
    with pytest.raises(ValueError):
        run_swap_search([SearchArm(key="A")], -1, lambda a: 0.5)


# --- build_swap_arms: offline candidate sourcing ----------------------------

class _FakeReport:
    def __init__(self, added, removed):
        self._added, self._removed = added, removed

    def to_manifest(self):
        return {"added": self._added, "removed": self._removed}


def test_build_arms_pairs_and_cycles_cuts():
    arms = build_swap_arms(
        Path("/d.dck"), 3, "heuristic",
        advise_fn=lambda **kw: _FakeReport(["A", "B", "C"], ["X", "Y"]),
    )
    assert [(a.add, a.cut) for a in arms] == [
        ("A", "X"), ("B", "Y"), ("C", "X")]
    assert arms[0].key == "+A / -X"
    assert all(isinstance(a, SearchArm) and not a.dead for a in arms)


def test_build_arms_protected_cuts_never_become_arms():
    """A protected cut would be stripped at apply time anyway — probing
    it would sim base-vs-base and burn a full pull on nothing. The
    filter is case-insensitive, like every other protection check."""
    arms = build_swap_arms(
        Path("/d.dck"), 3, "heuristic",
        protected=("x",),
        advise_fn=lambda **kw: _FakeReport(["A", "B"], ["X", "Y"]),
    )
    assert [(a.add, a.cut) for a in arms] == [("A", "Y"), ("B", "Y")]


def test_build_arms_coerces_claude_source_offline(capsys):
    """The curator stays OUT of the search inner loop: --source claude
    is coerced to the heuristic pool, loudly."""
    seen = {}

    def fake_advise(**kw):
        seen.update(kw)
        return _FakeReport(["A"], ["X"])

    arms = build_swap_arms(Path("/d.dck"), 3, "claude", advise_fn=fake_advise)
    assert seen["source"] == "heuristic"
    assert len(arms) == 1
    assert "claude" in capsys.readouterr().err.lower()


def test_build_arms_max_arms_caps_pool():
    arms = build_swap_arms(
        Path("/d.dck"), 3, "heuristic", max_arms=2,
        advise_fn=lambda **kw: _FakeReport(["A", "B", "C", "D"], ["X"]),
    )
    assert len(arms) == 2  # advisor order = ranked order; keep the best


# --- the search round: integration through run_improve_loop -----------------

def _scripted_sim(good_token="Good", decisive=(20, 5), total_games=45):
    """sim_fn double matching forge_batch.run_ab_simulation's shape.
    Decks containing ``good_token`` win ``decisive[0]`` of the decisive
    games; everything else loses. Records every call."""
    calls = []

    def sim(deck_a_path, deck_b_path, games=None, fillers=None, **kw):
        text = Path(deck_b_path).read_text(encoding="utf-8")
        # b_text is a SNAPSHOT at call time — every probe shares one
        # on-disk path that later pulls (and the final apply) overwrite,
        # so re-reading the path after the run shows the wrong deck.
        calls.append({"a": str(deck_a_path), "b": str(deck_b_path),
                      "b_text": text, "fillers": list(fillers or [])})
        hi, lo = decisive
        if good_token in text:
            wa, wb = lo, hi
        else:
            wa, wb = hi, lo
        return ABResult(deck_a=str(deck_a_path), deck_b=str(deck_b_path),
                        wins_a=wa, wins_b=wb, games=total_games,
                        status="done")

    sim.calls = calls  # type: ignore[attr-defined]
    return sim


def test_search_round_picks_scripted_best_and_keep_if_better_advances(tmp_path):
    """End-to-end round: the bandit finds the scripted-best swap
    (+Good), the combined proposal goes through the shared apply path,
    the verdict sim says 'kept', and run_improve_loop's UNCHANGED
    greedy machinery advances the base deck."""
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path)

    arms_built = {}

    def arm_builder(deck_path, bracket, source, *, protected=(), max_arms=None):
        arms_built.update(dict(bracket=bracket, source=source,
                               max_arms=max_arms))
        return [SearchArm(key="+Good / -OldCard A", add="Good", cut="OldCard A"),
                SearchArm(key="+Meh / -OldCard B", add="Meh", cut="OldCard B")]

    sim = _scripted_sim()
    round_fn = make_search_round_fn(arm_builder=arm_builder, sim_fn=sim)
    res = run_improve_loop(deck, "foo", 1, args, round_fn=round_fn)

    # Pool sizing: budget 5 // min_pulls 2 = 2 arms allowed.
    assert arms_built == {"bracket": 3, "source": "heuristic", "max_arms": 2}

    rr = res.history[0]
    assert rr.verdict == "kept"
    assert rr.advanced is True
    assert res.rounds_kept == 1
    assert Path(res.final_deck).name == "[USER] Foo v2 [B3].dck"
    assert rr.applied_adds == 1 and rr.applied_cuts == 1

    # The applied deck carries the bandit's winner, not the loser.
    out_text = Path(res.final_deck).read_text(encoding="utf-8")
    assert "1 Good" in out_text
    assert "1 OldCard A" not in out_text
    assert "1 Meh" not in out_text

    # Budget accounting: 5 pulls + 1 verdict sim, all on the SAME
    # fillers (picked once per round so rewards are comparable).
    assert len(sim.calls) == args.search_budget + 1
    assert all(c["fillers"] == ["F1.dck", "F2.dck"] for c in sim.calls)

    # Display-convention win rates (wins / ALL games, like the greedy
    # round) and the raw margin from the verdict sim.
    assert rr.win_rate_new == round(20 / 45, 4)  # rounded like the greedy round
    assert rr.margin == 15


def test_search_round_writes_iteration_row_via_existing_machinery(tmp_path):
    """The round must land a knowledge_log row exactly like a curated
    round: audit manifest from the applied proposal (source
    'bandit-search'), verdict filled in by the verdict sim."""
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path)

    def arm_builder(deck_path, bracket, source, *, protected=(), max_arms=None):
        return [SearchArm(key="+Good / -OldCard A", add="Good",
                          cut="OldCard A")]

    round_fn = make_search_round_fn(arm_builder=arm_builder,
                                    sim_fn=_scripted_sim())
    res = run_improve_loop(deck, "foo", 1, args, round_fn=round_fn)
    assert res.history[0].iteration_id is not None

    con = sqlite3.connect(args.db_path)
    con.row_factory = sqlite3.Row
    row = con.execute(
        "SELECT verdict, audit_manifest, sim_report FROM iterations"
    ).fetchone()
    con.close()
    assert row["verdict"] == "kept"
    manifest = json.loads(row["audit_manifest"])
    assert manifest["source"] == "bandit-search"
    assert manifest["added"] == ["Good"]
    assert manifest["removed"] == ["OldCard A"]
    assert json.loads(row["sim_report"])["wins_b"] == 20


def _replication_double(verdict):
    """replicate_fn double recording its calls; ``verdict`` is the
    scripted SECOND-run outcome."""
    calls: list[tuple] = []

    def fn(base_path, candidate_path, args, iteration_id=None):
        calls.append((Path(base_path), Path(candidate_path), iteration_id))
        return improve.Replication(
            verdict=verdict, confirmed=verdict == "kept",
            notes=f"replication_{'confirmed' if verdict == 'kept' else 'failed'}",
        )

    fn.calls = calls  # type: ignore[attr-defined]
    return fn


def test_search_round_inherits_the_replication_gate(tmp_path):
    """The search path shares run_improve_loop's ACCEPT path, so the
    2026-08-17 replication gate applies to it with no code of its own:
    the round's own 'kept' verdict sim is unchanged, but the base only
    moves when a second independent A/B over the same base-vs-applied
    pairing agrees."""
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path, replicate=True)

    def arm_builder(deck_path, bracket, source, *, protected=(), max_arms=None):
        return [SearchArm(key="+Good / -OldCard A", add="Good",
                          cut="OldCard A")]

    sim = _scripted_sim()
    rep = _replication_double("neutral")
    res = run_improve_loop(deck, "foo", 1, args,
                           round_fn=make_search_round_fn(
                               arm_builder=arm_builder, sim_fn=sim),
                           replicate_fn=rep)

    rr = res.history[0]
    assert rr.advanced is False               # unconfirmed -> no advance
    assert rr.verdict == "neutral"            # the second run's verdict
    assert rr.replicated is False
    assert Path(res.final_deck) == deck       # base unchanged
    # Same pairing the round's verdict sim used: base vs the applied v2.
    assert rep.calls[0][0] == deck
    assert rep.calls[0][1].name == "[USER] Foo v2 [B3].dck"
    # The round itself is untouched: pulls + one verdict sim, no more.
    assert len(sim.calls) == args.search_budget + 1


def test_search_round_advances_when_replication_confirms(tmp_path):
    """...and a confirmed swap still advances, exactly as before."""
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path, replicate=True)

    def arm_builder(deck_path, bracket, source, *, protected=(), max_arms=None):
        return [SearchArm(key="+Good / -OldCard A", add="Good",
                          cut="OldCard A")]

    rep = _replication_double("kept")
    res = run_improve_loop(deck, "foo", 1, args,
                           round_fn=make_search_round_fn(
                               arm_builder=arm_builder,
                               sim_fn=_scripted_sim()),
                           replicate_fn=rep)
    assert res.history[0].advanced is True
    assert res.history[0].replicated is True
    assert Path(res.final_deck).name == "[USER] Foo v2 [B3].dck"


def test_search_round_legality_guard_kills_illegal_swap(tmp_path):
    """A swap the shared apply path refuses (here: add already in the
    deck — singleton rule) must die at PROBE time without burning a
    sim, leave no winners, clean up the probe file, and convert the
    round into a zero-change no-op the loop converges on."""
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path)

    def arm_builder(deck_path, bracket, source, *, protected=(), max_arms=None):
        # Sol Ring is already in the fixture deck.
        return [SearchArm(key="+Sol Ring / -OldCard A", add="Sol Ring",
                          cut="OldCard A")]

    sim = _scripted_sim()
    round_fn = make_search_round_fn(arm_builder=arm_builder, sim_fn=sim)
    res = run_improve_loop(deck, "foo", 3, args, round_fn=round_fn)

    assert sim.calls == []  # the doomed probe never reached Forge
    assert res.converged is True  # 0/0 round -> no-op -> stop
    assert res.history[0].verdict == "no-op"
    assert Path(res.final_deck) == deck  # base never advanced
    # The probe .dck was a discarded experiment, not a proposal.
    assert not (tmp_path / "[USER] Foo v2 [B3].dck").exists()


def test_search_round_no_arms_is_noop_round(tmp_path):
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path)
    round_fn = make_search_round_fn(
        arm_builder=lambda *a, **k: [], sim_fn=_scripted_sim())
    res = run_improve_loop(deck, "foo", 2, args, round_fn=round_fn)
    assert res.converged is True
    assert res.history[0].verdict == "no-op"


def test_search_round_arm_builder_failure_is_error_round(tmp_path):
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path)

    def boom(*a, **k):
        raise RuntimeError("advisor exploded")

    round_fn = make_search_round_fn(arm_builder=boom, sim_fn=_scripted_sim())
    res = run_improve_loop(deck, "foo", 2, args, round_fn=round_fn)
    assert res.history[0].verdict == "error"
    assert "advisor exploded" in res.history[0].error
    assert res.rounds_run == 1  # error stops the loop, as ever


def test_search_round_protected_cards_reach_arm_builder(tmp_path):
    """--protect + intent wincons must flow into arm building so
    protected cuts are excluded BEFORE any budget is spent on them."""
    from commander_builder.intent import Intent
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(
        tmp_path, protect=["OldCard A"],
        intent=Intent(archetype="aggro", themes=[], key_wincons=["Sol Ring"],
                      color_identity=[]),
    )
    seen = {}

    def arm_builder(deck_path, bracket, source, *, protected=(), max_arms=None):
        seen["protected"] = list(protected)
        return []

    round_fn = make_search_round_fn(arm_builder=arm_builder,
                                    sim_fn=_scripted_sim())
    run_improve_loop(deck, "foo", 1, args, round_fn=round_fn)
    assert "OldCard A" in seen["protected"]
    assert "Sol Ring" in seen["protected"]


# --- CLI wiring: --search-budget --------------------------------------------

def _stub_loop(monkeypatch):
    captured = {}

    def stub(deck_path, deck_id, rounds, args, **kw):
        captured["round_fn"] = kw.get("round_fn")
        captured["args"] = args
        from commander_builder.improve import ImproveResult
        return ImproveResult(
            deck_id=deck_id, start_deck=str(deck_path),
            final_deck=str(deck_path), rounds_requested=rounds,
            rounds_run=0, rounds_kept=0, converged=False,
        )

    monkeypatch.setattr(improve, "run_improve_loop", stub)
    return captured


def test_budget_zero_is_greedy_path_bandit_never_constructed(tmp_path, monkeypatch):
    """--search-budget 0 (the default) must be byte-identical greedy:
    the search factory is never even constructed (spy raises if it is),
    and the loop receives the plain _default_round_fn."""
    captured = _stub_loop(monkeypatch)

    def trap(*a, **k):  # pragma: no cover — the point is it never runs
        raise AssertionError("make_search_round_fn constructed at budget 0")

    monkeypatch.setattr(improve_search, "make_search_round_fn", trap)
    deck = tmp_path / "[USER] Foo [B3].dck"
    deck.write_text("[metadata]\nName=Foo\n", encoding="utf-8")

    rc = improve_main([str(deck), "--rounds", "1"])
    assert rc == 0
    assert captured["round_fn"] is improve._default_round_fn
    assert captured["args"].search_budget == 0


def test_budget_positive_installs_search_round_fn(tmp_path, monkeypatch):
    captured = _stub_loop(monkeypatch)
    sentinel = object()
    made = {}

    def fake_factory(**kw):
        made["called"] = True
        return sentinel

    monkeypatch.setattr(improve_search, "make_search_round_fn", fake_factory)
    deck = tmp_path / "[USER] Foo [B3].dck"
    deck.write_text("[metadata]\nName=Foo\n", encoding="utf-8")

    rc = improve_main([str(deck), "--rounds", "1", "--search-budget", "6"])
    assert rc == 0
    assert made == {"called": True}
    assert captured["round_fn"] is sentinel
    assert captured["args"].search_budget == 6
    assert captured["args"].search_min_pulls == 2  # documented default


def test_budget_negative_rejected(tmp_path):
    deck = tmp_path / "[USER] Foo [B3].dck"
    deck.write_text("[metadata]\nName=Foo\n", encoding="utf-8")
    assert improve_main([str(deck), "--rounds", "1",
                         "--search-budget", "-1"]) == 2


def test_budget_incompatible_with_bandit_strategy(tmp_path, capsys):
    deck = tmp_path / "[USER] Foo [B3].dck"
    deck.write_text("[metadata]\nName=Foo\n", encoding="utf-8")
    rc = improve_main([str(deck), "--rounds", "1", "--strategy", "bandit",
                       "--search-budget", "4"])
    assert rc == 2
    assert "incompatible" in capsys.readouterr().out


def test_budget_below_min_pulls_rejected_up_front(tmp_path, capsys):
    """budget < min_pulls means NO arm can ever qualify — every round
    would burn the full Forge budget and apply nothing. Refused before
    any sim time is spent."""
    deck = tmp_path / "[USER] Foo [B3].dck"
    deck.write_text("[metadata]\nName=Foo\n", encoding="utf-8")
    rc = improve_main([str(deck), "--rounds", "1",
                       "--search-budget", "1", "--search-min-pulls", "2"])
    assert rc == 2
    assert "no-op" in capsys.readouterr().out


def test_min_pulls_below_one_rejected(tmp_path):
    deck = tmp_path / "[USER] Foo [B3].dck"
    deck.write_text("[metadata]\nName=Foo\n", encoding="utf-8")
    assert improve_main([str(deck), "--rounds", "1", "--search-budget", "4",
                         "--search-min-pulls", "0"]) == 2


def test_help_carries_honest_cost_note(capsys):
    with pytest.raises(SystemExit):
        improve_main(["--help"])
    out = capsys.readouterr().out
    assert "--search-budget" in out
    # The flag's help must state the real price of a pull.
    assert "COST" in out


# --- forge_py screening gate (FP-012 x forge_py; SCREEN, not judge) ---------

_SCREEN_ENV = "COMMANDER_BUILDER_FORGEPY_SCREEN"


def test_screen_off_is_byte_identical_screen_fn_never_called(tmp_path,
                                                             monkeypatch):
    """Default OFF must be byte-identical pre-screen behavior: with the
    flag absent AND the env var unset, the injected screen seam is
    never consulted and the round runs exactly as before (same sim-call
    accounting as the pre-screen integration test)."""
    monkeypatch.delenv(_SCREEN_ENV, raising=False)
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path)  # NOTE: no 'screen' attr at all

    def arm_builder(deck_path, bracket, source, *, protected=(), max_arms=None):
        return [SearchArm(key="+Good / -OldCard A", add="Good",
                          cut="OldCard A"),
                SearchArm(key="+Meh / -OldCard B", add="Meh",
                          cut="OldCard B")]

    def trap(*a, **k):  # pragma: no cover — the point is it never runs
        raise AssertionError("screen_fn consulted while screening is OFF")

    sim = _scripted_sim()
    round_fn = make_search_round_fn(arm_builder=arm_builder, sim_fn=sim,
                                    screen_fn=trap)
    res = run_improve_loop(deck, "foo", 1, args, round_fn=round_fn)
    assert res.history[0].verdict == "kept"
    # Identical budget accounting to the unscreened integration test.
    assert len(sim.calls) == args.search_budget + 1


def test_screen_flag_prunes_arms_before_any_forge_spend(tmp_path,
                                                        monkeypatch):
    """With --screen on, the screen seam runs BEFORE the bandit spends
    any Forge games: pruned arms never reach a sim; the whole budget
    concentrates on the kept arms. Forge still renders the verdict."""
    monkeypatch.delenv(_SCREEN_ENV, raising=False)
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path, screen=True, screen_keep=0.5,
                        screen_games=10)

    arms = [SearchArm(key="+Good / -OldCard A", add="Good",
                      cut="OldCard A"),
            SearchArm(key="+Meh / -OldCard B", add="Meh",
                      cut="OldCard B")]
    screened = {}

    def screen_fn(deck_path, pool, a):
        screened["pool"] = [x.key for x in pool]
        screened["args"] = a
        return [pool[0]]  # forge_py says only +Good deserves Forge time

    sim = _scripted_sim()
    round_fn = make_search_round_fn(
        arm_builder=lambda *a, **k: arms, sim_fn=sim, screen_fn=screen_fn)
    res = run_improve_loop(deck, "foo", 1, args, round_fn=round_fn)

    assert screened["pool"] == ["+Good / -OldCard A", "+Meh / -OldCard B"]
    assert screened["args"].screen_keep == 0.5
    # The pruned arm's card never touched Forge — every probe (and the
    # verdict) carries the kept swap only.
    assert res.history[0].verdict == "kept"
    for call in sim.calls:
        assert "1 Meh" not in call["b_text"]
    assert len(sim.calls) == args.search_budget + 1


def test_screen_env_var_enables_without_flag(tmp_path, monkeypatch):
    monkeypatch.setenv(_SCREEN_ENV, "1")
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path)  # no screen attr — env alone enables
    called = {}

    def screen_fn(deck_path, pool, a):
        called["yes"] = True
        return pool

    round_fn = make_search_round_fn(
        arm_builder=lambda *a, **k: [
            SearchArm(key="+Good / -OldCard A", add="Good",
                      cut="OldCard A")],
        sim_fn=_scripted_sim(), screen_fn=screen_fn)
    run_improve_loop(deck, "foo", 1, args, round_fn=round_fn)
    assert called == {"yes": True}


def test_screen_failure_degrades_loudly_to_unscreened_pool(tmp_path,
                                                           monkeypatch,
                                                           capsys):
    """A screen crash must NEVER block the improve loop: loud stderr
    note, then the full unscreened pool proceeds to the bandit."""
    monkeypatch.delenv(_SCREEN_ENV, raising=False)
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path, screen=True)

    def screen_fn(deck_path, pool, a):
        raise RuntimeError("forge_py melted")

    sim = _scripted_sim()
    round_fn = make_search_round_fn(
        arm_builder=lambda *a, **k: [
            SearchArm(key="+Good / -OldCard A", add="Good",
                      cut="OldCard A"),
            SearchArm(key="+Meh / -OldCard B", add="Meh",
                      cut="OldCard B")],
        sim_fn=sim, screen_fn=screen_fn)
    res = run_improve_loop(deck, "foo", 1, args, round_fn=round_fn)

    err = capsys.readouterr().err
    assert "forge_py melted" in err
    assert "unscreened" in err
    # Both arms reached the bandit — nothing was dropped by the crash.
    probed = {"1 Meh" in c["b_text"] for c in sim.calls}
    assert probed == {True, False}
    assert res.history[0].verdict == "kept"


def test_screen_empty_result_ignored_loudly(tmp_path, monkeypatch, capsys):
    """A screen that empties the pool violates its contract; the round
    keeps all arms and says so — a screen may narrow, never empty."""
    monkeypatch.delenv(_SCREEN_ENV, raising=False)
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path, screen=True)

    sim = _scripted_sim()
    round_fn = make_search_round_fn(
        arm_builder=lambda *a, **k: [
            SearchArm(key="+Good / -OldCard A", add="Good",
                      cut="OldCard A")],
        sim_fn=sim, screen_fn=lambda *a, **k: [])
    res = run_improve_loop(deck, "foo", 1, args, round_fn=round_fn)
    assert "never empty" in capsys.readouterr().err
    assert res.history[0].verdict == "kept"  # the arm still ran


# --- CLI wiring: --screen ---------------------------------------------------

def test_screen_requires_search_budget(tmp_path, capsys):
    deck = tmp_path / "[USER] Foo [B3].dck"
    deck.write_text("[metadata]\nName=Foo\n", encoding="utf-8")
    rc = improve_main([str(deck), "--rounds", "1", "--screen"])
    assert rc == 2
    assert "--search-budget" in capsys.readouterr().out


def test_screen_flags_pass_through_to_the_loop(tmp_path, monkeypatch):
    captured = _stub_loop(monkeypatch)
    deck = tmp_path / "[USER] Foo [B3].dck"
    deck.write_text("[metadata]\nName=Foo\n", encoding="utf-8")
    rc = improve_main([str(deck), "--rounds", "1", "--search-budget", "6",
                       "--screen"])
    assert rc == 0
    args = captured["args"]
    assert args.screen is True
    assert args.screen_keep == 0.5   # documented default
    assert args.screen_games == 20   # documented default


@pytest.mark.parametrize("frac", ["0", "1.5", "-0.2"])
def test_screen_keep_out_of_range_rejected(tmp_path, frac):
    deck = tmp_path / "[USER] Foo [B3].dck"
    deck.write_text("[metadata]\nName=Foo\n", encoding="utf-8")
    assert improve_main([str(deck), "--rounds", "1", "--search-budget",
                         "6", "--screen", "--screen-keep", frac]) == 2


def test_screen_games_below_one_rejected(tmp_path):
    deck = tmp_path / "[USER] Foo [B3].dck"
    deck.write_text("[metadata]\nName=Foo\n", encoding="utf-8")
    assert improve_main([str(deck), "--rounds", "1", "--search-budget",
                         "6", "--screen", "--screen-games", "0"]) == 2


def test_screen_help_states_the_contract(capsys):
    with pytest.raises(SystemExit):
        improve_main(["--help"])
    out = capsys.readouterr().out
    assert "--screen" in out
    # The contract must be in the operator's face, not just the docs.
    # (argparse re-wraps lines, so match words that survive wrapping.)
    assert "SCREEN," in out and "judge" in out.lower()


# --- R3 C-09 (2026-09-03): the search round stamps verdict provenance -----

def test_search_round_stamps_verdict_provenance(tmp_path):
    """A row scored under a raised --sim-margin used to be
    indistinguishable from a default row."""
    from commander_builder.knowledge_log import SIM_REPORT_VERDICT_PARAMS_KEY
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path)
    args.sim_margin = 3

    def arm_builder(deck_path, bracket, source, *, protected=(), max_arms=None):
        return [SearchArm(key="+Good / -OldCard A", add="Good", cut="OldCard A")]

    round_fn = make_search_round_fn(arm_builder=arm_builder, sim_fn=_scripted_sim())
    run_improve_loop(deck, "foo", 1, args, round_fn=round_fn)

    con = sqlite3.connect(args.db_path)
    con.row_factory = sqlite3.Row
    report = json.loads(con.execute("SELECT sim_report FROM iterations").fetchone()["sim_report"])
    con.close()
    params = report[SIM_REPORT_VERDICT_PARAMS_KEY]
    assert params["margin"] == 3
    assert params["alpha"] == 0.05
    assert params["min_decisive"] == 20


# --- 2026-12-28: an existing version file is never overwritten --------------

_HAND_EDITED = "[metadata]\nName=hand edited\n[Commander]\n1 Test Commander\n[Main]\n1 Mine\n"


def _good_and_meh(deck_path, bracket, source, *, protected=(), max_arms=None):
    return [SearchArm(key="+Good / -OldCard A", add="Good", cut="OldCard A"),
            SearchArm(key="+Meh / -OldCard B", add="Meh", cut="OldCard B")]


def test_search_round_never_overwrites_an_existing_v2(tmp_path):
    """A hand-edited ``v2`` sits beside the base. Probes go to a temporary
    name and the applied deck to the first unused version (v3); the v2 is
    byte for byte what it was and no probe is left behind."""
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    existing = tmp_path / "[USER] Foo v2 [B3].dck"
    existing.write_text(_HAND_EDITED, encoding="utf-8")
    sim = _scripted_sim()
    round_fn = make_search_round_fn(arm_builder=_good_and_meh, sim_fn=sim)

    res = run_improve_loop(deck, "foo", 1, _search_args(tmp_path), round_fn=round_fn)

    assert existing.read_text(encoding="utf-8") == _HAND_EDITED
    assert Path(res.final_deck).name == "[USER] Foo v3 [B3].dck"
    probes = {Path(c["b"]).name for c in sim.calls} - {"[USER] Foo v3 [B3].dck"}
    assert probes and all("TMP-PROBE" in name for name in probes)
    assert sorted(p.name for p in tmp_path.glob("*.dck")) == [
        "[USER] Foo [B3].dck", "[USER] Foo v2 [B3].dck", "[USER] Foo v3 [B3].dck"]


def test_search_probe_is_removed_when_the_sim_raises(tmp_path):
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    existing = tmp_path / "[USER] Foo v2 [B3].dck"
    existing.write_text(_HAND_EDITED, encoding="utf-8")

    def sim(deck_a_path, deck_b_path, games=None, fillers=None, **kw):
        assert Path(deck_b_path).exists()
        raise KeyboardInterrupt

    round_fn = make_search_round_fn(arm_builder=_good_and_meh, sim_fn=sim)
    with pytest.raises(KeyboardInterrupt):
        round_fn(deck, 1, _search_args(tmp_path))
    assert sorted(p.name for p in tmp_path.glob("*.dck")) == [
        "[USER] Foo [B3].dck", "[USER] Foo v2 [B3].dck"]
    assert existing.read_text(encoding="utf-8") == _HAND_EDITED


def test_build_swap_arms_drops_swaps_the_owner_guards_refuse(
        tmp_path, capsys, offline_scryfall, offline_game_changers):
    """The owner's real list (fixtures/miku_current, three Game Changers)
    tagged [B2]. Smothering Tithe is a Game Changer, so its arm is dropped
    at B2; an arm that cuts Sol Ring is dropped in any bracket; the third
    arm stays. Before 2026-12-28 no guard saw an arm."""
    deck = tmp_path / "[USER] Miku [B2].dck"
    deck.write_text((Path(__file__).parent / "fixtures" / "miku_current_2026-12-19.dck")
                    .read_text(encoding="utf-8"), encoding="utf-8")
    report = _FakeReport(["Smothering Tithe", "Mind Stone", "Harmonize"],
                         ["Boon Reflection", "Sol Ring", "Soul Warden"])
    arms = build_swap_arms(deck, 2, "heuristic", advise_fn=lambda **kw: report)
    assert [a.key for a in arms] == ["+Harmonize / -Soul Warden"]
    err = capsys.readouterr().err
    assert "+Smothering Tithe / -Boon Reflection dropped before any sim: bracket_legal" in err
    assert "+Mind Stone / -Sol Ring dropped before any sim: sol_ring" in err
    # match_key on the protected list: spelling and case do not matter.
    arms = build_swap_arms(deck, 2, "heuristic", advise_fn=lambda **kw: report,
                           protected=("SOUL  WARDEN",))
    assert [a.cut for a in arms] == ["Boon Reflection"] and arms[0].add == "Harmonize"


# --- review round 5 (2026-12-31): F07, F08, F13, F18 -------------------------

def _ns(**kw):
    return argparse.Namespace(**{"protect": [], "protect_from": None,
                                 "intent": None, **kw})


def test_a_missing_protect_file_is_an_error_not_an_empty_list(tmp_path):
    """F07: the search and the bandit skipped a mistyped path in silence."""
    from commander_builder.user_guards import ProtectFileError
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    with pytest.raises(ProtectFileError, match="not found"):
        improve_search._resolve_protected(
            deck, _ns(protect_from=str(tmp_path / "no-such.txt")))


@pytest.mark.parametrize("extra", [
    [],                                             # greedy
    ["--search-budget", "8"],                       # swap search
    ["--strategy", "bandit"],                       # bandit
])
def test_a_missing_protect_file_stops_every_strategy_before_any_work(
        tmp_path, monkeypatch, capsys, extra):
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)

    def trap(*a, **k):  # pragma: no cover - the point is it never runs
        raise AssertionError("work started with an unusable --protect-from")
    monkeypatch.setattr(improve, "run_improve_loop", trap)
    monkeypatch.setattr(improve, "_run_bandit_strategy", trap)
    rc = improve_main([str(deck), "--rounds", "1",
                       "--protect-from", str(tmp_path / "typo.txt"), *extra])
    assert rc == 2
    assert "--protect-from file not found" in capsys.readouterr().out


def test_a_byte_order_mark_does_not_unprotect_the_first_card(tmp_path):
    """F08: PowerShell 5.1 and old Notepad write a BOM; it was kept as
    part of the first name."""
    from commander_builder.collection import match_key
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    listing = tmp_path / "protect.txt"
    listing.write_bytes(b"\xef\xbb\xbfSol Ring\r\n\r\nSkullclamp\r\n")
    got = improve_search._resolve_protected(deck, _ns(protect_from=str(listing)))
    assert got == ["Sol Ring", "Skullclamp"]
    assert match_key("Sol Ring") in {match_key(x) for x in got}


def test_auto_curate_reads_a_protect_file_with_a_byte_order_mark(tmp_path):
    from commander_builder.user_guards import read_protect_file
    listing = tmp_path / "protect.txt"
    listing.write_bytes(b"\xef\xbb\xbfSol Ring\n")
    assert read_protect_file(listing) == ["Sol Ring"]
    src = Path(improve.__file__).with_name("_proposer_cli.py").read_text("utf-8")
    assert "read_protect_file(args.protect_from)" in src


def test_search_round_passes_the_intent_to_the_arm_builder(tmp_path):
    """F13: --preferences was printed as active and steered nothing."""
    from commander_builder.intent import Intent
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path, intent=Intent(
        archetype="aggro", themes=["tokens", "tokens", "goblins"],
        key_wincons=[], color_identity=[]))
    seen = {}

    def arm_builder(deck_path, bracket, source, *, protected=(), max_arms=None,
                    **themes):
        seen.update(themes)
        return []

    run_improve_loop(deck, "foo", 1, args, round_fn=make_search_round_fn(
        arm_builder=arm_builder, sim_fn=_scripted_sim()))
    assert seen["intent_themes"] == ["tokens", "goblins"]


def test_build_arms_hands_the_themes_to_the_advisor():
    seen = {}

    def fake_advise(**kw):
        seen.update(kw)
        return _FakeReport([], [])

    improve_search.build_swap_arms(
        Path("no-such.dck"), 3, "heuristic", advise_fn=fake_advise,
        intent_themes=["tokens"], free_text_themes=["sacrifice"])
    assert seen["intent_themes"] == ["tokens"]
    assert seen["free_text_themes"] == ["sacrifice"]
    seen.clear()
    improve_search.build_swap_arms(
        Path("no-such.dck"), 3, "heuristic", advise_fn=fake_advise)
    assert set(seen) == {"deck_path", "bracket", "source"}


def test_search_round_stamps_the_filler_override(tmp_path, capsys):
    """F18: a [PREMADE] deck named in --sim-fillers left no record."""
    deck = _make_dck(tmp_path, "[USER] Foo [B3].dck", _FIXTURE_MAIN)
    args = _search_args(tmp_path, sim_fillers="[PREMADE] One.dck,F2.dck")
    from commander_builder.filler_policy import filler_override_note
    assert filler_override_note(args.sim_fillers)      # the list does override

    def arm_builder(deck_path, bracket, source, *, protected=(), max_arms=None):
        return [SearchArm(key="+Good / -OldCard A", add="Good", cut="OldCard A")]

    run_improve_loop(deck, "foo", 1, args, round_fn=make_search_round_fn(
        arm_builder=arm_builder, sim_fn=_scripted_sim()))
    con = sqlite3.connect(args.db_path)
    report = json.loads(con.execute(
        "SELECT sim_report FROM iterations").fetchone()[0])
    con.close()
    assert report["fillers_overridden"] is True
    assert "[search]" in capsys.readouterr().err
