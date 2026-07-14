"""Guardian IPC client contract tests (U16, guardian integration).

The real HTTP counterpart of test_pr_organ's GuardianStub: the client must be a
drop-in for the stub's three-method surface (fetch_session / submit_draft /
report_completion), speaking HTTP to the guardian's IPC server with the static
bootstrap bearer token. Contract-first per the execution note: every envelope
these tests serve or assert comes from the shared vectors under
guardian_contract/ (KTD-7) — the same set the AMIRobot guardian validates.

The fake guardian here is a real in-process HTTP server, so the client's actual
stdlib transport (method, path, bearer header, JSON body, status handling) is
exercised, not mocked away.

Run (UTF-8, as on Linux): PYTHONUTF8=1 python -m pytest tests/test_guardian_client.py
"""

import http.server
import json
import pathlib
import socket
import threading

import pytest

_CONTRACT = pathlib.Path(__file__).resolve().parent.parent / "guardian_contract"

TOKEN = "bootstrap-token-for-tests"


def _load_vectors():
    return json.loads((_CONTRACT / "vectors.json").read_text(encoding="utf-8"))


def _vector(name):
    """A shared contract vector payload, by its name in vectors.json."""
    for case in _load_vectors()["valid"]:
        if case["name"] == name:
            return case["payload"]
    raise AssertionError(f"no contract vector named {name!r}")


def _free_port():
    """A port nothing is listening on (bound to 0, then released)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeGuardian:
    """Scriptable in-process guardian over real HTTP (KTD-7).

    Records every request (method, path, bearer, parsed body); serves scripted
    (status, body) responses per path FIFO, falling back to contract-following
    defaults: 401 AUTH_FAILED on a wrong bearer, no-pending-session on /session,
    an accepted ack on /draft and /completion.
    """

    def __init__(self, token=TOKEN):
        self.token = token
        self.requests = []
        self._scripts = {}
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                record = {
                    "method": self.command,
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "content_type": self.headers.get("Content-Type"),
                    "body": json.loads(raw) if raw else None,
                }
                fake.requests.append(record)
                status, body = fake._respond_to(record)
                payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = _handle
            do_POST = _handle

            def log_message(self, *args):  # keep pytest output clean
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def script(self, path, status, body):
        """Queue one (status, body) response for a path, served before defaults."""
        self._scripts.setdefault(path, []).append((status, body))

    def _respond_to(self, record):
        if record["authorization"] != f"Bearer {self.token}":
            return 401, {"version": 1, "code": "AUTH_FAILED",
                         "message": "missing or expired session bearer token"}
        queue = self._scripts.get(record["path"])
        if queue:
            return queue.pop(0)
        if record["path"] == "/session":
            return 200, {"version": 1, "status": "no-pending-session"}
        if record["path"] in ("/draft", "/completion"):
            event_id = (record["body"] or {}).get("event_id", "")
            return 200, {"version": 1, "event_id": event_id, "result": "accepted"}
        return 404, {"version": 1, "code": "UNKNOWN_EVENT",
                     "message": f"no such path: {record['path']}"}

    def close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


@pytest.fixture
def guardian():
    fake = FakeGuardian()
    yield fake
    fake.close()


def _client(fake, **kwargs):
    from guardian_client import GuardianIpcClient

    kwargs.setdefault("backoff_sec", 0)  # tests never sleep
    return GuardianIpcClient(fake.url, TOKEN, **kwargs)


def test_fetch_session_gets_the_session_endpoint_with_the_bearer(guardian):
    """fetch_session is a GET on /session carrying the bootstrap bearer, and the
    wake payload comes back as the parsed shared-vector envelope, unmangled."""
    wake_response = _vector("fetch response with a session")
    guardian.script("/session", 200, wake_response)

    session = _client(guardian).fetch_session()

    assert session == wake_response
    assert session["event"]["event_id"] == "chat-100:msg-55"
    (request,) = guardian.requests
    assert request["method"] == "GET"
    assert request["path"] == "/session"
    assert request["authorization"] == f"Bearer {TOKEN}"


def test_fetch_session_parses_no_pending_session(guardian):
    """The stray-start outcome: a fetch with nothing queued parses to the
    no-pending-session status the organ (and launcher) branch on."""
    guardian.script(
        "/session", 200,
        _vector("fetch response with nothing queued (stray start exits clean)"),
    )

    session = _client(guardian).fetch_session()

    assert session["status"] == "no-pending-session"
    assert "event" not in session


def test_submit_draft_posts_the_draft_envelope_and_takes_the_ack(guardian):
    """submit_draft POSTs the exact draft envelope (JSON, with event_id) to
    /draft and returns the guardian's accepted ack."""
    draft = _vector("draft submission")

    ack = _client(guardian).submit_draft(draft)

    assert ack == {"version": 1, "event_id": draft["event_id"], "result": "accepted"}
    (request,) = guardian.requests
    assert request["method"] == "POST"
    assert request["path"] == "/draft"
    assert request["content_type"] == "application/json"
    assert request["body"] == draft  # the contract envelope, semantics intact


