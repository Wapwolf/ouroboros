"""Tests for ouroboros/tools/evolve_tools.py (U4): the evolve-specific
tool-name set and its native/CLI edit-seam gate.

Per KTD-7: an evolve wake must never be offered both edit seams at once.
Native mode (the default) includes the native OpenRouter-drivable edit
primitives (repo_write_commit, apply_diff) plus the read/inspect/shell
tools an evolve loop needs, and excludes claude_code_edit (the Anthropic
CLI path). CLI mode is the exact inverse. An invalid/unrecognized seam
value must fall back to native -- never an empty or dual tool set.

Run: python -m pytest tests/test_evolve_tools.py -q
"""

from __future__ import annotations

import pytest

from ouroboros.tools.evolve_tools import evolve_tool_names, NATIVE_EDIT_TOOL_NAMES, CLI_EDIT_TOOL_NAMES


def test_native_seam_includes_native_edit_primitives_and_excludes_cli():
    names = evolve_tool_names("native")

    assert "apply_diff" in names
    assert "repo_write_commit" in names
    assert "claude_code_edit" not in names


def test_native_seam_includes_read_inspect_and_shell_tools():
    names = evolve_tool_names("native")

    for expected in ("repo_read", "repo_list", "git_status", "git_diff", "run_shell"):
        assert expected in names, f"{expected} missing from native evolve tool set"


@pytest.mark.parametrize("seam", ["native", "cli"])
def test_both_seams_can_read_and_rewrite_the_identity(seam):
    """AMI's public voice is memory/identity.md — the drafting system prompt —
    which lives in the drive, outside the repo the edit tools reach. Without
    drive_read and update_identity an evolve cycle aimed at personality could
    only touch code, never the voice itself. Both are seam-independent: they
    are not code-edit tools, so KTD-7's no-dual-seam rule is untouched."""
    names = evolve_tool_names(seam)

    assert "drive_read" in names
    assert "update_identity" in names


def test_cli_seam_is_exact_inverse_of_native():
    native = evolve_tool_names("native")
    cli = evolve_tool_names("cli")

    assert "claude_code_edit" in cli
    assert "apply_diff" not in cli
    assert "repo_write_commit" not in cli
    assert cli == CLI_EDIT_TOOL_NAMES
    assert native == NATIVE_EDIT_TOOL_NAMES


@pytest.mark.parametrize("bad_value", ["", "bogus", "NATIVE", "Cli", "both", None])
def test_invalid_or_unrecognized_seam_falls_back_to_native(bad_value):
    """An invalid seam value must fall back to the documented default
    (native) rather than silently including both edit seams or excluding
    all edit tools -- an evolve wake with zero edit tools would be a
    silent no-op failure mode."""
    names = evolve_tool_names(bad_value)

    assert names == NATIVE_EDIT_TOOL_NAMES
    assert "apply_diff" in names
    assert "claude_code_edit" not in names


def test_native_and_cli_never_overlap_on_edit_tools():
    """The model must never be offered both edit seams for the same wake."""
    native = evolve_tool_names("native")
    cli = evolve_tool_names("cli")

    edit_tools = {"apply_diff", "repo_write_commit", "claude_code_edit"}
    assert (native & edit_tools) & (cli & edit_tools) == set()


# --- env-gated resolution: OUROBOROS_EVOLVE_EDIT_SEAM ---

def test_evolve_tool_names_for_env_default_native(monkeypatch):
    from ouroboros.tools.evolve_tools import evolve_tool_names_for_env

    monkeypatch.delenv("OUROBOROS_EVOLVE_EDIT_SEAM", raising=False)
    names = evolve_tool_names_for_env()

    assert names == NATIVE_EDIT_TOOL_NAMES


def test_evolve_tool_names_for_env_explicit_cli(monkeypatch):
    from ouroboros.tools.evolve_tools import evolve_tool_names_for_env

    monkeypatch.setenv("OUROBOROS_EVOLVE_EDIT_SEAM", "cli")
    names = evolve_tool_names_for_env()

    assert names == CLI_EDIT_TOOL_NAMES


def test_evolve_tool_names_for_env_invalid_falls_back_to_native(monkeypatch):
    from ouroboros.tools.evolve_tools import evolve_tool_names_for_env

    monkeypatch.setenv("OUROBOROS_EVOLVE_EDIT_SEAM", "not-a-real-seam")
    names = evolve_tool_names_for_env()

    assert names == NATIVE_EDIT_TOOL_NAMES


@pytest.mark.parametrize("seam", ["native", "cli"])
def test_evolve_can_commit_and_push_edits_through_the_test_gate(seam):
    """On 2027-01-01 a cycle edited with apply_diff, had no gated way to ship
    the edit but rewriting the whole file (it read a truncated copy and broke
    it), and ended as a paid no-op. repo_commit_push ships edits in place."""
    assert "repo_commit_push" in evolve_tool_names(seam)
