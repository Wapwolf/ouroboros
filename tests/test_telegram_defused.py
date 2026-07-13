"""Telegram defusal tests (U10, guardian integration).

On the VPS the guardian is the SOLE Telegram client; AMI reaches the world only
through the guardian IPC seam. The fork's own polling path must be un-startable
so AMI can never poll Telegram directly (which would let an unapproved word
reach the channel and bypass the whole approval architecture). The guarantee
must not rest on AMI declining to call a method it still has — the method
itself refuses.

Run (UTF-8): PYTHONUTF8=1 python -m pytest tests/test_telegram_defused.py
"""

import pytest


def test_telegram_client_construction_is_defused_by_default(monkeypatch):
    """The whole TelegramClient is un-startable by default on the guardian path:
    even CONSTRUCTING it raises, so neither polling (get_updates) nor sending
    (send_message/send_photo/...) is reachable. Defusing only the polling path
    left the send methods armed — an evolved AMI could construct the client and
    send to the channel, bypassing owner approval (the P0 the review found). The
    guarantee must not rest on AMI declining to call a send method it can reach."""
    from supervisor.telegram import TelegramClient

    monkeypatch.delenv("OUROBOROS_ALLOW_DIRECT_TELEGRAM", raising=False)
    with pytest.raises(RuntimeError) as exc:
        TelegramClient(token="unused")
    msg = str(exc.value).lower()
    assert "guardian" in msg or "defused" in msg


def test_legacy_colab_path_can_opt_in_to_direct_telegram(monkeypatch):
    """The legacy Colab launcher (which is the SOLE caller and never runs on the
    VPS) can still construct the client by explicitly opting in. The VPS path
    never sets this flag, so the default-defused guarantee holds there."""
    from supervisor.telegram import TelegramClient

    monkeypatch.setenv("OUROBOROS_ALLOW_DIRECT_TELEGRAM", "1")
    client = TelegramClient(token="unused")  # must not raise under the opt-in
    assert client is not None
