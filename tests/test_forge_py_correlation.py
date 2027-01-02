"""Tests for the forge_py correlation harness.

Verifies the offline contract: log shape, header creation, summary
math. The actual forge_py.combat call is integration-tested
opportunistically (skipped when forge_py isn't installed) — the unit
tests here stub it.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from commander_builder.forge_py_correlation import (
    ForgePyABResult,
    correlation_summary,
    log_correlation_row,
    pearson_r,
    run_forge_py_ab,
)


# --- pearson_r (pure helper) ----------------------------------------------

def test_pearson_perfect_positive():
    assert pearson_r([1, 2, 3], [2, 4, 6]) == pytest.approx(1.0)


def test_pearson_perfect_negative():
    assert pearson_r([1, 2, 3], [6, 4, 2]) == pytest.approx(-1.0)


def test_pearson_uncorrelated_is_near_zero():
    r = pearson_r([1, 2, 3, 4], [1, 2, 1, 2])
    assert r is not None and abs(r) < 0.5


def test_pearson_undefined_cases():
    assert pearson_r([1], [1]) is None          # <2 points
    assert pearson_r([1, 2], [1, 2, 3]) is None  # length mismatch
    assert pearson_r([5, 5, 5], [1, 2, 3]) is None  # zero variance in x
    assert pearson_r([1, 2, 3], [7, 7, 7]) is None  # zero variance in y


# --- correlation_summary: pearson_r wiring --------------------------------

def _write(log, **margins):
    """Helper: write one row from forge/py (old,new) win pairs."""
    log_correlation_row(
        log, old_deck="x.dck", new_deck="y.dck",
        bracket=3, mode="1v1", games_per_pod=5,
        forge_old_wins=margins["f_o"], forge_new_wins=margins["f_n"], forge_draws=0,
        forge_duration_sec=30.0,
        py_old_wins=margins["p_o"], py_new_wins=margins["p_n"], py_draws=0,
        py_duration_sec=0.5,
    )


def test_summary_pearson_none_on_empty(tmp_path):
    s = correlation_summary(tmp_path / "ghost.csv")
    assert s["pearson_r"] is None
    assert s["pearson_n"] == 0


def test_summary_pearson_perfect_when_margins_track(tmp_path):
    log = tmp_path / "corr.csv"
    # forge margin (f_n - f_o) and py margin move together perfectly.
    for f_o, f_n, p_o, p_n in [(5, 0, 4, 1), (3, 2, 3, 2), (0, 5, 1, 4)]:
        _write(log, f_o=f_o, f_n=f_n, p_o=p_o, p_n=p_n)
    s = correlation_summary(log)
    assert s["pearson_n"] == 3
    assert s["pearson_r"] == pytest.approx(1.0, abs=0.05)


def test_summary_pearson_skips_error_rows(tmp_path):
    log = tmp_path / "corr.csv"
    _write(log, f_o=1, f_n=4, p_o=1, p_n=4)
    log_correlation_row(
        log, old_deck="x.dck", new_deck="y.dck",
        bracket=3, mode="1v1", games_per_pod=5,
        forge_old_wins=0, forge_new_wins=0, forge_draws=0, forge_duration_sec=0.0,
        py_old_wins=0, py_new_wins=0, py_draws=0, py_duration_sec=0.0,
        py_error="boom",
    )
    _write(log, f_o=4, f_n=1, p_o=4, p_n=1)
    s = correlation_summary(log)
    # Error row excluded from the correlation series.
    assert s["pearson_n"] == 2
    assert s["errors"] == 1


def test_log_correlation_row_creates_file_with_header(tmp_path):
    log = tmp_path / "corr.csv"
    log_correlation_row(
        log,
        old_deck="A.dck", new_deck="B.dck",
        bracket=3, mode="1v1", games_per_pod=5,
        forge_old_wins=2, forge_new_wins=3, forge_draws=0,
        forge_duration_sec=30.0,
        py_old_wins=2, py_new_wins=3, py_draws=0,
        py_duration_sec=0.4,
    )
    text = log.read_text(encoding="utf-8")
    # Header line first.
    assert text.splitlines()[0].startswith("ts,old_deck,new_deck,")
    # One data row.
    assert len(text.splitlines()) == 2
    assert "A.dck" in text
    assert "B.dck" in text


def test_log_correlation_row_appends_subsequent_writes(tmp_path):
    log = tmp_path / "corr.csv"
    for i in range(3):
        log_correlation_row(
            log,
            old_deck=f"a{i}.dck", new_deck=f"b{i}.dck",
            bracket=3, mode="1v1", games_per_pod=5,
            forge_old_wins=2, forge_new_wins=3, forge_draws=0,
            forge_duration_sec=30.0,
            py_old_wins=2, py_new_wins=3, py_draws=0,
            py_duration_sec=0.4,
        )
    lines = log.read_text(encoding="utf-8").splitlines()
    # 1 header + 3 rows.
    assert len(lines) == 4


def test_correlation_summary_reports_zero_when_no_log(tmp_path):
    summary = correlation_summary(tmp_path / "ghost.csv")
    assert summary["rows"] == 0
    assert summary["agreement_rate"] == 0.0


def test_correlation_summary_computes_agreement_rate(tmp_path):
    log = tmp_path / "corr.csv"
    # 3 agreeing rows, 1 disagreeing.
    rows = [
        # forge: new wins, py: new wins → agree
        (1, 4, 0, 1, 4, 0),
        # forge: old wins, py: old wins → agree
        (5, 1, 0, 4, 2, 0),
        # forge: tie, py: tie → agree
        (3, 3, 0, 3, 3, 0),
        # forge: old wins, py: new wins → DISAGREE
        (4, 1, 0, 1, 4, 0),
    ]
    for f_o, f_n, f_d, p_o, p_n, p_d in rows:
        log_correlation_row(
            log,
            old_deck="x.dck", new_deck="y.dck",
            bracket=3, mode="1v1", games_per_pod=5,
            forge_old_wins=f_o, forge_new_wins=f_n, forge_draws=f_d,
            forge_duration_sec=30.0,
            py_old_wins=p_o, py_new_wins=p_n, py_draws=p_d,
            py_duration_sec=0.5,
        )
    summary = correlation_summary(log)
    assert summary["rows"] == 4
    assert summary["agree"] == 3
    assert summary["disagree"] == 1
    assert summary["agreement_rate"] == 0.75


def test_correlation_summary_skips_error_rows(tmp_path):
    log = tmp_path / "corr.csv"
    log_correlation_row(
        log,
        old_deck="x.dck", new_deck="y.dck",
        bracket=3, mode="1v1", games_per_pod=5,
        forge_old_wins=2, forge_new_wins=3, forge_draws=0,
        forge_duration_sec=30.0,
        py_old_wins=0, py_new_wins=0, py_draws=0,
        py_duration_sec=0.0,
        py_error="forge_py crashed: tag_cards failed",
    )
    summary = correlation_summary(log)
    assert summary["rows"] == 1
    assert summary["errors"] == 1
    assert summary["agree"] == 0


def test_run_forge_py_ab_returns_error_when_missing_files(tmp_path):
    """Smoke: feed the harness paths that don't exist; it should
    surface the error in the result rather than raising."""
    out = run_forge_py_ab(
        tmp_path / "nope_old.dck", tmp_path / "nope_new.dck",
        games_per_pod=2, mode="1v1",
    )
    assert isinstance(out, ForgePyABResult)
    assert out.error is not None
    assert "parse_dck" in out.error or "forge_py not importable" in out.error


def test_run_forge_py_ab_handles_missing_forge_py(monkeypatch, tmp_path):
    """When forge_py isn't importable, the harness must NOT raise —
    it must return an error result so the parent flow keeps working."""
    import commander_builder.forge_py_correlation as fp
    monkeypatch.setattr(fp, "_maybe_import_forge_py", lambda: None)
    out = fp.run_forge_py_ab(
        tmp_path / "x.dck", tmp_path / "y.dck",
        games_per_pod=2, mode="1v1",
    )
    assert out.error == "forge_py not importable"
    assert out.total_games == 0


def test_cli_main_prints_human_summary(tmp_path, capsys):
    """The CLI's default text output is grep-friendly."""
    from commander_builder.forge_py_correlation import _cli_main
    log = tmp_path / "corr.csv"
    log_correlation_row(
        log,
        old_deck="a.dck", new_deck="b.dck",
        bracket=3, mode="1v1", games_per_pod=5,
        forge_old_wins=2, forge_new_wins=3, forge_draws=0,
        forge_duration_sec=30.0,
        py_old_wins=2, py_new_wins=3, py_draws=0,
        py_duration_sec=0.5,
    )
    rc = _cli_main(["--log", str(log)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Total rows:" in out
    assert "Agreement rate:" in out


def test_cli_main_json_output(tmp_path, capsys):
    """--json emits parseable JSON."""
    import json as _json
    from commander_builder.forge_py_correlation import _cli_main
    log = tmp_path / "corr.csv"
    log_correlation_row(
        log,
        old_deck="a.dck", new_deck="b.dck",
        bracket=3, mode="1v1", games_per_pod=5,
        forge_old_wins=2, forge_new_wins=3, forge_draws=0,
        forge_duration_sec=30.0,
        py_old_wins=2, py_new_wins=3, py_draws=0,
        py_duration_sec=0.5,
    )
    rc = _cli_main(["--log", str(log), "--json"])
    assert rc == 0
    out = capsys.readouterr().out
    parsed = _json.loads(out)
    assert parsed["rows"] == 1
    assert parsed["agreement_rate"] == 1.0


# --- _maybe_import_forge_py path resolution (sibling checkout / env) ------

import sys

import commander_builder.forge_py_correlation as fpc


def _make_fake_forge_py(checkout: Path, marker: str = "fake-parse") -> Path:
    """Create ``<checkout>/src/forge_py`` with the three modules
    ``_maybe_import_forge_py`` needs. ``parse_dck`` returns ``marker``
    so tests can tell WHICH fake got imported. Returns the checkout
    root (package under its ``src``, matching the canonical layout)."""
    pkg = checkout / "src" / "forge_py"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "dck_parser.py").write_text(
        f"def parse_dck(path):\n    return {marker!r}\n", encoding="utf-8")
    (pkg / "card_tagger.py").write_text(
        "def tag_cards(names, cache=True):\n    return {}\n", encoding="utf-8")
    (pkg / "combat.py").write_text(
        "def run_multiplayer_game(decks, seed=0, fixed_seat_order=False):\n"
        "    return None\n", encoding="utf-8")
    return checkout


@pytest.fixture
def isolated_forge_py(monkeypatch):
    """Guarantee the bare ``import forge_py`` fails: drop any cached
    forge_py modules and strip sys.path entries that contain a forge_py
    package (a real sibling checkout may exist on dev machines). Also
    clears FORGE_PY_DIR. monkeypatch restores originals on teardown;
    modules the test itself imported are purged here first."""
    for name in list(sys.modules):
        if name == "forge_py" or name.startswith("forge_py."):
            monkeypatch.delitem(sys.modules, name)
    clean = [p for p in sys.path if not (Path(p or ".") / "forge_py").is_dir()]
    monkeypatch.setattr(sys, "path", clean)
    monkeypatch.delenv("FORGE_PY_DIR", raising=False)
    yield
    for name in list(sys.modules):
        if name == "forge_py" or name.startswith("forge_py."):
            del sys.modules[name]


def _point_repo_at(monkeypatch, tmp_path: Path) -> Path:
    """Fake this module's on-disk location so sibling autodetect
    resolves against ``tmp_path`` instead of the real dev tree."""
    fake_repo = tmp_path / "commander-builder"
    (fake_repo / "src" / "commander_builder").mkdir(parents=True)
    monkeypatch.setattr(
        fpc, "__file__",
        str(fake_repo / "src" / "commander_builder" / "forge_py_correlation.py"))
    return fake_repo


def test_sibling_autodetect_makes_import_succeed(
        tmp_path, monkeypatch, isolated_forge_py, capsys):
    """Canonical layout: repo and forge_py side by side, package under
    ``<checkout>/src``. The import must succeed with ONE loud stderr
    line naming the path that was added."""
    sibling = _make_fake_forge_py(tmp_path / "forge_py")
    _point_repo_at(monkeypatch, tmp_path)

    deps = fpc._maybe_import_forge_py()

    assert deps is not None
    parse_dck, tag_cards, run_game = deps
    assert parse_dck(Path("x.dck")) == "fake-parse"
    err = capsys.readouterr().err
    assert err.count("\n") == 1  # ONE loud line
    assert str(sibling / "src") in err
    assert "sibling-checkout autodetect" in err


def test_forge_py_dir_override_wins_over_sibling(
        tmp_path, monkeypatch, isolated_forge_py, capsys):
    """FORGE_PY_DIR (pointing at a checkout root) beats the sibling."""
    _make_fake_forge_py(tmp_path / "forge_py", marker="sibling-parse")
    override = _make_fake_forge_py(tmp_path / "override", marker="override-parse")
    _point_repo_at(monkeypatch, tmp_path)
    monkeypatch.setenv("FORGE_PY_DIR", str(override))

    deps = fpc._maybe_import_forge_py()

    assert deps is not None
    assert deps[0](Path("x.dck")) == "override-parse"
    err = capsys.readouterr().err
    assert str(override / "src") in err
    assert "FORGE_PY_DIR" in err


def test_forge_py_dir_accepts_src_directly(
        tmp_path, monkeypatch, isolated_forge_py):
    """FORGE_PY_DIR may also point straight at ``<checkout>/src``."""
    override = _make_fake_forge_py(tmp_path / "override", marker="src-parse")
    _point_repo_at(monkeypatch, tmp_path)  # no sibling under tmp_path/forge_py
    monkeypatch.setenv("FORGE_PY_DIR", str(override / "src"))

    deps = fpc._maybe_import_forge_py()

    assert deps is not None
    assert deps[0](Path("x.dck")) == "src-parse"


def test_absent_everything_returns_none_quietly(
        tmp_path, monkeypatch, isolated_forge_py, capsys):
    """No install, no env var, no sibling: same quiet ``None`` as
    before (callers own the loud degrade message), and sys.path is
    left untouched."""
    _point_repo_at(monkeypatch, tmp_path)
    path_before = list(sys.path)

    assert fpc._maybe_import_forge_py() is None

    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == ""
    assert sys.path == path_before


# ---------------------------------------------------------------------------
# DM-20: sample floor, undecided rows, share margins, forge_py game column.
# ---------------------------------------------------------------------------

_HDR = ("ts,old_deck,new_deck,bracket,mode,games_per_pod,forge_old_wins,"
        "forge_new_wins,forge_draws,forge_duration_sec,py_old_wins,"
        "py_new_wins,py_draws,py_duration_sec,py_error\n")
_TWO = "t,a,b,3,pod,20,5,6,0,1,2,3,0,1,\nt,a,b,3,pod,20,9,3,0,1,4,1,0,1,\n"


def _log(tmp_path, body):
    path = tmp_path / "corr.csv"
    path.write_text(_HDR + body, encoding="utf-8")
    return path


def test_two_rows_are_not_a_gate_verdict(tmp_path, capsys):
    from commander_builder import forge_py_correlation as fc
    path = _log(tmp_path, _TWO)
    summary = fc.correlation_summary(path)
    assert summary["pearson_n"] == 2 and summary["gate_ready"] is False
    assert fc._cli_main(["--log", str(path)]) == 0
    out = capsys.readouterr().out
    assert "gate NOT EVALUATED" in out and "ok >= 0.90" not in out
    assert "Need 30+ valid paired rows" in out
    assert out.isascii()


def test_errored_rows_do_not_hide_the_sample_note(tmp_path, capsys):
    from commander_builder import forge_py_correlation as fc
    path = _log(tmp_path, _TWO + "t,a,b,3,pod,20,1,1,0,1,0,0,0,1,boom\n" * 38)
    summary = fc.correlation_summary(path)
    assert summary["rows"] == 40 and summary["errors"] == 38
    assert summary["gate_ready"] is False
    fc._cli_main(["--log", str(path)])
    assert "Need 30+ valid paired rows" in capsys.readouterr().out


def test_row_without_decisive_games_is_undecided_not_agreement(tmp_path):
    from commander_builder import forge_py_correlation as fc
    summary = fc.correlation_summary(
        _log(tmp_path, "t,a,b,3,pod,20,0,0,0,1,0,0,5,1,\n"))
    assert summary["undecided"] == 1
    assert summary["agree"] == 0 and summary["disagree"] == 0
    assert summary["pearson_n"] == 0


def test_margins_are_shares_of_decisive_games(tmp_path):
    from commander_builder import forge_py_correlation as fc
    # Forge 20 games, forge_py 5: identical shares (25%, 50%, 75% new)
    # must correlate perfectly whatever the raw win counts are.
    body = ("t,a,b,3,pod,20,15,5,0,1,3,1,0,1,\n"
            "t,a,b,3,pod,20,10,10,0,1,1,1,0,1,\n"
            "t,a,b,3,pod,20,4,12,0,1,1,3,0,1,\n")
    assert fc.correlation_summary(_log(tmp_path, body))["pearson_r"] == 1.0
    assert fc._normalized_margin(15, 5) == -0.5


def test_thirty_valid_rows_print_the_gate(tmp_path, capsys):
    from commander_builder import forge_py_correlation as fc
    body = "".join(
        f"t,a,b,3,pod,20,{20 - i % 19 - 1},{i % 19 + 1},0,1,"
        f"{20 - i % 19 - 1},{i % 19 + 1},0,1,\n" for i in range(30))
    path = _log(tmp_path, body)
    assert fc.correlation_summary(path)["gate_ready"] is True
    fc._cli_main(["--log", str(path)])
    assert "ok >= 0.90" in capsys.readouterr().out


def _row_kwargs():
    return dict(old_deck="a", new_deck="b", bracket=3, mode="pod",
                games_per_pod=20, forge_old_wins=5, forge_new_wins=6,
                forge_draws=0, forge_duration_sec=1.0, py_old_wins=2,
                py_new_wins=3, py_draws=0, py_duration_sec=1.0)


def test_new_log_records_the_forge_py_game_count(tmp_path):
    import csv
    from commander_builder import forge_py_correlation as fc
    path = tmp_path / "new.csv"
    fc.log_correlation_row(path, py_games_per_pod=5, **_row_kwargs())
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert rows[0]["games_per_pod"] == "20"
    assert rows[0]["py_games_per_pod"] == "5"
    assert fc.correlation_summary(path)["pearson_n"] == 1


def test_old_log_keeps_its_fifteen_columns(tmp_path):
    from commander_builder import forge_py_correlation as fc
    path = _log(tmp_path, _TWO)
    fc.log_correlation_row(path, py_games_per_pod=5, **_row_kwargs())
    lines = path.read_text(encoding="utf-8").splitlines()
    assert {len(line.split(",")) for line in lines} == {15}
    assert fc.correlation_summary(path)["pearson_n"] == 3
