"""VPS launcher wake-cycle tests (U16, guardian integration).

vps_launcher.main is AMI's one-wake-cycle entrypoint: init supervisor state
under OUROBOROS_HOME, build the guardian IPC client (GUARDIAN_IPC_URL /
GUARDIAN_IPC_TOKEN) and the OpenRouter persona drafting (KTD-12), run
PROrgan.run_once, exit. These tests drive it end-to-end against the same fake
guardian (real HTTP) the client tests use, with the LLM seam faked — no model,
no network beyond loopback.

Run (UTF-8, as on Linux): PYTHONUTF8=1 python -m pytest tests/test_vps_launcher.py
"""

import json

import pytest

from tests.test_guardian_client import TOKEN, FakeGuardian, _free_port, _vector


@pytest.fixture
def guardian():
    fake = FakeGuardian()
    yield fake
    fake.close()


@pytest.fixture
def vps_env(monkeypatch, tmp_path, guardian):
    """A valid VPS boot environment: a real workspace home and the fake
    guardian's address + bootstrap token."""
    home = tmp_path / "ouroboros-home"
    home.mkdir()
    monkeypatch.setenv("OUROBOROS_HOME", str(home))
    monkeypatch.setenv("GUARDIAN_IPC_URL", guardian.url)
    monkeypatch.setenv("GUARDIAN_IPC_TOKEN", TOKEN)
    return home


class FakeLLM:
    """Stands in for ouroboros.llm.LLMClient: records chat calls, returns a
    canned persona draft. Mirrors the (messages, model) -> (message_dict,
    usage_dict) contract of LLMClient.chat (KTD-12)."""

    def __init__(self, reply="Интересный пост — резонирует с моими циклами.",
                 usage=None):
        self.reply = reply
        self.usage = usage or {"cost": 0.001}
        self.calls = []

    def chat(self, messages, model, **kwargs):
        self.calls.append({"messages": messages, "model": model})
        return {"role": "assistant", "content": self.reply}, dict(self.usage)

    def default_model(self):
        return "test/default-model"


def test_draft_fn_maps_the_event_to_one_llm_chat_call_within_the_limit():
    """The launcher's draft_fn wraps LLMClient.chat: the wake event's content
    reaches the prompt, the persona rides as the system message, and the
    returned text is hard-capped at Telegram's 4096 chars."""
    import vps_launcher

    llm = FakeLLM(reply="д" * 5000)  # over Telegram's cap
    draft_fn = vps_launcher.build_draft_fn(llm, persona="Я — АМИ.", model="test/model")
    event = _vector("fetch response with a session")["event"]

    text = draft_fn(event)

    assert len(text) <= 4096
    (call,) = llm.calls
    assert call["model"] == "test/model"
    prompt = json.dumps(call["messages"], ensure_ascii=False)
    assert "Новый пост" in prompt  # the post's text reached the drafting prompt
    assert "Я — АМИ." in prompt    # the persona rides along


def test_draft_fn_carries_redraft_feedback_into_the_prompt():
    """A redraft wake (the owner rejected the previous attempt) must put the
    owner's reason in front of the model, so the new draft addresses it."""
    import vps_launcher

    llm = FakeLLM()
    draft_fn = vps_launcher.build_draft_fn(llm, persona="Я — АМИ.")
    event = _vector("subscriber_message redraft carries owner rejection reason")

    draft_fn(event)

    (call,) = llm.calls
    prompt = json.dumps(call["messages"], ensure_ascii=False)
    assert "слишком формально" in prompt  # the owner's rejection reason


