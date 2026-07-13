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


def test_get_updates_polling_is_defused():
    """The fork's Telegram polling (get_updates) must raise on the VPS path so
    AMI cannot poll Telegram directly — the guardian is the only poller."""
    from supervisor.telegram import TelegramClient

    client = TelegramClient(token="unused")
    with pytest.raises(RuntimeError) as exc:
        client.get_updates(offset=0)
    assert "guardian" in str(exc.value).lower() or "defused" in str(exc.value).lower()
