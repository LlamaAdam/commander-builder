"""The workflow files as text (2027-01-01). Nothing here runs a workflow:
these pin the properties a review found missing, so a later edit cannot
drop them unnoticed.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((REPO / ".github" / "workflows").glob("*.yml"))
ACTION = REPO / ".github" / "actions" / "patched-forge" / "action.yml"
PATCH_PATHS = ["forge-patches/**", ".github/actions/patched-forge/**",
               ".github/workflows/forge-build.yml"]


def _load(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    # YAML 1.1 reads the key ``on`` as the boolean True.
    if True in data:
        data["on"] = data.pop(True)
    return data


def _steps(doc: dict):
    for job_name, job in (doc.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            yield job_name, step


def test_every_workflow_and_the_action_is_valid_yaml():
    assert len(WORKFLOWS) >= 10
    for path in [*WORKFLOWS, ACTION]:
        doc = _load(path)
        assert isinstance(doc, dict), path.name
    for path in WORKFLOWS:
        doc = _load(path)
        assert doc.get("jobs"), path.name
        assert "on" in doc, path.name


def test_patch_series_is_built_on_a_pull_request_to_master():
    doc = _load(REPO / ".github" / "workflows" / "forge-build.yml")
    on = doc["on"]
    assert on["pull_request"]["branches"] == ["master"]
    assert on["pull_request"]["paths"] == PATCH_PATHS       # tight filter
    assert on["push"]["branches"] == ["master"]
    assert on["push"]["paths"] == PATCH_PATHS
    assert "workflow_dispatch" in on
    assert doc["permissions"] == {"contents": "read"}
    steps = [s for _job, s in _steps(doc)]
    build = [s for s in steps if s.get("uses") == "./.github/actions/patched-forge"]
    assert len(build) == 1 and "if" not in build[0]         # always applies + compiles
    games = [s for s in steps if s.get("name", "").startswith("One game")]
    assert len(games) == 1
    assert games[0]["if"] == "github.event_name != 'pull_request'"   # no sim on a PR


def test_no_workflow_uses_pull_request_target_or_a_secret():
    for path in WORKFLOWS:
        text = path.read_text(encoding="utf-8")
        assert "pull_request_target" not in _load(path)["on"], path.name
        assert "secrets." not in text, path.name


def test_no_expression_is_pasted_into_a_shell_script():
    # ${{ github.event... }}, ${{ inputs... }} and ${{ matrix... }} reach a
    # run: block only through env:, where they are data and not script.
    risky = re.compile(r"\$\{\{\s*(github\.event|inputs|matrix)\b")
    offenders = []
    for path in [*WORKFLOWS, ACTION]:
        doc = _load(path)
        steps = ([("action", s) for s in doc["runs"]["steps"]] if "runs" in doc
                 else list(_steps(doc)))
        for job, step in steps:
            if risky.search(str(step.get("run") or "")):
                offenders.append(f"{path.name}:{job}:{step.get('name') or step.get('id')}")
    assert offenders == []


def test_dispatch_request_goes_through_the_environment():
    doc = _load(REPO / ".github" / "workflows" / "fetch-archidekt-capture.yml")
    step = next(s for _j, s in _steps(doc) if s.get("name") == "Materialise a dispatch request")
    assert step["env"] == {"REQUEST": "${{ github.event.inputs.request }}"}
    assert 'printf \'%s\\n\' "$REQUEST" >' in step["run"]


def test_each_lane_that_caches_the_forge_folder_has_its_own_key():
    keys = {}
    for path in WORKFLOWS:
        for _job, step in _steps(_load(path)):
            with_ = step.get("with") or {}
            if str(step.get("uses", "")).startswith("actions/cache") and with_.get("path") == "vendor/forge":
                keys[path.name] = with_["key"]
    assert len(keys) >= 4
    assert len(set(keys.values())) == len(keys), keys


def test_sim_ai_has_a_combo_arm():
    text = (REPO / ".github" / "workflows" / "sim-ai.yml").read_text(encoding="utf-8")
    for arm in ('"ai": "combo"', 'THREE + ",combo"'):
        assert arm in text, arm
    for single in ("engines", "commander", "paylife", "combo"):
        assert f'"ai": "{single}"' in text, single


def test_one_test_job_installs_the_ledger_extra():
    doc = _load(REPO / ".github" / "workflows" / "test.yml")
    steps = [s for job, s in _steps(doc) if job == "test"]
    ledger = [s for s in steps if ".[ledger]" in str(s.get("run"))]
    assert len(ledger) == 1
    assert ledger[0]["if"] == "matrix.python-version == '3.12'"
    assert "import openpyxl" in ledger[0]["run"]
    # it is installed before pytest runs
    names = [s.get("name", "") for s in steps]
    assert names.index(ledger[0]["name"]) < next(
        i for i, n in enumerate(names) if n.startswith("Run pytest"))


def test_build_action_ships_the_patches_with_the_jar():
    text = ACTION.read_text(encoding="utf-8")
    assert 'cp forge-patches/*.patch forge-patches/UPSTREAM_TAG "$DEST/forge-patches/"' in text
    assert 'cp "$src/LICENSE" "$DEST/LICENSE"' in text
