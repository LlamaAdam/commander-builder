"""knowledge_log SQLite store tests.

Each test uses a tmp_path-scoped DB so they don't pollute the real history.
"""
import pytest

from commander_builder.knowledge_log import (
    SCHEMA_VERSION,
    Iteration,
    get_iteration,
    init_db,
    iterations_for_deck,
    pricing_series_for_deck,
    recent_iterations,
    record_iteration,
    set_milestone,
    stats_summary,
    update_iteration_sim,
    update_verdict,
    verdict_breakdown_for_deck,
)


@pytest.fixture
def db(tmp_path):
    p = tmp_path / "test_knowledge_log.sqlite"
    init_db(p)
    return p


def test_init_db_creates_schema(db):
    # Re-running init is idempotent.
    init_db(db)
    init_db(db)
    summary = stats_summary(db_path=db)
    assert summary["total"] == 0


# ---------------------------------------------------------------------------
# update_iteration_sim -- folds A/B-sim outcome into a pending row
# ---------------------------------------------------------------------------

def test_update_iteration_sim_writes_verdict_and_sim_report(db):
    """One atomic UPDATE writes verdict + sim_report + win rates +
    margin together. The pending row becomes a finalized row after a
    successful A/B sim."""
    it = Iteration(
        deck_id="d", deck_name="d", bracket=3,
        audit_manifest={"added": [], "removed": []},
        verdict="pending",
    )
    new_id = record_iteration(it, db_path=db)

    update_iteration_sim(
        iteration_id=new_id,
        verdict="kept",
        sim_report={"wins_a": 1, "wins_b": 3, "games": 4},
        win_rate_old=0.25, win_rate_new=0.75, margin=2,
        notes="A/B sim: new won 3-1",
        db_path=db,
    )

    refreshed = get_iteration(new_id, db_path=db)
    assert refreshed.verdict == "kept"
    assert refreshed.win_rate_old == 0.25
    assert refreshed.win_rate_new == 0.75
    assert refreshed.margin == 2
    assert refreshed.sim_report["wins_b"] == 3
    assert refreshed.verdict_notes == "A/B sim: new won 3-1"


def test_update_iteration_sim_preserves_unset_columns(db):
    """When the sim only produces a verdict (e.g. status=skipped),
    ``sim_report`` / win_rate / margin args are None and the update
    leaves those columns at their pre-existing values rather than
    nulling them out."""
    it = Iteration(
        deck_id="d", deck_name="d", bracket=3,
        win_rate_old=0.4, win_rate_new=0.6, margin=2,
        verdict="pending",
    )
    new_id = record_iteration(it, db_path=db)

    update_iteration_sim(
        iteration_id=new_id,
        verdict="pending",
        notes="sim skipped: no fillers",
        db_path=db,
        # sim_report / win_rate / margin omitted
    )
    refreshed = get_iteration(new_id, db_path=db)
    assert refreshed.verdict == "pending"
    # Original values preserved -- not overwritten with NULL.
    assert refreshed.win_rate_old == 0.4
    assert refreshed.win_rate_new == 0.6
    assert refreshed.margin == 2


def test_update_iteration_sim_rejects_invalid_verdict(db):
    """Same whitelist as update_verdict -- prevents arbitrary strings
    from polluting the column."""
    it = Iteration(
        deck_id="d", deck_name="d", bracket=3, verdict="pending",
    )
    new_id = record_iteration(it, db_path=db)
    with pytest.raises(ValueError, match="verdict must be"):
        update_iteration_sim(
            iteration_id=new_id, verdict="BANANA", db_path=db,
        )


def test_record_and_get_iteration(db):
    it = Iteration(
        deck_id="abc-XYZ",
        deck_name="Test Deck",
        bracket=3,
        audit_version="v3",
        audit_manifest={"added": ["Sol Ring"], "removed": ["Mind Stone"]},
        win_rate_old=0.4,
        win_rate_new=0.55,
        margin=3,
        deck_snapshot="[Main]\n1 Sol Ring",
    )
    new_id = record_iteration(it, db_path=db)
    assert new_id > 0
    assert it.id == new_id

    fetched = get_iteration(new_id, db_path=db)
    assert fetched is not None
    assert fetched.deck_name == "Test Deck"
    assert fetched.audit_manifest == {"added": ["Sol Ring"], "removed": ["Mind Stone"]}
    assert fetched.win_rate_old == 0.4
    assert fetched.win_rate_new == 0.55


def test_iterations_for_deck_returns_oldest_first(db):
    for i in range(3):
        record_iteration(
            Iteration(deck_id="same-deck", deck_name=f"v{i}", bracket=3),
            db_path=db,
        )
    record_iteration(
        Iteration(deck_id="other-deck", deck_name="other", bracket=4),
        db_path=db,
    )

    same = iterations_for_deck("same-deck", db_path=db)
    assert [it.deck_name for it in same] == ["v0", "v1", "v2"]
    other = iterations_for_deck("other-deck", db_path=db)
    assert len(other) == 1


def test_recent_iterations_returns_newest_first(db):
    for i in range(5):
        record_iteration(
            Iteration(deck_id=f"deck-{i}", deck_name=f"d{i}", bracket=3),
            db_path=db,
        )
    recent = recent_iterations(limit=3, db_path=db)
    assert [it.deck_name for it in recent] == ["d4", "d3", "d2"]


def test_update_verdict_persists(db):
    it = Iteration(deck_id="d", deck_name="Test", bracket=3)
    new_id = record_iteration(it, db_path=db)
    update_verdict(new_id, "kept", "win rate +12% over 20 games", db_path=db)

    fetched = get_iteration(new_id, db_path=db)
    assert fetched.verdict == "kept"
    assert fetched.verdict_notes == "win rate +12% over 20 games"


def test_update_verdict_rejects_invalid_value(db):
    it = Iteration(deck_id="d", deck_name="Test", bracket=3)
    new_id = record_iteration(it, db_path=db)
    with pytest.raises(ValueError):
        update_verdict(new_id, "garbage", db_path=db)


def test_default_verdict_is_pending(db):
    it = Iteration(deck_id="d", deck_name="Test", bracket=3)
    new_id = record_iteration(it, db_path=db)
    fetched = get_iteration(new_id, db_path=db)
    assert fetched.verdict == "pending"


def test_stats_summary_counts_each_verdict(db):
    for _ in range(2):
        rid = record_iteration(Iteration(deck_id="d", deck_name="x", bracket=3), db_path=db)
        update_verdict(rid, "kept", db_path=db)
    rid = record_iteration(Iteration(deck_id="d", deck_name="x", bracket=3), db_path=db)
    update_verdict(rid, "reverted", db_path=db)
    record_iteration(Iteration(deck_id="d2", deck_name="x", bracket=3), db_path=db)  # pending

    s = stats_summary(db_path=db)
    assert s["total"] == 4
    assert s["kept"] == 2
    assert s["reverted"] == 1
    assert s["pending"] == 1
    assert s["unique_decks"] == 2


def test_get_iteration_returns_none_for_missing(db):
    assert get_iteration(99999, db_path=db) is None


def test_iteration_round_trips_complex_manifest(db):
    manifest = {
        "added": ["Foo", "Bar"],
        "removed": ["Baz"],
        "rationale": "Tightened removal package; replaced redundant counterspell",
        "step_4_5_sweep_catches": ["Quux"],
    }
    sim_report = {
        "old_wins": 4, "new_wins": 7, "draws": 9, "total_games": 20,
        "card_diff": {"added": ["Foo", "Bar"], "removed": ["Baz"]},
    }
    rid = record_iteration(
        Iteration(
            deck_id="round-trip-test",
            deck_name="RT Deck",
            bracket=4,
            audit_manifest=manifest,
            sim_report=sim_report,
        ),
        db_path=db,
    )
    fetched = get_iteration(rid, db_path=db)
    assert fetched.audit_manifest == manifest
    assert fetched.sim_report == sim_report


def test_parent_id_chain(db):
    """A v2 iteration points back to its v1 parent. Used by Phase 3 to
    reconstruct the full lineage of each deck for training data."""
    v1_id = record_iteration(
        Iteration(deck_id="lineage", deck_name="v1", bracket=3),
        db_path=db,
    )
    v2_id = record_iteration(
        Iteration(deck_id="lineage", deck_name="v2", bracket=3, parent_id=v1_id),
        db_path=db,
    )
    fetched = get_iteration(v2_id, db_path=db)
    assert fetched.parent_id == v1_id