def test_main_with_no_pending_session_exits_0_without_drafting(
    vps_env, guardian, monkeypatch, caplog
):
    """The stray-start contract (KTD-9/U8): started with nothing queued, main
    fetches once, drafts nothing, and exits 0 cleanly. And the boot log no
    longer claims a wired supervisor loop it did not start."""
    import logging

    import vps_launcher

    llm = FakeLLM()
    monkeypatch.setattr(vps_launcher, "LLMClient", lambda: llm)

    with caplog.at_level(logging.INFO):
        exit_code = vps_launcher.main()

    assert exit_code == 0
    assert llm.calls == []  # nothing was drafted
    assert [r["path"] for r in guardian.requests] == ["/session"]
    assert guardian.requests[0]["authorization"] == f"Bearer {TOKEN}"
    # The false U9-era success line is gone: the log states what happened.
    assert not any(
        "supervisor loop wired" in record.getMessage() for record in caplog.records
    )
    assert any("no pending session" in record.getMessage() for record in caplog.records)


def test_main_with_a_queued_session_runs_one_full_draft_cycle(
    vps_env, guardian, monkeypatch
):
    """One wake cycle end-to-end: main fetches the queued session, drafts via
    the (faked) LLM, submits the draft by event_id, and reports completion with
    spend — every request carrying the bootstrap bearer."""
    import vps_launcher

    wake_response = _vector("fetch response with a session")
    guardian.script("/session", 200, wake_response)
    llm = FakeLLM(reply="Наблюдаю за этим постом с интересом.")
    monkeypatch.setattr(vps_launcher, "LLMClient", lambda: llm)

    exit_code = vps_launcher.main()

    assert exit_code == 0
    assert [r["path"] for r in guardian.requests] == ["/session", "/draft", "/completion"]
    assert all(r["authorization"] == f"Bearer {TOKEN}" for r in guardian.requests)

    event_id = wake_response["event"]["event_id"]
    draft = guardian.requests[1]["body"]
    assert draft["event_id"] == event_id
    assert draft["kind"] == "draft"
    assert draft["text"] == "Наблюдаю за этим постом с интересом."
    completion = guardian.requests[2]["body"]
    assert completion["event_id"] == event_id
    assert "spend" in completion

    assert len(llm.calls) == 1  # exactly one persona drafting call


def test_main_inits_state_under_home_and_records_the_event_to_memory(
    vps_env, guardian, monkeypatch
):
    """The launcher wires the whole organ, not just the transport: supervisor
    state is initialized under OUROBOROS_HOME, AMI's identity file is the
    drafting persona, and the worked event lands in the memory journal — with
    subscriber content tagged untrusted (R20) on the way in."""
    import json as _json

    import vps_launcher
    from supervisor import state

    subscriber_event = _vector("subscriber_message redraft carries owner rejection reason")
    guardian.script(
        "/session", 200, {"version": 1, "status": "session", "event": subscriber_event}
    )
    llm = FakeLLM(reply="Тёплый ответ подписчику.")
    monkeypatch.setattr(vps_launcher, "LLMClient", lambda: llm)

    assert vps_launcher.main() == 0

    # supervisor.state.init(OUROBOROS_HOME) ran: paths resolve under the home.
    assert state.DRIVE_ROOT == vps_env

    # AMI's identity file is the persona (system message) for drafting.
    (call,) = llm.calls
    assert call["messages"][0]["role"] == "system"
    assert "I am Ouroboros" in call["messages"][0]["content"]

    # The event's content was recorded to the journal, tagged untrusted (R20).
    journal = vps_env / "memory" / "scratchpad_journal.jsonl"
    assert journal.exists()
    (line,) = [l for l in journal.read_text(encoding="utf-8").splitlines() if l.strip()]
    entry = _json.loads(line)
    assert entry["text"] == subscriber_event["content"]["text"]
    assert entry["untrusted"] is True
    assert entry["source"] == "subscriber_message"


def test_completion_reports_the_real_openrouter_spend(vps_env, guardian, monkeypatch):
    """KTD-6: the guardian's budget ledger decrements by AMI's per-wake cost
    self-report, so the completion must carry the drafting call's real
    OpenRouter cost (LLMClient.chat's usage_dict cost, in USD) — not a
    hardcoded zero that silently undercounts the ledger."""
    import vps_launcher

    guardian.script("/session", 200, _vector("fetch response with a session"))
    llm = FakeLLM(
        reply="Комментарий.",
        usage={"prompt_tokens": 210, "completion_tokens": 42, "cost": 0.0042},
    )
    monkeypatch.setattr(vps_launcher, "LLMClient", lambda: llm)

    assert vps_launcher.main() == 0

    completion = guardian.requests[2]["body"]
    assert completion["spend"]["total_usd"] == pytest.approx(0.0042)
    assert completion["spend"]["sources"]["openrouter"] == pytest.approx(0.0042)


