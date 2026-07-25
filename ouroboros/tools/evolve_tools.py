"""Evolve tool-set assembly and native/CLI edit-seam gate (U4)."""

from __future__ import annotations

import os
from typing import FrozenSet, Optional

_DEFAULT_SEAM = "native"

NATIVE_EDIT_TOOL_NAMES: FrozenSet[str] = frozenset({
    "repo_read",
    "repo_list",
    "git_status",
    "git_diff",
    "repo_write_commit",
    "apply_diff",
    "run_shell",
})

CLI_EDIT_TOOL_NAMES: FrozenSet[str] = frozenset(
    (NATIVE_EDIT_TOOL_NAMES - {"repo_write_commit", "apply_diff"}) | {"claude_code_edit"}
)


def evolve_tool_names(seam: Optional[str]) -> FrozenSet[str]:
    return CLI_EDIT_TOOL_NAMES if seam == "cli" else NATIVE_EDIT_TOOL_NAMES


def evolve_tool_names_for_env() -> FrozenSet[str]:
    seam = os.environ.get("OUROBOROS_EVOLVE_EDIT_SEAM", _DEFAULT_SEAM).strip()
    return evolve_tool_names(seam)
