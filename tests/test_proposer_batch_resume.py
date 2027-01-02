"""A re-run of the same ``--batch`` does not curate its own earlier
outputs (review round 5, F12, 2026-12-31).

The decks are the owner's Hakbal lists
(``fixtures/hakbal_original_2026-12-27.dck`` / ``hakbal_v2_2026-12-27.dck``).
"""
from __future__ import annotations

from pathlib import Path

from commander_builder import proposer  # noqa: F401  (import order: proposer first)
from commander_builder import _proposer_cli as cli

FIX = Path(__file__).parent / "fixtures"
V1 = (FIX / "hakbal_original_2026-12-27.dck").read_text(encoding="utf-8")
V2 = (FIX / "hakbal_v2_2026-12-27.dck").read_text(encoding="utf-8")


def _trap(argv):  # pragma: no cover - the point is it never runs
    raise AssertionError(f"the pipeline ran for {argv[0]}")


def _record(path: Path, monkeypatch, force=False) -> dict:
    monkeypatch.setattr(cli, "auto_curate_main", _trap)
    return cli._process_one_deck(path, ["--batch", "x"], force, frozenset())


def test_second_batch_run_skips_the_base_and_its_earlier_output(
        tmp_path, monkeypatch):
    base = tmp_path / "[USER] Hakbal [B3].dck"
    v2 = tmp_path / "[USER] Hakbal v2 [B3].dck"
    base.write_text(V1, encoding="utf-8")
    v2.write_text(V2, encoding="utf-8")
    matched = cli._resolve_batch_glob(str(tmp_path / "[USER]*[B3].dck"))
    assert [p.name for p in matched] == [base.name, v2.name]
    records = [_record(p, monkeypatch) for p in matched]
    assert [r["status"] for r in records] == ["skipped", "skipped"]
    assert "a version of [USER] Hakbal [B3].dck" in records[1]["reason"]


def test_a_version_with_no_base_beside_it_is_a_deck_in_its_own_right(tmp_path):
    v2 = tmp_path / "[USER] Hakbal v2 [B3].dck"
    v2.write_text(V2, encoding="utf-8")
    assert cli._earlier_output_of(v2) is None
    assert not cli._already_versioned(v2)


def test_untagged_versions_are_recognised_too(tmp_path):
    base = tmp_path / "Hakbal.dck"
    v3 = tmp_path / "Hakbal v3.dck"
    base.write_text(V1, encoding="utf-8")
    v3.write_text(V2, encoding="utf-8")
    assert cli._earlier_output_of(v3) == base
    assert cli._earlier_output_of(base) is None


def test_force_still_curates_an_earlier_output(tmp_path, monkeypatch):
    base = tmp_path / "[USER] Hakbal [B3].dck"
    v2 = tmp_path / "[USER] Hakbal v2 [B3].dck"
    base.write_text(V1, encoding="utf-8")
    v2.write_text(V2, encoding="utf-8")
    seen = []
    monkeypatch.setattr(cli, "auto_curate_main",
                        lambda argv: seen.append(argv[0]) or 0)
    record = cli._process_one_deck(v2, ["--batch", "x"], True, frozenset())
    assert seen == [str(v2)] and record["status"] != "skipped"


def test_abbreviated_flags_are_not_accepted(tmp_path, capsys):
    import pytest
    deck = tmp_path / "[USER] Hakbal [B3].dck"
    deck.write_text(V1, encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.auto_curate_main([str(deck), "--bracket", "3", "--dry-ru"])
    assert "unrecognized arguments" in capsys.readouterr().err