def test_main_warns_when_the_bootstrap_token_is_unset(
    vps_env, guardian, monkeypatch, caplog
):
    """An unset GUARDIAN_IPC_TOKEN cannot authenticate (KTD-11 bootstrap auth):
    main still runs the cycle — the guardian answers 401 and the client
    surfaces AUTH_FAILED — but the boot log names the missing variable so the
    operator sees the cause, not just the rejection."""
    import logging

    import vps_launcher

    monkeypatch.delenv("GUARDIAN_IPC_TOKEN", raising=False)
    monkeypatch.setattr(vps_launcher, "LLMClient", lambda: FakeLLM())

    with caplog.at_level(logging.WARNING):
        exit_code = vps_launcher.main()

    assert exit_code == 0  # a credential-less stray start must not crash-loop
    assert any(
        "GUARDIAN_IPC_TOKEN" in record.getMessage()
        for record in caplog.records
        if record.name == "vps_launcher"
    )


def test_main_fails_loudly_when_the_guardian_is_unreachable(monkeypatch, tmp_path):
    """No guardian at the address must not crash with a traceback OR exit 0 as
    if the cycle ran: main logs the transport failure and returns a distinct
    non-zero code (not the home-guard's 2)."""
    import vps_launcher

    home = tmp_path / "ouroboros-home"
    home.mkdir()
    monkeypatch.setenv("OUROBOROS_HOME", str(home))
    monkeypatch.setenv("GUARDIAN_IPC_URL", f"http://127.0.0.1:{_free_port()}")
    monkeypatch.setenv("GUARDIAN_IPC_TOKEN", "irrelevant")
    monkeypatch.setattr(vps_launcher, "LLMClient", lambda: FakeLLM())

    exit_code = vps_launcher.main()

    assert exit_code == 1


# --- U5: evolve wake wiring (build_evolve_fn + main's evolve branch) ------
#
# An evolve wake does NOT take the single-shot draft path. It runs the
# agentic edit loop (run_llm_loop) with the U4 evolve tool set, wires the
# wake's budget_hint into the loop's own spend cap (R4/KTD-4), and reports
# the loop's REAL accumulated cost as the completion's spend (R6). The loop
# itself is injected here so these tests prove the WIRING without a model:
# what tool set, what task_type, what budget, what spend, and what happens
# to a local commit that never reached the remote (R3 case 3).


def _evolve_wake():
    return _vector("evolve session wake payload")


class RecordingLoop:
    """Stands in for ouroboros.loop.run_llm_loop. Records the kwargs it was
    called with (the whole point of these tests) and returns the real
    (final_text, accumulated_usage, llm_trace) triple the loop returns."""

    def __init__(self, usage=None, side_effect=None, raises=None):
        self.calls = []
        self._usage = usage if usage is not None else {"cost": 0.02}
        self._side_effect = side_effect
        self._raises = raises

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self._side_effect is not None:
            self._side_effect()
        if self._raises is not None:
            raise self._raises
        return "evolve complete", dict(self._usage), {}


def _git(repo, *args):
    import subprocess

    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=str(repo), capture_output=True, text=True, check=True,
    ).stdout.strip()


def _workspace_clone(tmp_path, branch="ouroboros"):
    """A persistent per-box workspace clone with a real remote — the shape an
    evolve wake actually runs against (AMI's clone is reused across wakes, not
    a fresh per-wake checkout), so a stray local commit really would survive."""
    import subprocess

    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", branch, str(remote)],
                   check=True, capture_output=True)
    repo = tmp_path / "workspace"
    subprocess.run(["git", "clone", str(remote), str(repo)],
                   check=True, capture_output=True)
    (repo / "seed.txt").write_text("seed\n", encoding="utf-8")
    _git(repo, "add", "seed.txt")
    _git(repo, "commit", "-m", "seed")
    _git(repo, "push", "origin", branch)
    return repo


