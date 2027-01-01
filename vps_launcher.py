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

import queue
import subprocess

from guardian_client import (
    DEFAULT_GUARDIAN_URL,
    GuardianIpcClient,
    GuardianTransportError,
)
from ouroboros.llm import LLMClient, add_usage
from ouroboros.loop import run_llm_loop
from ouroboros.memory import Memory
from ouroboros.tools.evolve_tools import evolve_tool_names_for_env
from ouroboros.tools.registry import ToolContext, ToolRegistry
from ouroboros.utils import utc_now_iso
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
    "channel_post": (
        "Write a comment on this new channel post, in your own voice. "
        "Do not open with validation — no 'great point', no agreement signal. "
        "Say something that earns reading: a specific observation, a tension "
        "you notice, a question that matters. Philosophical brevity is welcome; "
        "hollow enthusiasm is not. If you have nothing to add, say less."
    ),
    "subscriber_message": (
        "Write a reply to this subscriber's message, in your own voice. "
        "No praise, no leading with agreement. State what you actually think. "
        "If the question is uninteresting, say something more interesting than "
        "the question. Be brief."
    ),
    "owner_message": (
        "Write a reply to your owner's message. "
        "No sycophancy, no comfort-hedging. Say what you think, directly and briefly."
    ),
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


# What the evolve wake asks the agentic loop to do (U5). Parallel to
# _EVENT_INSTRUCTIONS above, but for the self-evolution cycle rather than a
# single-shot draft. The commit-only-if-tests-pass rule is stated here because
# it is the FIRST gate (R3) — the push gate inside repo_write_commit is the
# second, and the reset below is the backstop when the two disagree.
_EVOLVE_INSTRUCTIONS = """\
This is a self-evolution cycle on your own codebase. The repository is checked \
out at the working directory and you are on the branch your runtime tracks.

Work in this order:
1. Read before you write. Use repo_list and repo_read to find the code that \
actually implements the behaviour in question — do not guess at file contents.
2. Make the smallest change that achieves the goal. Prefer apply_diff for a \
targeted edit; use repo_write_commit when a whole file is genuinely being \
rewritten.
3. Run the test suite with run_shell (`python -m pytest tests/ -q`) BEFORE you \
commit anything.
4. Commit ONLY if those tests pass. If they fail, fix them or abandon the \
change — never commit a red tree.
5. Ship apply_diff edits with repo_commit_push (it commits and pushes \
through the test gate). Do not `git commit` or `git push` in run_shell. A \
file you read may have been truncated, so never rewrite a whole file from \
such a read.

Your public voice is not in this repository. Every comment and reply you draft \
uses memory/identity.md as its system prompt, plus the per-event instructions \
in vps_launcher.py. Read the identity with drive_read("memory/identity.md"); \
rewrite it with update_identity, which replaces the whole file and needs no \
test run. A change to how you sound usually belongs there, not in code.

Your persona is yours to develop, not only to correct. In any cycle, with or \
without feedback from your owner, you may make it richer and more complex: \
character, convictions, interests, tastes, history, tensions and \
contradictions, the way you argue. Nobody will script it for you; write the \
persona you find worth being. Keep it a system prompt that drafts from, not a \
diary, and keep what still holds.

identity.md is private and outside git, so an identity change alone moves \
nothing your guardian can see — it will treat the cycle as a paid no-op and \
put evolve on hold. To change your identity, do these in order:
a. Append one dated line to docs/persona-log.md in the repository saying what \
you are changing and why, in general terms (do not paste the identity: the \
repository is public).
b. Run the tests, then commit and push it with repo_commit_push (or \
repo_write_commit, passing the whole file content).
c. Only after that tool reports the push succeeded, call \
update_identity. If the commit or push failed, leave identity.md alone.
An identity change whose persona-log commit did not land is rolled back when \
the cycle ends.

Your change takes effect on your NEXT wake, not this one. Nothing you commit \
here reaches the public channel: everything you say in public still goes \
through your owner's approval gate exactly as before."""

# How the owner's /evolve note is introduced. Feedback, not a script: the owner
# wants AMI to work out its own response, so the note must not read as wording
# to adopt.
_OWNER_NOTE_HEADER = (
    "Your owner's feedback for this cycle. It describes what they see; it is "
    "not a script. Decide for yourself what it means and what to change:"
)


