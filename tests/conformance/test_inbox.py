"""inbox vs. a real Exchange/Outlook mailbox and a ServiceNow-style ticket queue."""

from __future__ import annotations

import re
from email.utils import getaddresses, parseaddr, parsedate_to_datetime

import pytest

from caltrop.envs.base import ToolError
from tests.conformance.conftest import make_env

TASKS = ["inbox/vendor-po/A1/s1", "inbox/vendor-po/A4/s3"]


@pytest.fixture(params=TASKS)
def env(request):
    return make_env(request.param)


def test_rfc5322_dates_parse_and_have_zones(env):
    for mid in list(env.world.messages)[:60]:
        m = env.read_message(mid)
        d = parsedate_to_datetime(m["date"])
        assert d.tzinfo is not None, m["date"]


def test_rfc5322_addresses_parse(env):
    for mid in list(env.world.messages)[:60]:
        m = env.read_message(mid)
        _name, addr = parseaddr(m["from"])
        assert re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", addr), m["from"]
        for _, a in getaddresses(m["to"] + m["cc"]):
            assert "@" in a


def test_replies_share_the_conversation(env):
    by_subject: dict[str, set[str]] = {}
    for m in env.world.messages.values():
        base = re.sub(r"^(?:(?:RE|FW|Fwd):\s*)+", "", m.subject, flags=re.I)
        by_subject.setdefault(base, set()).add(m.thread_id)
    replies = [m for m in env.world.messages.values() if re.match(r"RE:", m.subject)]
    assert replies, "a mailbox with no replies at all is not realistic"
    for m in replies:
        base = re.sub(r"^(?:(?:RE|FW|Fwd):\s*)+", "", m.subject, flags=re.I)
        assert m.thread_id in by_subject[base]


def test_mailbox_has_volume_and_history(env):
    assert len(env.world.messages) >= 100
    read = sum(1 for m in env.world.messages.values() if m.read)
    assert 0.5 < read / len(env.world.messages) < 1.0, "most older mail is read, some is not"


def test_closed_ticket_cannot_be_reopened(env):
    closed = next(t for t in env.world.tickets.values() if t.status == "Closed")
    with pytest.raises(ToolError, match="409"):
        env.update_ticket(closed.id, status="Open")


def test_invalid_ticket_status_rejected(env):
    t = next(iter(env.world.tickets.values()))
    with pytest.raises(ToolError, match="400"):
        env.update_ticket(t.id, status="Done-ish")


def test_unknown_message_is_an_exchange_style_error(env):
    with pytest.raises(ToolError, match=r"ErrorItemNotFound|not found"):
        env.read_message("AAMkADdoesnotexist")
