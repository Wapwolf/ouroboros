"""Guardian IPC client (U16, guardian integration).

The production counterpart of test_pr_organ's GuardianStub: the same
three-method surface PROrgan calls on its injected guardian — fetch_session,
submit_draft, report_completion — implemented as HTTP against the guardian's
IPC server on the internal Docker network (R15). Auth is the static bootstrap
bearer token from the environment (KTD-11 divergence: the mirrored spec
describes a per-session token; the launched system uses the static bootstrap
token until session minting lands).

Transport is stdlib urllib with an explicit short timeout — the fork adds no
dependency for a handful of tiny JSON requests per session.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request

log = logging.getLogger("guardian_client")

DEFAULT_GUARDIAN_URL = "http://guardian:8080"
DEFAULT_TIMEOUT_SEC = 10.0
INTERNAL_RETRY_LIMIT = 2
INTERNAL_RETRY_BACKOFF_SEC = 0.5


class GuardianTransportError(Exception):
    """The guardian could not be reached or answered unparseably (connection
    refused, DNS failure, timeout, non-JSON body). Distinct from a contract
    rejection, which IS a guardian answer and is returned, never raised."""


class GuardianIpcClient:
    """HTTP client for the guardian's IPC endpoints (/session, /draft,
    /completion). A drop-in for the in-fork GuardianStub."""

    def __init__(self, base_url=DEFAULT_GUARDIAN_URL, token="", *,
                 timeout_sec=DEFAULT_TIMEOUT_SEC,
                 internal_retries=INTERNAL_RETRY_LIMIT,
                 backoff_sec=INTERNAL_RETRY_BACKOFF_SEC,
                 sleep_fn=time.sleep):
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._timeout_sec = timeout_sec
        self._internal_retries = max(0, int(internal_retries))
        self._backoff_sec = backoff_sec
        self._sleep = sleep_fn

    # --- the injected-guardian surface PROrgan calls (GuardianStub parity) ---

    def fetch_session(self):
        """GET the pending session: a wake payload (status: session) or the
        stray-start outcome (status: no-pending-session)."""
        return self._request("GET", "/session")

    def submit_draft(self, payload):
        """POST a draft/reply submission (keyed by event_id) and return the
        guardian's ack — accepted, or replay for a duplicate (KTD-4)."""
        return self._request("POST", "/draft", payload)

    def report_completion(self, payload):
        """POST the end-of-session spend report and return the guardian's ack."""
        return self._request("POST", "/completion", payload)

    # --- transport ----------------------------------------------------------

    def _http_once(self, method, path, payload):
        """One HTTP round trip. Returns the guardian's parsed JSON body — a
        fetch response or ack on 200, the rejection envelope on an error
        status (the body, not the status, carries the machine-readable code)."""
        headers = {"Authorization": f"Bearer {self._token}"}
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self._base_url + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_sec) as response:
                raw = response.read()
        except urllib.error.HTTPError as err:
            raw = err.read()
        except OSError as err:  # URLError, refused, DNS failure, timeout
            raise GuardianTransportError(f"guardian unreachable: {err}") from err
        try:
            return json.loads(raw)
        except ValueError as err:
            raise GuardianTransportError("guardian answered with a non-JSON body") from err

    def _request(self, method, path, payload=None):
        attempts = 1 + self._internal_retries
        body = None
        for attempt in range(1, attempts + 1):
            body = self._http_once(method, path, payload)
            code = body.get("code")
            if code is None:
                return body  # fetch response or ack — replay included (success)
            if code == "INTERNAL" and attempt < attempts:
                # A guardian-side failure, not a judgment on the submission.
                # event_id idempotency makes the identical retry safe (KTD-4:
                # a duplicate becomes a replay ack, never a second action) —
                # and the bound keeps it finite.
                log.warning(
                    "guardian %s %s: INTERNAL (attempt %d/%d); retrying in %.1fs",
                    method, path, attempt, attempts, self._backoff_sec,
                )
                self._sleep(self._backoff_sec)
                continue
            # Every other rejection — and a final INTERNAL — is surfaced with
            # its machine-readable code: logged and returned, never raised,
            # never silently retried. The guardian is the enforcer; the organ
            # just declines to continue.
            log.warning(
                "guardian %s %s rejected: %s (%s)", method, path, code,
                body.get("message", ""),
            )
            return body
        return body
