"""Evolve tool-set assembly and native/CLI edit-seam gate (U4)."""

from __future__ import annotations

import os
from typing import FrozenSet, Optional

_DEFAULT_SEAM = "native"

# The public voice is memory/identity.md, which lives in the drive, not the
# repo — so a cycle aimed at personality needs these to reach it at all. Not
# code-edit tools, so both seams get them without breaking KTD-7.
_IDENTITY_TOOL_NAMES: FrozenSet[str] = frozenset({"drive_read", "update_identity"})

NATIVE_EDIT_TOOL_NAMES: FrozenSet[str] = frozenset({
    "repo_read",
    "repo_list",
    "git_status",
    "git_diff",
    "repo_write_commit",
    "apply_diff",
    "run_shell",
    # Ships apply_diff edits (or commits already made) through the pre-push
    # test gate. Without it the only gated push rewrote whole files.
    "repo_commit_push",
}) | _IDENTITY_TOOL_NAMES

CLI_EDIT_TOOL_NAMES: FrozenSet[str] = frozenset(
    (NATIVE_EDIT_TOOL_NAMES - {"repo_write_commit", "apply_diff"}) | {"claude_code_edit"}
)


def evolve_tool_names(seam: Optional[str]) -> FrozenSet[str]:
    return CLI_EDIT_TOOL_NAMES if seam == "cli" else NATIVE_EDIT_TOOL_NAMES


def evolve_tool_names_for_env() -> FrozenSet[str]:
    seam = os.environ.get("OUROBOROS_EVOLVE_EDIT_SEAM", _DEFAULT_SEAM).strip()
    return evolve_tool_names(seam)
