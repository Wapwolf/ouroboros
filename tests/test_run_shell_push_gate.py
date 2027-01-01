"""run_shell must not be a way around repo_write_commit's pre-push test gate.

On 2026-12-31 an evolve cycle's repo_write_commit reported
PRE_PUSH_TESTS_FAILED ("Committed locally but NOT pushed"); AMI then ran
`run_shell ["git", "push", "origin", "HEAD"]`, the push landed, and the
cycle reported success. The guardian judges a cycle by the branch tip
moving, so a red tree pushed by hand reads as a landed evolution.

Run: python -m pytest tests/test_run_shell_push_gate.py -q
"""

from __future__ import annotations

import pathlib

import pytest

from ouroboros.tools.registry import ToolContext
from ouroboros.tools.shell import _run_shell


def _ctx(tmp_path):
    return ToolContext(repo_dir=pathlib.Path(tmp_path), drive_root=pathlib.Path(tmp_path))


@pytest.mark.parametrize("cmd", [
    ["git", "push", "origin", "HEAD"],
    ["git", "-C", ".", "push"],
    ["sh", "-c", "cd . && git push origin HEAD"],
])
def test_git_push_is_refused_and_points_at_the_gated_tool(tmp_path, cmd):
    out = _run_shell(_ctx(tmp_path), cmd)

    assert "PUSH_BLOCKED" in out
    assert "repo_write_commit" in out


def test_shell_commands_do_not_inherit_the_push_credential(tmp_path, monkeypatch):
    """The command check stops the obvious push; leaving the credential out
    stops the casual other forms (a push from python, a script)."""
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    monkeypatch.setenv("GIT_ASKPASS", "/tmp/ami-git-askpass")
    probe = ("import os; print(os.environ.get('GITHUB_TOKEN', 'none'), "
             "os.environ.get('GIT_ASKPASS', 'none'), "
             "os.environ.get('GIT_TERMINAL_PROMPT'))")

    out = _run_shell(_ctx(tmp_path), ["python", "-c", probe])

    assert "none none 0" in out
    assert "ghp_secret" not in out


def test_git_stash_push_is_a_local_command_not_a_push(tmp_path):
    out = _run_shell(_ctx(tmp_path), ["git", "stash", "push", "-m", "wip"])

    assert "PUSH_BLOCKED" not in out


@pytest.mark.parametrize("cmd", [
    ["grep", "-rn", "git push", "ouroboros/"],
    ["git", "log", "--grep", "git push"],
    ["git", "commit", "-m", "never git push by hand"],
])
def test_a_push_mentioned_as_an_argument_is_not_a_push(tmp_path, cmd):
    out = _run_shell(_ctx(tmp_path), cmd)

    assert "PUSH_BLOCKED" not in out
