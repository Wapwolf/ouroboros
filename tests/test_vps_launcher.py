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