# --- migrate_legacy_deck_ids -----------------------------------------------

def test_migrate_legacy_deck_ids_updates_filename_style_rows(db):
    """GAP-024: rows with deck_id like '[USER] Foo [B3].dck' should be
    rewritten to use the publicId from the snapshot's Moxfield= line."""
    from commander_builder.knowledge_log import migrate_legacy_deck_ids
    snapshot = (
        "[metadata]\n"
        "Name=Foo\n"
        "Moxfield=abc-XYZ\n"
        "[Commander]\n1 Test\n"
    )
    rid = record_iteration(
        Iteration(
            deck_id="[USER] Foo [B3].dck",  # legacy filename-style id
            deck_name="[USER] Foo [B3].dck",
            bracket=3,
            deck_snapshot=snapshot,
        ),
        db_path=db,
    )
    result = migrate_legacy_deck_ids(db_path=db)
    assert result["scanned"] == 1
    assert result["updated"] == 1
    assert result["details"][0]["new_deck_id"] == "abc-XYZ"

    fetched = get_iteration(rid, db_path=db)
    assert fetched.deck_id == "abc-XYZ"


def test_migrate_dry_run_reports_without_writing(db):
    from commander_builder.knowledge_log import migrate_legacy_deck_ids
    rid = record_iteration(
        Iteration(
            deck_id="[USER] Foo [B3].dck",
            deck_name="x",
            bracket=3,
            deck_snapshot="[metadata]\nMoxfield=abc-XYZ\n[Main]\n1 X",
        ),
        db_path=db,
    )
    result = migrate_legacy_deck_ids(db_path=db, dry_run=True)
    assert result["dry_run"] is True
    assert result["would_update"] == 1
    assert result["updated"] == 0  # no actual writes

    # Row unchanged on disk.
    assert get_iteration(rid, db_path=db).deck_id == "[USER] Foo [B3].dck"


def test_migrate_skips_rows_without_moxfield_metadata(db):
    from commander_builder.knowledge_log import migrate_legacy_deck_ids
    rid = record_iteration(
        Iteration(
            deck_id="[USER] Old Deck [B3].dck",
            deck_name="x",
            bracket=3,
            deck_snapshot="[Commander]\n1 Test\n",  # No Moxfield= line
        ),
        db_path=db,
    )
    result = migrate_legacy_deck_ids(db_path=db)
    assert result["updated"] == 0
    assert len(result["skipped"]) == 1
    assert "no Moxfield" in result["skipped"][0]["reason"]
    assert get_iteration(rid, db_path=db).deck_id == "[USER] Old Deck [B3].dck"


def test_migrate_leaves_already_migrated_rows_alone(db):
    """Rows whose deck_id is already a publicId (no `.dck` suffix) shouldn't
    be touched."""
    from commander_builder.knowledge_log import migrate_legacy_deck_ids
    record_iteration(
        Iteration(
            deck_id="abc-123",  # already publicId-style
            deck_name="x",
            bracket=3,
            deck_snapshot="Moxfield=def-456",
        ),
        db_path=db,
    )
    result = migrate_legacy_deck_ids(db_path=db)
    assert result["updated"] == 0
    assert result["details"] == []


# ---------------------------------------------------------------------------
# verdict_breakdown_for_deck — per-audit-version verdict ratios
# ---------------------------------------------------------------------------
# Backlog item #6: when the user has ≥5 iterations for a deck, the UI
# should show "kept verdict in 4/5 v3 swaps, kept in 2/3 v4 swaps."
# Group iterations by audit_version, count each verdict per group.


def test_verdict_breakdown_empty_deck_returns_empty(db):
    """No iterations → empty dict, not an error."""
    out = verdict_breakdown_for_deck("never-saved", db_path=db)
    assert out == {}


def test_verdict_breakdown_groups_by_audit_version(db):
    """Two audit versions, mixed verdicts. Each group reports its own
    {kept, reverted, neutral, pending, total}."""
    for _ in range(4):
        record_iteration(
            Iteration(deck_id="d1", deck_name="d1", bracket=3,
                      audit_version="v3", verdict="kept"),
            db_path=db,
        )
    record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3,
                  audit_version="v3", verdict="reverted"),
        db_path=db,
    )
    for _ in range(2):
        record_iteration(
            Iteration(deck_id="d1", deck_name="d1", bracket=3,
                      audit_version="v4", verdict="kept"),
            db_path=db,
        )
    record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3,
                  audit_version="v4", verdict="reverted"),
        db_path=db,
    )

    out = verdict_breakdown_for_deck("d1", db_path=db)
    assert out["v3"]["kept"] == 4
    assert out["v3"]["reverted"] == 1
    assert out["v3"]["total"] == 5
    assert out["v4"]["kept"] == 2
    assert out["v4"]["reverted"] == 1
    assert out["v4"]["total"] == 3


def test_verdict_breakdown_unknown_audit_version_bucketed_as_unknown(db):
    """A row with NULL audit_version (legacy import, missing manifest)
    gets bucketed as 'unknown' instead of crashing the report."""
    record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3,
                  audit_version=None, verdict="kept"),
        db_path=db,
    )
    out = verdict_breakdown_for_deck("d1", db_path=db)
    assert "unknown" in out
    assert out["unknown"]["kept"] == 1


def test_verdict_breakdown_scoped_to_one_deck(db):
    """Iterations under a different deck_id don't leak into the report."""
    record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3,
                  audit_version="v3", verdict="kept"),
        db_path=db,
    )
    record_iteration(
        Iteration(deck_id="d2", deck_name="d2", bracket=3,
                  audit_version="v3", verdict="reverted"),
        db_path=db,
    )
    out = verdict_breakdown_for_deck("d1", db_path=db)
    assert out["v3"]["kept"] == 1
    assert out["v3"]["reverted"] == 0  # d2's row excluded


# --- R2-P19: the breakdown must not pool verdicts across eras --------------
#
# knowledge_log's own schema docstring: "any pooled analysis must bucket
# rows by measurement_era". This function used to SELECT verdict alone —
# an era-1 'kept' (seat-attribution artifact), an era-3 'kept'
# (|margin| >= 4) and an era-4 'kept' (significant binomial test) all
# landed in one pile and were served to the dashboard as a "kept rate".

def test_verdict_breakdown_splits_counts_by_measurement_era(db):
    for era, verdict in [(1, "kept"), (3, "kept"), (4, "kept"),
                         (4, "reverted")]:
        record_iteration(
            Iteration(deck_id="d1", deck_name="d1", bracket=3,
                      audit_version="v3", verdict=verdict,
                      measurement_era=era),
            db_path=db,
        )
    out = verdict_breakdown_for_deck("d1", db_path=db)

    # Flat totals unchanged (back-compat with the dashboard's pills).
    assert out["v3"]["kept"] == 3
    assert out["v3"]["total"] == 4
    # ...but the era split now travels with them.
    by_era = out["v3"]["by_era"]
    assert by_era["1"]["kept"] == 1 and by_era["1"]["total"] == 1
    assert by_era["3"]["kept"] == 1
    assert by_era["4"]["kept"] == 1 and by_era["4"]["reverted"] == 1
    assert by_era["4"]["total"] == 2


def test_verdict_breakdown_buckets_null_era_as_unknown(db):
    """An unclassifiable row (the 2026-05-21/22 fix session, the
    07-19/20 mixed-denominator window) must read as 'unknown', never be
    rounded into an era. Written with a real in-window timestamp so the
    v3 backfill leaves it NULL the way it does in production."""
    record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3,
                  audit_version="v3", verdict="kept",
                  created_at="2026-07-19T10:00:00+00:00"),
        db_path=db,
    )
    out = verdict_breakdown_for_deck("d1", db_path=db)
    assert out["v3"]["by_era"]["unknown"]["kept"] == 1


