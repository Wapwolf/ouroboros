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


def _tip(remote):
    return subprocess.run(["git", "rev-parse", "ouroboros"], cwd=remote,
                          capture_output=True, text=True).stdout


def test_the_gate_still_blocks_a_push_of_commits_already_made(tmp_path, monkeypatch):
    repo, remote = _clone_with_a_local_commit(tmp_path)
    before = _tip(remote)
    monkeypatch.setattr(gitmod, "_run_pre_push_tests", lambda ctx: "boom")
    ctx = ToolContext(repo_dir=repo, drive_root=tmp_path, branch_dev="ouroboros")

    out = gitmod._repo_commit_push(ctx, "ship it")

    assert "PRE_PUSH_TESTS_FAILED" in out
    assert _tip(remote) == before


def test_paths_with_nothing_staged_still_ship_earlier_commits(tmp_path, monkeypatch):
    """An unrelated untracked file made `git status` non-empty, so the tool
    tried to commit nothing and failed instead of pushing."""
    repo, remote = _clone_with_a_local_commit(tmp_path)
    (repo / "scratch.log").write_text("noise\n")
    monkeypatch.setattr(gitmod, "_run_pre_push_tests", lambda ctx: None)
    ctx = ToolContext(repo_dir=repo, drive_root=tmp_path, branch_dev="ouroboros")

    out = gitmod._repo_commit_push(ctx, "ship it", paths=["a.txt"])

    assert "GIT_ERROR" not in out
    assert "pushed existing commits" in out
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout
    assert _tip(remote) == head


def test_uncommitted_tracked_changes_refuse_the_push(tmp_path, monkeypatch):
    """The gate tests the working tree, not the commit: with edits left out of
    the commit, a green run can push a red commit."""
    repo, remote = _clone_with_a_local_commit(tmp_path)
    before = _tip(remote)
    (repo / "b.txt").write_text("b\n"); _git(repo, "add", "b.txt"); _git(repo, "commit", "-qm", "b")
    (repo / "b.txt").write_text("edited, not committed\n")
    monkeypatch.setattr(gitmod, "_run_pre_push_tests", lambda ctx: None)
    ctx = ToolContext(repo_dir=repo, drive_root=tmp_path, branch_dev="ouroboros")

    out = gitmod._repo_commit_push(ctx, "ship a.txt only", paths=["a.txt"])

    assert "UNCOMMITTED_CHANGES" in out
    assert _tip(remote) == before


def test_an_unreadable_upstream_is_an_error_not_nothing_to_push(tmp_path, monkeypatch):
    repo, remote = _clone_with_a_local_commit(tmp_path)
    monkeypatch.setattr(gitmod, "_run_pre_push_tests", lambda ctx: None)
    ctx = ToolContext(repo_dir=repo, drive_root=tmp_path, branch_dev="ouroboros")
    _git(repo, "update-ref", "-d", "refs/remotes/origin/ouroboros")

    out = gitmod._repo_commit_push(ctx, "ship it")

    assert "GIT_ERROR" in out and "GIT_NO_CHANGES" not in out


def test_push_refusal_messages_point_at_repo_commit_push(tmp_path):
    from ouroboros.tools.shell import _run_shell

    out = _run_shell(ToolContext(repo_dir=tmp_path, drive_root=tmp_path),
                     ["git", "push", "origin", "HEAD"])

    assert "repo_commit_push" in out
