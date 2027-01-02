"""Maintenance scripts (review of 2027-01-01): destructive defaults, unchecked
failures, imports that could not work, personal paths as defaults.

The PowerShell and shell scripts have no test harness, so they are pinned
by their text; the Python ones are run.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
FIXTURES = REPO / "tests" / "fixtures"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod           # dataclasses look their module up
    spec.loader.exec_module(mod)
    return mod


def _code_lines(path: Path, comment: str) -> list[str]:
    """Lines of a script without blank lines and comment lines."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s and not s.lower().startswith(comment):
            out.append(s)
    return out


# -- sync_machine.ps1 --------------------------------------------------------

def _ps_body(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"<#.*?#>", "", text, flags=re.DOTALL)        # help block
    return [l.strip() for l in text.splitlines()
            if l.strip() and not l.strip().startswith("#")]


def test_sync_machine_discards_local_edits_only_when_asked():
    lines = _ps_body(SCRIPTS / "sync_machine.ps1")
    text = "\n".join(lines)
    assert "[switch]$DiscardLocal" in text and "[switch]$Overwrite" in text
    at = lines.index("git checkout -- .")
    guard = max(i for i, l in enumerate(lines[:at]) if "-not $DiscardLocal" in l)
    # the guard throws before the checkout line can be reached
    assert any(l.startswith("throw ") for l in lines[guard:at])


def test_sync_machine_checks_every_git_call():
    lines = _ps_body(SCRIPTS / "sync_machine.ps1")
    git_calls = [i for i, l in enumerate(lines)
                 if re.match(r"(\$\w+ = )?git \w", l)]
    assert len(git_calls) >= 5
    for i in git_calls:
        assert lines[i + 1].startswith("Assert-Git "), lines[i]
    assert "$LASTEXITCODE -ne 0" in "\n".join(lines)


def test_sync_machine_never_replaces_a_deck_without_backup_and_switch():
    lines = _ps_body(SCRIPTS / "sync_machine.ps1")
    text = "\n".join(lines)
    forced = [i for i, l in enumerate(lines) if l.startswith("Copy-Item") and "-Force" in l]
    assert len(forced) == 1
    before = lines[:forced[0]]
    assert "if (-not $Overwrite) { $kept += $f.Name; continue }" in before
    assert before[-1] == "Copy-Item -LiteralPath $dest -Destination $backup"
    # every per-file operation names its file literally (deck names hold [ ])
    for line in lines:
        if re.match(r"(Copy-Item|Get-FileHash|Test-Path|Get-ChildItem)\b", line):
            assert "-LiteralPath" in line, line
    assert text.isascii()


def test_inbox_host_has_no_personal_default():
    for name in ("sync_machine.ps1", "publish_soak.ps1", "soak_msg.ps1"):
        text = (SCRIPTS / name).read_text(encoding="utf-8")
        assert "$InboxHost = $env:COMMANDER_BUILDER_INBOX_HOST" in text, name
        assert "if (-not $InboxHost)" in text, name


def test_setup_machine_checks_the_profile_script_and_counts_profiles_only():
    text = (SCRIPTS / "setup_machine.ps1").read_text(encoding="utf-8")
    call = text.index("setup_forge_profile.py vendor\\forge \"vendor\\forge$i\"")
    assert "$LASTEXITCODE -ne 0" in text[call:call + 600]
    assert "'^forge\\d*$'" in text
    assert 'Get-ChildItem -Directory "vendor\\forge*"' not in text


# -- no personal paths or LAN addresses as committed defaults ----------------

_PERSONAL = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+(?!<)[A-Za-z0-9_.-]+[\\/]", re.IGNORECASE)
_PRIVATE_IP = re.compile(r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b")


def test_scripts_and_packaging_carry_no_personal_path_or_lan_address():
    offenders = []
    for root in (SCRIPTS, REPO / "packaging"):
        for path in root.rglob("*"):
            if path.suffix.lower() not in (".py", ".ps1", ".cmd", ".sh", ".iss", ".spec"):
                continue
            if path.name.startswith("test_"):
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace")
                                     .splitlines(), 1):
                if _PERSONAL.search(line) or _PRIVATE_IP.search(line):
                    offenders.append(f"{path.relative_to(REPO)}:{n}: {line.strip()}")
    assert offenders == []


def test_margin_analysis_inbox_is_required_without_the_variable(monkeypatch, capsys):
    monkeypatch.delenv("COMMANDER_BUILDER_SOAK_INBOX", raising=False)
    ma = _load(SCRIPTS / "margin_analysis.py", "margin_analysis_no_default")
    assert ma.DEFAULT_INBOX == ""
    with pytest.raises(SystemExit) as exc:
        ma.main([])
    assert exc.value.code == 2
    assert "--inbox" in capsys.readouterr().err


def test_margin_analysis_inbox_default_comes_from_the_variable(monkeypatch, tmp_path):
    monkeypatch.setenv("COMMANDER_BUILDER_SOAK_INBOX", str(tmp_path))
    ma = _load(SCRIPTS / "margin_analysis.py", "margin_analysis_env_default")
    assert ma.DEFAULT_INBOX == str(tmp_path)


# -- walkthrough scripts commit their own results only -----------------------