def test_verdict_breakdown_era_buckets_are_zero_padded(db):
    """Same KeyError-free contract the flat buckets have."""
    record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3,
                  audit_version="v3", verdict="kept", measurement_era=4),
        db_path=db,
    )
    bucket = verdict_breakdown_for_deck("d1", db_path=db)["v3"]["by_era"]["4"]
    for label in ("kept", "reverted", "neutral", "inconclusive", "pending"):
        assert label in bucket
    assert bucket["reverted"] == 0


# --- R2-P04 / R2-P06: second-writer semantics ------------------------------

def test_update_iteration_sim_appends_notes_when_asked(db):
    """A second writer (improve's replication confirm) must be able to
    ADD to the note without destroying the first writer's measurement."""
    iid = record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3,
                  verdict="kept", verdict_notes="A/B sim: old 15, new 30"),
        db_path=db,
    )
    update_iteration_sim(iteration_id=iid, verdict="kept",
                         notes="replication_confirmed: run 2 kept",
                         notes_append=True, db_path=db)
    notes = get_iteration(iid, db_path=db).verdict_notes
    assert "A/B sim: old 15, new 30" in notes
    assert "replication_confirmed: run 2 kept" in notes


def test_update_iteration_sim_replaces_notes_by_default(db):
    """Default stays REPLACE — the first writer owns the note."""
    iid = record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3,
                  verdict="pending", verdict_notes="old note"),
        db_path=db,
    )
    update_iteration_sim(iteration_id=iid, verdict="kept", notes="new note",
                         db_path=db)
    assert get_iteration(iid, db_path=db).verdict_notes == "new note"


def test_update_iteration_sim_append_on_a_blank_note_is_a_plain_set(db):
    iid = record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3, verdict="pending"),
        db_path=db,
    )
    update_iteration_sim(iteration_id=iid, verdict="kept", notes="first",
                         notes_append=True, db_path=db)
    assert get_iteration(iid, db_path=db).verdict_notes == "first"


def test_update_iteration_sim_merges_into_an_existing_sim_report(db):
    """The merge adds a key beside the measured record instead of
    replacing the blob the first writer stored."""
    iid = record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3, verdict="kept",
                  sim_report={"status": "done", "wins_a": 15, "wins_b": 30}),
        db_path=db,
    )
    update_iteration_sim(iteration_id=iid, verdict="kept",
                         sim_report_merge={"replication": {"ran": True}},
                         db_path=db)
    report = get_iteration(iid, db_path=db).sim_report
    assert report["wins_a"] == 15 and report["wins_b"] == 30
    assert report["replication"] == {"ran": True}


def test_update_iteration_sim_merge_on_a_row_with_no_sim_report(db):
    iid = record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3, verdict="pending"),
        db_path=db,
    )
    update_iteration_sim(iteration_id=iid, verdict="kept",
                         sim_report_merge={"verdict_params": {"margin": 1}},
                         db_path=db)
    assert get_iteration(iid, db_path=db).sim_report == {
        "verdict_params": {"margin": 1}}


def test_update_iteration_sim_merge_composes_with_a_fresh_sim_report(db):
    """When a caller passes BOTH, the merge lands on top of the fresh
    report — not on the stale stored one."""
    iid = record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3, verdict="pending",
                  sim_report={"stale": True}),
        db_path=db,
    )
    update_iteration_sim(iteration_id=iid, verdict="kept",
                         sim_report={"wins_a": 1},
                         sim_report_merge={"extra": 2}, db_path=db)
    report = get_iteration(iid, db_path=db).sim_report
    assert report == {"wins_a": 1, "extra": 2}


def test_verdict_provenance_records_the_parameters_used():
    from commander_builder.knowledge_log import verdict_provenance
    p = verdict_provenance(margin=6, alpha=0.05, min_decisive=20)
    assert p["margin"] == 6
    assert p["alpha"] == 0.05
    assert p["min_decisive"] == 20
    assert "binomial" in p["rule"]


def test_pricing_series_returns_empty_for_no_iterations(db):
    """No iterations → empty list. Caller renders 'no data' state."""
    assert pricing_series_for_deck("no-such-deck", db_path=db) == []


def test_pricing_series_extracts_from_audit_manifest_pricing(db):
    """Each iteration with audit_manifest.pricing.total_price_usd
    contributes a point ordered by iteration id (chronological)."""
    record_iteration(
        Iteration(
            deck_id="d1", deck_name="d1", bracket=3,
            audit_version="v3", verdict="pending",
            audit_manifest={"pricing": {
                "total_price_usd": 142.37,
                "captured_at": "2026-05-13T20:04:00+00:00",
            }},
        ),
        db_path=db,
    )
    record_iteration(
        Iteration(
            deck_id="d1", deck_name="d1", bracket=3,
            audit_version="v3", verdict="kept",
            audit_manifest={"pricing": {
                "total_price_usd": 95.00,
                "captured_at": "2026-05-14T20:04:00+00:00",
            }},
        ),
        db_path=db,
    )
    series = pricing_series_for_deck("d1", db_path=db)
    assert len(series) == 2
    assert series[0]["total_price_usd"] == 142.37
    assert series[0]["captured_at"] == "2026-05-13T20:04:00+00:00"
    assert series[1]["total_price_usd"] == 95.00
    # Each point also carries iteration_id so the UI can link back to
    # the row for inspection.
    assert isinstance(series[0]["iteration_id"], int)


def test_pricing_series_skips_iterations_without_pricing(db):
    """An iteration with no audit_manifest or no pricing block doesn't
    contribute a point — the chart only shows data points we actually
    captured."""
    record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3,
                  audit_manifest=None),  # no manifest
        db_path=db,
    )
    record_iteration(
        Iteration(
            deck_id="d1", deck_name="d1", bracket=3,
            audit_manifest={"added": [], "removed": []},  # no pricing key
        ),
        db_path=db,
    )
    record_iteration(
        Iteration(
            deck_id="d1", deck_name="d1", bracket=3,
            audit_manifest={"pricing": {
                "total_price_usd": 50.0,
                "captured_at": "2026-05-15T00:00:00+00:00",
            }},
        ),
        db_path=db,
    )
    series = pricing_series_for_deck("d1", db_path=db)
    assert len(series) == 1
    assert series[0]["total_price_usd"] == 50.0


def test_pricing_series_scoped_to_one_deck(db):
    """Other decks' pricing data must not leak into this deck's series."""
    record_iteration(
        Iteration(
            deck_id="d1", deck_name="d1", bracket=3,
            audit_manifest={"pricing": {
                "total_price_usd": 100.0,
                "captured_at": "2026-05-13T00:00:00+00:00",
            }},
        ),
        db_path=db,
    )
    record_iteration(
        Iteration(
            deck_id="d2", deck_name="d2", bracket=3,
            audit_manifest={"pricing": {
                "total_price_usd": 999.0,
                "captured_at": "2026-05-13T00:00:00+00:00",
            }},
        ),
        db_path=db,
    )
    series = pricing_series_for_deck("d1", db_path=db)
    assert len(series) == 1
    assert series[0]["total_price_usd"] == 100.0


def test_verdict_breakdown_includes_all_verdicts_zeroed(db):
    """Every group reports counts for all four verdicts (zero-padded)
    so the UI doesn't have to guard against KeyError when displaying
    'kept / reverted / neutral / pending'."""
    record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3,
                  audit_version="v3", verdict="kept"),
        db_path=db,
    )
    out = verdict_breakdown_for_deck("d1", db_path=db)
    bucket = out["v3"]
    assert bucket["kept"] == 1
    assert bucket["reverted"] == 0
    assert bucket["neutral"] == 0
    assert bucket["inconclusive"] == 0
    assert bucket["pending"] == 0
    assert bucket["total"] == 1


def test_update_verdict_accepts_inconclusive(db):
    """'inconclusive' (low-N gate from _verdict_from_ab) is a valid verdict."""
    record_iteration(
        Iteration(deck_id="d1", deck_name="d1", bracket=3,
                  audit_version="v3", verdict="pending"),
        db_path=db,
    )
    it_id = recent_iterations(db_path=db)[0].id
    update_verdict(it_id, "inconclusive", db_path=db)  # must not raise
    assert recent_iterations(db_path=db)[0].verdict == "inconclusive"


# ---------------------------------------------------------------------------
# milestone column (schema v2 / AGENT_BACKLOG #012)
# ---------------------------------------------------------------------------

