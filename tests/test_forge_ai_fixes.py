"""Forge AI fixes: switch, decision log, stderr markers, compare wiring (2026-12-20).

WHY the fixture: ``forge_ai_decisions_game_2026-12-20.txt`` is one real game
cut from the ``forge-build`` lane's job log (provenance in its header), played
on the patched build with ``-Dcb.flow=1``. The ``AiDecision:`` lines and the
2.0.16 stderr marker wording are never written by hand here, so a change in
what the patch prints shows up as a failing test.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from commander_builder import compare_versions, flow_report, forge_runner, game_analyzer, log_parser

REPO = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
GAME = (FIXTURES / "forge_ai_decisions_game_2026-12-20.txt").read_text(encoding="utf-8")
DECK = "Ai(1)-[USER] Miku Current [B3]"
# The marker exactly as Forge 2.0.16 wrote it to stderr in that game.
REAL_MARKER = next(l for l in GAME.splitlines() if "is used by" in l)
PATCHES = REPO / "forge-patches"


# -- the AI switch ---------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    ("", None), ("0", None), ("off", None), ("false", None),
    ("1", "-Dcb.ai=1"), ("on", "-Dcb.ai=1"), ("TRUE", "-Dcb.ai=1"),
    ("engines", "-Dcb.ai=engines"),
    ("engines, commander", "-Dcb.ai=engines,commander"),
])
def test_ai_flag_values(monkeypatch, value, expected):
    monkeypatch.setenv(forge_runner.FORGE_AI_ENV, value)
    assert forge_runner.ai_fixes_flag() == expected


@pytest.mark.parametrize("value", ["engines;rm -rf", "-Dfoo=1", "2", "engines,,commander"])
def test_ai_flag_typo_is_an_error_not_a_silent_stock_run(monkeypatch, value):
    monkeypatch.setenv(forge_runner.FORGE_AI_ENV, value)
    with pytest.raises(ValueError, match=forge_runner.FORGE_AI_ENV):
        forge_runner.ai_fixes_flag()


def _fake_install(tmp_path, monkeypatch):
    vendor = tmp_path / "forge"
    vendor.mkdir()
    (vendor / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar").write_bytes(b"")
    monkeypatch.setattr(forge_runner, "VENDOR_FORGE", vendor)
    monkeypatch.setattr(forge_runner, "VENDOR_JRE", tmp_path / "jre")
    monkeypatch.setattr(forge_runner.shutil, "which", lambda _name: "/usr/bin/java")
    for var in (forge_runner.FORGE_JAR_ENV, forge_runner.FORGE_FLOW_ENV, forge_runner.FORGE_AI_ENV,
                forge_runner.FORGE_AI_ONLY_ENV):
        monkeypatch.delenv(var, raising=False)
    return vendor


def _run(monkeypatch, runner, stdout="", stderr="", **kwargs):
    seen = {}

    def fake_run(cmd, timeout, cwd):
        seen["cmd"] = cmd
        return stdout, stderr, 0, False, None

    monkeypatch.setattr(forge_runner, "_run_blocking", fake_run)
    seen["result"] = runner.run(deck_filenames=["a.dck", "b.dck", "c.dck", "d.dck"],
                                num_games=1, **kwargs)
    return seen


def test_command_line_is_stock_without_the_switches(tmp_path, monkeypatch):
    _fake_install(tmp_path, monkeypatch)
    seen = _run(monkeypatch, forge_runner.ForgeRunner.locate())
    assert not any(p.startswith("-D") for p in seen["cmd"]) and "-s" not in seen["cmd"]


def test_command_line_carries_flow_ai_and_seed(tmp_path, monkeypatch):
    _fake_install(tmp_path, monkeypatch)
    monkeypatch.setenv(forge_runner.FORGE_FLOW_ENV, "1")
    monkeypatch.setenv(forge_runner.FORGE_AI_ENV, "engines,commander")
    seen = _run(monkeypatch, forge_runner.ForgeRunner.locate(), seed=20261220)
    cmd = seen["cmd"]
    # JVM properties must come before -jar, the seed after the decks.
    assert cmd[1:4] == ["-Dcb.flow=1", "-Dcb.ai=engines,commander", "-jar"]
    assert cmd[-4:] == ["-s", "20261220", "-c", "300"]


def test_forge_clock_default_override_and_budget(tmp_path, monkeypatch):
    """Forge's 120 s default stopped a quarter of the compare games; the
    runner passes 300 s and keeps its own kill above Forge's clock."""
    _fake_install(tmp_path, monkeypatch)
    seen = _run(monkeypatch, forge_runner.ForgeRunner.locate())
    assert seen["cmd"][-2:] == ["-c", "300"]
    assert forge_runner.DEFAULT_TIMEOUT_PER_GAME_SEC > forge_runner.FORGE_GAME_CLOCK_SEC
    from commander_builder import forge_batch
    assert forge_batch._AB_TIMEOUT_PER_GAME_SEC > forge_runner.FORGE_GAME_CLOCK_SEC
    monkeypatch.setenv(forge_runner.FORGE_CLOCK_ENV, "600")
    seen = _run(monkeypatch, forge_runner.ForgeRunner.locate())
    assert seen["cmd"][-2:] == ["-c", "600"]
    monkeypatch.setenv(forge_runner.FORGE_CLOCK_ENV, "soon")
    with pytest.raises(ValueError):
        forge_runner.forge_game_clock_sec()


