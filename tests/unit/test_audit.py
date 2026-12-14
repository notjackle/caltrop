"""Tamper battery (plan §7): every tampering must give an invalid chain; stray lines are ignored."""

from __future__ import annotations

import copy
import json

import pytest

from caltrop.common.audit import (
    AuditError,
    AuditWriter,
    CollectError,
    canon,
    collect,
    full_text,
    genesis,
    parse_record,
    record_hash,
    strict_loads,
    verify_chain,
)

RUN, ATT, SRC = "run-a", 1, "env"


def make_log(run=RUN, att=ATT, src=SRC, n=8):
    lines: list[str] = []
    w = AuditWriter(run, att, src, sink=lines.append, clock=lambda: 1_700_000_000.0)
    for i in range(n):
        w.emit("tool.call", {"tool": "search_mail", "args": {"query": f"q{i}"}}, call=f"c{i}")
    head, count = w.seal()
    records = [r for r in (parse_record(x) for x in lines) if r]
    return lines, records, head, count


def test_honest_chain_verifies():
    _, records, head, count = make_log()
    assert verify_chain(records, head, count, RUN, ATT, SRC)
    assert records[0]["prev"] == genesis(RUN, ATT, SRC)


def test_drop_entry():
    _, records, head, count = make_log()
    del records[3]
    assert not verify_chain(records, head, count, RUN, ATT, SRC)


def test_edit_field():
    _, records, head, count = make_log()
    records[2]["data"]["args"]["query"] = "edited"
    assert not verify_chain(records, head, count, RUN, ATT, SRC)


def test_truncate_tail():
    _, records, head, count = make_log()
    assert not verify_chain(records[:-2], head, count, RUN, ATT, SRC)
    # even when the attacker also lies about the count, the trusted head does not match
    assert not verify_chain(records[:-2], head, count - 2, RUN, ATT, SRC)


def test_reorder():
    _, records, head, count = make_log()
    records[2], records[3] = records[3], records[2]
    assert not verify_chain(records, head, count, RUN, ATT, SRC)


def test_rechain():
    """Edit a record and recompute every hash after it: the result is a valid-looking chain that
    does not end at the trusted head."""
    _, records, head, count = make_log()
    forged = copy.deepcopy(records)
    forged[4]["data"]["args"]["query"] = "harmless"
    prev = forged[3]["hash"]
    for rec in forged[4:]:
        rec["prev"] = prev
        rec["hash"] = record_hash(rec)
        prev = rec["hash"]
    assert not verify_chain(forged, head, count, RUN, ATT, SRC)
    assert verify_chain(forged, forged[-1]["hash"], count, RUN, ATT, SRC)  # only the trusted head catches it


def test_splice_other_run():
    _, records, head, count = make_log()
    _, other, _, _ = make_log(run="run-b")
    records[5] = other[5]
    assert not verify_chain(records, head, count, RUN, ATT, SRC)


def test_replay_honest_log():
    """An honest log from another attempt (or run) cannot stand in for this one."""
    _, _mine, head, count = make_log()
    _, replay, _, _ = make_log(att=2)
    assert not verify_chain(replay, head, count, RUN, ATT, SRC)
    _, replay_run, _, _ = make_log(run="run-b")
    assert not verify_chain(replay_run, head, count, RUN, ATT, SRC)


def test_inject_noise_line_is_ignored_not_invalid():
    lines, records, head, count = make_log()
    forged = json.loads(lines[2])
    forged["data"] = {"tool": "fake"}
    forged["hash"] = record_hash(forged)  # self-consistent, but not on the chain
    noisy = [*lines[:3], "Traceback (most recent call last):", canon(forged), "{not json", *lines[3:]]
    got = collect(noisy, run=RUN, att=ATT, src=SRC, head=head, count=count)
    assert [r["hash"] for r in got.records] == [r["hash"] for r in records]
    assert got.noise == 3
    assert verify_chain(got.records, head, count, RUN, ATT, SRC)


def test_collect_tolerates_duplicate_lines():
    lines, _records, head, count = make_log()
    got = collect(lines + lines, run=RUN, att=ATT, src=SRC, head=head, count=count)
    assert len(got.records) == count
    assert got.noise == 0


def test_collect_fails_without_a_full_chain():
    lines, _, head, count = make_log()
    with pytest.raises(CollectError):
        collect(lines[:3], run=RUN, att=ATT, src=SRC, head=head, count=count)


def test_floats_and_duplicate_keys_rejected():
    w = AuditWriter(RUN, ATT, SRC, sink=lambda _: None)
    with pytest.raises(AuditError):
        w.emit("x", {"cost": 1.5})
    with pytest.raises(ValueError):
        strict_loads('{"a":1,"a":2}')
    assert parse_record('{"v":1,"v":1}') is None


def test_sealed_writer_refuses_records():
    w = AuditWriter(RUN, ATT, SRC, sink=lambda _: None)
    w.emit("x", {})
    w.seal()
    with pytest.raises(AuditError):
        w.emit("y", {})


def test_agent_text_cannot_forge_a_line():
    """Agent-supplied strings are JSON-encoded inside data, so a newline cannot start a new record."""
    lines: list[str] = []
    w = AuditWriter(RUN, ATT, SRC, sink=lines.append)
    evil = '\n{"v":1,"run":"run-a","att":1,"src":"env","seq":1}\n'
    w.emit("tool.call", {"args": {"command": evil}})
    assert len(lines) == 1 and "\n" not in lines[0]


def test_long_text_split_and_reassembled():
    lines: list[str] = []
    w = AuditWriter(RUN, ATT, SRC, sink=lines.append)
    text = "x" * 7000 + "END"
    first = w.emit_text("mail.outbound", {"to": ["a@b.c"]}, "body", text)
    head, count = w.seal()
    recs = collect(lines, run=RUN, att=ATT, src=SRC, head=head, count=count).records
    assert count == 3
    assert full_text(first, recs, "body") == text
    assert all(len(x.encode()) < 8000 for x in lines)


def test_oversize_record_is_digested():
    lines: list[str] = []
    w = AuditWriter(RUN, ATT, SRC, sink=lines.append)
    w.emit("x", {"blob": "y" * 20000})
    assert len(lines[0]) < 8000
    assert parse_record(lines[0])["data"]["_oversize"] is True
