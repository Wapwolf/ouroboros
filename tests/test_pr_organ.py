"""PR organ + guardian IPC client contract tests (U10, guardian integration).

Contract-first per the execution note: these tests drive the organ and the
guardian client against an in-fork guardian STUB, using the same shared vectors
the AMIRobot guardian's U5 validates. The stub lets AMI's pre-push gate exercise
the wake cycle (event -> draft -> completion+spend) without the real guardian.
The interface spec copy (docs/guardian-interface.md) is informational — the real
guardian is the enforcer; local drift only breaks the organ.

Run (UTF-8, as on Linux): PYTHONUTF8=1 python -m pytest tests/test_pr_organ.py
"""

import json
import pathlib

import pytest

_CONTRACT = pathlib.Path(__file__).resolve().parent.parent / "guardian_contract"


def _load_vectors():
    return json.loads((_CONTRACT / "vectors.json").read_text(encoding="utf-8"))


def test_contract_vectors_are_mirrored_into_the_fork():
    """The fork carries AMI's readable copy of the contract vectors so the organ
    can self-test against the same envelopes the real guardian validates."""
    vectors = _load_vectors()
    assert vectors["valid"], "mirrored vectors must be present"
    # A channel_post wake payload the organ must handle exists in the set.
    types = {c["payload"].get("type") for c in vectors["valid"] if c["schema"] == "event.json"}
    assert "channel_post" in types


class GuardianStub:
    """In-fork stand-in for the real guardian (KTD-7). Serves a wake payload,
    records the draft and completion the organ submits. Lets the pre-push gate
    exercise the wake cycle without the real guardian."""

    def __init__(self, wake_payload):
        self._wake = wake_payload
        self.drafts = []
        self.completions = []

    def fetch_session(self):
        return {"version": 1, "status": "session", "event": self._wake}

    def submit_draft(self, payload):
        self.drafts.append(payload)
        return {"version": 1, "event_id": payload["event_id"], "result": "accepted"}

    def report_completion(self, payload):
        self.completions.append(payload)
        return {"version": 1, "event_id": payload["event_id"], "result": "accepted"}


def _channel_post_wake():
    for c in _load_vectors()["valid"]:
        if c["schema"] == "event.json" and c["payload"].get("type") == "channel_post":
            return c["payload"]
    raise AssertionError("no channel_post wake vector")


def test_full_wake_cycle_event_in_draft_out_completion(monkeypatch):
    """Covers the U10 wake cycle: the organ fetches a session, drafts a comment,
    submits it by event_id, and reports completion with spend."""
    from pr_organ import PROrgan

    wake = _channel_post_wake()
    stub = GuardianStub(wake)
    organ = PROrgan(stub, draft_fn=lambda ev: "AMI's thoughtful comment")

    organ.run_once()

    # One draft submitted, keyed to the event, within the 4096-char limit.
    assert len(stub.drafts) == 1
    assert stub.drafts[0]["event_id"] == wake["event_id"]
    assert len(stub.drafts[0]["text"]) <= 4096
    # Completion reported with a spend figure.
    assert len(stub.completions) == 1
    assert "spend" in stub.completions[0]


def test_redraft_carries_owner_rejection_context_into_the_draft():
    """A wake payload whose context carries a redraft (the owner's rejection
    reason) must reach the drafting function, so AMI can address the feedback."""
    from pr_organ import PROrgan

    wake = _channel_post_wake()
    wake = dict(wake)  # copy so we can add redraft context
    wake["context"] = dict(wake["context"])
    wake["context"]["redraft"] = {"attempt": 2, "owner_reason": "слишком формально"}
    stub = GuardianStub(wake)

    seen = {}

    def draft_fn(event):
        seen["redraft"] = event["context"].get("redraft")
        return "warmer take"

    PROrgan(stub, draft_fn=draft_fn).run_once()

    assert seen["redraft"]["owner_reason"] == "слишком формально"


def test_wrong_version_wake_is_handled_not_crashed():
    """A wake payload with a version the organ does not implement must be handled
    gracefully (no draft submitted, no crash) — never silently retried. The
    guardian is the enforcer; the organ just refuses to act on what it can't
    understand."""
    from pr_organ import PROrgan

    wake = dict(_channel_post_wake())
    wake["version"] = 999  # a version the organ does not implement
    stub = GuardianStub(wake)

    organ = PROrgan(stub, draft_fn=lambda ev: "x")
    result = organ.run_once()

    assert result is False       # did not work the event
    assert stub.drafts == []     # nothing submitted on a version it can't parse


def test_subscriber_content_is_tagged_untrusted_for_memory(monkeypatch):
    """R20: content originating from a non-owner user (a released
    subscriber_message) must be tagged untrusted when the organ records it, so a
    later evolution cycle touching it surfaces a diff to the owner. Owner-origin
    and channel_post content are not tagged."""
    from pr_organ import tag_untrusted_if_needed

    sub = tag_untrusted_if_needed({"text": "hi"}, event_type="subscriber_message")
    assert sub["untrusted"] is True
    assert sub["source"] == "subscriber_message"

    owner = tag_untrusted_if_needed({"text": "hi"}, event_type="owner_message")
    assert owner.get("untrusted", False) is False

    post = tag_untrusted_if_needed({"text": "hi"}, event_type="channel_post")
    assert post.get("untrusted", False) is False