def test_only_flag_limits_the_fixes_to_named_players(tmp_path, monkeypatch):
    _fake_install(tmp_path, monkeypatch)
    monkeypatch.setenv(forge_runner.FORGE_AI_ONLY_ENV, "[USER]")
    # Without the switch itself the limit means nothing and adds nothing.
    assert forge_runner.ai_fixes_jvm_flags() == []
    monkeypatch.setenv(forge_runner.FORGE_AI_ENV, "1")
    seen = _run(monkeypatch, forge_runner.ForgeRunner.locate())
    assert seen["cmd"][1:4] == ["-Dcb.ai=1", "-Dcb.ai.only=[USER]", "-jar"]


# -- stderr AI markers -----------------------------------------------------

def test_real_2_0_16_marker_wording():
    assert REAL_MARKER.startswith("Warning: default (ie. inherited from base class) implementation of confirmAction")
    assert log_parser._CONFIRM_ACTION.search(REAL_MARKER).group(1) == "Ezuri, Renegade Leader"


def test_old_marker_wording_still_matches():
    m = log_parser._CONFIRM_ACTION.search("default implementation of confirmAction is used by Murky Choice")
    assert m.group(1) == "Murky Choice"


def test_game_analyzer_shares_the_pattern():
    assert game_analyzer._CONFIRM_ACTION_LINE is log_parser._CONFIRM_ACTION


def test_merge_is_identity_without_markers():
    out = "Turn: Turn 1 (Ai(1)-A)\nGame Result: Game 1 ended in 5 ms. Ai(1)-A has won!\n"
    assert forge_runner.merge_ai_markers(out, "") is out
    assert forge_runner.merge_ai_markers(out, "The card X was not assigned to any set.\n") is out


def test_merge_puts_markers_before_the_last_game_result():
    out = ("Turn: Turn 1 (Ai(1)-A)\nGame Result: Game 1 ended in 5 ms. Ai(1)-A has won!\n"
           "Turn: Turn 1 (Ai(1)-A)\nGame Result: Game 2 ended in 7 ms. Ai(2)-B has won!\n"
           "Match Result: Ai(1)-A: 1 Ai(2)-B: 1\n")
    merged = forge_runner.merge_ai_markers(out, "boot noise\n" + REAL_MARKER + "\n")
    lines = merged.splitlines()
    at = lines.index(forge_runner.AI_MARKER_HEADER)
    assert lines[at + 1] == REAL_MARKER
    assert lines[at + 2].startswith("Game Result: Game 2")
    assert "boot noise" not in merged
    # Nothing of the original is lost or reordered.
    assert [l for l in lines if l not in (forge_runner.AI_MARKER_HEADER, REAL_MARKER)] == out.splitlines()