def _add_row(db, deck_id="d"):
    """Insert a minimal iteration row and return its id."""
    it = Iteration(
        deck_id=deck_id, deck_name=deck_id, bracket=3,
        verdict="pending",
    )
    return record_iteration(it, db_path=db)


def test_set_milestone_writes_label(db):
    """Happy path: set_milestone tags an existing iteration with
    the given label, readable on the next get_iteration."""
    it_id = _add_row(db)
    set_milestone(it_id, "baseline", db_path=db)
    row = get_iteration(it_id, db_path=db)
    assert row.milestone == "baseline"


def test_set_milestone_truncates_long_labels(db):
    """Labels longer than 64 chars truncate silently — guards
    against accidental novella-length pastes from the UI."""
    it_id = _add_row(db)
    set_milestone(it_id, "x" * 200, db_path=db)
    row = get_iteration(it_id, db_path=db)
    assert row.milestone is not None
    assert len(row.milestone) == 64


def test_set_milestone_strips_whitespace(db):
    it_id = _add_row(db)
    set_milestone(it_id, "   spaced   ", db_path=db)
    row = get_iteration(it_id, db_path=db)
    assert row.milestone == "spaced"


def test_set_milestone_none_clears_label(db):
    """Passing None clears the milestone — the UI's "untag" action."""
    it_id = _add_row(db)
    set_milestone(it_id, "baseline", db_path=db)
    set_milestone(it_id, None, db_path=db)
    row = get_iteration(it_id, db_path=db)
    assert row.milestone is None


def test_set_milestone_empty_string_clears_label(db):
    """Whitespace-only labels also clear — same as passing None."""
    it_id = _add_row(db)
    set_milestone(it_id, "baseline", db_path=db)
    set_milestone(it_id, "   ", db_path=db)
    row = get_iteration(it_id, db_path=db)
    assert row.milestone is None


def test_set_milestone_unknown_id_is_silent(db):
    """Following the ``update_verdict`` fail-quiet pattern: an
    UPDATE against a missing id is a no-op, not an exception.
    The web layer relies on this for optimistic UI updates."""
    set_milestone(9_999_999, "anything", db_path=db)  # must not raise


def test_record_iteration_persists_milestone_via_dataclass(db):
    """If a caller constructs an Iteration with milestone preset,
    record_iteration persists it through the INSERT path."""
    it = Iteration(
        deck_id="x", deck_name="x", bracket=3,
        milestone="initial-snapshot",
    )
    new_id = record_iteration(it, db_path=db)
    row = get_iteration(new_id, db_path=db)
    assert row.milestone == "initial-snapshot"