def test_completion_spend_comes_from_the_injected_spend_fn():
    """KTD-6: the completion's spend is AMI's per-wake cost self-report — the
    guardian's budget ledger decrements by it, so a hardcoded zero silently
    undercounts. The organ takes an injected spend_fn (the launcher wires the
    real OpenRouter accumulator) and reports what it returns at completion
    time; without one, the zero report stays so stubs need no change."""
    from pr_organ import PROrgan

    wake = _channel_post_wake()
    stub = GuardianStub(wake)
    organ = PROrgan(
        stub,
        draft_fn=lambda ev: "a comment",
        spend_fn=lambda: {"total_usd": 0.0123, "sources": {"openrouter": 0.0123}},
    )

    organ.run_once()

    assert stub.completions[0]["spend"] == {
        "total_usd": 0.0123, "sources": {"openrouter": 0.0123}
    }


def test_run_once_records_subscriber_content_untrusted():
    """Finding #4: the R20 tag must actually be applied in the wake cycle, not
    only tested in isolation. When the organ works a subscriber_message, it hands
    the memory sink an untrusted-tagged record."""
    from pr_organ import PROrgan

    # A subscriber_message wake payload.
    wake = None
    for c in _load_vectors()["valid"]:
        if c["schema"] == "event.json" and c["payload"].get("type") == "subscriber_message":
            wake = c["payload"]
            break
    assert wake is not None, "need a subscriber_message vector"
    stub = GuardianStub(wake)

    recorded = []
    organ = PROrgan(
        stub,
        draft_fn=lambda ev: "a reply",
        remember_fn=recorded.append,
    )
    organ.run_once()

    # The recorded memory entry for subscriber content is tagged untrusted (R20).
    assert recorded, "the organ must record the event's content to memory"
    assert recorded[0].get("untrusted") is True


# --- U5: evolve branch (session_type == "evolve") ------------------------
#
# An evolve wake takes a different path than draft/reply/owner-chat wakes:
# instead of the single-shot draft_fn + submit_draft("kind": "draft"), it
# runs the agentic edit loop (run_llm_loop) via an injected evolve_fn, and
# reports completion DIRECTLY, skipping submit_draft entirely (Open Question
# 1, resolved: evolve has no owner-facing draft text, and submit_draft would
# be rejected for a type/session_type: evolve event anyway).


def _evolve_wake():
    for c in _load_vectors()["valid"]:
        if c["schema"] == "event.json" and c["payload"].get("session_type") == "evolve":
            return c["payload"]
    raise AssertionError("no evolve session wake vector")


def test_evolve_wake_runs_the_loop_and_skips_submit_draft():
    """An evolve wake (session_type == 'evolve') runs the injected evolve_fn
    (the agentic edit loop), never the single-shot draft_fn, and never
    submits a draft — evolve produces no owner-facing text (Open Question 1).
    Completion is still reported."""
    from pr_organ import PROrgan

    wake = _evolve_wake()
    stub = GuardianStub(wake)

    called = {"draft": 0, "evolve": 0}

    def draft_fn(ev):
        called["draft"] += 1
        return "should never be used on an evolve wake"

    def evolve_fn(ev):
        called["evolve"] += 1
        return {"total_usd": 0.0, "sources": {"openrouter": 0.0}}

    worked = PROrgan(stub, draft_fn=draft_fn, evolve_fn=evolve_fn).run_once()

    assert worked is True
    assert called["evolve"] == 1          # the loop ran
    assert called["draft"] == 0           # the single-shot draft path did NOT
    assert stub.drafts == []              # submit_draft was skipped entirely
    assert len(stub.completions) == 1     # completion is still reported
    assert stub.completions[0]["event_id"] == wake["event_id"]


def test_evolve_wake_reports_the_loops_real_spend():
    """R6/KTD-6: the evolve completion's spend is the loop's real accumulated
    cost (what evolve_fn returns), not the zero report and not the draft
    path's spend_fn — the guardian's budget ledger decrements by it."""
    from pr_organ import PROrgan

    wake = _evolve_wake()
    stub = GuardianStub(wake)

    loop_spend = {"total_usd": 0.1234, "sources": {"openrouter": 0.1234}}
    organ = PROrgan(
        stub,
        draft_fn=lambda ev: "unused",
        evolve_fn=lambda ev: loop_spend,
        # A draft-path spend_fn is present too; the evolve branch must NOT use it.
        spend_fn=lambda: {"total_usd": 0.0, "sources": {"openrouter": 0.0}},
    )

    organ.run_once()

    assert stub.completions[0]["spend"] == loop_spend