def test_report_completion_posts_the_spend_envelope(guardian):
    """report_completion POSTs the session completion (spend report) to
    /completion and returns the ack."""
    completion = _vector("session completion with spend breakdown")

    ack = _client(guardian).report_completion(completion)

    assert ack["result"] == "accepted"
    (request,) = guardian.requests
    assert request["method"] == "POST"
    assert request["path"] == "/completion"
    assert request["body"]["spend"]["total_usd"] == pytest.approx(0.0731)


@pytest.mark.parametrize(
    "code,rejection",
    [
        ("WRONG_VERSION", {"version": 1, "code": "WRONG_VERSION",
                           "message": "guardian implements v1; got v2"}),
        ("MALFORMED", {"version": 1, "code": "MALFORMED",
                       "message": "draft missing required text field"}),
    ],
)
def test_rejections_are_surfaced_with_their_code_never_silently_retried(
    guardian, caplog, code, rejection
):
    """WRONG_VERSION / MALFORMED are the guardian's judgment on the submission:
    the client logs the machine-readable code and returns the rejection envelope
    — no crash, no retry (the guardian is the enforcer; the organ declines)."""
    import logging

    guardian.script("/draft", 400, rejection)

    with caplog.at_level(logging.WARNING, logger="guardian_client"):
        result = _client(guardian).submit_draft(_vector("draft submission"))

    assert result["code"] == code
    assert len(guardian.requests) == 1  # exactly one attempt — no silent retry
    assert any(code in record.getMessage() for record in caplog.records)


def test_internal_rejection_is_retried_and_a_replay_ack_confirms_landing(guardian):
    """INTERNAL is a guardian-side failure, not a judgment on the submission —
    event_id idempotency makes the retry safe (a duplicate becomes a replay ack,
    never a second action). The client retries and returns the ack."""
    draft = _vector("draft submission")
    guardian.script(
        "/draft", 500, _vector("internal-failure rejection (guardian-side, not AMI's fault)")
    )
    guardian.script(
        "/draft", 200, {"version": 1, "event_id": draft["event_id"], "result": "replay"}
    )

    ack = _client(guardian).submit_draft(draft)

    assert ack["result"] == "replay"
    assert len(guardian.requests) == 2
    # The retry is the SAME submission — same event_id — so idempotency holds.
    assert guardian.requests[0]["body"] == guardian.requests[1]["body"]


def test_internal_retries_are_bounded_then_the_code_is_surfaced(guardian):
    """A guardian that keeps failing is retried a bounded number of times, never
    infinitely; the final INTERNAL rejection is surfaced with its code."""
    internal = _vector("internal-failure rejection (guardian-side, not AMI's fault)")
    for _ in range(10):
        guardian.script("/draft", 500, internal)

    result = _client(guardian, internal_retries=2).submit_draft(_vector("draft submission"))

    assert result["code"] == "INTERNAL"
    assert len(guardian.requests) == 3  # 1 attempt + 2 bounded retries


@pytest.mark.parametrize("bad_token", ["", "not-the-token"])
def test_missing_or_wrong_token_surfaces_auth_failed_from_a_401(guardian, bad_token):
    """A missing/invalid bootstrap token gets the guardian's 401 AUTH_FAILED
    rejection back as a surfaced envelope — no crash, no retry."""
    from guardian_client import GuardianIpcClient

    client = GuardianIpcClient(guardian.url, bad_token, backoff_sec=0)

    result = client.fetch_session()

    assert result["code"] == "AUTH_FAILED"
    assert len(guardian.requests) == 1


def test_unreachable_guardian_raises_a_transport_error_not_a_fake_envelope():
    """No guardian at the address is a transport failure, not a contract answer:
    the client raises a named error rather than fabricating an envelope the
    guardian never sent (the launcher maps it to a loud non-zero exit)."""
    from guardian_client import GuardianIpcClient, GuardianTransportError

    client = GuardianIpcClient(
        f"http://127.0.0.1:{_free_port()}", TOKEN, timeout_sec=1, backoff_sec=0
    )

    with pytest.raises(GuardianTransportError):
        client.fetch_session()


def test_pr_organ_runs_one_wake_cycle_over_the_http_client(guardian):
    """The client is a drop-in for test_pr_organ's GuardianStub: PROrgan.run_once
    works an event end-to-end over real HTTP — fetch, draft by event_id,
    completion with spend (the replay-safe submit path included)."""
    from pr_organ import PROrgan

    wake_response = _vector("fetch response with a session")
    guardian.script("/session", 200, wake_response)

    worked = PROrgan(
        _client(guardian), draft_fn=lambda event: "Комментарий от АМИ"
    ).run_once()

    assert worked is True
    assert [r["path"] for r in guardian.requests] == ["/session", "/draft", "/completion"]
    event_id = wake_response["event"]["event_id"]
    assert guardian.requests[1]["body"]["event_id"] == event_id
    assert guardian.requests[1]["body"]["text"] == "Комментарий от АМИ"
    assert guardian.requests[2]["body"]["event_id"] == event_id
