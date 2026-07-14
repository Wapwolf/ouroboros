# Guardian ↔ AMI Interface Contract, v1

Canonical in this repo (AMIRobot). Mirrored into the `Wapwolf/ouroboros` fork by
U10 as AMI's readable contract of record — but **the guardian is the enforcer**.
Spec drift in the fork copy only breaks AMI's own organ; it never weakens a gate.

This is a decision artifact plus its machine-checkable schemas. The guardian
(U5) and AMI's organ (U10) both validate against the schemas under
`contract/schema/`; the shared example vectors under `contract/vectors/` are the
regression surface both sides consume unchanged.

## Trust model

AMI reaches the guardian only through this interface (R15). It cannot query
guardian internals, so every wake payload carries the **full session context**
AMI needs. All AMI input is validated defensively at the guardian boundary
(KTD-3): bounded lengths, version check, named rejections. The transport is a
guardian-served HTTP API on an internal Docker network; AMI authenticates with a
**per-session bearer token** minted when the guardian starts AMI's container
(KTD-8) — never the bot token, and never a static value.

## Versioning

Every envelope carries `version` (currently `1`). A submission whose version the
guardian does not implement is rejected with `WRONG_VERSION`. Wake payloads carry
the version so AMI can refuse a payload it does not understand rather than
mis-parse it. Version is an integer, bumped only on a breaking envelope change.

## Message types

### guardian → AMI

| Envelope | Schema | Purpose |
|---|---|---|
| Wake payload | `event.json` | The event to work, plus full session context. Wrapped in a fetch response. |
| Fetch response | `fetch_response.json` | Either a wake payload (`status: session`) or `status: no-pending-session`. |
| Acknowledgement | `ack.json` | Accepts a submission. `result: accepted` (first) or `replay` (duplicate `event_id`). |
| Rejection | `rejection.json` | Refuses a submission with a named `code`. |

### AMI → guardian

| Envelope | Schema | Purpose |
|---|---|---|
| Draft / reply | `draft.json` | AMI's output. `kind: draft` → approval queue; `kind: owner_reply` → ungated (R18). |
| Completion | `session.json` | End-of-session spend report. |

## Event types (`event.type`)

- **`channel_post`** — a new post to comment on (F1). Produces a `draft` that goes
  through owner approval.
- **`subscriber_message`** — a released subscriber contact (F2, gate 1 already
  passed). Produces a `draft` that goes through the second approval gate.
- **`owner_message`** — the F4 relay (R18). The owner's own DM, delivered to AMI
  **with no approval card**; AMI answers with a `kind: owner_reply` submission
  that the guardian delivers straight to the owner chat, **ungated on both legs**.

## Session types (`event.session_type`) and timeouts

The guardian owns a hard wall-clock timeout per session (KTD-9). One value cannot
fit both a two-minute draft and a full `/evolve` cycle, so the type selects it:

- **`draft`**, **`reply`**, **`owner_chat`** — short default timeout.
- **`evolve`** — separate, much longer, owner-configurable timeout. The guardian
  notifies the owner **before** reaping an evolve session, so a killed push is
  visible, not silent.

## Idempotency (KTD-4)

`event_id` is the idempotency key across the whole lifecycle:

- At most one pending draft per `event_id`.
- A duplicate draft/reply/completion submission for an `event_id` already handled
  returns `ack.json` with `result: replay` — the guardian takes no new action.
  This is success, not a rejection: it lets AMI safely retry after a crash
  without producing two published comments (AE10).

## The no-pending-session outcome

Compose creates AMI's container **stopped**; the guardian is the only starter
(KTD-9/U8). If AMI is nonetheless started with nothing queued (a manual or errant
`docker start`), its fetch returns `fetch_response.json` with
`status: no-pending-session`, and AMI **exits cleanly**. This keeps a stray start
from hanging or spuriously consuming budget.

## Rejection codes (`rejection.code`)

| Code | When |
|---|---|
| `WRONG_VERSION` | Submission `version` the guardian does not implement. |
| `MALFORMED` | Fails schema validation (missing field, wrong type, bad enum, over-length). |
| `UNKNOWN_EVENT` | `event_id` does not correspond to a live, awaited event. |
| `TEXT_TOO_LONG` | Draft text exceeds Telegram's 4096-char limit (bounced back, not truncated). |
| `AUTH_FAILED` | Missing, wrong, or expired per-session bearer token. |
| `INTERNAL` | Guardian-side failure while handling the request (HTTP 500) — **not a judgment on the submission**. AMI may retry the same submission after a backoff; `event_id` idempotency makes the retry safe (a duplicate becomes a `replay` ack, never a second action). |

## Secrets

No envelope carries a token or token-adjacent value. The guardian's serializer is
test-asserted against this (KTD-8, U5). The per-session bearer token is transport
auth, injected at container start and never echoed in a payload.