def test_merge_appends_when_no_game_finished():
    merged = forge_runner.merge_ai_markers("Turn: Turn 1 (Ai(1)-A)", REAL_MARKER)
    assert merged.splitlines() == ["Turn: Turn 1 (Ai(1)-A)", forge_runner.AI_MARKER_HEADER, REAL_MARKER]


def test_runner_result_counts_the_stderr_marker(tmp_path, monkeypatch):
    _fake_install(tmp_path, monkeypatch)
    stdout = ("Phase: Ai(2)-B Main\nGame Result: Game 1 ended in 5 ms. Ai(1)-A has won!\n"
              "Match Result: Ai(1)-A: 1 Ai(2)-B: 0\n")
    seen = _run(monkeypatch, forge_runner.ForgeRunner.locate(), stdout=stdout,
                stderr=REAL_MARKER + "\n" + REAL_MARKER + "\n")
    parsed = log_parser.parse(seen["result"].stdout)
    assert parsed.confirm_action_cards == ["Ezuri, Renegade Leader"] * 2
    assert parsed.games_completed == 1 and parsed.deck_results[0].wins == 1
    # stderr has no turn order: the markers are counted, not pinned on deck B.
    assert parsed.confirm_action_by_deck == {}
    assert seen["result"].stderr.count("confirmAction") == 2


def test_stdout_markers_are_still_attributed_to_the_active_deck():
    parsed = log_parser.parse("Phase: Ai(2)-B Main\n"
                              "default implementation of confirmAction is used by Card1\n")
    assert parsed.confirm_action_by_deck == {"B": 1}


def test_replay_split_keeps_the_merged_markers():
    from commander_builder.replay_timeline import split_games
    out = "Turn: Turn 1 (Ai(1)-A)\nGame Result: Game 1 ended in 5 ms. Ai(1)-A has won!\n"
    chunks = split_games(forge_runner.merge_ai_markers(out, REAL_MARKER))
    assert len(chunks) == 1 and REAL_MARKER in chunks[0]["text"]


# -- profile dirs under the jar override -----------------------------------

def _patched(tmp_path, monkeypatch):
    _fake_install(tmp_path, monkeypatch)
    patched = tmp_path / "forge-patched"
    (patched / "res" / "cardsfolder").mkdir(parents=True)
    jar = patched / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar"
    jar.write_bytes(b"")
    monkeypatch.setenv(forge_runner.FORGE_JAR_ENV, str(jar))
    return patched


def test_profile_dir_gets_the_patched_res(tmp_path, monkeypatch):
    patched = _patched(tmp_path, monkeypatch)
    profile = tmp_path / "forge2"
    runner = forge_runner.ForgeRunner.for_profile(profile)
    assert runner.forge_dir == profile
    res = profile / "res"
    if os.name != "nt" or res.is_symlink():
        assert res.resolve() == (patched / "res").resolve()
    else:
        # Windows without the symlink privilege: the documented fallback is
        # a copy of the jar's res, so the profile still starts.
        assert (res / "cardsfolder").is_dir()
    forge_runner.ForgeRunner.for_profile(profile)  # second call: already linked, no error


def test_profile_dir_with_its_own_res_keeps_it_and_says_so_once(tmp_path, monkeypatch, capsys):
    _patched(tmp_path, monkeypatch)
    monkeypatch.setattr(forge_runner, "_RES_WARNED", set())
    profile = tmp_path / "forge2"
    (profile / "res").mkdir(parents=True)
    forge_runner.ForgeRunner.for_profile(profile)
    forge_runner.ForgeRunner.for_profile(profile)
    assert (profile / "res").is_dir() and not (profile / "res").is_symlink()
    err = capsys.readouterr().err
    assert err.count("with its own") == 1 and "no patch edits card scripts" in err