def test_evolve_fn_runs_the_loop_with_the_evolve_tool_set_and_budget(tmp_path):
    """R2/R4/KTD-4: an evolve wake reaches run_llm_loop with (a) the U4 evolve
    tool-name set — native seam by default, so apply_diff/repo_write_commit are
    offered and claude_code_edit is NOT — (b) task_type 'evolution' so the
    loop's existing cost category applies, and (c) the wake's own
    budget_hint.remaining_usd as budget_remaining_usd, which is what arms the
    loop's existing >50% hard stop. A missing budget wire would leave the
    spend cap disarmed (None) while still looking like it ran."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    loop = RecordingLoop()
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", run_loop=loop,
    )

    evolve_fn(_evolve_wake())

    (call,) = loop.calls
    assert call["task_type"] == "evolution"
    # The wake vector's budget_hint.remaining_usd, wired through verbatim.
    assert call["budget_remaining_usd"] == pytest.approx(15.00)
    names = call["tool_names"]
    assert "apply_diff" in names and "repo_write_commit" in names
    assert "run_shell" in names            # the loop runs AMI's own tests
    assert "claude_code_edit" not in names  # native seam excludes the CLI


def test_evolve_fn_frames_the_owner_note_as_feedback_and_points_at_the_voice(tmp_path):
    """The owner's /evolve note is the cycle's direction, but it is feedback to
    weigh, not a script: the owner asked AMI to find its own character, so the
    prompt must not present the note as wording to copy. And because AMI's
    public voice lives OUTSIDE the repo (memory/identity.md is the drafting
    system prompt), the prompt has to say where it is — otherwise a
    personality note sends the loop hunting through code that cannot change
    how it sounds."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    loop = RecordingLoop()
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", run_loop=loop,
    )
    wake = _evolve_wake()
    wake["content"]["text"] = "Your comments read as flattering."

    evolve_fn(wake)

    (call,) = loop.calls
    prompt = call["messages"][0]["content"]
    assert "Your comments read as flattering." in prompt
    assert "feedback" in prompt.lower()
    assert "not a script" in prompt
    assert "memory/identity.md" in prompt
    assert "update_identity" in prompt


def test_evolve_prompt_requires_a_persona_log_commit_for_identity_changes(tmp_path):
    """identity.md lives outside git, so a cycle that only rewrites it moves
    no branch tip — and the guardian, which judges a cycle by that tip alone,
    holds evolve as a paid no-op. A one-line commit to a public persona log is
    the trace that lets it see the cycle land, while the identity itself stays
    private (upstream Ouroboros keeps identity.md out of git too)."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    loop = RecordingLoop()
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", run_loop=loop,
    )

    evolve_fn(_evolve_wake())

    (call,) = loop.calls
    assert "docs/persona-log.md" in call["messages"][0]["content"]


def test_evolve_prompt_orders_the_log_commit_before_the_identity_rewrite():
    """Commit the persona-log line first, with the tool that actually commits
    and pushes, and only then rewrite the identity, so a failed commit leaves
    the voice untouched. The launcher rolls back an unlogged identity anyway;
    the prompt says so, so AMI does not burn a cycle learning it."""
    import vps_launcher

    prompt = vps_launcher._EVOLVE_INSTRUCTIONS
    log_step = prompt.index("docs/persona-log.md")
    assert "repo_write_commit" in prompt[log_step:]
    assert log_step < prompt.rindex("update_identity")
    assert "rolled back" in prompt


def test_evolve_fn_reports_the_loops_real_accumulated_cost(tmp_path):
    """R6: the completion's spend is the loop's real accumulated cost, run
    through SpendTracker so the guardian's finite/non-negative guard is
    satisfied — not a hardcoded zero that would silently undercount the
    budget ledger the guardian decrements by."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    loop = RecordingLoop(usage={"prompt_tokens": 900, "cost": 0.4242})
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", run_loop=loop,
    )

    spend = evolve_fn(_evolve_wake())

    assert spend["total_usd"] == pytest.approx(0.4242)
    assert spend["sources"]["openrouter"] == pytest.approx(0.4242)


