"""apply_diff tool: exposes apply_patch.py's hunk-matching engine as a native
in-process ToolEntry the agentic loop can call directly (no subprocess to the
/usr/local/bin/apply_patch CLI shim). See KTD-2/KTD-3 in the evolve-on-
OpenRouter plan.

Matching logic (`_norm_line`, `_find_subseq`, `_find_subseq_rstrip`) is
imported from ouroboros/apply_patch.py -- the single source of truth also
used to generate the CLI shim -- so the two callers cannot drift apart.
"""

from __future__ import annotations

from typing import Any, List

from ouroboros.apply_patch import _find_subseq, _find_subseq_rstrip, _norm_line
from ouroboros.tools.registry import ToolContext, ToolEntry
from ouroboros.tools.git import _acquire_git_lock, _release_git_lock


def _split_hunk(hunk: List[str]) -> "tuple[list[str], list[str]]":
    """Split a single *** Update File hunk (' context'/'-removed'/'+added'
    lines) into (old_seq, new_seq), matching apply_patch.py's vocabulary."""
    old_seq: List[str] = []
    new_seq: List[str] = []
    for line in hunk:
        if line.startswith("+"):
            new_seq.append(line[1:])
        elif line.startswith("-"):
            old_seq.append(line[1:])
        else:
            c = _norm_line(line)
            old_seq.append(c)
            new_seq.append(c)
    return old_seq, new_seq


def _normalize_hunks(hunk: Any) -> List[List[str]]:
    """Accept either a single hunk (list[str]) or multiple hunks
    (list[list[str]]) and normalize to list[list[str]]."""
    if not isinstance(hunk, list):
        raise TypeError("hunk must be a list")
    if hunk and isinstance(hunk[0], list):
        return hunk
    return [hunk]


def _apply_diff(ctx: ToolContext, path: str, hunk: Any) -> str:
    """Apply one or more hunks to a single repo-confined file.

    Path confinement: `path` is resolved through ctx.repo_path()
    (repo_dir / safe_relpath(path), resolved) -- the same confinement
    repo_write_commit already applies -- before any file I/O happens, so a
    traversal ('../') is rejected by safe_relpath before reaching the
    matching logic. ctx.repo_path()'s result is also verified to still be
    inside the repo root (defense in depth against absolute-path escapes
    safe_relpath's traversal check does not itself catch).

    On no clean match (raw and rstrip-normalized search both fail), returns
    a structured "warning APPLY_DIFF_ERROR" string naming the file and
    echoing the unmatched hunk -- never raises, never silently mis-patches.
    Nothing is written to disk unless every hunk in the call matches; the
    match is fully computed in-memory first.
    """
    try:
        target = ctx.repo_path(path)
    except ValueError as e:
        return f"⚠️ APPLY_DIFF_ERROR: unsafe path {path!r}: {e}"

    repo_root = ctx.repo_dir.resolve()
    if target != repo_root and repo_root not in target.parents:
        return f"⚠️ APPLY_DIFF_ERROR: path {path!r} escapes the repo root, refusing."

    if not target.exists():
        return f"⚠️ APPLY_DIFF_ERROR: file not found: {path}"
    if not target.is_file():
        return f"⚠️ APPLY_DIFF_ERROR: not a file: {path}"

    try:
        hunks = _normalize_hunks(hunk)
    except TypeError as e:
        return f"⚠️ APPLY_DIFF_ERROR: {e}"

    lock = _acquire_git_lock(ctx)
    try:
        text = target.read_text(encoding="utf-8")
        src = text.splitlines()

        applied = 0
        for h in hunks:
            old_seq, new_seq = _split_hunk(h)

            idx = _find_subseq(src, old_seq)
            if idx < 0:
                idx = _find_subseq_rstrip(src, old_seq)
            if idx < 0:
                return (
                    f"⚠️ APPLY_DIFF_ERROR: no match for hunk in {path} "
                    f"(hunk {applied + 1} of {len(hunks)})\n"
                    + "\n".join(old_seq)
                )

            src = src[:idx] + new_seq + src[idx + len(old_seq):]
            applied += 1

        target.write_text("\n".join(src) + "\n", encoding="utf-8")
    except Exception as e:
        return f"⚠️ APPLY_DIFF_ERROR: {type(e).__name__}: {e}"
    finally:
        _release_git_lock(lock)

    total_lines = sum(len(h) for h in hunks)
    return f"OK: applied {len(hunks)} hunk(s) ({total_lines} lines) to {path}"


def get_tools() -> List[ToolEntry]:
    return [
        ToolEntry("apply_diff", {
            "name": "apply_diff",
            "description": (
                "Apply one or more context-anchored hunks to a single repo file "
                "in place, without rewriting the whole file. Hunk lines use the "
                "*** Update File vocabulary: ' context' (unchanged, leading "
                "space), '-removed', '+added'. Multiple hunks apply in order, "
                "each against the result of the previous one. On no match, "
                "returns a warning APPLY_DIFF_ERROR naming the file and echoing "
                "the unmatched hunk instead of modifying anything -- retry with "
                "an adjusted hunk or fall back to repo_write_commit."
            ),
            "parameters": {"type": "object", "properties": {
                "path": {"type": "string", "description": "Repo-relative file path."},
                "hunk": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Hunk lines (' context'/'-removed'/'+added'), or a list "
                        "of such hunks (list of list[str]) to apply in sequence."
                    ),
                },
            }, "required": ["path", "hunk"]},
        }, _apply_diff, is_code_tool=True),
    ]
