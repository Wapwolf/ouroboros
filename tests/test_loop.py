"""Tests for ouroboros/loop.py (U4): run_llm_loop's tool-schema assembly.

No test file existed for loop.py before this unit (verified: fork tests/
had zero coverage of loop.py itself, per the plan's Risks section). This
file has two jobs:

1. CHARACTERIZATION: pin run_llm_loop's current default behavior (no
   `tool_names` argument) so the KTD-7 gate parameter cannot silently
   change what every existing non-evolve caller sees. Written and run
   against the *unmodified* loop.py first; must still pass unchanged
   after the tool_names parameter is added.
2. NEW BEHAVIOR: a passed `tool_names` set restricts the assembled
   schema list to exactly those names (plus the always-on
   list_available_tools/enable_tools meta-tools), instead of falling
   back to the module-level CORE_TOOL_NAMES constant.

Run: python -m pytest tests/test_loop.py -q
"""

from __future__ import annotations

import pathlib
import queue
from typing import Any, Dict, List, Optional, Tuple

import pytest

from ouroboros.tools.registry import ToolRegistry


# The exact core-tool schema name set as of this unit's baseline (captured
# via `ToolRegistry(...).schemas(core_only=True)` against the unmodified
# registry, before any loop.py change). If this set ever needs to change,
# it must change because CORE_TOOL_NAMES or the registered tools changed
# on purpose -- not as a side effect of the tool_names gate.
_EXPECTED_DEFAULT_CORE_SCHEMA_NAMES = {
    "analyze_screenshot", "browse_page", "browser_action", "chat_history",
    "claude_code_edit", "drive_list", "drive_read", "drive_write",
    "enable_tools", "get_task_result", "git_diff", "git_status",
    "knowledge_read", "knowledge_write", "list_available_tools",
    "promote_to_stable", "repo_commit_push", "repo_list", "repo_read",
    "repo_write_commit", "request_restart", "run_shell", "schedule_task",
    "send_owner_message", "switch_model", "update_identity",
    "update_scratchpad", "wait_for_task", "web_search",
}


class _FakeLLMClient:
    """Minimal duck-typed stand-in for LLMClient. run_llm_loop only calls
    .default_model() and .chat(...) on its `llm` argument -- no need to hit
    OpenRouter or subclass the real client for these tests.

    Records the `tools` kwarg from the most recent .chat() call so tests
    can inspect exactly what schema list run_llm_loop assembled and sent.
    """

    def __init__(self, model: str = "google/gemini-3.1-flash-lite-preview"):
        self._model = model
        self.last_tools: Optional[List[Dict[str, Any]]] = None
        self.call_count = 0

    def default_model(self) -> str:
        return self._model

    def chat(
        self,
        messages: List[Dict[str, Any]],
        model: str,
        tools: Optional[List[Dict[str, Any]]] = None,
        reasoning_effort: str = "medium",
        max_tokens: int = 16384,
        tool_choice: str = "auto",
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        self.call_count += 1
        self.last_tools = tools
        # No tool_calls, non-empty content -> run_llm_loop treats this as a
        # final response and returns immediately (single round).
        return (
            {"role": "assistant", "content": "done", "tool_calls": []},
            {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0001},
        )


def _make_registry(tmp_path: pathlib.Path) -> ToolRegistry:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    drive_root = tmp_path / "drive"
    drive_root.mkdir()
    return ToolRegistry(repo_dir=repo_dir, drive_root=drive_root)


def _run_loop(tmp_path, tools, llm, **kwargs):
    from ouroboros.loop import run_llm_loop

    drive_logs = tmp_path / "logs"
    drive_logs.mkdir(exist_ok=True)
    return run_llm_loop(
        messages=[{"role": "user", "content": "hello"}],
        tools=tools,
        llm=llm,
        drive_logs=drive_logs,
        emit_progress=lambda _msg: None,
        incoming_messages=queue.Queue(),
        task_id="test-task",
        **kwargs,
    )


# --- Characterization: current default behavior, must survive the change ---

def test_default_tool_schema_names_unchanged_with_no_tool_names_arg(tmp_path):
    """run_llm_loop with no tool_names argument must assemble exactly the
    same schema-name set as today's tools.schemas(core_only=True) call --
    proving the new optional parameter does not alter any existing
    (non-evolve) caller's behavior when it isn't passed."""
    reg = _make_registry(tmp_path)
    llm = _FakeLLMClient()

    final_text, accumulated_usage, llm_trace = _run_loop(tmp_path, reg, llm)

    assert llm.call_count == 1
    assert final_text == "done"
    sent_names = {t["function"]["name"] for t in llm.last_tools}
    assert sent_names == _EXPECTED_DEFAULT_CORE_SCHEMA_NAMES


def test_default_tool_schema_matches_direct_registry_call(tmp_path):
    """Belt-and-suspenders characterization: the schema list run_llm_loop
    sends to the LLM (with no tool_names arg) must be name-identical to a
    direct `tools.schemas(core_only=True)` call on the same registry --
    the exact call site KTD-7 identifies as needing to become
    configurable, proven unchanged in its default path."""
    reg = _make_registry(tmp_path)
    llm = _FakeLLMClient()
    expected_names = {s["function"]["name"] for s in reg.schemas(core_only=True)}

    _run_loop(tmp_path, reg, llm)

    sent_names = {t["function"]["name"] for t in llm.last_tools}
    assert sent_names == expected_names


# --- New behavior: ToolRegistry.schemas(only=...) is the seam tool_names
# will route through. Drive that seam directly first (registry-level),
# before exercising it via run_llm_loop's new tool_names parameter.

def test_registry_schemas_only_restricts_to_given_names(tmp_path):
    """ToolRegistry.schemas(only={...}) should return schemas for exactly
    the given tool names (plus the always-on discovery meta-tools),
    regardless of CORE_TOOL_NAMES -- the seam run_llm_loop's new
    tool_names parameter will route through."""
    reg = _make_registry(tmp_path)
    restricted = {"repo_read", "repo_list", "git_status", "git_diff", "run_shell"}

    result = reg.schemas(only=restricted)

    names = {s["function"]["name"] for s in result}
    assert "claude_code_edit" not in names
    assert restricted <= names
    # Nothing beyond the requested set + the two discovery meta-tools.
    assert names <= (restricted | {"list_available_tools", "enable_tools"})


def test_tool_names_restricts_schema_to_exactly_the_given_set(tmp_path):
    """Passing tool_names to run_llm_loop should exclude claude_code_edit
    and include only the caller-supplied evolve-native set (plus the
    always-on discovery meta-tools), regardless of CORE_TOOL_NAMES -- this
    is the actual call site (loop.py's tools.schemas(core_only=True)) KTD-7
    identifies as needing to become configurable."""
    reg = _make_registry(tmp_path)
    llm = _FakeLLMClient()
    restricted = {"repo_read", "repo_list", "git_status", "git_diff", "run_shell"}

    _run_loop(tmp_path, reg, llm, tool_names=restricted)

    sent_names = {t["function"]["name"] for t in llm.last_tools}
    assert "claude_code_edit" not in sent_names
    assert restricted <= sent_names
    assert sent_names <= (restricted | {"list_available_tools", "enable_tools"})
