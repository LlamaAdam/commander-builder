"""Tests for ``scripts/install_git_hooks.py``.

Round 5 review, design note 2: the installer must write the hook where
git actually reads hooks from (``git rev-parse --git-path hooks``: the
main checkout's hooks directory from a linked worktree, or
``core.hooksPath``), and must never destroy an existing hook.

Every test runs in a throwaway repository under ``tmp_path``.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "install_git_hooks.py"


@pytest.fixture(scope="module")
def installer():
    spec = importlib.util.spec_from_file_location(
        "install_git_hooks", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["install_git_hooks"] = module
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t",
         "-c", "commit.gpgsign=false", *args],
        cwd=repo, capture_output=True, text=True,
    )
    assert proc.returncode == 0, (
        f"git {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout


@pytest.fixture()
def git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "commit", "--allow-empty", "-m", "init")
    return repo


def _backups(hooks: Path) -> list[Path]:
    return sorted(hooks.glob("pre-commit.bak-*"))


def test_installs_into_dot_git_hooks(installer, git_repo, monkeypatch):
    monkeypatch.chdir(git_repo)
    assert installer.main([]) == 0
    hook = git_repo / ".git" / "hooks" / "pre-commit"
    assert hook.read_bytes().decode("utf-8") == installer.HOOK_BODY
    assert "pre_commit_secret_scan.py --staged" in installer.HOOK_BODY


def test_installs_from_a_subdirectory(installer, git_repo, monkeypatch):
    sub = git_repo / "a" / "b"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    assert installer.main([]) == 0
    assert (git_repo / ".git" / "hooks" / "pre-commit").exists()


def test_linked_worktree_installs_into_the_hooks_dir_git_reads(
    installer, git_repo, tmp_path, monkeypatch
):
    # From a linked worktree git reads the MAIN checkout's hooks; the old
    # installer wrote .git/worktrees/<name>/hooks, which git never reads.
    wt = tmp_path / "wt"
    _git(git_repo, "worktree", "add", "-q", str(wt), "-b", "side")
    monkeypatch.chdir(wt)
    assert installer.main([]) == 0
    main_hook = git_repo / ".git" / "hooks" / "pre-commit"
    assert main_hook.exists()
    assert not (
        git_repo / ".git" / "worktrees" / "wt" / "hooks" / "pre-commit"
    ).exists()


def test_respects_core_hooks_path(installer, git_repo, monkeypatch):
    _git(git_repo, "config", "core.hooksPath", "my hooks")
    monkeypatch.chdir(git_repo)
    assert installer.main([]) == 0
    assert (git_repo / "my hooks" / "pre-commit").exists()
    assert not (git_repo / ".git" / "hooks" / "pre-commit").exists()


def test_rerun_is_idempotent_and_makes_no_backup(
    installer, git_repo, monkeypatch, capsys
):
    monkeypatch.chdir(git_repo)
    assert installer.main([]) == 0
    assert installer.main([]) == 0
    hooks = git_repo / ".git" / "hooks"
    assert _backups(hooks) == []
    assert "already installed" in capsys.readouterr().out


def test_existing_foreign_hook_is_backed_up_before_replacing(
    installer, git_repo, monkeypatch, capsys
):
    hooks = git_repo / ".git" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    theirs = "#!/bin/sh\n# my own checks\nexec ./run-lint.sh\n"
    (hooks / "pre-commit").write_bytes(theirs.encode("utf-8"))
    monkeypatch.chdir(git_repo)
    assert installer.main([]) == 0
    backups = _backups(hooks)
    assert len(backups) == 1
    assert backups[0].read_bytes().decode("utf-8") == theirs
    assert (hooks / "pre-commit").read_bytes().decode(
        "utf-8") == installer.HOOK_BODY
    out = capsys.readouterr().out
    assert backups[0].name in out
    assert out.isascii()


def test_second_replace_does_not_overwrite_the_first_backup(
    installer, git_repo, monkeypatch
):
    hooks = git_repo / ".git" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(git_repo)
    for body in ("#!/bin/sh\necho one\n", "#!/bin/sh\necho two\n"):
        (hooks / "pre-commit").write_bytes(body.encode("utf-8"))
        assert installer.main([]) == 0
    texts = sorted(b.read_bytes().decode("utf-8") for b in _backups(hooks))
    assert texts == ["#!/bin/sh\necho one\n", "#!/bin/sh\necho two\n"]


def test_hook_that_already_runs_the_scanner_is_left_alone(
    installer, git_repo, monkeypatch, capsys
):
    # The tracked setup/hooks/pre-commit, reached through core.hooksPath.
    shipped = (REPO_ROOT / "setup" / "hooks" / "pre-commit").read_bytes()
    hooks = git_repo / "setup" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "pre-commit").write_bytes(shipped)
    _git(git_repo, "config", "core.hooksPath", "setup/hooks")
    monkeypatch.chdir(git_repo)
    assert installer.main([]) == 0
    assert (hooks / "pre-commit").read_bytes() == shipped
    assert _backups(hooks) == []
    assert "left unchanged" in capsys.readouterr().out


def test_uninstall_removes_only_our_hook(installer, git_repo, monkeypatch):
    hooks = git_repo / ".git" / "hooks"
    monkeypatch.chdir(git_repo)
    assert installer.main([]) == 0
    assert installer.main(["--uninstall"]) == 0
    assert not (hooks / "pre-commit").exists()

    theirs = b"#!/bin/sh\nexec ./run-lint.sh\n"
    (hooks / "pre-commit").write_bytes(theirs)
    assert installer.main(["--uninstall"]) == 1
    assert (hooks / "pre-commit").read_bytes() == theirs


def test_outside_a_repository_fails_cleanly(
    installer, tmp_path, monkeypatch
):
    outside = tmp_path / "plain"
    outside.mkdir()
    monkeypatch.chdir(outside)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    with pytest.raises(SystemExit):
        installer.main([])


def test_installed_hook_blocks_a_staged_key(installer, git_repo, monkeypatch):
    # End to end: the installed shim is what runs on `git commit`.
    scripts = git_repo / "scripts"
    scripts.mkdir()
    (scripts / "pre_commit_secret_scan.py").write_bytes(
        (REPO_ROOT / "scripts" / "pre_commit_secret_scan.py").read_bytes())
    monkeypatch.chdir(git_repo)
    assert installer.main([]) == 0
    key = "sk-ant-" + "api03-" + "Z" * 70
    (git_repo / "cfg.txt").write_text("K=" + key + "\n", encoding="utf-8")
    _git(git_repo, "add", "cfg.txt")
    # Working copy cleaned after staging: the commit would still carry it.
    (git_repo / "cfg.txt").write_text("K=\n", encoding="utf-8")
    proc = subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t",
         "-c", "commit.gpgsign=false", "commit", "-q", "-m", "add cfg"],
        cwd=git_repo, capture_output=True, text=True,
    )
    assert proc.returncode != 0
    assert "secret scan FAILED" in proc.stderr
    assert key not in proc.stderr