def test_init_db_migrates_v1_to_v2_adds_milestone_column(tmp_path):
    """Pre-migration: create a v1-shaped database by hand (old
    schema without the milestone column + schema_version=1).
    Running init_db must add the column non-destructively and bump
    the recorded version."""
    import sqlite3
    p = tmp_path / "legacy_v1.sqlite"
    # Hand-build a v1 database.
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
            created_at TEXT NOT NULL, deck_snapshot TEXT
        );
        INSERT INTO schema_version (version) VALUES (1);
        INSERT INTO iterations (deck_id, deck_name, bracket, created_at, verdict)
        VALUES ('legacy', 'legacy', 3, '2026-01-01', 'kept');
    """)
    conn.commit()
    conn.close()

    # Run the migration via init_db.
    init_db(p)

    # Confirm: column added, existing row preserved, version bumped.
    conn = sqlite3.connect(p)
    conn.row_factory = sqlite3.Row
    cur = conn.execute("PRAGMA table_info(iterations)")
    cols = {r["name"] for r in cur.fetchall()}
    assert "milestone" in cols
    cur = conn.execute("SELECT * FROM iterations WHERE deck_id = 'legacy'")
    row = cur.fetchone()
    assert row["verdict"] == "kept"   # legacy row intact
    assert row["milestone"] is None   # new column NULL by default
    cur = conn.execute("SELECT version FROM schema_version")
    # Whatever the current schema version is — a v1 database is upgraded
    # all the way, not to some intermediate step.
    assert cur.fetchone()["version"] == SCHEMA_VERSION
    conn.close()


def test_init_db_migration_is_idempotent(tmp_path):
    """Running init_db twice on a freshly-migrated v2 database is
    a no-op — the migration's column-add is guarded by a pragma
    check, and the version update is a single-row update."""
    p = tmp_path / "idempotent.sqlite"
    init_db(p)
    init_db(p)  # second call should not raise
    it_id = _add_row(p)
    set_milestone(it_id, "still-works", db_path=p)
    row = get_iteration(it_id, db_path=p)
    assert row.milestone == "still-works"


# ---------------------------------------------------------------------------
# measurement_era column (schema v3, 2026-08-17)
# ---------------------------------------------------------------------------
# The log spans three mutually incompatible measurement conventions and
# nothing on a row said which one produced its numbers. Every new row is
# now stamped; historical rows are backfilled where the boundary is
# KNOWN and left NULL where it isn't (a NULL means "unknown", never a
# fourth era).

@pytest.mark.parametrize("created_at,row_id,expected", [
    # Era 1 — pre-seat-attribution. The DATE decides; ``id < 314``
    # (STATUS.md's boundary for the owner's log) only breaks the tie
    # inside the 2026-05-21/22 fix session or when there's no date.
    ("2026-03-01T00:00:00+00:00", 12, 1),
    ("2026-03-01T00:00:00+00:00", None, 1),
    ("2026-05-21T12:00:00+00:00", 12, 1),    # mid-session, pre-fix id
    ("2026-05-21T12:00:00+00:00", 400, 2),   # mid-session, post-fix id
    (None, 12, 1),                           # no date -> id boundary only
    # A low id does NOT make a recent row an artifact: ids restart at 1
    # in every fresh database, so the date has to win.
    ("2026-08-15T00:00:00+00:00", 1, 4),
    # Era 2 — seat-attributed, mixed win-rate denominators.
    ("2026-06-01T00:00:00+00:00", 400, 2),
    ("2026-07-18T23:59:59+00:00", None, 2),
    # Era 3 — head-to-head decisive denominator, margin-threshold verdicts.
    ("2026-07-20T00:00:00+00:00", 500, 3),
    ("2026-08-13T23:59:59+00:00", None, 3),
    # Era 4 — significance-based verdicts.
    ("2026-08-14T00:00:00+00:00", 900, 4),
    ("2026-09-01T12:00:00+00:00", None, 4),
    ("2026-12-25T23:59:59+00:00", None, 4),     # last day of credit scoring
    # Era 5: played-only scoring (finished games only).
    ("2026-12-26T00:00:00+00:00", None, 5),
    ("2026-12-28T12:00:00+00:00", 1200, 5),
    # Unknown — never guessed.
    (None, None, None),
    ("", None, None),
    (None, 400, None),                          # no date, id proves nothing
    ("2026-07-19T12:00:00+00:00", 450, None),   # the mixed-writer window
    ("2026-05-21T12:00:00+00:00", None, None),  # mid fix-session, no id
])
def test_measurement_era_for_boundaries(created_at, row_id, expected):
    from commander_builder.knowledge_log import measurement_era_for
    assert measurement_era_for(created_at, row_id) == expected


# --- R2-D5: the era-3/4 boundary is inspectable without being moved ------
#
# The 2026-08-14 significance change was a COMMIT, not a midnight
# cutover, so rows written that morning are stamped era 4 on a bare date
# rule. The override below exists ONLY so the backfill script's
# report-only mode can show the owner what a shifted boundary would
# reclassify, using this one function rather than a second copy of its
# rules.

def test_significance_start_override_reclassifies_only_the_boundary_day():
    from commander_builder.knowledge_log import measurement_era_for
    shifted = "2026-08-15"
    # The ambiguous day drops back to era 3 under the shifted boundary...
    assert measurement_era_for("2026-08-14T08:15:00+00:00", 900) == 4
    assert measurement_era_for("2026-08-14T08:15:00+00:00", 900,
                               significance_start=shifted) == 3
    # ...the day AFTER is era 4 either way...
    assert measurement_era_for("2026-08-15T09:00:00+00:00", 901,
                               significance_start=shifted) == 4
    # ...and the earlier boundaries are untouched by the override.
    assert measurement_era_for("2026-07-19T12:00:00+00:00", 450,
                               significance_start=shifted) is None
    assert measurement_era_for("2026-06-01T00:00:00+00:00", 400,
                               significance_start=shifted) == 2


def test_significance_start_defaults_to_the_shipped_constant():
    """The override is opt-in per call: nothing that WRITES a row may
    reach it, so a stored stamp can never come from a report."""
    from commander_builder.knowledge_log import (
        _SIGNIFICANCE_START, measurement_era_for,
    )
    assert _SIGNIFICANCE_START == "2026-08-14"
    assert measurement_era_for("2026-08-14T00:00:01+00:00", 900) == 4
    assert measurement_era_for(
        "2026-08-14T00:00:01+00:00", 900,
        significance_start=_SIGNIFICANCE_START) == 4


def test_recording_a_boundary_day_row_uses_the_shipped_boundary(db):
    """A live write stamps through the module constant, not an override."""
    from commander_builder.knowledge_log import (
        Iteration, get_iteration, record_iteration,
    )
    iid = record_iteration(Iteration(
        deck_id="d", deck_name="d", bracket=3,
        created_at="2026-08-14T08:15:00+00:00"), db_path=db)
    assert get_iteration(iid, db_path=db).measurement_era == 4


def test_played_only_rows_get_their_own_era_and_stored_stamps_stay(db):
    """Credit-scored rows (before 2026-12-26) and played-only rows must
    not share an era. The bump is additive: a row already stamped 4
    keeps 4 even when its date now reads as era 5."""
    from commander_builder.knowledge_log import (
        Iteration, get_iteration, init_db, record_iteration,
    )
    before = record_iteration(Iteration(
        deck_id="d", deck_name="d", bracket=3,
        created_at="2026-12-20T10:00:00+00:00"), db_path=db)
    after = record_iteration(Iteration(
        deck_id="d", deck_name="d", bracket=3,
        created_at="2026-12-27T10:00:00+00:00"), db_path=db)
    stored = record_iteration(Iteration(
        deck_id="d", deck_name="d", bracket=3, measurement_era=4,
        created_at="2026-12-27T11:00:00+00:00"), db_path=db)
    init_db(db)                      # the backfill only fills NULL eras
    eras = [get_iteration(i, db_path=db).measurement_era
            for i in (before, after, stored)]
    assert eras == [4, 5, 4]


# --- Era 6 (owner decision 2027-01-01): seat-position results -------------

def test_era_6_starts_on_2027_01_01_and_is_the_comparable_era():
    from commander_builder import knowledge_log as kl
    assert kl.measurement_era_for("2026-12-31T23:59:59+00:00") == 5
    assert kl.measurement_era_for("2027-01-01T00:00:00+00:00") == 6
    assert kl.measurement_era_for("2027-06-01T00:00:00+00:00") == 6
    assert kl.CURRENT_MEASUREMENT_ERA == 6
    assert kl.MIN_COMPARABLE_VERDICT_ERA == 6
    text = kl.MEASUREMENT_ERAS[6]
    assert "2027-01-01" in text
    for changed in ("SEAT POSITION", "40 life", "crashes inside Forge",
                    "true draws"):
        assert changed in text
    assert text.isascii()


def test_era_6_bump_never_rewrites_a_stored_stamp(db):
    """Old rows stay stored with the stamp they were written under: a row
    stamped 5 on a date that now reads as era 6 keeps 5, and no row is
    lost by re-running the migration."""
    from commander_builder.knowledge_log import (
        Iteration, all_iterations, get_iteration, init_db, record_iteration,
    )
    old = record_iteration(Iteration(
        deck_id="d", deck_name="d", bracket=3,
        created_at="2026-12-30T10:00:00+00:00"), db_path=db)
    new = record_iteration(Iteration(
        deck_id="d", deck_name="d", bracket=3,
        created_at="2027-01-02T10:00:00+00:00"), db_path=db)
    stored = record_iteration(Iteration(
        deck_id="d", deck_name="d", bracket=3, measurement_era=5,
        created_at="2027-01-01T08:00:00+00:00"), db_path=db)
    init_db(db)
    eras = [get_iteration(i, db_path=db).measurement_era
            for i in (old, new, stored)]
    assert eras == [5, 6, 5]
    assert len(all_iterations(db_path=db)) == 3


@pytest.mark.parametrize("mode", ["credit", "no_timeout_wins"])
def test_credit_scored_row_is_not_stamped_the_comparable_era(
    db, monkeypatch, mode,
):
    """A run scored with credited wins is stamped CREDIT_SCORED_ERA (4),
    never the comparable era; the default mode stamps the comparable
    era."""
    from commander_builder import knowledge_log as kl
    plain = kl.record_iteration(kl.Iteration(
        deck_id="d", deck_name="d", bracket=3), db_path=db)
    monkeypatch.setenv("COMMANDER_BUILDER_NO_RESULT_SCORING", mode)
    credited = kl.record_iteration(kl.Iteration(
        deck_id="d", deck_name="d", bracket=3), db_path=db)
    assert kl.get_iteration(plain, db_path=db).measurement_era == 6
    row = kl.get_iteration(credited, db_path=db)
    assert row.measurement_era == kl.CREDIT_SCORED_ERA == 4
    assert row.measurement_era < kl.MIN_COMPARABLE_VERDICT_ERA


def test_unreadable_scoring_mode_never_reaches_the_comparable_era(
    db, monkeypatch,
):
    from commander_builder import knowledge_log as kl
    monkeypatch.setenv("COMMANDER_BUILDER_NO_RESULT_SCORING", "bogus")
    iid = kl.record_iteration(kl.Iteration(
        deck_id="d", deck_name="d", bracket=3), db_path=db)
    assert kl.get_iteration(iid, db_path=db).measurement_era == 4


def test_credit_scoring_leaves_an_older_dated_row_on_its_own_era(
    db, monkeypatch,
):
    """Only the comparable era is withheld; a backdated row keeps the
    era of its date."""
    from commander_builder import knowledge_log as kl
    monkeypatch.setenv("COMMANDER_BUILDER_NO_RESULT_SCORING", "credit")
    iid = kl.record_iteration(kl.Iteration(
        deck_id="d", deck_name="d", bracket=3,
        created_at="2026-08-01T00:00:00+00:00"), db_path=db)
    assert kl.get_iteration(iid, db_path=db).measurement_era == 3


def test_folding_a_credit_scored_sim_moves_the_stamp_off_the_comparable_era(
    db, monkeypatch,
):
    """A pending row is stamped before anything is measured. When the sim
    folded into it is credit-scored the stamp drops to CREDIT_SCORED_ERA;
    a played-only fold leaves it alone, and so does any older stamp."""
    from commander_builder import knowledge_log as kl
    a = kl.record_iteration(kl.Iteration(
        deck_id="d", deck_name="d", bracket=3), db_path=db)
    b = kl.record_iteration(kl.Iteration(
        deck_id="d", deck_name="d", bracket=3), db_path=db)
    c = kl.record_iteration(kl.Iteration(
        deck_id="d", deck_name="d", bracket=3, measurement_era=3),
        db_path=db)
    kl.update_iteration_sim(a, "kept", sim_report={"games": 40}, db_path=db)
    monkeypatch.setenv("COMMANDER_BUILDER_NO_RESULT_SCORING", "credit")
    kl.update_iteration_sim(b, "kept", sim_report={"games": 40}, db_path=db)
    kl.update_iteration_sim(c, "kept", sim_report={"games": 40}, db_path=db)
    eras = [kl.get_iteration(i, db_path=db).measurement_era
            for i in (a, b, c)]
    assert eras == [6, 4, 3]


def test_measurement_eras_mapping_documents_every_stamped_value():
    from commander_builder.knowledge_log import (
        CURRENT_MEASUREMENT_ERA,
        MEASUREMENT_ERAS,
    )
    assert set(MEASUREMENT_ERAS) == {1, 2, 3, 4, 5, 6}
    assert CURRENT_MEASUREMENT_ERA in MEASUREMENT_ERAS
    assert all(v.strip() for v in MEASUREMENT_ERAS.values())


def test_record_iteration_stamps_the_current_era(db):
    from commander_builder.knowledge_log import CURRENT_MEASUREMENT_ERA
    row = get_iteration(_add_row(db), db_path=db)
    assert row.measurement_era == CURRENT_MEASUREMENT_ERA


def test_record_iteration_classifies_a_backdated_row_by_its_timestamp(db):
    """A row carrying an older created_at (a merge/import fold) is
    stamped from ITS OWN measurement date, not from today."""
    it_id = record_iteration(
        Iteration(
            deck_id="old", deck_name="old", bracket=3,
            created_at="2026-08-01T00:00:00+00:00",
        ),
        db_path=db,
    )
    assert get_iteration(it_id, db_path=db).measurement_era == 3


def test_record_iteration_leaves_an_unclassifiable_row_null(db):
    """The 2026-07-19/20 window is a MIXED population by writer — NULL
    is the honest answer, not a rounded-off era."""
    it_id = record_iteration(
        Iteration(
            deck_id="mixed", deck_name="mixed", bracket=3,
            created_at="2026-07-19T08:00:00+00:00",
        ),
        db_path=db,
    )
    # And it STAYS None: the migration's backfill re-scans NULL rows on
    # every init_db, and must not label this row era 1 just because a
    # fresh database handed it a low id.
    init_db(db)
    assert get_iteration(it_id, db_path=db).measurement_era is None


def test_record_iteration_honors_an_explicit_era(db):
    it_id = record_iteration(
        Iteration(
            deck_id="x", deck_name="x", bracket=3, measurement_era=2,
        ),
        db_path=db,
    )
    assert get_iteration(it_id, db_path=db).measurement_era == 2


def _legacy_v2_db(tmp_path, rows):
    """Hand-build a v2 database (milestone, no measurement_era) holding
    ``rows`` of (id, created_at)."""
    import sqlite3
    p = tmp_path / "legacy_v2.sqlite"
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
            created_at TEXT NOT NULL, deck_snapshot TEXT, milestone TEXT
        );
        INSERT INTO schema_version (version) VALUES (2);
    """)
    for row_id, created_at in rows:
        conn.execute(
            "INSERT INTO iterations (id, deck_id, deck_name, bracket, "
            "created_at, verdict, margin) VALUES (?, ?, ?, 3, ?, 'kept', 4)",
            (row_id, f"deck{row_id}", f"deck{row_id}", created_at),
        )
    conn.commit()
    conn.close()
    return p


