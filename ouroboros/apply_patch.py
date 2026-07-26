"""
Apply-patch shim for Claude Code CLI, and the shared hunk-matching engine
used both by that CLI shim and by the in-process `apply_diff` loop tool
(ouroboros/tools/apply_diff.py).

Writes apply_patch script to /usr/local/bin/ on import.

Supports: *** Update File, *** Add File, *** Delete File, *** End of File.

Single-source-of-truth note: `_norm_line`, `_find_subseq`, `_find_subseq_rstrip`
below are the ONE real implementation, used directly by `apply_update_file`
(this module) and by `ouroboros/tools/apply_diff.py`'s in-process tool. The
CLI shim written to /usr/local/bin/apply_patch must be a dependency-free
standalone script (it runs as a subprocess the Claude Code CLI invokes, with
no `ouroboros` package on its import path), so its copy of these functions
and of `apply_update_file` is generated from this module's own source via
`inspect.getsource()` in `_build_apply_patch_code()` below rather than
hand-duplicated — editing the real functions here automatically keeps the
CLI shim in sync, so there is exactly one place this matching logic lives.
"""
import inspect
import pathlib
import sys


def _norm_line(l: str) -> str:
    if l.startswith(" "):
        return l[1:]
    return l


def _find_subseq(hay, needle):
    if not needle:
        return 0
    n = len(needle)
    for i in range(0, len(hay) - n + 1):
        ok = True
        for j in range(n):
            if hay[i + j] != needle[j]:
                ok = False
                break
        if ok:
            return i
    return -1


def _find_subseq_rstrip(hay, needle):
    if not needle:
        return 0
    hay2 = [x.rstrip() for x in hay]
    needle2 = [x.rstrip() for x in needle]
    return _find_subseq(hay2, needle2)


def apply_update_file(path: str, hunks: "list[list[str]]"):
    """CLI-facing entry point: read `path` off disk, apply `hunks` in order,
    write the result back. Exits the process on failure (file not found,
    hunk match failure) — this is the contract the CLI shim's callers rely
    on. `ouroboros/tools/apply_diff.py` does NOT call this function directly
    (a tool must never sys.exit the whole loop process); it uses the shared
    matching primitives above directly and returns a structured ⚠️ string
    instead.
    """
    p = pathlib.Path(path)
    if not p.exists():
        sys.stderr.write(f"apply_patch: file not found: {path}\n")
        sys.exit(2)

    text = p.read_text(encoding="utf-8")
    src = text.splitlines()

    for hunk in hunks:
        old_seq = []
        new_seq = []
        for line in hunk:
            if line.startswith("+"):
                new_seq.append(line[1:])
            elif line.startswith("-"):
                old_seq.append(line[1:])
            else:
                c = _norm_line(line)
                old_seq.append(c)
                new_seq.append(c)

        idx = _find_subseq(src, old_seq)
        if idx < 0:
            idx = _find_subseq_rstrip(src, old_seq)
        if idx < 0:
            sys.stderr.write("apply_patch: failed to match hunk in file: " + path + "\n")
            sys.stderr.write("HUNK (old_seq):\n" + "\n".join(old_seq) + "\n")
            sys.exit(3)

        src = src[:idx] + new_seq + src[idx + len(old_seq):]

    p.write_text("\n".join(src) + "\n", encoding="utf-8")


def apply_add_file(path: str, content_lines: "list[str]"):
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(content_lines) + "\n", encoding="utf-8")


def apply_delete_file(path: str):
    p = pathlib.Path(path)
    if p.exists():
        p.unlink()
    else:
        sys.stderr.write(f"apply_patch: delete target not found (ignored): {path}\n")


def _is_action_boundary(line: str) -> bool:
    return line.startswith("*** ") and any(
        line.startswith(p) for p in (
            "*** Update File:", "*** Add File:", "*** Delete File:",
            "*** End Patch", "*** End of File",
        )
    )


def _cli_main():
    lines = sys.stdin.read().splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]

        if line.startswith("*** Begin Patch"):
            i += 1
            continue

        if line.startswith("*** Update File:"):
            path = line.split(":", 1)[1].strip()
            i += 1

            hunks = []
            cur = []
            while i < len(lines) and not _is_action_boundary(lines[i]):
                if lines[i].startswith("@@"):
                    if cur:
                        hunks.append(cur)
                        cur = []
                    i += 1
                    continue
                cur.append(lines[i])
                i += 1
            if cur:
                hunks.append(cur)
            # Skip optional *** End of File marker
            if i < len(lines) and lines[i].startswith("*** End of File"):
                i += 1

            apply_update_file(path, hunks)
            continue

        if line.startswith("*** Add File:"):
            path = line.split(":", 1)[1].strip()
            i += 1

            content_lines = []
            while i < len(lines) and not _is_action_boundary(lines[i]):
                l = lines[i]
                if l.startswith("+"):
                    content_lines.append(l[1:])
                elif l.strip():  # non-empty, non-+ line — treat as content
                    content_lines.append(l)
                i += 1
            # Skip optional *** End of File marker
            if i < len(lines) and lines[i].startswith("*** End of File"):
                i += 1

            apply_add_file(path, content_lines)
            continue

        if line.startswith("*** Delete File:"):
            path = line.split(":", 1)[1].strip()
            i += 1
            apply_delete_file(path)
            continue

        if line.startswith("*** End Patch"):
            i += 1
            continue

        if line.startswith("*** End of File"):
            i += 1
            continue

        if line.startswith("***"):
            sys.stderr.write(f"apply_patch: unknown directive: {line}\n")
            sys.exit(4)

        i += 1


APPLY_PATCH_PATH = pathlib.Path("/usr/local/bin/apply_patch")


def _build_apply_patch_code() -> str:
    """Assemble the standalone CLI shim's source text from this module's own
    function source via inspect.getsource() (single source of truth — see
    module docstring). The shim is a plain script with no `ouroboros` import,
    so its text embeds the real function bodies rather than importing them.
    """
    funcs = (
        _norm_line,
        _find_subseq,
        _find_subseq_rstrip,
        apply_update_file,
        apply_add_file,
        apply_delete_file,
        _is_action_boundary,
    )
    body = "\n\n".join(inspect.getsource(fn) for fn in funcs)
    main_src = inspect.getsource(_cli_main).replace("_cli_main", "main")
    return (
        "#!/usr/bin/env python3\n"
        "import os\n"
        "import sys\n"
        "import pathlib\n\n"
        f"{body}\n\n"
        f"{main_src}\n"
        'if __name__ == "__main__":\n'
        "    main()\n"
    )


def install():
    """Install apply_patch script to /usr/local/bin/."""
    APPLY_PATCH_PATH.parent.mkdir(parents=True, exist_ok=True)
    APPLY_PATCH_PATH.write_text(_build_apply_patch_code(), encoding="utf-8")
    APPLY_PATCH_PATH.chmod(0o755)