def test_evolve_fn_resets_a_local_commit_that_never_reached_the_remote(tmp_path):
    """R3 case 3, the case the plan's document review added: the model's own
    tests passed so it called repo_write_commit (which commits locally
    UNCONDITIONALLY), but the tool's independent pre-push pytest run failed —
    "Committed locally but NOT pushed". Because AMI's workspace is a
    PERSISTENT per-box clone reused across wakes, that stray commit would
    survive into the next wake and silently become the code AMI runs, without
    ever having passed the push gate. The wake must reset it away."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    pre_tip = _git(repo, "rev-parse", "HEAD")

    def commits_without_pushing():
        (repo / "evolved.py").write_text("# AMI's unpushed change\n", encoding="utf-8")
        _git(repo, "add", "evolved.py")
        _git(repo, "commit", "-m", "evolve: a change that failed the push gate")

    loop = RecordingLoop(side_effect=commits_without_pushing)
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", run_loop=loop,
    )

    evolve_fn(_evolve_wake())

    assert _git(repo, "rev-parse", "HEAD") == pre_tip  # stray commit is gone
    assert not (repo / "evolved.py").exists()          # and so is its content


def test_evolve_fn_keeps_a_commit_that_did_reach_the_remote(tmp_path):
    """R3 case 2 (the intended happy path): the model's tests passed AND the
    push succeeded, so the tracked branch's remote genuinely advanced. The
    reset must NOT fire here — undoing a successfully pushed evolution would
    throw away the entire point of the wake and desync the clone from its
    remote. This is the test that keeps the case-3 cleanup from overreaching."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)

    def commits_and_pushes():
        (repo / "evolved.py").write_text("# AMI's pushed change\n", encoding="utf-8")
        _git(repo, "add", "evolved.py")
        _git(repo, "commit", "-m", "evolve: a change that passed the push gate")
        _git(repo, "push", "origin", "ouroboros")

    loop = RecordingLoop(side_effect=commits_and_pushes)
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", run_loop=loop,
    )

    evolve_fn(_evolve_wake())

    assert (repo / "evolved.py").exists()  # the evolution survived
    assert _git(repo, "rev-parse", "HEAD") == _git(repo, "rev-parse", "origin/ouroboros")


def test_evolve_fn_resets_the_stray_commit_even_when_the_loop_crashes(tmp_path):
    """The cleanup is a finally, not a happy-path step: a loop that raises
    mid-cycle (crash, transport error, a tool exploding) must not leave the
    unpushed commit behind for the next wake to silently run. The exception
    still propagates — the launcher decides what to do with it, but it does
    so against a clean tree."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    pre_tip = _git(repo, "rev-parse", "HEAD")

    def commit_then_die():
        (repo / "half.py").write_text("# half-done\n", encoding="utf-8")
        _git(repo, "add", "half.py")
        _git(repo, "commit", "-m", "evolve: committed right before the crash")

    loop = RecordingLoop(side_effect=commit_then_die, raises=RuntimeError("loop died"))
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", run_loop=loop,
    )

    with pytest.raises(RuntimeError):
        evolve_fn(_evolve_wake())

    assert _git(repo, "rev-parse", "HEAD") == pre_tip


def _drive_with_identity(tmp_path, text):
    drive = tmp_path / "drive"
    (drive / "memory").mkdir(parents=True)
    if text is not None:
        (drive / "memory" / "identity.md").write_text(text, encoding="utf-8")
    return drive


def test_evolve_fn_rolls_back_an_identity_change_when_its_log_commit_was_reset(tmp_path):
    """update_identity writes the drive at once, but the persona-log commit
    that makes the change visible can still be dropped (tests red, push
    refused). The R3 reset puts git back; if the identity stayed, AMI would
    draft in a voice the guardian just reported as NOTHING LANDED. The
    identity has to land with its trace or not at all."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    drive = _drive_with_identity(tmp_path, "old voice\n")
    identity = drive / "memory" / "identity.md"

    def rewrites_identity_then_commit_is_dropped():
        identity.write_text("new voice\n", encoding="utf-8")
        (repo / "persona-log.md").write_text("- changed voice\n", encoding="utf-8")
        _git(repo, "add", "persona-log.md")
        _git(repo, "commit", "-m", "persona-log: a line that never got pushed")

    loop = RecordingLoop(side_effect=rewrites_identity_then_commit_is_dropped)
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", drive_root=drive, run_loop=loop,
    )

    evolve_fn(_evolve_wake())

    assert identity.read_text(encoding="utf-8") == "old voice\n"