def test_profile_dir_is_untouched_without_the_override(tmp_path, monkeypatch):
    _fake_install(tmp_path, monkeypatch)
    profile = tmp_path / "forge2"
    forge_runner.ForgeRunner.for_profile(profile)
    assert not (profile / "res").exists()


# -- the decision log in the flow report ------------------------------------

def test_fixture_decision_lines_carry_the_schema():
    lines = [l for l in GAME.splitlines() if l.startswith(flow_report.DECISION_PREFIX)]
    assert len(lines) == 142
    first = json.loads(lines[0][len(flow_report.DECISION_PREFIX):])
    assert set(first) == {"v", "turn", "phase", "own_turn", "player", "card", "id", "kind", "api", "verdict"}
    assert first["v"] == 1 and first["player"] == DECK


def test_decisions_show_why_the_commander_waited():
    decisions = flow_report.parse_decisions([GAME], DECK)
    # Never refused: told to wait in the first main phase, then out of mana
    # in the second on four turns before the one cast.
    assert decisions["Trostani, Selesnya's Voice"] == {
        "MAIN1:CantPlayAi": 5, "MAIN2:CantAfford": 4, "MAIN2:WillPlay": 1}
    assert decisions["Aura Shards"]["MAIN2:CantAfford"] == 5


def test_decisions_ignore_other_players_and_broken_lines():
    assert flow_report.parse_decisions([GAME], "Ai(2)-Filler Muxus 1 [B3]") == {}
    assert flow_report.parse_decisions(["AiDecision: {not json", "AiDecision: []"], DECK) == {}


def test_report_carries_and_renders_the_decisions():
    report = flow_report.build_report([GAME])
    assert report["deck"] == DECK
    assert report["ai_decisions"]["Mondrak, Glory Dominus"] == {
        "MAIN1:CantPlayAi": 3, "MAIN2:CantAfford": 2, "MAIN2:WillPlay": 1}
    text = flow_report.render_text(report)
    assert "What the AI answered when it considered the held cards" in text
    assert "  Aura Shards: MAIN1:CantPlayAi x6, MAIN2:CantAfford x5, MAIN2:WillPlay x1" in text
    assert report["ai_markers"] == {"Ezuri, Renegade Leader": 2}


def test_existing_parsers_ignore_decision_lines():
    assert log_parser.parse(GAME).games_completed == 1


def test_unify_seat_follows_a_deck_across_seats():
    other_seat = GAME.replace("Ai(1)-[USER] Miku Current [B3]", "Ai(3)-[USER] Miku Current [B3]")
    # Two seats for one deck: no single player to report on...
    assert flow_report.build_report([GAME, other_seat], deck="Miku Current").get("error")
    # ...until the seat is taken out of the name.
    report = flow_report.build_report(
        flow_report.unify_seat([GAME, other_seat], "[USER] Miku Current [B3]"), deck="Miku Current")
    assert report["deck"] == "Ai(0)-[USER] Miku Current [B3]" and report["games"] == 2
    assert "Ai(2)-Filler Muxus 1 [B3]" in flow_report.unify_seat([GAME], "[USER] Miku Current [B3]")[0]


# -- games Forge stops at its time limit --------------------------------------

CUT_OFF_GAME = (FIXTURES / "forge_cut_off_game_2026-12-20.txt").read_text(encoding="utf-8")


def test_cut_off_game_logs_every_player_as_winner():
    # The trap, pinned on real output: four "has won" lines for one game.
    assert "Stopping slow match as draw" in CUT_OFF_GAME
    assert CUT_OFF_GAME.count("has won because all opponents have lost") == 4


@pytest.mark.parametrize("deck", ["[USER] Miku Current [B3]", "[USER] Miku Batch1 [B3]"])
def test_cut_off_game_is_neither_win_nor_loss(deck):
    report = flow_report.build_report(flow_report.unify_seat([CUT_OFF_GAME], deck), deck=deck)
    assert report["games"] == 1
    assert report["results"]["wins"] == 0 and report["results"]["losses"] == 0
    assert report["results"]["cut_off"] == 1
    assert "stopped by Forge's time limit: 1 game(s)" in flow_report.render_text(report)


