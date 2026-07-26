"""Public-relations organ (U10, guardian integration).

The evolvable organ AMI grows: it consumes a wake payload from the guardian,
drafts a comment or reply, submits it by event_id, and reports completion with
spend. It talks to the guardian only through the injected client (the real
guardian IPC client in production, a stub in tests). AMI never touches Telegram
directly — the guardian is the sole Telegram client.

This module is AMI's own organ; the guardian is the enforcer. Local drift from
the mirrored contract only breaks the organ, never a gate (KTD-7).
"""

from __future__ import annotations

import logging

log = logging.getLogger("pr_organ")

CONTRACT_VERSION = 1
TELEGRAM_TEXT_LIMIT = 4096

# Event types whose content originates from a non-owner user. Content released
# from these must be tagged untrusted in AMI's memory (R20), so an evolution
# cycle whose triggering context includes it surfaces a diff to the owner before
# push. This is a fork-resident soft rail — best-effort, like the in-session
# budget reserve — not a guardian-enforced guarantee.
_UNTRUSTED_EVENT_TYPES = {"subscriber_message"}


def tag_untrusted_if_needed(entry, event_type):
    """Return a memory entry, tagged untrusted when it originates from a
    non-owner user (R20). Owner and channel-post content pass through untagged.
    Non-mutating: returns a new dict rather than editing the caller's."""
    tagged = dict(entry)
    if event_type in _UNTRUSTED_EVENT_TYPES:
        tagged["untrusted"] = True
        tagged["source"] = event_type
    return tagged


class PROrgan:
    def __init__(self, guardian, *, draft_fn, evolve_fn=None, remember_fn=None, spend_fn=None):
        self._guardian = guardian
        # draft_fn(event) -> text. In production this is the persona-driven
        # LLM drafting; injected so the wake cycle is testable without a model.
        self._draft_fn = draft_fn
        # evolve_fn(event) -> spend report ({"total_usd": ..., "sources": {...}}).
        # The agentic edit loop (run_llm_loop with the U4 evolve tool set) an
        # evolve wake runs INSTEAD of the single-shot draft path (U5). Injected
        # so the wake cycle is testable without a model, a real tool registry,
        # or a git workspace: this organ tests the WIRING (does an evolve
        # session_type reach the loop, skip submit_draft, and report the loop's
        # real spend), not the loop's internals (U4 covers those). None when the
        # launcher did not wire it — an evolve wake then refuses rather than
        # falling through to the draft path (which the guardian rejects for a
        # type: evolve event anyway).
        self._evolve_fn = evolve_fn
        # remember_fn(entry) records an event's content to AMI's memory. Injected
        # so the wake cycle applies the R20 untrusted tag on the way in, rather
        # than leaving tagging to a separate call a self-evolution might skip.
        self._remember = remember_fn
        # spend_fn() -> the wake's spend report for the completion envelope
        # ({"total_usd": ..., "sources": {...}}). Injected so the launcher can
        # self-report the real OpenRouter drafting cost the guardian's budget
        # ledger decrements by (KTD-6) — a hardcoded zero would silently
        # undercount. Defaults to the zero report so stubs need no change.
        # (The evolve branch does NOT use spend_fn — its spend is evolve_fn's
        # own return, the loop's real accumulated cost.)
        self._spend_fn = spend_fn

    def run_once(self):
        """One wake cycle: fetch session, draft, submit, report completion.
        Returns True if an event was worked, False on no-pending-session."""
        session = self._guardian.fetch_session()
        if session.get("status") != "session":
            return False
        event = session["event"]

        # Refuse a wake payload whose version the organ does not implement.
        # Surface it; never silently retry or act on what we can't parse. The
        # guardian is the enforcer — the organ just declines.
        if event.get("version") != CONTRACT_VERSION:
            log.warning(
                "pr_organ: wake payload version %r != implemented v%d; refusing to draft",
                event.get("version"), CONTRACT_VERSION,
            )
            return False

        # Record the event's content to memory, tagging non-owner (subscriber)
        # content untrusted (R20) as it enters — so a later evolution cycle
        # touching it surfaces a diff to the owner. Applied in the wake cycle,
        # not as a separate call, so the tag is on by default.
        if self._remember is not None:
            entry = tag_untrusted_if_needed(
                {"text": event.get("content", {}).get("text", "")},
                event_type=event.get("type", ""),
            )
            self._remember(entry)

        # Evolve branch (U5): an evolve wake runs the agentic edit loop instead
        # of the single-shot draft path, and reports completion DIRECTLY —
        # skipping submit_draft entirely (evolve has no owner-facing text;
        # Open Question 1, resolved). Keyed on session_type rather than type
        # because session_type is what the guardian derives the wake's TIMEOUT
        # from (KTD-9) — an evolve wake carries type: evolve AND session_type:
        # evolve, but session_type is the field whose evolve value is load-
        # bearing on both sides of the contract.
        if event.get("session_type") == "evolve":
            return self._run_evolve(event)

        text = self._draft_fn(event)[:TELEGRAM_TEXT_LIMIT]
        self._guardian.submit_draft({
            "version": CONTRACT_VERSION,
            "event_id": event["event_id"],
            "kind": "draft",
            "text": text,
        })

        # The completion's spend is AMI's per-wake cost self-report (KTD-6):
        # the injected accumulator's figure when wired, the zero report when not.
        if self._spend_fn is not None:
            spend = self._spend_fn()
        else:
            spend = {"total_usd": 0.0, "sources": {}}
        self._guardian.report_completion({
            "version": CONTRACT_VERSION,
            "event_id": event["event_id"],
            "spend": spend,
        })
        return True

    def _run_evolve(self, event):
        """Work an evolve wake (U5): run the agentic edit loop via the injected
        evolve_fn, then report completion with the loop's real accumulated cost
        — no submit_draft (evolve has no owner-facing text).

        evolve_fn(event) -> the spend report the completion carries. In
        production it runs run_llm_loop with the U4 evolve tool set, wires the
        wake's budget_hint into the loop's spend cap, and performs the case-3
        local-commit reset. Injected so the organ tests the WIRING, not the
        loop's internals.

        If no evolve_fn was wired, refuse the wake rather than fall through to
        the draft path (which would submit an owner-facing draft the guardian
        rejects for a type: evolve event) — surface it, never silently mis-route.
        """
        if self._evolve_fn is None:
            log.warning(
                "pr_organ: evolve wake %r but no evolve_fn wired; refusing "
                "(would otherwise mis-route to the draft path)",
                event.get("event_id"),
            )
            return False

        spend = self._evolve_fn(event)
        if not spend:
            spend = {"total_usd": 0.0, "sources": {}}
        self._guardian.report_completion({
            "version": CONTRACT_VERSION,
            "event_id": event["event_id"],
            "spend": spend,
        })
        return True
