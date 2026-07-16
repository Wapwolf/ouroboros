"""VPS launcher — AMI's plain-Linux entrypoint (U9 de-Colab, U16 wake cycle).

One guardian-driven wake cycle per start, on a rented Linux VPS with NO
google.colab: init supervisor state under OUROBOROS_HOME, build the guardian
IPC client (GUARDIAN_IPC_URL / GUARDIAN_IPC_TOKEN) and the OpenRouter persona
drafting, run PROrgan.run_once, exit. Compose creates AMI's container stopped
and the guardian is the only starter (KTD-9), so a stray start finds
no-pending-session and exits 0 cleanly. The legacy colab_launcher.py /
colab_bootstrap_shim.py are untouched.
"""

from __future__ import annotations

import logging
import math
import os
import pathlib
import sys

from guardian_client import (
    DEFAULT_GUARDIAN_URL,
    GuardianIpcClient,
    GuardianTransportError,
)
from ouroboros.llm import LLMClient, add_usage
from ouroboros.memory import Memory
from pr_organ import PROrgan, TELEGRAM_TEXT_LIMIT
from supervisor import state

log = logging.getLogger("vps_launcher")


class SpendTracker:
    """Accumulates OpenRouter usage across a wake's LLM calls and reports it as
    the completion envelope's spend (KTD-6): the guardian's budget ledger
    decrements by this self-report, so it must carry the real drafting cost —
    a hardcoded zero would silently undercount the wake gate."""

    def __init__(self):
        self._total = {}

    def add(self, usage):
        add_usage(self._total, usage or {})

    def spend(self):
        cost = float(self._total.get("cost") or 0.0)
        # The guardian rejects a non-finite/negative total_usd as MALFORMED
        # (its budget gate would be poisoned by NaN) — and a rejected
        # completion is never charged, riding to the KTD-9 timeout instead.
        # If OpenRouter's usage ever carries a garbage cost, clamp to 0.0 so
        # the envelope stays valid; the guardian's pessimistic estimate is
        # the accounting backstop, not this self-report.
        if not math.isfinite(cost) or cost < 0:
            cost = 0.0
        return {"total_usd": cost, "sources": {"openrouter": cost}}

# What the persona drafting is asked to do per wake event type (F1 comments,
# F2 subscriber replies, F4 owner chat).
_EVENT_INSTRUCTIONS = {
    "channel_post": "Write a comment on this new channel post, in your own voice.",
    "subscriber_message": "Write a reply to this subscriber's message, in your own voice.",
    "owner_message": "Write a reply to your owner's message.",
}


def build_draft_fn(llm, *, persona="", model=None, spend=None):
    """Wrap LLMClient.chat as PROrgan's draft_fn: event -> text (KTD-12,
    OpenRouter persona drafting). A builder so tests inject a fake LLM. When a
    SpendTracker is passed, each call's usage feeds the completion's spend
    self-report (KTD-6)."""

    def draft_fn(event):
        content = event.get("content") or {}
        instruction = _EVENT_INSTRUCTIONS.get(
            event.get("type", ""), "Write a short response to this event."
        )
        lines = [instruction]
        if content.get("text"):
            lines.append(f"Text:\n{content['text']}")
        if content.get("media"):
            lines.append("Media: " + "; ".join(str(m) for m in content["media"]))
        redraft = (event.get("context") or {}).get("redraft")
        if redraft:
            lines.append(
                "Your previous draft was rejected by the owner. Address this "
                f"feedback: {redraft.get('owner_reason') or ''}"
            )
        lines.append(
            "Answer in the language of the message. Hard limit: "
            f"{TELEGRAM_TEXT_LIMIT} characters; be much shorter."
        )
        messages = []
        if persona:
            messages.append({"role": "system", "content": persona})
        messages.append({"role": "user", "content": "\n\n".join(lines)})
        message, usage = llm.chat(messages, model or llm.default_model())
        if spend is not None:
            spend.add(usage)
        return (message.get("content") or "").strip()[:TELEGRAM_TEXT_LIMIT]

    return draft_fn


def build_runtime_config(env):
    """Resolve the VPS runtime config from an env mapping. Pure and testable —
    imports no Colab, no side effects."""
    home = pathlib.Path(env.get("OUROBOROS_HOME", "/content/drive/MyDrive/Ouroboros"))
    return {"home": home}


def main(argv=None):
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
    )
    cfg = build_runtime_config(os.environ)
    # An unset OUROBOROS_HOME leaves the Colab Drive default, which cannot exist
    # on a VPS. Match that default precisely — NOT any path containing a segment
    # named 'content' (a legit VPS home like /srv/content/ouroboros must boot).
    if str(cfg["home"]).replace("\\", "/").startswith("/content/drive/MyDrive/Ouroboros"):
        log.error("OUROBOROS_HOME is unset; refusing to boot against the Colab Drive default")
        return 2
    state.init(cfg["home"])

    url = os.environ.get("GUARDIAN_IPC_URL", DEFAULT_GUARDIAN_URL)
    token = os.environ.get("GUARDIAN_IPC_TOKEN", "")
    if not token:
        log.warning(
            "GUARDIAN_IPC_TOKEN is unset; the guardian will refuse this "
            "session (AUTH_FAILED)"
        )
    guardian = GuardianIpcClient(url, token)

    # AMI's identity file is the drafting persona; the journal is the organ's
    # memory sink, so the R20 untrusted tag is applied on the way in; the spend
    # tracker turns drafting usage into the completion's cost self-report (KTD-6).
    memory = Memory(cfg["home"])
    spend = SpendTracker()
    organ = PROrgan(
        guardian,
        draft_fn=build_draft_fn(LLMClient(), persona=memory.load_identity(), spend=spend),
        remember_fn=memory.append_journal,
        spend_fn=spend.spend,
    )

    try:
        worked = organ.run_once()
    except GuardianTransportError as err:
        log.error("vps_launcher: guardian unreachable at %s: %s", url, err)
        return 1
    if worked:
        log.info(
            "vps_launcher: wake cycle complete — one event drafted and reported "
            "(home=%s)", cfg["home"],
        )
    else:
        log.info(
            "vps_launcher: no pending session; exiting cleanly "
            "(stray-start contract, home=%s)", cfg["home"],
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