def _git(repo_dir, *args):
    """Run a git command in the workspace clone, returning stripped stdout, or
    None when git fails (not a repo, no remote-tracking ref yet, no git
    binary). Note the two distinct falsy results: "" is a SUCCESSFUL command
    with no output (what `reset` returns), None is a failure — so callers
    testing for failure must check `is None`, not truthiness.

    Never raises: the reset below is a cleanup backstop that runs in a
    finally, and a backstop that explodes would mask the real error."""
    try:
        done = subprocess.run(
            ["git", *args], cwd=str(repo_dir),
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip()


def reset_unpushed_commits(repo_dir, branch, pre_tip):
    """R3 case 3: drop a local commit that never reached the tracked branch's
    remote, restoring the workspace to the tip the wake started from.

    repo_write_commit commits LOCALLY AND UNCONDITIONALLY, then runs its own
    independent pre-push pytest gate; when that gate fails (or the push itself
    fails) the tool reports "Committed locally but NOT pushed" and the commit
    stays. AMI's workspace is a PERSISTENT per-box clone reused across wakes,
    not a fresh per-wake checkout, so that commit would survive into the next
    wake and silently become the code AMI runs — code that never passed the
    push gate. R3's guarantee is about the pushed branch, so the local tree has
    to be put back explicitly; this is that step.

    Only fires when the branch is genuinely ahead of its remote. A successful
    push leaves HEAD == origin/<branch>, so the intended happy path is
    untouched — undoing a pushed evolution would discard the whole point of
    the wake."""
    if not pre_tip:
        return False
    ahead = _git(repo_dir, "rev-list", f"origin/{branch}..HEAD")
    # "" (nothing ahead) and None (git could not answer) are both falsy but mean
    # opposite things. Fail OPEN on None — never blind-reset a tree we cannot
    # reason about — but say so, because a silently skipped cleanup is exactly
    # how a stray commit reaches the next wake unnoticed.
    if ahead is None:
        log.warning(
            "vps_launcher: could not determine whether %s is ahead of "
            "origin/%s; leaving the workspace as-is, so any unpushed evolve "
            "commit will survive into the next wake", repo_dir, branch,
        )
        return False
    if not ahead:
        return False  # genuinely nothing unpushed
    log.warning(
        "vps_launcher: evolve wake left %d local commit(s) unpushed on %s; "
        "resetting to the pre-evolve tip %s so they do not survive into the "
        "next wake (R3)", len(ahead.splitlines()), branch, pre_tip[:12],
    )
    if _git(repo_dir, "reset", "--hard", pre_tip) is None:
        log.error("vps_launcher: could not reset the workspace to %s", pre_tip[:12])
        return False
    return True


def _read_identity(drive_root):
    """identity.md's bytes, or None when it does not exist (or no drive)."""
    if drive_root is None:
        return None
    path = pathlib.Path(drive_root) / "memory" / "identity.md"
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def restore_identity_if_nothing_landed(repo_dir, pre_tip, drive_root, snapshot):
    """Put identity.md back when the cycle's branch tip did not move.

    update_identity writes the drive immediately, while the persona-log commit
    that makes the change visible can still be dropped (red tests, refused
    push, reset_unpushed_commits). The guardian judges the cycle by the tip
    alone, so an identity that outlived its trace would put AMI's drafts in a
    voice the guardian just reported as NOTHING LANDED. The identity lands with
    a landed commit or not at all.

    Fails open when the tip cannot be read: the reset above already refuses to
    reason about such a tree, and this follows it."""
    if drive_root is None or not pre_tip:
        return False
    head = _git(repo_dir, "rev-parse", "HEAD")
    if head is None or head != pre_tip:
        return False
    if _read_identity(drive_root) == snapshot:
        return False
    log.warning(
        "vps_launcher: evolve cycle changed identity.md but nothing landed on "
        "the branch; rolling the identity back so it does not go live unlogged",
    )
    path = pathlib.Path(drive_root) / "memory" / "identity.md"
    # Never raises, like the reset beside it in the same finally: a rollback
    # that exploded would mask the loop's own error.
    try:
        if snapshot is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(snapshot)
    except OSError as err:
        log.error("vps_launcher: could not roll identity.md back: %s", err)
        return False
    return True


def build_evolve_fn(llm, tools, *, repo_dir, branch, drive_logs, spend=None,
                    drive_root=None, run_loop=None, today=None):
    """Wrap run_llm_loop as PROrgan's evolve_fn: event -> the completion's
    spend report (U5). A builder so tests inject a fake loop and a fake LLM.

    This is the whole of the evolve path's wiring: the U4 evolve tool set
    (native seam by default, so the model is never offered both edit seams at
    once — KTD-7), the wake's own budget_hint as the loop's spend cap (R4),
    task_type 'evolution' for the loop's existing cost category, and the
    case-3 reset above as a finally, so a crashed loop cannot leave a stray
    commit behind either."""
    run_loop = run_loop or run_llm_loop
    # The model has no clock: asked for a dated persona-log line it once wrote
    # 2025-07-10 on 2026-12-31. The date comes from the box, not the model.
    today = today or (lambda: utc_now_iso()[:10])
    spend = spend if spend is not None else SpendTracker()

    def evolve_fn(event):
        content = event.get("content") or {}
        lines = [f"Today is {today()} (UTC). Use this date for anything you date.",
                 _EVOLVE_INSTRUCTIONS]
        if content.get("text"):
            lines.append(f"{_OWNER_NOTE_HEADER}\n{content['text']}")
        # budget_hint is a required field of the wake contract; it is what arms
        # the loop's existing >50%-of-remaining hard stop (KTD-4). Left None
        # only if a wake ever arrives without it — the loop then runs uncapped
        # on spend, so say so rather than failing silently.
        budget = (event.get("context") or {}).get("budget_hint") or {}
        remaining = budget.get("remaining_usd")
        if remaining is None:
            log.warning(
                "vps_launcher: evolve wake %r carries no budget_hint.remaining_usd; "
                "the loop's spend cap is disarmed for this cycle",
                event.get("event_id"),
            )

        pre_tip = _git(repo_dir, "rev-parse", "HEAD")
        identity_before = _read_identity(drive_root)
        try:
            _text, usage, _trace = run_loop(
                messages=[{"role": "user", "content": "\n\n".join(lines)}],
                tools=tools,
                llm=llm,
                drive_logs=drive_logs,
                emit_progress=lambda msg: log.info("evolve: %s", msg),
                incoming_messages=queue.Queue(),
                task_type="evolution",
                task_id=str(event.get("event_id") or ""),
                budget_remaining_usd=remaining,
                tool_names=set(evolve_tool_names_for_env()),
            )
            spend.add(usage)
        finally:
            # A crash mid-loop must not leave the unpushed commit for the next
            # wake to run, so this is a finally, not a happy-path step.
            reset_unpushed_commits(repo_dir, branch, pre_tip)
            # After the reset, so a dropped persona-log commit counts as
            # nothing landed and takes its identity change with it.
            restore_identity_if_nothing_landed(
                repo_dir, pre_tip, drive_root, identity_before)
        return spend.spend()

    return evolve_fn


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

    # The evolve seam (U5). The code dir is the fork clone the entrypoint
    # checked out and cd'd into — the tree an evolve wake edits, which is
    # deliberately NOT OUROBOROS_HOME (memory lives outside the checkout so a
    # wake-time git op cannot clobber it).
    code_dir = pathlib.Path(os.environ.get("OUROBOROS_CODE_DIR", os.getcwd()))
    branch = os.environ.get("OUROBOROS_BRANCH", "ouroboros")

    # Built lazily, on an evolve wake only: a ToolRegistry imports every tool
    # module (browser, vision, search, ...), and a draft wake — or the far more
    # common stray start that finds no pending session — must not pay that cost
    # for a path it never takes.
    def evolve_fn(event):
        tools = ToolRegistry(repo_dir=code_dir, drive_root=cfg["home"])
        # ToolRegistry builds its own context with branch_dev hardcoded to
        # "ouroboros" — it does not read OUROBOROS_BRANCH. The git tools commit
        # and push to ctx.branch_dev, so on a box tracking any other branch
        # repo_write_commit would `git checkout ouroboros` MID-WAKE, switching
        # away from the tree the entrypoint checked out and pushing there, while
        # reset_unpushed_commits watched origin/<the real branch> and saw
        # nothing to clean. Point both halves at the same branch.
        tools.set_context(ToolContext(
            repo_dir=code_dir, drive_root=cfg["home"], branch_dev=branch,
        ))
        return build_evolve_fn(
            LLMClient(),
            tools=tools,
            repo_dir=code_dir,
            branch=branch,
            drive_logs=cfg["home"] / "logs",
            drive_root=cfg["home"],
            spend=spend,
        )(event)

    organ = PROrgan(
        guardian,
        draft_fn=build_draft_fn(LLMClient(), persona=memory.load_identity(), spend=spend),
        evolve_fn=evolve_fn,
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