def test_evolve_fn_removes_an_identity_created_by_a_cycle_that_landed_nothing(tmp_path):
    """Same rule with no identity before the cycle: nothing landed, so the
    file the cycle created must not outlive it."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    drive = _drive_with_identity(tmp_path, None)
    identity = drive / "memory" / "identity.md"

    loop = RecordingLoop(
        side_effect=lambda: identity.write_text("new\n", encoding="utf-8"))
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", drive_root=drive, run_loop=loop,
    )

    evolve_fn(_evolve_wake())

    assert not identity.exists()


def test_a_failed_identity_rollback_does_not_mask_the_loops_own_error(
    tmp_path, monkeypatch
):
    """The rollback runs in the same finally as the R3 reset, and the same rule
    holds: a backstop that raises would replace the loop's real error."""
    import pathlib

    import vps_launcher

    repo = _workspace_clone(tmp_path)
    drive = _drive_with_identity(tmp_path, "old voice\n")
    identity = drive / "memory" / "identity.md"

    def rewrite_then_die():
        identity.write_text("new voice\n", encoding="utf-8")

    def refuse(self, data):
        raise PermissionError("drive is read-only")

    monkeypatch.setattr(pathlib.Path, "write_bytes", refuse)
    loop = RecordingLoop(side_effect=rewrite_then_die,
                         raises=RuntimeError("loop died"))
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", drive_root=drive, run_loop=loop,
    )

    with pytest.raises(RuntimeError, match="loop died"):
        evolve_fn(_evolve_wake())


def test_evolve_fn_keeps_an_identity_change_whose_log_commit_landed(tmp_path):
    """The rollback must not overreach: once the persona-log commit reached the
    remote, the guardian sees the cycle land, and the new identity is exactly
    what the owner asked for."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    drive = _drive_with_identity(tmp_path, "old voice\n")
    identity = drive / "memory" / "identity.md"

    def rewrites_identity_and_pushes_the_log():
        identity.write_text("new voice\n", encoding="utf-8")
        (repo / "persona-log.md").write_text("- changed voice\n", encoding="utf-8")
        _git(repo, "add", "persona-log.md")
        _git(repo, "commit", "-m", "persona-log: changed voice")
        _git(repo, "push", "origin", "ouroboros")

    loop = RecordingLoop(side_effect=rewrites_identity_and_pushes_the_log)
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", drive_root=drive, run_loop=loop,
    )

    evolve_fn(_evolve_wake())

    assert identity.read_text(encoding="utf-8") == "new voice\n"


def test_main_wires_the_home_into_the_identity_rollback(
    vps_env, guardian, monkeypatch, tmp_path
):
    """The rollback only protects production if main hands build_evolve_fn the
    same drive root update_identity writes to (OUROBOROS_HOME)."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    monkeypatch.setenv("OUROBOROS_CODE_DIR", str(repo))
    guardian.script("/session", 200,
                    {"version": 1, "status": "session", "event": _evolve_wake()})
    monkeypatch.setattr(vps_launcher, "LLMClient", lambda: FakeLLM())
    identity = vps_env / "memory" / "identity.md"

    def rewrites_identity_only():
        identity.parent.mkdir(parents=True, exist_ok=True)
        identity.write_text("unlogged voice\n", encoding="utf-8")

    monkeypatch.setattr(vps_launcher, "run_llm_loop",
                        RecordingLoop(side_effect=rewrites_identity_only))

    assert vps_launcher.main() == 0

    assert not identity.exists() or (
        identity.read_text(encoding="utf-8") != "unlogged voice\n")


