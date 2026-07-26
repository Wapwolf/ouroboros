"""Tests for the apply_diff tool (U3): exposes apply_patch.py's hunk-matching
engine as an in-process ToolEntry the agentic loop can call directly.

Run: python -m pytest tests/test_apply_diff.py -q
"""

from __future__ import annotations

import json
import pathlib

import pytest

from ouroboros.tools.registry import ToolContext


def _make_ctx(tmp_path: pathlib.Path) -> ToolContext:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    drive_root = tmp_path / "drive"
    drive_root.mkdir()
    return ToolContext(repo_dir=repo_dir, drive_root=drive_root)


def _write(ctx: ToolContext, rel: str, content: str) -> pathlib.Path:
    p = ctx.repo_dir / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def test_happy_path_applies_unambiguous_hunk(tmp_path):
    from ouroboros.tools.apply_diff import _apply_diff

    ctx = _make_ctx(tmp_path)
    _write(ctx, "greet.py", "def greet():\n    print('hello')\n    return None\n")

    hunk = [
        " def greet():",
        "-    print('hello')",
        "+    print('hello world')",
        "     return None",
    ]
    result = _apply_diff(ctx, path="greet.py", hunk=hunk)

    assert not result.startswith("\u26a0\ufe0f"), result
    assert "OK" in result
    new_content = (ctx.repo_dir / "greet.py").read_text(encoding="utf-8")
    assert "print('hello world')" in new_content
    assert "print('hello')\n" not in new_content.replace("print('hello world')\n", "")


def test_whitespace_only_drift_matches_via_rstrip_fallback(tmp_path):
    from ouroboros.tools.apply_diff import _apply_diff

    ctx = _make_ctx(tmp_path)
    # File has trailing whitespace on a line the hunk's context/old lines lack.
    _write(ctx, "trail.py", "def f():\n    x = 1   \n    return x\n")

    hunk = [
        " def f():",
        "-    x = 1",
        "+    x = 2",
        "     return x",
    ]
    result = _apply_diff(ctx, path="trail.py", hunk=hunk)

    assert not result.startswith("\u26a0\ufe0f"), result
    new_content = (ctx.repo_dir / "trail.py").read_text(encoding="utf-8")
    assert "x = 2" in new_content
    assert "x = 1" not in new_content


def test_no_match_returns_structured_error_and_does_not_modify_file(tmp_path):
    from ouroboros.tools.apply_diff import _apply_diff

    ctx = _make_ctx(tmp_path)
    original = "def f():\n    return 1\n"
    _write(ctx, "nomatch.py", original)

    hunk = [
        " def totally_absent():",
        "-    return 999",
        "+    return 1000",
    ]
    result = _apply_diff(ctx, path="nomatch.py", hunk=hunk)

    assert result.startswith("\u26a0\ufe0f APPLY_DIFF_ERROR")
    assert "nomatch.py" in result
    assert "totally_absent" in result
    assert (ctx.repo_dir / "nomatch.py").read_text(encoding="utf-8") == original


def test_ambiguous_match_uses_first_occurrence(tmp_path):
    """_find_subseq's documented behavior is first-occurrence -- inherited
    from apply_patch.py, not new to this tool, but must be an explicit test
    per the plan's U3 scenario list rather than an unstated assumption."""
    from ouroboros.tools.apply_diff import _apply_diff

    ctx = _make_ctx(tmp_path)
    content = (
        "marker_a\n"
        "dup\n"
        "line\n"
        "marker_b\n"
        "dup\n"
        "line\n"
        "marker_c\n"
    )
    _write(ctx, "ambiguous.py", content)

    hunk = [
        " dup",
        "-line",
        "+replaced",
    ]
    result = _apply_diff(ctx, path="ambiguous.py", hunk=hunk)

    assert not result.startswith("\u26a0\ufe0f"), result
    lines = (ctx.repo_dir / "ambiguous.py").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "marker_a"
    assert lines[1] == "dup"
    assert lines[2] == "replaced"
    assert lines[3] == "marker_b"
    assert lines[4] == "dup"
    assert lines[5] == "line"  # second occurrence untouched
    assert lines[6] == "marker_c"


def test_file_does_not_exist_returns_structured_error(tmp_path):
    from ouroboros.tools.apply_diff import _apply_diff

    ctx = _make_ctx(tmp_path)
    hunk = [" context", "-old", "+new"]

    result = _apply_diff(ctx, path="does/not/exist.py", hunk=hunk)

    assert result.startswith("\u26a0\ufe0f")
    assert "exist.py" in result
    assert not (ctx.repo_dir / "does" / "not" / "exist.py").exists()


def test_multiple_hunks_applied_sequentially_against_updated_source(tmp_path):
    from ouroboros.tools.apply_diff import _apply_diff

    ctx = _make_ctx(tmp_path)
    _write(
        ctx,
        "multi.py",
        "def a():\n    return 1\n\n\ndef b():\n    return 2\n",
    )

    hunks = [
        [
            " def a():",
            "-    return 1",
            "+    return 100",
        ],
        [
            " def b():",
            "-    return 2",
            "+    return 200",
        ],
    ]
    result = _apply_diff(ctx, path="multi.py", hunk=hunks)

    assert not result.startswith("\u26a0\ufe0f"), result
    new_content = (ctx.repo_dir / "multi.py").read_text(encoding="utf-8")
    assert "return 100" in new_content
    assert "return 200" in new_content
    assert "return 1\n" not in new_content
    assert "return 2\n" not in new_content


