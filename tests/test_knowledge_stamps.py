"""Provenance stamps on knowledge-log rows (owner decision BR-D1, 2026-12-20).

Pins: every writer stamps new rows with the bracket rules in force and the
Forge pilot; rows that predate the stamps stay NULL and are never
rewritten; the migration is additive on an existing database; pooled
surfaces say when they mix stamps and keep their existing numbers.
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

from commander_builder import knowledge_stamps as ks
from commander_builder.bracket_rules import RULES_AS_OF
from commander_builder.export import export_knowledge_log, import_knowledge_log
from commander_builder.knowledge_log import (
    SCHEMA_VERSION, Iteration, all_iterations, fp013_gate_progress, init_db,
    record_iteration, stats_summary, update_iteration_judge,
    update_iteration_sim,
)
from commander_builder.report import render_deck_history
from commander_builder.status import collect_status, format_text

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import margin_analysis  # noqa: E402
import merge_soak  # noqa: E402

_SPEC = importlib.util.spec_from_file_location(
    "judge_agreement_stamps", REPO / "scripts" / "judge_agreement.py",
)
judge_agreement = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(judge_agreement)


@pytest.fixture
def db(tmp_path) -> Path:
    return tmp_path / "klog.sqlite"


@pytest.fixture(autouse=True)
def _stock_env(monkeypatch):
    monkeypatch.delenv(ks.FORGE_JAR_ENV, raising=False)
    monkeypatch.delenv(ks.FORGE_AI_ENV, raising=False)


def _raw(db: Path) -> list[dict]:
    with closing(sqlite3.connect(str(db))) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(
            "SELECT * FROM iterations ORDER BY id")]


def _legacy(db: Path, bracket: int = 4, deck_id: str = "old",
            verdict: str = "kept") -> None:
    """A row as it exists on the owner's PC today: written before the
    stamps, so both columns are NULL."""
    init_db(db)
    with closing(sqlite3.connect(str(db))) as conn:
        conn.execute(
            "INSERT INTO iterations (deck_id, deck_name, bracket, verdict, "
            "created_at, measurement_era) VALUES (?, ?, ?, ?, "
            "'2026-11-02T10:00:00+00:00', 4)",
            (deck_id, deck_id, bracket, verdict),
        )
        conn.commit()


# --- the constant and the pilot -------------------------------------------

def test_rules_version_is_owned_by_bracket_rules():
    assert RULES_AS_OF == "2026-12-14"
    assert ks.RULES_AS_OF is RULES_AS_OF


@pytest.mark.parametrize("env, pilot", [
    ({}, "stock"),
    ({"COMMANDER_BUILDER_FORGE_JAR": "/opt/forge/patched.jar"}, "patched"),
    ({"COMMANDER_BUILDER_FORGE_JAR": "/opt/forge/patched.jar",
      "COMMANDER_BUILDER_FORGE_AI": "1"}, "patched+ai"),
    ({"COMMANDER_BUILDER_FORGE_JAR": "/opt/forge/patched.jar",
      "COMMANDER_BUILDER_FORGE_AI": "0"}, "patched"),
    # The launcher passes -Dcb.ai whenever the AI variable is set, jar
    # variable or not, so those games are never stamped stock.
    ({"COMMANDER_BUILDER_FORGE_AI": "1"}, "patched+ai"),
    ({"COMMANDER_BUILDER_FORGE_AI": "0"}, "stock"),
    ({"COMMANDER_BUILDER_FORGE_JAR": "  "}, "stock"),
])
def test_current_sim_pilot_reads_the_environment(env, pilot):
    assert ks.current_sim_pilot(env) == pilot


# --- writers ---------------------------------------------------------------

def test_new_row_is_stamped_with_rules_and_stock_pilot(db):
    record_iteration(Iteration(deck_id="d", deck_name="D", bracket=4), db_path=db)
    row = _raw(db)[0]
    assert row["bracket_rules_as_of"] == "2026-12-14"
    assert row["sim_pilot"] == "stock"
    it = all_iterations(db_path=db)[0]
    assert (it.bracket_rules_as_of, it.sim_pilot) == ("2026-12-14", "stock")


def test_new_row_records_the_patched_ai_pilot(db, monkeypatch):
    monkeypatch.setenv(ks.FORGE_JAR_ENV, "/opt/forge/patched.jar")
    record_iteration(Iteration(deck_id="d", deck_name="D", bracket=3), db_path=db)
    monkeypatch.setenv(ks.FORGE_AI_ENV, "1")
    record_iteration(Iteration(deck_id="d", deck_name="D", bracket=3), db_path=db)
    assert [r["sim_pilot"] for r in _raw(db)] == ["patched", "patched+ai"]


def test_backdated_row_is_not_given_rules_or_a_pilot_it_never_had(db, monkeypatch):
    monkeypatch.setenv(ks.FORGE_JAR_ENV, "/opt/forge/patched.jar")
    record_iteration(Iteration(
        deck_id="d", deck_name="D", bracket=4,
        created_at="2026-11-30T12:00:00+00:00"), db_path=db)
    row = _raw(db)[0]
    assert row["bracket_rules_as_of"] is None
    assert row["sim_pilot"] is None


def test_caller_dated_row_after_the_update_gets_rules_but_no_guessed_pilot(db):
    record_iteration(Iteration(
        deck_id="d", deck_name="D", bracket=4,
        created_at="2026-12-14T00:00:00+00:00"), db_path=db)
    row = _raw(db)[0]
    assert row["bracket_rules_as_of"] == "2026-12-14"
    assert row["sim_pilot"] is None


def test_unstamped_sentinel_stores_null(db):
    record_iteration(Iteration(
        deck_id="d", deck_name="D", bracket=4,
        bracket_rules_as_of=ks.UNSTAMPED, sim_pilot=ks.UNSTAMPED), db_path=db)
    row = _raw(db)[0]
    assert row["bracket_rules_as_of"] is None and row["sim_pilot"] is None


def test_later_updates_never_rewrite_an_existing_rows_stamps(db, monkeypatch):
    _legacy(db)
    monkeypatch.setenv(ks.FORGE_JAR_ENV, "/opt/forge/patched.jar")
    monkeypatch.setenv(ks.FORGE_AI_ENV, "1")
    update_iteration_sim(1, "reverted", sim_report={"wins_a": 9}, db_path=db)
    update_iteration_judge(1, "kept", {"order_flip": False}, db_path=db)
    for _ in range(3):
        init_db(db)
    row = _raw(db)[0]
    assert row["bracket_rules_as_of"] is None and row["sim_pilot"] is None


# --- migration -------------------------------------------------------------

def test_v4_database_migrates_additively_and_backfills_nothing(tmp_path):
    p = tmp_path / "v4.sqlite"
    conn = sqlite3.connect(p)
    conn.executescript("""
        CREATE TABLE schema_version (version INTEGER PRIMARY KEY);
        CREATE TABLE iterations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            deck_id TEXT NOT NULL, deck_name TEXT NOT NULL,
            bracket INTEGER NOT NULL, parent_id INTEGER,
            audit_version TEXT, audit_manifest TEXT, sim_report TEXT,
            verdict TEXT NOT NULL DEFAULT 'pending', verdict_notes TEXT,
            win_rate_old REAL, win_rate_new REAL, margin INTEGER,
            created_at TEXT NOT NULL, deck_snapshot TEXT, milestone TEXT,
            measurement_era INTEGER, judge_verdict TEXT, judge_report TEXT
        );
        INSERT INTO schema_version (version) VALUES (4);
        INSERT INTO iterations (deck_id, deck_name, bracket, created_at,
                                verdict, margin, win_rate_new, measurement_era)
        VALUES ('old4', 'old4', 4, '2026-12-16T09:00:00+00:00', 'kept', 6, 0.65, 4);
    """)
    conn.commit()
    conn.close()
    before = None
    with closing(sqlite3.connect(str(p))) as c:
        c.row_factory = sqlite3.Row
        before = dict(c.execute("SELECT * FROM iterations").fetchone())

    for _ in range(3):  # idempotent
        init_db(p)

    after = _raw(p)[0]
    # Every pre-existing column is byte-for-byte what it was ...
    assert {k: after[k] for k in before} == before
    # ... and the row is NOT stamped, although its date is after the
    # update: the log cannot know which rules its writer applied.
    assert after["bracket_rules_as_of"] is None
    assert after["sim_pilot"] is None
    with closing(sqlite3.connect(str(p))) as c:
        assert c.execute("SELECT version FROM schema_version").fetchall() == [
            (SCHEMA_VERSION,)]
    assert SCHEMA_VERSION == 5


def test_two_row_schema_version_guard_still_refuses(tmp_path):
    p = tmp_path / "k.sqlite"
    init_db(p)
    with closing(sqlite3.connect(str(p))) as c:
        c.execute("INSERT INTO schema_version (version) VALUES (3)")
        c.commit()
    with pytest.raises(RuntimeError, match="schema_version has 2 rows"):
        init_db(p)


# --- import / fold ---------------------------------------------------------

def test_import_carries_the_sources_stamps_not_this_machines(tmp_path, monkeypatch):
    src, dst = tmp_path / "src.sqlite", tmp_path / "dst.sqlite"
    _legacy(src, deck_id="legacy")
    record_iteration(Iteration(deck_id="new", deck_name="new", bracket=4), db_path=src)
    out = tmp_path / "export.json"
    export_knowledge_log(out, db_path=src)

    monkeypatch.setenv(ks.FORGE_JAR_ENV, "/opt/forge/patched.jar")
    monkeypatch.setenv(ks.FORGE_AI_ENV, "1")
    import_knowledge_log(out, db_path=dst)
    got = {r["deck_id"]: (r["bracket_rules_as_of"], r["sim_pilot"])
           for r in _raw(dst)}
    assert got == {"legacy": (None, None), "new": ("2026-12-14", "stock")}


def test_export_taken_before_the_stamps_still_dedupes_as_identical(tmp_path):
    db = tmp_path / "k.sqlite"
    _legacy(db, deck_id="legacy")
    out = tmp_path / "export.json"
    payload = export_knowledge_log(out, db_path=db)
    for row in payload["iterations"]:  # the shape a pre-stamp export had
        row.pop("bracket_rules_as_of")
        row.pop("sim_pilot")
    out.write_text(json.dumps(payload), encoding="utf-8")
    result = import_knowledge_log(out, db_path=db)
    assert result["skipped_identical"] == 1
    assert result["inserted"] == 0


def test_soak_fold_carries_row_stamps_and_leaves_old_rows_unstamped(tmp_path, monkeypatch):
    db = tmp_path / "k.sqlite"
    monkeypatch.setenv(ks.FORGE_JAR_ENV, "/opt/forge/patched.jar")
    rows = [
        {"ts": "2026-11-01T00:00:00Z", "host": "box1", "status": "done",
         "deck_a": "A [B4].dck", "deck_b": "A v2 [B4].dck",
         "games": 40, "wins_a": 12, "wins_b": 20},
        {"ts": "2026-12-20T00:00:00Z", "host": "box1", "status": "done",
         "deck_a": "B [B4].dck", "deck_b": "B v2 [B4].dck",
         "games": 40, "wins_a": 12, "wins_b": 20,
         "bracket_rules_as_of": "2026-12-14", "sim_pilot": "patched+ai"},
    ]
    merge_soak.fold_to_knowledge_log(rows, db, 1)
    got = {r["deck_id"]: (r["bracket_rules_as_of"], r["sim_pilot"])
           for r in _raw(db)}
    # deck_id is the version-stripped stem since 2026-12-30 (merge_soak).
    assert got == {"A [B4]": (None, None),
                   "B [B4]": ("2026-12-14", "patched+ai")}


def test_soak_rows_written_now_carry_both_stamps(monkeypatch):
    monkeypatch.setenv(ks.FORGE_JAR_ENV, "/opt/forge/patched.jar")
    assert ks.soak_row_stamps() == {
        "bracket_rules_as_of": "2026-12-14", "sim_pilot": "patched"}


# --- aggregates: split, say so, change no number ---------------------------

def _mixed_log(db: Path, monkeypatch) -> None:
    _legacy(db, bracket=4, deck_id="deck", verdict="kept")
    _legacy(db, bracket=2, deck_id="deck", verdict="neutral")
    record_iteration(Iteration(deck_id="deck", deck_name="deck", bracket=4,
                               verdict="reverted"), db_path=db)
    monkeypatch.setenv(ks.FORGE_JAR_ENV, "/opt/forge/patched.jar")
    monkeypatch.setenv(ks.FORGE_AI_ENV, "1")
    record_iteration(Iteration(deck_id="deck", deck_name="deck", bracket=4,
                               verdict="kept"), db_path=db)


def test_stats_summary_keeps_its_numbers_and_adds_the_split(db, monkeypatch):
    _mixed_log(db, monkeypatch)
    s = stats_summary(db_path=db)
    assert {k: s[k] for k in ("total", "kept", "reverted", "neutral",
                              "inconclusive", "pending", "unique_decks")} == {
        "total": 4, "kept": 2, "reverted": 1, "neutral": 1,
        "inconclusive": 0, "pending": 0, "unique_decks": 1}
    st = s["stamps"]
    assert st["by_bracket_rules"] == {"unstamped": 2, "2026-12-14": 2}
    assert st["by_sim_pilot"] == {"unstamped": 2, "stock": 1, "patched+ai": 1}
    assert st["by_bracket_rules_per_bracket"] == {
        "4": {"unstamped": 1, "2026-12-14": 2}}
    assert st["mixed_brackets"] == [4]
    assert st["mixes_bracket_rules"] and st["mixes_sim_pilots"]
    assert any("mixes bracket rules" in n and "B4" in n for n in st["notes"])
    assert any("mixes sim pilots" in n for n in st["notes"])


def test_brackets_one_and_two_never_count_as_mixed(db):
    _legacy(db, bracket=2)
    record_iteration(Iteration(deck_id="d", deck_name="D", bracket=2), db_path=db)
    st = stats_summary(db_path=db)["stamps"]
    assert st["mixes_bracket_rules"] is False
    # Unstamped rows ARE stock, so stock + unstamped is one pilot.
    assert st["mixes_sim_pilots"] is False
    assert st["notes"] == []


def test_status_prints_one_line_per_stamp_and_the_mix_notes(db, tmp_path, monkeypatch):
    _mixed_log(db, monkeypatch)
    text = format_text(collect_status(
        deck_dir=tmp_path / "none", pool_dir=tmp_path / "none",
        match_dir=tmp_path / "none", compare_dir=tmp_path / "none",
        db_path=db))
    assert ("  bracket rules: 2026-12-14 2, unstamped 2   "
            "(unstamped = before 2026-12-14 or unknown)") in text
    assert ("  sim pilot: patched+ai 1, stock 1, unstamped 2   "
            "(unstamped = stock, before pilots were recorded)") in text
    assert "NOTE: mixes bracket rules" in text
    assert "NOTE: mixes sim pilots" in text


def test_status_on_an_unmixed_log_has_the_two_lines_and_no_note(db, tmp_path):
    record_iteration(Iteration(deck_id="d", deck_name="D", bracket=4), db_path=db)
    text = format_text(collect_status(
        deck_dir=tmp_path / "none", pool_dir=tmp_path / "none",
        match_dir=tmp_path / "none", compare_dir=tmp_path / "none",
        db_path=db))
    assert "bracket rules: 2026-12-14 1" in text
    assert "sim pilot: stock 1" in text
    assert "NOTE:" not in text


def test_history_report_names_the_mix(db, monkeypatch):
    _mixed_log(db, monkeypatch)
    md = render_deck_history("deck", db_path=db)
    assert "**Note**: mixes bracket rules" in md
    assert "**Note**: mixes sim pilots" in md
    assert "**Verdict tally**: kept: 2, neutral: 1, reverted: 1" in md


def test_fp013_gate_count_is_unchanged_and_discloses_the_pilots(db, monkeypatch):
    def _row():
        record_iteration(Iteration(
            deck_id="d", deck_name="D", bracket=4, verdict="kept",
            audit_manifest={"added": []}, sim_report={"games": 60}), db_path=db)
    _row()
    monkeypatch.setenv(ks.FORGE_JAR_ENV, "/opt/forge/patched.jar")
    monkeypatch.setenv(ks.FORGE_AI_ENV, "1")
    _row()
    g = fp013_gate_progress(db_path=db)
    assert g["count"] == 2
    assert g["stamps"]["by_sim_pilot"] == {"stock": 1, "patched+ai": 1}
    assert g["stamps"]["mixes_sim_pilots"] is True


def test_judge_agreement_splits_per_pilot_and_keeps_the_pooled_table(db, monkeypatch, capsys):
    def _pair(sim, judge):
        rid = record_iteration(Iteration(deck_id="d", deck_name="D", bracket=4), db_path=db)
        update_iteration_sim(rid, sim, sim_report={"wins_a": 1}, db_path=db)
        update_iteration_judge(rid, judge, {"order_flip": False}, db_path=db)
    _pair("kept", "kept")
    _pair("kept", "reverted")
    monkeypatch.setenv(ks.FORGE_JAR_ENV, "/opt/forge/patched.jar")
    monkeypatch.setenv(ks.FORGE_AI_ENV, "1")
    _pair("reverted", "reverted")

    collected = judge_agreement.collect(db)
    stats = judge_agreement.analyze(collected["paired"])
    assert (stats["n"], stats["agreements"], stats["decided"]) == (3, 2, 3)
    assert {p: (s["n"], s["agreements"]) for p, s in stats["per_sim_pilot"].items()} == {
        "stock": (2, 1), "patched+ai": (1, 1)}
    assert stats["stamps"]["mixes_sim_pilots"] is True
    text = judge_agreement._render(collected, stats)
    assert "NOTE: mixes sim pilots" in text
    assert "[patched+ai] n=1  agree 1/1" in text
    assert "[stock] n=2  agree 1/2" in text


def test_judge_agreement_single_pilot_prints_no_split(db):
    rid = record_iteration(Iteration(deck_id="d", deck_name="D", bracket=4), db_path=db)
    update_iteration_sim(rid, "kept", sim_report={"wins_a": 1}, db_path=db)
    update_iteration_judge(rid, "kept", {"order_flip": False}, db_path=db)
    collected = judge_agreement.collect(db)
    text = judge_agreement._render(
        collected, judge_agreement.analyze(collected["paired"]))
    assert "Per sim pilot" not in text and "NOTE: mixes" not in text


def test_margin_analysis_row_summary_flags_mixed_soak_rows():
    rows = [
        {"deck_b": "A v2 [B4].dck", "status": "done"},
        {"deck_b": "B v2 [B4].dck", "status": "done",
         "bracket_rules_as_of": "2026-12-14", "sim_pilot": "patched+ai"},
        {"test_deck": "C [B2].dck", "status": "done"},
    ]
    st = margin_analysis.row_stamp_summary(rows)
    assert st["mixed_brackets"] == [4]
    assert st["by_sim_pilot"] == {"unstamped": 2, "patched+ai": 1}
    assert len(st["notes"]) == 2
    # Rows from before the stamps alone are not "mixed": the report then
    # carries no extra key and stays byte-identical.
    assert margin_analysis.row_stamp_summary(rows[:1])["notes"] == []


def test_verdict_breakdown_route_reports_the_stamps(db, monkeypatch, tmp_path):
    pytest.importorskip("flask")
    from commander_builder.web.app import create_app

    _mixed_log(db, monkeypatch)
    app = create_app(deck_dir=tmp_path, knowledge_db=db)
    body = app.test_client().get("/api/verdict_breakdown?deck=deck").get_json()
    assert body["total_iterations"] == 4
    assert body["stamps"]["mixes_bracket_rules"] is True
    assert body["stamps"]["mixes_sim_pilots"] is True
    assert body["stamps"]["by_sim_pilot"] == {
        "unstamped": 2, "stock": 1, "patched+ai": 1}


@pytest.mark.parametrize("env, pilot", [
    ({"COMMANDER_BUILDER_FORGE_JAR": "x.jar",
      "COMMANDER_BUILDER_FORGE_AI": "engines, commander"},
     "patched+ai(commander,engines)"),   # fix names are stored sorted
    ({"COMMANDER_BUILDER_FORGE_JAR": "x.jar",
      "COMMANDER_BUILDER_FORGE_AI": "1",
      "COMMANDER_BUILDER_FORGE_AI_ONLY": "[USER]"},
     "patched+ai(only=[USER])"),
    ({"COMMANDER_BUILDER_FORGE_JAR": "x.jar",
      "COMMANDER_BUILDER_FORGE_AI": "off"}, "patched"),
    ({"COMMANDER_BUILDER_FORGE_AI": "engines"}, "patched+ai(engines)"),
])
def test_sim_pilot_names_a_partial_ai_setup(env, pilot):
    """A fix-name list or a seat filter is not 'every fix, every seat'."""
    assert ks.current_sim_pilot(env) == pilot