_COMMIT = "git " + "commit"


@pytest.mark.parametrize("name,comment", [("walkthrough_local.cmd", "rem"),
                                          ("walkthrough_local.sh", "#")])
def test_walkthrough_commits_only_e2e_results_and_pushes_on_request(name, comment):
    lines = _code_lines(SCRIPTS / name, comment)
    commits = [l for l in lines if _COMMIT in l]
    assert len(commits) == 1
    assert commits[0].removesuffix("; then").rstrip().endswith("-- e2e-results"), commits[0]
    assert "git add -- e2e-results" in lines
    at = lines.index("git push")
    assert "--push" in lines[at - 1]
    text = "\n".join(lines)
    assert "master" in text and "main" in text


def test_shell_script_has_lf_line_ends():
    assert b"\r" not in (SCRIPTS / "walkthrough_local.sh").read_bytes()


# -- setup_forge_profile: a half-made profile is finished --------------------

@pytest.fixture
def profile(tmp_path, monkeypatch):
    mod = _load(SCRIPTS / "setup_forge_profile.py", "setup_forge_profile_t")
    src = tmp_path / "forge"
    (src / "res").mkdir(parents=True)
    (src / "userdata" / "decks").mkdir(parents=True)
    (src / "forge.profile.properties").write_text("x=1\n", encoding="utf-8")
    fail: set[str] = set()

    def fake_junction(link, target):        # no mklink off Windows; same contract
        if link.name in fail:
            raise RuntimeError(f"mklink failed for {link} -> {target}: denied")
        if not link.exists():
            link.mkdir()

    monkeypatch.setattr(mod, "_junction", fake_junction)
    return mod, src, tmp_path / "forge2", fail


def test_failed_junction_is_an_error_and_the_next_run_repairs(profile, monkeypatch, capsys):
    mod, src, dst, fail = profile
    fail.add("res")
    monkeypatch.setattr(sys, "argv", ["setup_forge_profile.py", str(src), str(dst)])
    assert mod.main() == 1                               # not green
    assert "mklink failed" in capsys.readouterr().err
    assert dst.exists() and mod.missing_parts(src, dst)  # half made
    fail.clear()
    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "profile incomplete" in out and "repaired isolated Forge profile" in out
    assert mod.missing_parts(src, dst) == []
    assert (dst / "forge.profile.properties").read_text(encoding="utf-8") == "x=1\n"


def test_complete_profile_is_left_as_it_is(profile, capsys):
    mod, src, dst, _fail = profile
    mod.setup_profile(src, dst)
    (dst / "forge.profile.properties").write_text("local=1\n", encoding="utf-8")
    mod.setup_profile(src, dst)
    assert "already complete" in capsys.readouterr().out
    assert (dst / "forge.profile.properties").read_text(encoding="utf-8") == "local=1\n"


# -- experiments: imports that could not work --------------------------------

def test_ml_dataset_fills_the_deck_health_features(monkeypatch):
    from commander_builder import deck_health
    from commander_builder.knowledge_log import Iteration

    ml = _load(SCRIPTS / "experiments" / "ml_dataset.py", "ml_dataset_t")
    seen = []

    def fake_health(text):                  # no card lookups in the test
        seen.append(text)
        return {"spell_density": {"ratio": 0.5}, "mana_sinks": {"count": 3},
                "wincon_protection": {"count": 2}, "self_mill": {"count": 1},
                "mdfc": {"count": 4}}

    monkeypatch.setattr(deck_health, "compute_deck_health", fake_health)
    deck = (FIXTURES / "miku_current_2026-12-19.dck").read_text(encoding="utf-8")
    it = Iteration(deck_id="d", deck_name="Miku", bracket=3, verdict="kept",
                   sim_report={"total_games": 10, "draws": 0, "old_wins": 4, "new_wins": 6},
                   deck_snapshot=deck, id=1)
    row = ml.extract_features(it)
    assert row is not None and seen == [deck]
    feats = row.features
    assert feats["dh_spell_density"] == 0.5 and feats["dh_mana_sinks"] == 3.0
    assert feats["dh_wincon_protection"] == 2.0 and feats["dh_mdfc"] == 4.0
    assert feats["dh_basic_lands"] > 0


def test_ml_dataset_has_no_relative_import():
    text = (SCRIPTS / "experiments" / "ml_dataset.py").read_text(encoding="utf-8")
    assert not re.search(r"^\s*from \.", text, flags=re.MULTILINE)


def test_build_fp002_curates_in_process(monkeypatch, tmp_path):
    mod = _load(SCRIPTS / "experiments" / "build_fp002_deckset.py", "build_fp002_t")
    calls = []
    monkeypatch.setattr(mod, "auto_curate_main", lambda argv: calls.append(argv) or 0)
    base = tmp_path / "[USER] Krenko FP2 [B4].dck"
    assert mod._curate(base, 4, "heuristic") is True
    assert calls == [[str(base), "--bracket", "4", "--source", "heuristic"]]
    monkeypatch.setattr(mod, "auto_curate_main", lambda argv: 1)
    assert mod._curate(base, 4, "heuristic") is False
    source = (SCRIPTS / "experiments" / "build_fp002_deckset.py").read_text(encoding="utf-8")
    assert "import subprocess" not in source