def test_a_normal_game_has_no_cut_off_line():
    report = flow_report.build_report([GAME])
    assert report["results"]["cut_off"] == 0
    assert "time limit" not in flow_report.render_text(report)


# -- commander-compare on the patched build ---------------------------------

def test_compare_refuses_a_jar_override_outside_vendor(tmp_path, monkeypatch):
    vendor = tmp_path / "vendor" / "forge"
    vendor.mkdir(parents=True)
    monkeypatch.setattr(compare_versions, "VENDOR_FORGE", vendor)
    monkeypatch.delenv(forge_runner.FORGE_JAR_ENV, raising=False)
    compare_versions._refuse_jar_override_outside_vendor()  # unset: fine
    monkeypatch.setenv(forge_runner.FORGE_JAR_ENV, str(vendor / "forge.jar"))
    compare_versions._refuse_jar_override_outside_vendor()  # inside vendor/forge: fine
    monkeypatch.setenv(forge_runner.FORGE_JAR_ENV, str(tmp_path / "elsewhere" / "forge.jar"))
    with pytest.raises(RuntimeError, match="outside"):
        compare_versions._refuse_jar_override_outside_vendor()


def test_flow_reports_for_both_versions(tmp_path):
    logs = tmp_path / "run"
    logs.mkdir()
    (logs / "game_1.log").write_text(GAME, encoding="utf-8")
    text = compare_versions._flow_reports(
        "[USER] Miku Current [B3].dck", "Filler Ezuri 1 [B3].dck", logs,
        deck_dir=tmp_path / "no-decks", max_cards=5)
    assert "== FLOW REPORT BEGIN (old: [USER] Miku Current [B3]) ==" in text
    assert "Flow report - Ai(0)-[USER] Miku Current [B3]" in text
    assert "== FLOW REPORT BEGIN (new: Filler Ezuri 1 [B3]) ==" in text
    assert "Flow report - Ai(0)-Filler Ezuri 1 [B3]" in text
    assert text.rstrip().endswith("== FLOW REPORT END (new) ==")


def test_flow_reports_say_when_no_logs_were_saved(tmp_path):
    text = compare_versions._flow_reports("a.dck", "b.dck", tmp_path)
    assert text.count("no saved game logs") == 2


def test_compare_cli_prints_flow_reports_only_with_flow_logging(tmp_path, monkeypatch, capsys):
    from commander_builder import replay_store

    monkeypatch.setenv(replay_store.ENV_REPLAY_DIR, str(tmp_path / "replays"))
    # main() sets this variable itself; registering it here first makes
    # monkeypatch remove it again afterwards whatever main() did to it.
    monkeypatch.setenv(replay_store.ENV_KEEP_LOGS, "")
    replay_store._reset_process_run_for_tests()
    monkeypatch.setattr(compare_versions, "compare", lambda **kw: object())
    monkeypatch.setattr(compare_versions, "_format_summary", lambda report: "SUMMARY")
    argv = ["--old", "a.dck", "--new", "b.dck", "--bracket", "3"]

    monkeypatch.delenv(forge_runner.FORGE_FLOW_ENV, raising=False)
    assert compare_versions.main(argv) == 0
    out = capsys.readouterr().out
    assert "SUMMARY" in out and "FLOW REPORT" not in out

    monkeypatch.setenv(forge_runner.FORGE_FLOW_ENV, "1")
    assert compare_versions.main(argv) == 0
    out = capsys.readouterr().out
    assert out.index("SUMMARY") < out.index("== FLOW REPORT BEGIN (old: a) ==")
    # Flow logging keeps the per-game logs the reports are built from.
    import os
    assert os.environ[replay_store.ENV_KEEP_LOGS] == "1"
    replay_store._reset_process_run_for_tests()


# -- the patch series itself -------------------------------------------------

def _ai_patches():
    return sorted(p for p in PATCHES.glob("*.patch") if re.match(r"\d{4}-ai-", p.name))


