"""What loading a module drags in with it.

A command that only reads the knowledge log, or only reads cached card
data, should not pay for the sim runner or for the HTTP stack at start.
Each check runs in a fresh interpreter, because inside the test process
those modules are loaded already.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"


def _loaded_after_import(module: str, watched: tuple[str, ...]) -> set[str]:
    code = (
        "import sys\n"
        f"import {module}\n"
        f"print(','.join(m for m in {watched!r} if m in sys.modules))\n"
    )
    env = dict(os.environ, PYTHONPATH=str(SRC))
    done = subprocess.run([sys.executable, "-c", code], env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return {m for m in done.stdout.strip().split(",") if m}


@pytest.mark.parametrize("module", [
    "commander_builder.knowledge_log",
    "commander_builder.report",
    "commander_builder.export",
])
def test_reading_the_log_does_not_load_the_sim_runner(module):
    loaded = _loaded_after_import(module, (
        "commander_builder.forge_runner", "commander_builder.forge_batch",
        "concurrent.futures"))
    assert loaded == set()


@pytest.mark.parametrize("module", [
    "commander_builder.scryfall_client",
    "commander_builder.game_changers",
    "commander_builder.combo_detection",
    "commander_builder.win_routes",
])
def test_modules_that_mostly_read_local_data_do_not_load_the_http_stack(module):
    assert _loaded_after_import(module, ("urllib.request", "http.client")) == set()


def test_the_default_log_path_is_still_under_the_runners_repo_root():
    """knowledge_log works the repo root out for itself now; it must stay
    the root forge_runner uses."""
    from commander_builder import forge_runner, knowledge_log
    # conftest points DEFAULT_DB_PATH at a temp file, so compare the rule.
    root = Path(knowledge_log.__file__).resolve().parents[2]
    assert root == forge_runner.REPO_ROOT == forge_runner.VENDOR_FORGE.parent.parent
