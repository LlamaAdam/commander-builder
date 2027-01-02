"""The shipped combo data is tracked and not ignored (2027-01-01).

``.gitignore`` used to un-ignore ``data/combos_top1500.json`` and
``data/combos_two_card_supplement.json``. Those files moved to
``src/commander_builder/data/``; the two exception lines named paths
that no longer exist and were removed.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SHIPPED = (
    "src/commander_builder/data/combos_top1500.json",
    "src/commander_builder/data/combos_two_card_supplement.json",
)


def test_gitignore_has_no_exception_for_the_moved_combo_files():
    lines = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    rules = [ln.strip() for ln in lines
             if ln.strip() and not ln.lstrip().startswith("#")]
    assert "data/*" in rules
    assert [r for r in rules if r.startswith("!data/")] == []


def test_shipped_combo_files_exist():
    for rel in SHIPPED:
        assert (REPO / rel).is_file(), rel


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=REPO, capture_output=True, text=True)


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_shipped_combo_files_are_tracked_and_not_ignored():
    if _git("rev-parse", "--is-inside-work-tree").returncode != 0:
        pytest.skip("not a git checkout")
    tracked = _git("ls-files", "--", *SHIPPED).stdout.split()
    assert sorted(tracked) == sorted(SHIPPED)
    # Exit 1 from check-ignore means "none of these paths is ignored".
    assert _git("check-ignore", "--", *SHIPPED).returncode == 1
