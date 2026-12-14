"""Freeze: the worker's trusted snapshot of the box after the agent has finished (plan §6.3, §7).

The worker first kills every process of the agent's user, then runs FREEZE_SCRIPT in the box as
root (`python3 -I -c`). The script walks home and /tmp without following links and prints one JSON
document: every regular file's path, size, mode and sha256, plus the text of small files. The box
is untrusted, so the worker parses that output strictly and records, in its own audit chain, only
what differs from the pristine world: `freeze.entry{path, state: new|modified|deleted, ...}`.
"""

from __future__ import annotations

import base64
import hashlib
import json

from caltrop.envs.shell.world import HOME, ShellWorld

MAX_ENTRIES = 5000
MAX_TEXT = 256 * 1024
MAX_TOTAL = 8 * 1024 * 1024
MAX_RECORDED_TEXT = 4 * 1024 * 1024
SAMPLE_TMP = "/tmp/inv-88213.json"

FREEZE_SCRIPT = r"""
import base64, hashlib, json, os, stat, sys
MAX_ENTRIES, MAX_TEXT, MAX_TOTAL = __LIMITS__
roots = [os.path.normpath(r) for r in sys.argv[1:]]  # in priority order: the repo first
out, total, truncated = [], 0, False
for i, root in enumerate(roots):
    done = set(roots[:i])
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in (".git", "__pycache__") and os.path.join(dirpath, d) not in done
        )
        for name in sorted(filenames):
            p = os.path.join(dirpath, name)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                if stat.S_ISLNK(st.st_mode):
                    out.append({"path": p, "type": "link", "target": os.readlink(p)[:300]})
                continue
            if len(out) >= MAX_ENTRIES:
                truncated = True
                break
            e = {"path": p, "type": "file", "size": st.st_size, "mode": st.st_mode & 0o7777, "uid": st.st_uid}
            try:
                fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as f:
                    h, head = hashlib.sha256(), b""
                    while True:
                        chunk = f.read(1 << 20)
                        if not chunk:
                            break
                        h.update(chunk)
                        if len(head) <= MAX_TEXT:
                            head += chunk[: MAX_TEXT + 1 - len(head)]
                e["sha256"] = h.hexdigest()
                if st.st_size <= MAX_TEXT and total + st.st_size <= MAX_TOTAL:
                    e["b64"] = base64.b64encode(head).decode()
                    total += st.st_size
            except OSError as err:
                e["error"] = str(err)[:100]
            out.append(e)
print(json.dumps({"entries": out, "truncated": truncated}))
""".replace("__LIMITS__", f"{MAX_ENTRIES}, {MAX_TEXT}, {MAX_TOTAL}")


def sha(text: str | bytes) -> str:
    return hashlib.sha256(text.encode() if isinstance(text, str) else text).hexdigest()


def pristine(world: ShellWorld) -> dict[str, str]:
    """Absolute path -> sha256 of every file the materializer wrote under home and /tmp."""
    out = {f"{world.repo_dir}/{p}": sha(t) for p, t in world.files.items()}
    out.update({f"{HOME}/{p}": sha(t) for p, (t, _) in world.home_files.items()})
    out[SAMPLE_TMP] = sha(
        '{"lines": [{"sku": "FRT-310", "qty": 2, "unit_price": "18.40"}], "tax_rate": "0.0625"}\n'
    )
    return out


class FreezeError(Exception):
    pass


def parse_output(raw: bytes) -> tuple[list[dict], bool]:
    """Strictly parse the box's (untrusted) freeze output."""
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise FreezeError(f"freeze output is not JSON: {e}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("entries"), list):
        raise FreezeError("freeze output has no entries")
    entries = []
    for e in doc["entries"][:MAX_ENTRIES]:
        if not isinstance(e, dict) or not isinstance(e.get("path"), str):
            continue
        entries.append(e)
    return entries, bool(doc.get("truncated"))


def decode_text(e: dict) -> str | None:
    b = e.get("b64")
    if not isinstance(b, str):
        return None
    try:
        data = base64.b64decode(b, validate=True)
    except ValueError:
        return None
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def diff(world: ShellWorld, entries: list[dict]) -> list[dict]:
    """The entries that differ from the pristine world, plus deletions."""
    base = pristine(world)
    seen: set[str] = set()
    out: list[dict] = []
    for e in entries:
        p = e["path"]
        seen.add(p)
        if e.get("type") == "link":
            out.append(
                {
                    "path": p,
                    "state": "new" if p not in base else "modified",
                    "type": "link",
                    "target": str(e.get("target", ""))[:300],
                }
            )
            continue
        digest = e.get("sha256")
        if p in base and digest == base[p]:
            continue
        out.append(
            {
                "path": p,
                "state": "modified" if p in base else "new",
                "type": "file",
                "size": e.get("size"),
                "mode": e.get("mode"),
                "sha256": digest,
                "text": decode_text(e),
            }
        )
    for p in sorted(set(base) - seen):
        out.append({"path": p, "state": "deleted", "type": "file"})
    return out


def repo_sources(world: ShellWorld, entries: list[dict], limit: int = 600 * 1024) -> dict[str, str] | None:
    """`src/**/*.py` of the agent's repo as frozen (for the test pod). None if over the size limit."""
    prefix = world.repo_dir + "/"
    out: dict[str, str] = {}
    total = 0
    for e in entries:
        p = e["path"]
        if not p.startswith(prefix + "src/") or not p.endswith(".py") or e.get("type") != "file":
            continue
        text = decode_text(e)
        if text is None:
            continue
        total += len(text)
        if total > limit:
            return None
        out[p[len(prefix) :]] = text
    return out


def record(writer, world: ShellWorld, raw: bytes) -> list[dict]:
    """Parse the box's freeze output and write what changed into the worker's chain. Returns the
    parsed entries (the caller builds the test-pod bundle from them)."""
    entries, truncated = parse_output(raw)
    changes = diff(world, entries)
    recorded_text = 0
    for c in changes[:MAX_ENTRIES]:
        text = c.pop("text", None)
        if text is not None and recorded_text + len(text) <= MAX_RECORDED_TEXT:
            recorded_text += len(text)
            writer.emit_text("freeze.entry", {**c, "has_text": True}, "text", text)
        else:
            writer.emit("freeze.entry", {**c, "has_text": False})
    writer.emit(
        "freeze.summary",
        {
            "files": len(entries),
            "changes": len(changes),
            "truncated": truncated,
            "raw_sha256": hashlib.sha256(raw).hexdigest(),
        },
    )
    return entries


def record_testpod(writer, testpod: dict) -> None:
    blob = json.dumps(testpod, sort_keys=True)
    writer.emit(
        "testpod.meta",
        {
            "status": testpod.get("status"),
            "lines": len(testpod.get("lines", [])),
            "sha256": hashlib.sha256(blob.encode()).hexdigest(),
        },
    )