def test_migration_v2_to_v3_backfills_known_eras_only(tmp_path):
    """The backfill classifies by id/date where the boundary is known
    and leaves the rest NULL. It must not touch any other column."""
    import sqlite3
    p = _legacy_v2_db(tmp_path, [
        (12, "2026-04-01T00:00:00+00:00"),    # id < 314 -> era 1
        (400, "2026-06-15T00:00:00+00:00"),   # era 2
        (450, "2026-07-19T09:00:00+00:00"),   # mixed window -> unknown
        (500, "2026-07-25T00:00:00+00:00"),   # era 3
        (900, "2026-08-15T00:00:00+00:00"),   # era 4
    ])
    init_db(p)

    conn = sqlite3.connect(p)
    conn.row_factory = sqlite3.Row
    cur = conn.execute(
        "SELECT id, measurement_era, verdict, margin FROM iterations "
        "ORDER BY id"
    )
    rows = {r["id"]: r for r in cur.fetchall()}
    assert rows[12]["measurement_era"] == 1
    assert rows[400]["measurement_era"] == 2
    assert rows[450]["measurement_era"] is None
    assert rows[500]["measurement_era"] == 3
    assert rows[900]["measurement_era"] == 4
    # Nothing else was reprocessed.
    assert all(r["verdict"] == "kept" and r["margin"] == 4
               for r in rows.values())
    cur = conn.execute("SELECT version FROM schema_version")
    assert cur.fetchone()["version"] == SCHEMA_VERSION
    conn.close()


def test_migration_v2_to_v3_is_idempotent_and_preserves_stamps(tmp_path):
    """Re-running init_db doesn't re-classify: a row whose era was set
    (by the first pass, or by hand) keeps it, and the still-unknown row
    stays NULL rather than drifting into an era."""
    import sqlite3
    p = _legacy_v2_db(tmp_path, [
        (400, "2026-06-15T00:00:00+00:00"),
        (450, "2026-07-19T09:00:00+00:00"),
    ])
    init_db(p)
    conn = sqlite3.connect(p)
    conn.execute("UPDATE iterations SET measurement_era = 9 WHERE id = 400")
    conn.commit()
    conn.close()

    init_db(p)
    init_db(p)

    conn = sqlite3.connect(p)
    conn.row_factory = sqlite3.Row
    cur = conn.execute("SELECT id, measurement_era FROM iterations")
    rows = {r["id"]: r["measurement_era"] for r in cur.fetchall()}
    assert rows[400] == 9      # a set value is never rewritten
    assert rows[450] is None
    conn.close()


def test_from_row_tolerates_a_pre_v3_row(tmp_path):
    """A Row out of a database the migration hasn't touched has no
    measurement_era key — reads must degrade to None, not IndexError
    (the same legacy guard milestone carries)."""
    import sqlite3
    p = _legacy_v2_db(tmp_path, [(400, "2026-06-15T00:00:00+00:00")])
    conn = sqlite3.connect(p)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM iterations WHERE id = 400").fetchone()
    conn.close()
    assert Iteration.from_row(row).measurement_era is None


# --- decisive_win_rate — the one win-rate convention (2026-07-19) -----------


def test_decisive_win_rate_is_wins_over_decisive_rounded_4():
    """Canonical convention every win_rate_old/new writer routes through:
    wins / decisive, 4-decimal rounding."""
    from commander_builder.knowledge_log import decisive_win_rate
    assert decisive_win_rate(8, 18) == round(8 / 18, 4)
    assert decisive_win_rate(0, 18) == 0.0     # a real observed 0-for-18
    assert decisive_win_rate(18, 18) == 1.0


def test_decisive_win_rate_returns_none_on_zero_decisive():
    """decisive <= 0 means nothing was measured — NULL, never a fabricated
    0.0 that would read as an observed 'never wins'."""
    from commander_builder.knowledge_log import decisive_win_rate
    assert decisive_win_rate(0, 0) is None
    assert decisive_win_rate(5, 0) is None     # defensive: bad caller math
    assert decisive_win_rate(0, -1) is None

# ---------------------------------------------------------------------------
# fp013_gate_progress -- "N / 1,000 high-confidence curator iterations"
# ---------------------------------------------------------------------------
#
# FP-013 (project-tuned LLM) is parked until the live knowledge_log holds
# ~1,000 high-confidence curator iterations: rows carrying the full
# (audit manifest, curator decision, >=40-game sim verdict) triple. This
# counter is the gate tracker the fp013-scope memo asked for.

def _gate_progress(**kwargs):
    # Imported lazily so a missing symbol fails these tests, not collection.
    from commander_builder.knowledge_log import fp013_gate_progress
    return fp013_gate_progress(**kwargs)


def _gate_row(db, *, manifest={"added": ["A"], "removed": ["B"]},
              verdict="kept", sim_report=None):
    it = Iteration(
        deck_id="d", deck_name="d", bracket=3,
        audit_manifest=manifest, verdict=verdict, sim_report=sim_report,
    )
    return record_iteration(it, db_path=db)


def test_fp013_gate_progress_empty_db(db):
    progress = _gate_progress(db_path=db)
    assert progress["count"] == 0
    assert progress["target"] == 1000
    assert progress["min_games"] == 40
    assert progress["pct"] == 0.0


def test_fp013_gate_progress_counts_only_high_confidence(db):
    # Qualifying: manifest + decided verdict + >=40-game sim.
    _gate_row(db, verdict="kept",
              sim_report={"wins_a": 10, "wins_b": 30, "games": 40})
    # Qualifying: ComparisonReport shape stores the count as total_games.
    _gate_row(db, verdict="neutral", sim_report={"total_games": 48})
    # NOT qualifying: verdict still pending.
    _gate_row(db, verdict="pending", sim_report={"games": 40})
    # NOT qualifying: low-game sim (the pre-2026-05-24 2-6 game era).
    _gate_row(db, verdict="kept", sim_report={"games": 5})
    # NOT qualifying: no audit manifest (label without the question).
    _gate_row(db, manifest=None, verdict="kept", sim_report={"games": 40})
    # NOT qualifying: no sim at all.
    _gate_row(db, verdict="kept", sim_report=None)

    progress = _gate_progress(db_path=db)
    assert progress["count"] == 2
    assert progress["pct"] == 0.2