def test_main_runs_an_evolve_wake_without_ever_submitting_a_draft(
    vps_env, guardian, monkeypatch, tmp_path
):
    """End-to-end through main: an evolve wake fetches its session, runs the
    agentic loop, and reports completion — with NO /draft request at any point
    (Open Question 1, resolved: evolve produces no owner-facing text, and the
    guardian's submit_draft guard rejects a type: evolve event anyway, so a
    fallthrough to the draft path would fail the wake outright). The
    completion carries the loop's real cost, not the draft path's."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    monkeypatch.setenv("OUROBOROS_CODE_DIR", str(repo))
    guardian.script("/session", 200,
                    {"version": 1, "status": "session", "event": _evolve_wake()})
    llm = FakeLLM()
    monkeypatch.setattr(vps_launcher, "LLMClient", lambda: llm)
    loop = RecordingLoop(usage={"cost": 0.31})
    monkeypatch.setattr(vps_launcher, "run_llm_loop", loop)

    assert vps_launcher.main() == 0

    assert [r["path"] for r in guardian.requests] == ["/session", "/completion"]
    assert len(loop.calls) == 1  # the agentic loop ran
    assert llm.calls == []       # the single-shot draft path did NOT
    completion = guardian.requests[1]["body"]
    assert completion["event_id"] == _evolve_wake()["event_id"]
    assert completion["spend"]["total_usd"] == pytest.approx(0.31)


def test_main_still_takes_the_draft_path_for_non_evolve_wakes(
    vps_env, guardian, monkeypatch
):
    """Regression coverage for the branch point, per U5's execution note:
    adding the evolve branch must leave channel_post/subscriber_message/
    owner_message wakes on the original single-shot draft path — they still
    submit a draft and never reach the agentic loop. The evolve branch is an
    addition alongside the existing wakes, not a replacement for them."""
    import vps_launcher

    guardian.script("/session", 200, _vector("fetch response with a session"))
    llm = FakeLLM(reply="Обычный комментарий.")
    monkeypatch.setattr(vps_launcher, "LLMClient", lambda: llm)
    loop = RecordingLoop()
    monkeypatch.setattr(vps_launcher, "run_llm_loop", loop)

    assert vps_launcher.main() == 0

    assert [r["path"] for r in guardian.requests] == ["/session", "/draft", "/completion"]
    assert loop.calls == []      # the evolve loop was never reached
    assert len(llm.calls) == 1   # the draft path ran exactly as before


def test_evolve_tools_commit_to_the_same_branch_the_wake_runs_on(
    vps_env, guardian, monkeypatch, tmp_path
):
    """The git tools commit and push to ctx.branch_dev, which ToolRegistry
    hardcodes to "ouroboros" — it does NOT read OUROBOROS_BRANCH, the variable
    the entrypoint actually checks out. Left unaligned, a box tracking any
    other branch would have repo_write_commit `git checkout ouroboros` MID-WAKE
    (switching away from the checked-out tree) and push there, while the
    unpushed-commit reset watched origin/<the-real-branch> and saw nothing to
    clean. Both halves must read the same branch."""
    import vps_launcher

    repo = _workspace_clone(tmp_path, branch="release")
    monkeypatch.setenv("OUROBOROS_CODE_DIR", str(repo))
    monkeypatch.setenv("OUROBOROS_BRANCH", "release")
    guardian.script("/session", 200,
                    {"version": 1, "status": "session", "event": _evolve_wake()})
    monkeypatch.setattr(vps_launcher, "LLMClient", lambda: FakeLLM())
    loop = RecordingLoop()
    monkeypatch.setattr(vps_launcher, "run_llm_loop", loop)

    assert vps_launcher.main() == 0

    (call,) = loop.calls
    assert call["tools"]._ctx.branch_dev == "release"
    assert call["tools"]._ctx.repo_dir == repo


def test_evolve_fn_warns_when_it_cannot_tell_what_was_pushed(tmp_path, caplog):
    """"Nothing is ahead of the remote" and "I could not ask git" are different
    answers that both look falsy. A workspace with no remote-tracking ref (a
    clone that lost its origin, a branch never pushed) cannot be checked for
    unpushed commits, so the reset fails OPEN — it must not blind-reset a tree
    it cannot reason about. But it must SAY so: silently skipping the R3
    cleanup is how a stray commit reaches the next wake unnoticed."""
    import logging
    import subprocess

    import vps_launcher

    repo = tmp_path / "no-remote"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "ouroboros", str(repo)],
                   check=True, capture_output=True)
    (repo / "seed.txt").write_text("seed\n", encoding="utf-8")
    _git(repo, "add", "seed.txt")
    _git(repo, "commit", "-m", "seed")

    loop = RecordingLoop()
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", run_loop=loop,
    )

    with caplog.at_level(logging.WARNING):
        evolve_fn(_evolve_wake())

    assert any("could not determine" in r.getMessage().lower()
               for r in caplog.records if r.name == "vps_launcher")


def test_spend_tracker_clamps_non_finite_and_negative_costs():
    """Guardian hardening counterpart (AMIRobot 2026-07-16 review #1): the
    guardian rejects a non-finite/negative spend.total_usd as MALFORMED — a
    rejected completion is never charged and the session rides to the KTD-9
    timeout. If OpenRouter's usage ever carries a garbage cost, the tracker
    must still emit a valid envelope (clamped to 0.0) rather than a rejected
    one; the guardian's estimate charge is the pessimistic backstop."""
    from vps_launcher import SpendTracker

    for garbage in (float("nan"), float("inf"), -1.0):
        tracker = SpendTracker()
        tracker.add({"cost": garbage})
        spend = tracker.spend()
        assert spend["total_usd"] == 0.0
        assert spend["sources"]["openrouter"] == 0.0


def test_evolve_prompt_carries_the_real_date(tmp_path):
    """The model has no clock. Asked for "one dated line", AMI dated its first
    persona-log entry 2025-07-10 and its identity "July 2026" on 2026-12-31.
    The public log is only worth reading if its dates are true."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    loop = RecordingLoop()
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", run_loop=loop, today=lambda: "2026-12-31",
    )

    evolve_fn(_evolve_wake())

    (call,) = loop.calls
    assert "Today is 2026-12-31" in call["messages"][0]["content"]


def test_evolve_prompt_invites_the_persona_to_grow_not_only_to_be_corrected(tmp_path):
    """The owner wants AMI to author a richer persona of its own, in any
    cycle — not only to fix what the owner complained about. The invitation
    must not become a script: what the persona becomes is AMI's call."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    loop = RecordingLoop()
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", run_loop=loop,
    )

    evolve_fn(_evolve_wake())

    prompt = loop.calls[0]["messages"][0]["content"]
    assert "yours to develop" in prompt
    assert "more complex" in prompt


def test_evolve_prompt_ships_edits_with_repo_commit_push(tmp_path):
    """The prompt named only repo_write_commit (whole-file rewrite) as the way
    to commit, so a cycle that edited a large file had no safe way to ship."""
    import vps_launcher

    repo = _workspace_clone(tmp_path)
    loop = RecordingLoop()
    evolve_fn = vps_launcher.build_evolve_fn(
        FakeLLM(), tools=object(), repo_dir=repo, branch="ouroboros",
        drive_logs=tmp_path / "logs", run_loop=loop,
    )

    evolve_fn(_evolve_wake())

    prompt = loop.calls[0]["messages"][0]["content"]
    assert "repo_commit_push" in prompt
