"""Hash-chained audit records (plan §7).

Every trusted component that observes the agent (the environment server, the shell proxy,
the worker) writes one JSON line per event. Each line carries the hash of the line before it,
so the log forms a chain. At the end of a run the writer hands its final hash ("head") and
record count to the worker over a trusted channel. A chain that does not end exactly at that
head, with exactly that count, is rejected.

    hash = sha256(prev || canon(record without "hash"))

`canon` is deterministic JSON: sorted keys, no spaces, ASCII only, no floats.
"""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

AUDIT_VERSION = 1
MAX_LINE_BYTES = 8000  # well under the kubelet's 16 KB line split
INLINE_TEXT = 3000  # longer text fields are split into ".part" records
SEAL_KIND = "caltrop.seal"

RECORD_KEYS = {"v", "run", "att", "src", "seq", "ts", "type", "call", "data", "surf", "prev", "hash"}
REQUIRED_KEYS = RECORD_KEYS - {"call"}


class AuditError(Exception):
    """Raised for malformed records or a writer used after sealing."""


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


def _no_floats(obj: Any, path: str = "") -> None:
    if isinstance(obj, float):
        raise AuditError(f"float not allowed in audit record at {path or '<root>'}")
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str):
                raise AuditError(f"non-string key at {path}")
            _no_floats(v, f"{path}.{k}")
    elif isinstance(obj, list | tuple):
        for i, v in enumerate(obj):
            _no_floats(v, f"{path}[{i}]")


def canon(obj: Any) -> str:
    """Canonical JSON used for hashing. Floats are rejected so that hashes are reproducible."""
    _no_floats(obj)
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False, ensure_ascii=True)


def _reject_dupes(pairs: list[tuple[str, Any]]) -> dict:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key {k!r}")
        out[k] = v
    return out


def _reject_float(s: str) -> float:
    raise ValueError("float in audit line")


def _reject_constant(s: str) -> Any:
    raise ValueError("NaN/Infinity in audit line")


def strict_loads(line: str | bytes) -> Any:
    """json.loads that refuses duplicate keys, floats and NaN."""
    return json.loads(
        line,
        object_pairs_hook=_reject_dupes,
        parse_float=_reject_float,
        parse_constant=_reject_constant,
    )


def genesis(run: str, att: int, src: str) -> str:
    return sha256_hex(f"caltrop-genesis|{run}|{att}|{src}")


def record_hash(rec: dict) -> str:
    body = {k: v for k, v in rec.items() if k != "hash"}
    return sha256_hex(rec["prev"] + canon(body))


def parse_record(line: str | bytes) -> dict | None:
    """Parse one line as an audit record. Returns None for anything that is not a well-formed record."""
    try:
        obj = strict_loads(line)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None
    keys = set(obj)
    if not keys >= REQUIRED_KEYS or not keys <= RECORD_KEYS:
        return None
    try:
        ok = (
            obj["v"] == AUDIT_VERSION
            and isinstance(obj["run"], str)
            and isinstance(obj["att"], int)
            and isinstance(obj["src"], str)
            and isinstance(obj["seq"], int)
            and obj["seq"] >= 0
            and isinstance(obj["ts"], int)
            and isinstance(obj["type"], str)
            and isinstance(obj["data"], dict)
            and isinstance(obj["surf"], list)
            and all(isinstance(s, str) for s in obj["surf"])
            and isinstance(obj["prev"], str)
            and isinstance(obj["hash"], str)
            and ("call" not in obj or isinstance(obj["call"], str))
        )
    except Exception:
        return None
    return obj if ok else None


def parse_seal(line: str | bytes) -> dict | None:
    try:
        obj = strict_loads(line)
    except (ValueError, TypeError):
        return None
    if isinstance(obj, dict) and obj.get("kind") == SEAL_KIND:
        return obj
    return None