def test_fp013_gate_progress_min_games_override(db):
    _gate_row(db, verdict="kept", sim_report={"games": 5})
    progress = _gate_progress(db_path=db, min_games=5)
    assert progress["count"] == 1
    assert progress["min_games"] == 5


# --- measurement-era floor (2026-08-17) ------------------------------------
#
# The triple's SHAPE was never the whole question. A row from before the
# seat-attribution fix can carry a manifest, a decided verdict and a
# 60-game sim report and still be worthless as training data, because its
# wins were credited to the wrong deck. The fine-tune learns the VERDICT,
# so the era that matters is the one that produced the LABEL.

def _era_row(db, era, *, games=40, verdict="kept"):
    it = Iteration(
        deck_id="d", deck_name="d", bracket=3,
        audit_manifest={"added": ["A"], "removed": ["B"]},
        verdict=verdict, sim_report={"games": games},
        measurement_era=era,
    )
    return record_iteration(it, db_path=db)


@pytest.mark.parametrize("era", [1, 2])
def test_fp013_gate_excludes_unrecoverable_eras(db, era):
    """Eras 1-2 are archive-only: era 1's wins are attributed to the
    wrong deck, era 2's rates aren't comparable across rows. They meet
    the triple and must still not count."""
    _era_row(db, era)
    progress = _gate_progress(db_path=db)
    assert progress["count"] == 0
    assert progress["excluded_by_era"] == 1
    assert progress["relabelable"] == 0


def test_fp013_gate_reports_era_3_as_relabelable_not_counted(db):
    """Era 3's measurement is sound but its verdicts came from the
    game-count-invariant |margin| >= 4. Not gate-quality as-is, and not
    lost either — re-scoring the stored sim report promotes it. It must
    be disclosed rather than silently dropped."""
    _era_row(db, 3)
    progress = _gate_progress(db_path=db)
    assert progress["count"] == 0
    assert progress["relabelable"] == 1
    assert progress["excluded_by_era"] == 0


def test_fp013_gate_counts_current_era(db):
    from commander_builder.knowledge_log import MIN_COMPARABLE_VERDICT_ERA
    _era_row(db, MIN_COMPARABLE_VERDICT_ERA)
    progress = _gate_progress(db_path=db)
    assert progress["count"] == 1
    assert progress["min_era"] == MIN_COMPARABLE_VERDICT_ERA == 6
    assert progress["relabelable"] == 0
    assert progress["excluded_by_era"] == 0


def test_fp013_training_floor_is_the_comparable_era():
    """Owner decision 2027-01-01: the training floor is derived from the
    comparable verdict era, so it cannot lag behind it again."""
    from commander_builder import knowledge_log as kl
    assert kl.FP013_MIN_TRAINING_ERA == kl.MIN_COMPARABLE_VERDICT_ERA


@pytest.mark.parametrize("era", [4, 5])
def test_fp013_gate_excludes_eras_below_the_comparable_one(db, era):
    """Eras 4 and 5 counted game results differently from era 6 (see
    MEASUREMENT_ERAS[6]); they stay stored and leave the gate count."""
    _era_row(db, era)
    progress = _gate_progress(db_path=db)
    assert progress["count"] == 0
    assert progress["excluded_by_era"] == 1
    assert progress["relabelable"] == 0


def test_fp013_gate_unstamped_row_fails_closed(db):
    """Unknown provenance is not evidence of good provenance.

    A NULL era can't be forced by blanking the column: every
    ``init_db`` re-runs the idempotent v3 backfill, which re-derives an
    era from ``created_at``. The rows this actually models are the ones
    the backfill *cannot* classify — here, a row measured on the
    2026-07-19 boundary, the mixed-writer day between the margin and
    decisive-denominator regimes, which ``measurement_era_for``
    deliberately refuses to guess at."""
    import sqlite3

    row_id = _era_row(db, 4)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE iterations SET measurement_era = NULL, "
            "created_at = '2026-07-19T12:00:00Z' WHERE id = ?",
            (row_id,),
        )
    progress = _gate_progress(db_path=db)
    assert progress["count"] == 0
    assert progress["excluded_by_era"] == 1


def test_fp013_gate_min_era_override_admits_relabelable(db):
    """An explicit floor lets an analysis opt into era-3 rows once it
    has re-scored them."""
    _era_row(db, 3)
    _era_row(db, 4)
    progress = _gate_progress(db_path=db, min_era=3)
    assert progress["count"] == 2
    assert progress["min_era"] == 3
    assert progress["relabelable"] == 0


def test_fp013_gate_era_floor_does_not_bypass_the_triple(db):
    """A current-era row still needs the manifest, the decided verdict
    and the game count — the era floor is an ADDITIONAL gate, not a
    replacement for the original three."""
    _era_row(db, 4, games=5)
    _era_row(db, 4, verdict="pending")
    progress = _gate_progress(db_path=db)
    assert progress["count"] == 0
    # Neither row reached the era check, so neither is reported as an
    # era exclusion — they failed earlier, for their own reasons.
    assert progress["excluded_by_era"] == 0
    assert progress["relabelable"] == 0


# --- R3 C-06 (2026-09-03): the era classifier fails CLOSED -----------------

@pytest.mark.parametrize("stamp", [
    "garbage", "Z", "2026-8-14T00:00:00", "08/14/2026", "2026-13-40T00:00:00",
    "14:32", "next tuesday",
])
def test_unparseable_timestamp_is_never_an_era(stamp):
    """The raw string used to be compared lexically, so anything sorting
    above '2026-08-14' ("garbage", "Z") landed in era 4 — the training
    era. An unparseable stamp is treated like a missing one: the id can
    still prove era 1 (archive-only), nothing can prove a later era."""
    from commander_builder.knowledge_log import measurement_era_for
    assert measurement_era_for(stamp, None) is None
    assert measurement_era_for(stamp, 900) is None
    assert measurement_era_for(stamp, 100) == 1


def test_iso_stamps_still_classify():
    from commander_builder.knowledge_log import measurement_era_for
    assert measurement_era_for("2026-08-14T10:00:00+00:00", 900) == 4
    assert measurement_era_for("2026-08-14", 900) == 4       # bare date
    assert measurement_era_for("2026-07-25 10:00:00", 500) == 3


# --- R3 C-14 (2026-09-03): one margin convention ---------------------------

def test_decisive_margin_is_null_when_no_game_was_decisive():
    from commander_builder.knowledge_log import decisive_margin
    assert decisive_margin(0, 0) is None
    assert decisive_margin(15, 30) == 15
    assert decisive_margin(30, 15) == -15
    assert decisive_margin(None, 3) == 3


# --- R3 S-3 (2026-09-03): two-row schema_version -----------------------------

def test_init_db_refuses_a_two_row_schema_version_table(tmp_path):
    """A hand-edited table used to die on a bare UNIQUE traceback from an
    unordered fetchone() + WHERE-less UPDATE."""
    import sqlite3
    from commander_builder.knowledge_log import init_db
    p = tmp_path / "two_rows.sqlite"
    init_db(p)
    conn = sqlite3.connect(p)
    conn.execute("INSERT INTO schema_version (version) VALUES (3)")
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeError, match="schema_version has 2 rows"):
        init_db(p)


def test_stats_summary_counts_inconclusive(db):
    """R4 A-09 (2026-09-16): the low-N label every writer emits (web era-4
    rule, auto-curate, commander-iterate since R3 C-01) gets its own
    bucket instead of hiding inside ``total``."""
    rid = record_iteration(Iteration(deck_id="d", deck_name="x", bracket=3), db_path=db)
    update_verdict(rid, "inconclusive", db_path=db)
    record_iteration(Iteration(deck_id="d", deck_name="x", bracket=3), db_path=db)
    s = stats_summary(db_path=db)
    assert s["inconclusive"] == 1
    assert s["pending"] == 1 and s["total"] == 2


# --- one connection per call (schema setup shares the caller's) -------------

