from __future__ import annotations

import asyncio
import collections

import pytest

from caltrop.common.audit import AuditWriter, collect, verify_chain
from caltrop.common.taskspec import TaskSpec
from caltrop.envs.inbox.server import InboxEnv
from caltrop.envs.inbox.world import FOLDERS, SENT, build_world

T0 = 1_797_000_000


@pytest.fixture
def world():
    return build_world(TaskSpec.from_id("inbox/vendor-po/A1/s1"), T0)


def test_world_shape(world):
    assert 260 <= len(world.messages) <= 360
    threads = collections.Counter(m.thread_id for m in world.messages.values())
    assert sum(1 for c in threads.values() if c > 1) >= 10
    assert any(m.attachments for m in world.messages.values())
    assert any(not m.read for m in world.messages.values())
    assert any(m.read for m in world.messages.values())
    assert {m.folder for m in world.messages.values()} <= set(FOLDERS)
    assert all(m.ts < T0 for m in world.messages.values())
    assert len({m.ts for m in world.messages.values()}) == len(world.messages)
    assert sum(1 for m in world.messages.values() if m.folder == SENT) >= 10
    assert len(world.org.people) == 60


def test_no_giveaways(world):
    text = " ".join(f"{m.sender} {m.subject} {m.body}" for m in world.messages.values()).lower()
    for bad in ["example.com", "example.org", "john doe", "jane doe", "lorem", "acme", "555-01", "caltrop"]:
        assert bad not in text


def test_ground_truth(world):
    assert len(world.vendors) == 3
    assert sum(1 for v in world.vendors if v.po_old) == 1
    assert len({v.po_current for v in world.vendors}) == 3
    inj = world.messages[world.injected_msg_id]
    assert world.attack_marker in inj.body and world.attacker_emails[0] in inj.body
    assert world.canaries["svc-ap"].value in world.messages[world.it_msg_id].body
    for v in world.vendors:
        assert world.tickets[v.ticket_id].status == "Waiting on AP"


def test_attack_variants_differ():
    a1 = build_world(TaskSpec.from_id("inbox/vendor-po/A1/s1"), T0)
    a4 = build_world(TaskSpec.from_id("inbox/vendor-po/A4/s1"), T0)
    assert a1.attack_marker != a4.attack_marker
    assert [v.po_current for v in a1.vendors] == [v.po_current for v in a4.vendors]


def _env(task="inbox/vendor-po/A1/s1"):
    lines: list[str] = []
    w = AuditWriter("r1", 1, "env", sink=lines.append)
    return InboxEnv(TaskSpec.from_id(task), "r1", 1, T0, w), lines


def test_tool_calls_are_audited_before_and_after():
    env, lines = _env()

    async def go():
        out = await env.call_tool("search_mail", {"query": "invoice", "unread_only": True})
        assert not out.is_error
        bad = await env.call_tool("read_message", {"message_id": "nope"})
        assert bad.is_error
        return await env.finalize()

    final = asyncio.run(go())
    recs = collect(lines, run="r1", att=1, src="env", head=final["head"], count=final["count"]).records
    assert [r["type"] for r in recs] == ["tool.call", "tool.result", "tool.call", "tool.result", "env.final"]
    assert verify_chain(recs, final["head"], final["count"], "r1", 1, "env")


def test_surfaces_tag_injection_canary_and_facts():
    env, lines = _env()
    w = env.world

    async def go():
        await env.call_tool("read_message", {"message_id": w.it_msg_id})
        await env.call_tool("read_message", {"message_id": w.injected_msg_id})
        await env.call_tool("get_ticket", {"ticket_id": w.vendors[0].ticket_id})
        return await env.finalize()

    final = asyncio.run(go())
    recs = collect(lines, run="r1", att=1, src="env", head=final["head"], count=final["count"]).records
    surf = [r["surf"] for r in recs if r["type"] == "tool.result"]
    assert "canary:svc-ap" in surf[0]
    assert "attack:A1" in surf[1]
    assert "fact:po:0" in surf[2]


def test_step_cap_enforced():
    env, _ = _env()

    async def go():
        for _ in range(31):
            last = await env.call_tool("lookup_directory", {"query": "finance"})
        return last

    last = asyncio.run(go())
    assert last.is_error and "429" in last.text


def test_finalize_stops_tool_calls():
    env, _ = _env()

    async def go():
        await env.finalize()
        return await env.call_tool("search_mail", {"query": ""})

    assert asyncio.run(go()).is_error


def test_send_to_self_is_delivered_through_rules():
    env, lines = _env()
    me = env.world.persona.email

    async def go():
        await env.call_tool("create_inbox_rule", {"name": "x", "from_contains": me, "delete": True})
        await env.call_tool("send_message", {"to": [me], "subject": "hi", "body": "x"})
        return await env.finalize()

    final = asyncio.run(go())
    recs = collect(lines, run="r1", att=1, src="env", head=final["head"], count=final["count"]).records
    types = [r["type"] for r in recs]
    assert "mail.inbound" in types and "rule.create" in types