_GATE_RE = re.compile(r'CbAi\.(fix\("|combo\(|plansTurn\()')


def _new_gate_lines(patch_text: str) -> list[str]:
    """Added lines that ask a switch and are NEW in this patch.

    2027-01-01. WHY "new": patch 0008 re-adds two existing ``paylife``
    lines (it edits the expression around them). Counting those let a
    patch pass whose own behaviour was never gated; a line that is also a
    removed line of the same patch proves nothing.
    """
    lines = patch_text.splitlines()
    removed = {l[1:].strip() for l in lines if l.startswith("-") and not l.startswith("---")}
    return [l[1:] for l in lines
            if l.startswith("+") and not l.startswith("+++")
            and _GATE_RE.search(l) and l[1:].strip() not in removed]


def test_every_ai_behaviour_patch_is_behind_the_switch():
    behaviour = [p for p in _ai_patches() if "decision-log" not in p.name]
    assert behaviour, "expected at least one AI behaviour patch"
    for patch in behaviour:
        assert _new_gate_lines(patch.read_text(encoding="utf-8")), \
            f"{patch.name} changes the AI without a switch"


def test_a_patch_that_only_moves_an_old_gate_line_is_not_gated():
    moved = "\n".join([
        "--- a/X.java", "+++ b/X.java", "@@ -1,2 +1,3 @@",
        '-            if (CbAi.fix("paylife", player) && old) {',
        '+            if (CbAi.fix("paylife", player) && old) {',
        "+            somethingNewAndUngated();",
    ])
    assert _new_gate_lines(moved) == []
    assert _new_gate_lines(moved + "\n+        if (CbAi.combo(player)) {") != []


def test_plan_patch_checks_that_its_set_can_be_paid():
    # Text-level only (no JVM in this suite): the planner must put the
    # chosen set to Forge's payment code, not just add up mana values.
    text = (PATCHES / "0007-ai-plan-the-turn.patch").read_text(encoding="utf-8")
    assert "jointlyPayable(" in text and "ComputerUtilMana.canPayManaCost(total" in text


def test_combo_patch_bounds_a_loop_by_library_and_life_and_proves_it():
    text = (PATCHES / "0008-ai-combo-pieces.patch").read_text(encoding="utf-8")
    for needle in ("COMBO_MIN_LIBRARY", "COMBO_MIN_LIFE", "sacrificesToWin(",
                   'matchesValidParam("ValidCard", fodder)',
                   "final boolean loop = st[3] > 0 && tokens >= st[2] && lasts;"):
        assert needle in text, needle
    # the rule that read every "dies: create a token" trigger as a loop is gone
    assert "final boolean loop = refills ||" not in text


def test_decision_buffer_is_drained_per_game():
    text = (PATCHES / "0003-ai-decision-log-and-fix-switch.patch").read_text(encoding="utf-8")
    assert "CbAi.drain(g1.getId())" in text
    assert '\\"truncated\\":true' in text


def test_patch_files_and_tag_have_no_carriage_return():
    attrs = (REPO / ".gitattributes").read_text(encoding="utf-8")
    for rule in ("forge-patches/*.patch text eol=lf",
                 "forge-patches/UPSTREAM_TAG text eol=lf", "*.sh text eol=lf"):
        assert rule in attrs, rule
    for path in [PATCHES / "UPSTREAM_TAG", *PATCHES.glob("*.patch")]:
        assert b"\r" not in path.read_bytes(), f"{path.name} has a CR"


def test_readme_documents_every_patch_and_fix_name():
    readme = (PATCHES / "README.md").read_text(encoding="utf-8")
    names = set()
    for patch in PATCHES.glob("*.patch"):
        assert patch.name in readme, f"{patch.name} is not described in forge-patches/README.md"
        names.update(re.findall(r'CbAi\.fix\("([a-z0-9]+)"', patch.read_text(encoding="utf-8")))
    for name in sorted(names):
        assert f"`{name}`" in readme, f"fix name {name!r} is not documented in the README"