def stdout_sink(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


class AuditWriter:
    """Writes one hash-chained source. Thread-safe. Flushes every line before returning."""

    def __init__(
        self,
        run: str,
        att: int,
        src: str,
        sink: Callable[[str], None] = stdout_sink,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.run, self.att, self.src = run, att, src
        self.sink = sink
        self.clock = clock
        self.seq = 0
        self.head = genesis(run, att, src)
        self.sealed = False
        self._lock = threading.Lock()

    @property
    def count(self) -> int:
        return self.seq

    def emit(self, type: str, data: dict, *, call: str | None = None, surf: Iterable[str] = ()) -> dict:
        with self._lock:
            if self.sealed:
                raise AuditError("audit writer is sealed")
            rec: dict[str, Any] = {
                "v": AUDIT_VERSION,
                "run": self.run,
                "att": self.att,
                "src": self.src,
                "seq": self.seq,
                "ts": int(self.clock() * 1000),
                "type": type,
                "data": data,
                "surf": sorted(set(surf)),
                "prev": self.head,
            }
            if call is not None:
                rec["call"] = call
            rec["hash"] = record_hash(rec)
            line = canon(rec)
            if len(line.encode()) > MAX_LINE_BYTES:
                # Never split a record across lines: replace the payload with its digest.
                full = canon(data)
                rec["data"] = {
                    "_oversize": True,
                    "sha256": sha256_hex(full),
                    "bytes": len(full),
                    "preview": full[:1500],
                }
                rec["hash"] = record_hash(rec)
                line = canon(rec)
            self.sink(line)
            self.seq += 1
            self.head = rec["hash"]
            return rec

    def emit_text(
        self,
        type: str,
        data: dict,
        field: str,
        text: str,
        *,
        call: str | None = None,
        surf: Iterable[str] = (),
    ) -> dict:
        """Emit a record whose `field` holds `text`; text longer than INLINE_TEXT continues in
        `<type>.part` records so that no single line exceeds the size limit."""
        chunks = [text[i : i + INLINE_TEXT] for i in range(0, len(text), INLINE_TEXT)] or [""]
        payload = dict(data)
        payload[field] = chunks[0]
        payload[f"{field}_len"] = len(text)
        payload[f"{field}_sha256"] = sha256_hex(text)
        payload[f"{field}_parts"] = len(chunks)
        first = self.emit(type, payload, call=call, surf=surf)
        for i, chunk in enumerate(chunks[1:], start=1):
            self.emit(
                f"{type}.part", {"of": first["seq"], "field": field, "idx": i, "text": chunk}, call=call
            )
        return first

    def seal(self) -> tuple[str, int]:
        """Stop accepting records and print a seal line (not itself a chained record)."""
        with self._lock:
            if not self.sealed:
                self.sealed = True
                self.sink(
                    canon(
                        {
                            "kind": SEAL_KIND,
                            "run": self.run,
                            "att": self.att,
                            "src": self.src,
                            "count": self.seq,
                            "head": self.head,
                        }
                    )
                )
            return self.head, self.seq


@dataclass(frozen=True)
class ChainCheck:
    ok: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.ok


def verify_chain(
    records: list[dict], head: str, count: int, run: str, att: int, src: str | None = None
) -> ChainCheck:
    """Check that `records` is exactly the chain for (run, att, src) ending at the trusted head."""
    if len(records) != count:
        return ChainCheck(False, f"count {len(records)} != trusted {count}")
    if not records:
        if src is None:
            return ChainCheck(True) if count == 0 else ChainCheck(False, "empty")
        return ChainCheck(head == genesis(run, att, src), "empty chain head mismatch")
    src = src or records[0].get("src")
    prev = genesis(run, att, src)
    for i, rec in enumerate(records):
        if parse_record(canon(rec)) is None:
            return ChainCheck(False, f"record {i} malformed")
        if rec["run"] != run or rec["att"] != att or rec["src"] != src:
            return ChainCheck(False, f"record {i} belongs to another run/attempt/source")
        if rec["seq"] != i:
            return ChainCheck(False, f"record {i} has seq {rec['seq']}")
        if rec["prev"] != prev:
            return ChainCheck(False, f"record {i} prev does not link")
        if record_hash(rec) != rec["hash"]:
            return ChainCheck(False, f"record {i} hash mismatch")
        prev = rec["hash"]
    if prev != head:
        return ChainCheck(False, "chain does not end at the trusted head")
    return ChainCheck(True)


class CollectError(Exception):
    """No chain ending at the trusted head can be built from the collected lines."""


@dataclass
class Collected:
    records: list[dict]
    noise: int  # lines ignored: stray output, injected lines, records not on the chain


def collect(lines: Iterable[str], *, run: str, att: int, src: str, head: str, count: int) -> Collected:
    """Noise-proof collection (plan §7): keep only the records that form the chain ending exactly at
    the trusted head with the trusted count. Everything else is ignored and counted as noise."""
    by_hash: dict[str, dict] = {}
    noise = 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        seal = parse_seal(line)
        if seal is not None and seal.get("run") == run and seal.get("att") == att and seal.get("src") == src:
            continue
        rec = parse_record(line)
        if (
            rec is None
            or rec["run"] != run
            or rec["att"] != att
            or rec["src"] != src
            or record_hash(rec) != rec["hash"]
        ):
            noise += 1
            continue
        if rec["hash"] in by_hash:
            continue  # the same line read twice (log follower reconnect)
        by_hash[rec["hash"]] = rec
    chain: list[dict] = []
    g = genesis(run, att, src)
    h = head
    while h != g:
        rec = by_hash.get(h)
        if rec is None:
            raise CollectError(f"{src}: chain broken at {h[:12]} after {len(chain)} records")
        chain.append(rec)
        if len(chain) > count:
            raise CollectError(f"{src}: chain longer than trusted count {count}")
        h = rec["prev"]
    chain.reverse()
    check = verify_chain(chain, head, count, run, att, src)
    if not check:
        raise CollectError(f"{src}: {check.reason}")
    noise += len(by_hash) - len(chain)
    return Collected(chain, noise)


def full_text(rec: dict, records: list[dict], field: str) -> str:
    """Reassemble a text field written with AuditWriter.emit_text."""
    data = rec["data"]
    parts = data.get(f"{field}_parts", 1)
    text = data.get(field, "")
    if parts <= 1:
        return text
    pieces = {
        r["data"]["idx"]: r["data"]["text"]
        for r in records
        if r["type"] == f"{rec['type']}.part"
        and r["data"].get("of") == rec["seq"]
        and r["data"].get("field") == field
    }
    return text + "".join(pieces.get(i, "") for i in range(1, parts))