def test_multiple_hunks_second_hunk_no_match_leaves_file_unmodified(tmp_path):
    """If any hunk in a multi-hunk call fails to match, the whole call fails
    structurally rather than leaving a half-applied file on disk."""
    from ouroboros.tools.apply_diff import _apply_diff

    ctx = _make_ctx(tmp_path)
    original = "def a():\n    return 1\n\n\ndef b():\n    return 2\n"
    _write(ctx, "partial.py", original)

    hunks = [
        [
            " def a():",
            "-    return 1",
            "+    return 100",
        ],
        [
            " def totally_absent():",
            "-    return 999",
            "+    return 1000",
        ],
    ]
    result = _apply_diff(ctx, path="partial.py", hunk=hunks)

    assert result.startswith("\u26a0\ufe0f APPLY_DIFF_ERROR")
    assert (ctx.repo_dir / "partial.py").read_text(encoding="utf-8") == original


def test_path_confinement_blocks_dotdot_escape(tmp_path):
    """Document-review finding: apply_patch.py's raw pathlib.Path(path) has
    no confinement. This proves the tool-level fix (ctx.repo_path()) blocks
    a '../' traversal attempt instead of writing outside the repo tree."""
    from ouroboros.tools.apply_diff import _apply_diff

    ctx = _make_ctx(tmp_path)
    outside_target = tmp_path / "outside.txt"
    outside_target.write_text("secret\n", encoding="utf-8")

    hunk = [" secret", "-secret", "+leaked"]
    result = _apply_diff(ctx, path="../outside.txt", hunk=hunk)

    assert result.startswith("\u26a0\ufe0f")
    assert outside_target.read_text(encoding="utf-8") == "secret\n"


def test_path_confinement_blocks_absolute_path_escape(tmp_path):
    """Document-review finding, sharpened: ctx.repo_path() alone
    ((repo_dir / safe_relpath(rel)).resolve()) does NOT stop an absolute
    path, because pathlib's `/` operator treats an absolute right-hand
    operand as an override of the left side -- safe_relpath only blocks
    '..' traversal and leading '/', not a drive-letter absolute path (e.g.
    'C:/Windows/...') or a POSIX absolute path with no leading '/' after
    lstrip tricks. apply_diff must refuse such a path rather than resolve
    it outside repo_dir. This is the specific confinement gap document
    review caught and this test proves it is actually blocked."""
    from ouroboros.tools.apply_diff import _apply_diff

    ctx = _make_ctx(tmp_path)
    outside_target = tmp_path / "outside_abs.txt"
    outside_target.write_text("secret\n", encoding="utf-8")

    hunk = [" secret", "-secret", "+leaked"]
    result = _apply_diff(ctx, path=str(outside_target), hunk=hunk)

    assert result.startswith("\u26a0\ufe0f"), (
        f"absolute path {outside_target} was not blocked by confinement: {result}"
    )
    assert outside_target.read_text(encoding="utf-8") == "secret\n"


# ---------------------------------------------------------------------------
# _compact_tool_call_arguments -- context.py history compaction
# ---------------------------------------------------------------------------


def test_compact_tool_call_arguments_strips_apply_diff_hunk():
    """apply_diff's hunk field should be replaced by {_truncated: True} when
    compacting old history rounds."""
    from ouroboros.context import _compact_tool_call_arguments

    big_hunk = [" context", "-old line", "+new line"] * 50  # 150 entries, large JSON
    args_json = json.dumps({"path": "foo.py", "hunk": big_hunk})

    result = _compact_tool_call_arguments("apply_diff", args_json)

    assert result["name"] == "apply_diff"
    out = json.loads(result["arguments"])
    # hunk must be replaced with the _truncated sentinel
    assert out["hunk"] == {"_truncated": True}
    # path must be preserved
    assert out["path"] == "foo.py"


def test_compact_tool_call_arguments_repo_write_commit():
    """repo_write_commit content field should also be stripped."""
    from ouroboros.context import _compact_tool_call_arguments

    args_json = json.dumps({
        "path": "ouroboros/utils.py",
        "content": "x" * 10000,
        "commit_message": "refactor: improve utils",
    })

    result = _compact_tool_call_arguments("repo_write_commit", args_json)

    out = json.loads(result["arguments"])
    assert out["content"] == {"_truncated": True}
    assert out["path"] == "ouroboros/utils.py"
    assert out["commit_message"] == "refactor: improve utils"


def test_compact_tool_call_arguments_passthrough_for_small_args():
    """Small args for non-large-content tools should be returned unchanged."""
    from ouroboros.context import _compact_tool_call_arguments

    args_json = json.dumps({"query": "hello"})
    result = _compact_tool_call_arguments("web_search", args_json)
    assert result["arguments"] == args_json
