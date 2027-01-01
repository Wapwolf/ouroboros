"""repo_commit_push must also ship commits that are already made.

On 2027-01-01 AMI committed with `git commit` in run_shell, then could not
push: run_shell refuses pushes, and repo_commit_push answered GIT_NO_CHANGES
because the tree was clean. The cycle ended with two unpushed commits.

Run: python -m pytest tests/test_repo_commit_push.py -q
"""

from __future__ import annotations

import pathlib
import subprocess

from ouroboros.tools import git as gitmod
from ouroboros.tools.registry import ToolContext


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _clone_with_a_local_commit(tmp_path):
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "ouroboros", str(remote))
    repo = tmp_path / "repo"
    _git(tmp_path, "clone", "-q", str(remote), str(repo))
    _git(repo, "config", "user.email", "t@t"); _git(repo, "config", "user.name", "t")
    _git(repo, "checkout", "-q", "-b", "ouroboros")
    (repo / "a.txt").write_text("one\n"); _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "base"); _git(repo, "push", "-q", "origin", "ouroboros")
    (repo / "a.txt").write_text("two\n"); _git(repo, "commit", "-qam", "made in run_shell")
    return repo, remote


def test_a_clean_tree_with_unpushed_commits_is_pushed_through_the_gate(tmp_path, monkeypatch):
    repo, remote = _clone_with_a_local_commit(tmp_path)
    gated = []
    monkeypatch.setattr(gitmod, "_run_pre_push_tests", lambda ctx: gated.append(1) or None)
    ctx = ToolContext(repo_dir=repo, drive_root=tmp_path, branch_dev="ouroboros")

    out = gitmod._repo_commit_push(ctx, "ship it")

    assert "GIT_NO_CHANGES" not in out
    assert gated == [1]  # the tests still ran first
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout
    tip = subprocess.run(["git", "rev-parse", "ouroboros"], cwd=remote, capture_output=True, text=True).stdout
    assert head == tip