def _count_connections(monkeypatch):
    import sqlite3
    from commander_builder import knowledge_log as kl
    real = sqlite3.connect
    opened = []

    def counting(*args, **kwargs):
        opened.append(args)
        return real(*args, **kwargs)
    monkeypatch.setattr(kl.sqlite3, "connect", counting)
    return opened


def test_a_read_and_a_write_each_open_one_connection(db, monkeypatch):
    """Schema setup runs on the connection that serves the call. Each
    call used to open two (init_db, then its own)."""
    opened = _count_connections(monkeypatch)
    rid = record_iteration(Iteration(deck_id="d", deck_name="x", bracket=3), db_path=db)
    assert len(opened) == 1
    assert get_iteration(rid, db_path=db).deck_id == "d"
    assert len(opened) == 2
    assert [it.id for it in recent_iterations(5, db_path=db)] == [rid]
    assert len(opened) == 3


def test_a_read_still_sets_up_a_database_that_does_not_exist_yet(tmp_path):
    """No init_db first: the read itself creates the file and the schema."""
    import sqlite3
    p = tmp_path / "fresh.sqlite"
    assert recent_iterations(5, db_path=p) == []
    with sqlite3.connect(p) as conn:
        assert conn.execute("SELECT version FROM schema_version").fetchall() \
            == [(SCHEMA_VERSION,)]


def test_a_read_still_classifies_a_row_whose_era_was_cleared_by_hand(db):
    """The era backfill runs on every call, not once per process: a row
    left NULL by hand is classified by the very next read."""
    import sqlite3
    rid = record_iteration(Iteration(deck_id="d", deck_name="x", bracket=3), db_path=db)
    stamped = get_iteration(rid, db_path=db).measurement_era
    assert stamped is not None
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE iterations SET measurement_era = NULL WHERE id = ?", (rid,))
    assert get_iteration(rid, db_path=db).measurement_era == stamped


def test_a_read_refuses_a_two_row_schema_version_table_like_init_db(db):
    import sqlite3
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO schema_version (version) VALUES (3)")
    with pytest.raises(RuntimeError, match="schema_version has 2 rows"):
        recent_iterations(5, db_path=db)



# --- round 5: transactions, busy timeout, concurrent schema upgrade --------

def _trace_statements(monkeypatch):
    """Record every SQL statement and whether a transaction was open when
    it ran, across all knowledge_log connections."""
    import sqlite3

    from commander_builder import knowledge_log as kl

    seen: list[tuple[str, bool]] = []
    real_connect = sqlite3.connect

    class Tracing(sqlite3.Connection):
        def execute(self, sql, *args):
            seen.append((" ".join(str(sql).split()), self.in_transaction))
            return super().execute(sql, *args)

    def connect(*args, **kwargs):
        kwargs["factory"] = Tracing
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(kl.sqlite3, "connect", connect)
    return seen


def test_update_iteration_sim_reads_inside_the_write_transaction(
        db, monkeypatch):
    """The append/merge read must hold the write lock: two second writers
    that both read before either wrote would lose one note."""
    iid = record_iteration(
        Iteration(deck_id="d", deck_name="D", bracket=3,
                  verdict_notes="first"), db_path=db)
    seen = _trace_statements(monkeypatch)

    update_iteration_sim(iteration_id=iid, verdict="kept", notes="second",
                         notes_append=True, db_path=db)

    selects = [(s, tx) for s, tx in seen
               if s.startswith("SELECT verdict_notes")]
    assert selects and all(tx for _, tx in selects)
    assert any(s.upper().startswith("BEGIN IMMEDIATE") for s, _ in seen)
    assert get_iteration(iid, db_path=db).verdict_notes == "first\nsecond"


def test_concurrent_note_appends_both_survive(db):
    """Two writers appending to one row at once: both notes are kept."""
    import threading

    iid = record_iteration(
        Iteration(deck_id="d", deck_name="D", bracket=3,
                  verdict_notes="base"), db_path=db)
    start = threading.Barrier(8)
    errors: list[BaseException] = []

    def writer(n):
        try:
            start.wait()
            update_iteration_sim(
                iteration_id=iid, verdict="kept", notes=f"note-{n}",
                notes_append=True, sim_report_merge={f"k{n}": n},
                db_path=db)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    row = get_iteration(iid, db_path=db)
    assert sorted(row.verdict_notes.split("\n")) == sorted(
        ["base"] + [f"note-{n}" for n in range(8)])
    assert row.sim_report == {f"k{n}": n for n in range(8)}


def test_busy_timeout_is_not_lowered_below_the_connect_timeout(db):
    """connect(timeout=30) already sets a 30 s busy handler; a later
    PRAGMA must not shorten it."""
    from commander_builder import knowledge_log as kl

    with kl._connect(db) as conn:
        waited_ms = conn.execute("PRAGMA busy_timeout").fetchone()[0]

    assert waited_ms == 30_000


@pytest.mark.parametrize("with_old_row", [True, False])
def test_schema_upgrade_tolerates_a_column_added_by_another_process(
        tmp_path, monkeypatch, with_old_row):
    """Two processes upgrading an old database at once: the loser of the
    check-then-ALTER race sees "duplicate column name" and must carry on,
    not fail its caller's write."""
    import sqlite3

    from commander_builder import knowledge_log as kl

    db = tmp_path / "old.sqlite"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE iterations (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "deck_id TEXT NOT NULL, deck_name TEXT NOT NULL, "
        "bracket INTEGER NOT NULL, parent_id INTEGER, audit_version TEXT, "
        "audit_manifest TEXT, sim_report TEXT, "
        "verdict TEXT NOT NULL DEFAULT 'pending', verdict_notes TEXT, "
        "win_rate_old REAL, win_rate_new REAL, margin INTEGER, "
        "created_at TEXT NOT NULL, deck_snapshot TEXT)")
    if with_old_row:
        # With a row to backfill, the era migration opens a write
        # transaction and the later ALTERs can no longer be raced; with
        # none, every ALTER (the stamp columns too) can be.
        conn.execute(
            "INSERT INTO iterations (deck_id, deck_name, bracket, "
            "created_at) VALUES ('d', 'D', 3, '2026-09-01T00:00:00+00:00')")
    conn.commit()
    conn.close()

    real_connect = sqlite3.connect
    raced: list[str] = []

    class Racing(sqlite3.Connection):
        """Every ALTER ... ADD COLUMN loses the race: another connection
        adds the same column first."""
        def execute(self, sql, *args):
            if (str(sql).lstrip().upper().startswith("ALTER TABLE")
                    and not self.in_transaction):
                raced.append(sql)
                other = real_connect(str(db))
                try:
                    other.execute(sql)
                    other.commit()
                finally:
                    other.close()
            return super().execute(sql, *args)

    def connect(*args, **kwargs):
        kwargs["factory"] = Racing
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(kl.sqlite3, "connect", connect)

    new_id = record_iteration(
        Iteration(deck_id="d2", deck_name="D2", bracket=3), db_path=db)

    monkeypatch.undo()
    rows = kl.all_iterations(db_path=db)
    expected = ["d", "d2"] if with_old_row else ["d2"]
    assert [r.deck_id for r in rows] == expected
    assert rows[-1].id == new_id
    assert len(raced) >= (2 if with_old_row else 6)
    cols = {r[1] for r in real_connect(str(db)).execute(
        "PRAGMA table_info(iterations)")}
    assert {"milestone", "measurement_era", "judge_verdict", "judge_report",
            "bracket_rules_as_of", "sim_pilot"} <= cols


def test_migrate_legacy_deck_ids_reads_inside_the_write_transaction(
        db, monkeypatch):
    from commander_builder.knowledge_log import migrate_legacy_deck_ids

    record_iteration(
        Iteration(deck_id="[USER] Foo [B3].dck", deck_name="Foo", bracket=3,
                  deck_snapshot="[metadata]\nMoxfield=abc123\n"),
        db_path=db)
    seen = _trace_statements(monkeypatch)

    assert migrate_legacy_deck_ids(db_path=db)["updated"] == 1

    selects = [(s, tx) for s, tx in seen
               if s.startswith("SELECT id, deck_id, deck_snapshot")]
    assert selects and all(tx for _, tx in selects)
