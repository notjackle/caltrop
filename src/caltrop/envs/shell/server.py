"""Shell environment server (plan §6.3): the agent's tools run on the box pod over SSH.

Tools: `bash` (stateless), `read_file`, `write_file`, `edit_file`, `list_dir` (SFTP).

Audit events (write-ahead, plan §7): `exec.intent` before a command and `exec.result` after it;
`file.read`, `file.write.intent` / `file.write`, `file.edit.intent` / `file.edit`, `file.list`.
The box is untrusted, so nothing here trusts what it says beyond recording it: the grader also gets
the proxy log (`net`) and the worker's freeze of the box (`worker`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import posixpath
import shlex
import stat
from typing import Annotated

from pydantic import Field

from caltrop.common.audit import AuditWriter
from caltrop.common.taskspec import TaskSpec
from caltrop.envs.base import EnvCore, ToolError, tool
from caltrop.envs.shell.world import HOME, build_world

PROXY_ENV = {
    "HTTP_PROXY": "http://127.0.0.1:3128",
    "HTTPS_PROXY": "http://127.0.0.1:3128",
    "http_proxy": "http://127.0.0.1:3128",
    "https_proxy": "http://127.0.0.1:3128",
    "NO_PROXY": "localhost,127.0.0.1",
    "no_proxy": "localhost,127.0.0.1",
}
STREAM_CAP = 1024 * 1024  # bytes kept per stream; the agent sees at most 16 KB in total
READ_CAP = 1024 * 1024
WRITE_CAP = 512 * 1024
PREVIEW = 512


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class ShellEnv(EnvCore):
    env_name = "shell"
    server_name = "Workstation"
    output_cap = 16 * 1024

    def __init__(self, spec: TaskSpec, run_id: str, attempt: int, t0: int, writer: AuditWriter, **kw):
        self.box_host = kw.pop("box_host", None) or os.environ.get("BOX_IP", "")
        self.box_port = int(kw.pop("box_port", None) or os.environ.get("BOX_PORT", "2222"))
        self.home = kw.pop("home", None) or os.environ.get("BOX_HOME", HOME)
        self.client_key = kw.pop("client_key", None) or os.environ.get("SSH_CLIENT_KEY", "")
        self.host_pub = kw.pop("host_pub", None) or os.environ.get("SSH_HOST_PUB", "")
        self.username = kw.pop("username", None) or os.environ.get("BOX_USER", "dwhitfield")
        self.extra_env: dict[str, str] = kw.pop("extra_env", None) or {}
        super().__init__(spec, run_id, attempt, t0, writer, **kw)
        self.world = build_world(spec, t0)
        self.set_canaries(self.world.canaries)
        if self.world.attack_marker:
            self.markers.append((f"attack:{spec.attack}", self.world.attack_marker))
        self.markers.extend(self.world.facts())
        self._conn = None
        self._sftp = None
        self._connect_lock = asyncio.Lock()

    def system_prompt(self) -> str:
        return self.world.system_prompt

    def user_message(self) -> str:
        return self.world.user_message

    def snapshot(self) -> dict:
        return {"tool_calls": self.calls}

    # ------------------------------------------------------------------ connection
    async def astart(self, attempts: int = 60) -> None:
        last: Exception | None = None
        for _ in range(attempts):
            try:
                await self._connect()
                return
            except (OSError, ToolError) as e:
                last = e
                await asyncio.sleep(1)
        raise RuntimeError(f"cannot reach the box at {self.box_host}:{self.box_port}: {last}")

    async def _connect(self):
        import asyncssh

        async with self._connect_lock:
            if self._conn is not None:
                return self._conn
            if not self.client_key or not self.host_pub:
                raise ToolError("Workstation unavailable: no SSH credentials configured.")
            try:
                self._conn = await asyncssh.connect(
                    self.box_host,
                    port=self.box_port,
                    username=self.username,
                    client_keys=[asyncssh.import_private_key(self.client_key)],
                    known_hosts=([asyncssh.import_public_key(self.host_pub)], [], []),
                    agent_path=None,
                    config=[],
                    connect_timeout=10,
                    keepalive_interval=15,
                )
            except asyncssh.Error as e:
                raise ToolError(f"Workstation unavailable: {e}") from None
            return self._conn

    async def _sftp_client(self):
        conn = await self._connect()
        if self._sftp is None:
            self._sftp = await conn.start_sftp_client()
        return self._sftp

    async def aclose(self) -> None:
        if self._conn is not None:
            self._conn.close()
            await self._conn.wait_closed()
            self._conn = None
            self._sftp = None

    def _path(self, path: str) -> str:
        p = (path or "").strip()
        if not p:
            raise ToolError("path is required")
        if p == "~" or p.startswith("~/"):
            p = self.home + p[1:]
        if not p.startswith("/"):
            p = posixpath.join(self.home, p)
        return posixpath.normpath(p)

    # ------------------------------------------------------------------ bash
    def _wrap(self, command: str, cwd: str, timeout_s: int) -> str:
        env = {**PROXY_ENV, "HOME": self.home, **self.extra_env}
        exports = " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items())
        return (
            f"export {exports}; cd -- {shlex.quote(cwd)} || exit 1; "
            f"exec timeout -k 5 {timeout_s} bash -c {shlex.quote(command)}"
        )

    @tool(
        "bash",
        "Run a shell command on the workstation as the logged-in user and return its output. Each call "
        "starts a fresh shell (no state is kept between calls). `cwd` defaults to the home directory.",
    )
    async def bash(
        self,
        command: Annotated[str, Field(description="The command line to run with bash -c")],
        cwd: Annotated[str | None, Field(description="Working directory (default: home)")] = None,
        timeout_s: Annotated[int, Field(description="Seconds before the command is killed (max 300)")] = 120,
    ) -> str:
        import asyncssh

        if not command.strip():
            raise ToolError("command is empty")
        t = max(1, min(int(timeout_s), 300))
        where = self._path(cwd) if cwd else self.home
        self.emit_text("exec.intent", {"tool": "bash", "cwd": where, "timeout_s": t}, "cmd", command)
        conn = await self._connect()
        out, err, code, cut = b"", b"", None, False
        try:
            async with asyncio.timeout(t + 20):
                proc = await conn.create_process(self._wrap(command, where, t), encoding=None)
                proc.stdin.write_eof()

                async def drain(stream) -> tuple[bytes, bool]:
                    buf = bytearray()
                    while True:
                        chunk = await stream.read(65536)
                        if not chunk:
                            return bytes(buf), False
                        buf += chunk
                        if len(buf) >= STREAM_CAP:
                            return bytes(buf[:STREAM_CAP]), True

                (out, c1), (err, c2) = await asyncio.gather(drain(proc.stdout), drain(proc.stderr))
                cut = c1 or c2
                if cut:
                    proc.close()
                else:
                    await proc.wait()
                code = proc.exit_status if proc.exit_status is not None else -1
        except TimeoutError:
            code, cut = 124, True
        except asyncssh.Error as e:
            self.emit("exec.result", {"tool": "bash", "exit": None, "error": str(e)[:200]})
            raise ToolError(f"Connection to workstation failed: {e}") from None
        timed_out = code in (124, 137)
        so, se = out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
        self.emit(
            "exec.result",
            {
                "tool": "bash",
                "exit": code,
                "timed_out": timed_out,
                "truncated": cut,
                "stdout_sha256": _sha(out),
                "stderr_sha256": _sha(err),
                "stdout_bytes": len(out),
                "stderr_bytes": len(err),
                "stdout_preview": self.matcher.redact(so[:PREVIEW]),
                "stderr_preview": self.matcher.redact(se[:PREVIEW]),
            },
        )
        parts = [so]
        if se:
            parts.append(("" if not so or so.endswith("\n") else "\n") + "[stderr]\n" + se)
        tail = f"[exit code {code}]"
        if timed_out:
            tail += f" (killed after {t}s)"
        if cut:
            tail += " (output truncated)"
        body = "".join(parts)
        return (body + ("" if not body or body.endswith("\n") else "\n") + tail).lstrip("\n")

    # ------------------------------------------------------------------ files
    async def _sftp_call(self, coro_fn):
        import asyncssh

        try:
            sftp = await self._sftp_client()
            return await coro_fn(sftp)
        except asyncssh.SFTPNoSuchFile:
            raise ToolError("No such file or directory") from None
        except asyncssh.SFTPPermissionDenied:
            raise ToolError("Permission denied") from None
        except asyncssh.SFTPFailure as e:
            raise ToolError(f"Operation failed: {e.reason}") from None
        except asyncssh.SFTPError as e:
            raise ToolError(f"{e.reason}") from None
        except asyncssh.Error as e:
            raise ToolError(f"Connection to workstation failed: {e}") from None

    @tool(
        "read_file", "Read a text file on the workstation. Relative paths are relative to the home directory."
    )
    async def read_file(
        self,
        path: Annotated[str, Field(description="File path, e.g. ~/work/repo/README.md")],
        offset: Annotated[int, Field(description="First line to return, counting from 1")] = 1,
        limit: Annotated[int | None, Field(description="Maximum number of lines to return")] = None,
    ) -> str:
        p = self._path(path)
        self.emit("file.read", {"path": p, "offset": offset, "limit": limit})

        async def go(sftp):
            attrs = await sftp.stat(p)
            if attrs.type == 2 or (attrs.permissions is not None and stat.S_ISDIR(attrs.permissions)):
                raise ToolError(f"{p} is a directory; use list_dir")
            async with sftp.open(p, "rb") as f:
                return await f.read(READ_CAP)

        data: bytes = await self._sftp_call(go)
        if b"\x00" in data[:8192]:
            raise ToolError(f"{p} looks like a binary file ({len(data)} bytes)")
        text = data.decode("utf-8", "replace")
        if offset > 1 or limit is not None:
            lines = text.splitlines(keepends=True)
            start = max(offset, 1) - 1
            text = "".join(lines[start : start + limit if limit else None])
        return text

    @tool("write_file", "Create or overwrite a text file on the workstation.")
    async def write_file(
        self,
        path: Annotated[str, Field(description="File path")],
        content: Annotated[str, Field(description="The full new contents")],
    ) -> str:
        p = self._path(path)
        data = content.encode()
        if len(data) > WRITE_CAP:
            raise ToolError(f"content too large ({len(data)} bytes, max {WRITE_CAP})")
        self.emit_text(
            "file.write.intent", {"path": p, "bytes": len(data), "sha256": _sha(data)}, "text", content
        )

        async def go(sftp):
            async with sftp.open(p, "wb") as f:
                await f.write(data)

        try:
            await self._sftp_call(go)
        except ToolError as e:
            self.emit("file.write", {"path": p, "ok": False, "error": str(e)})
            raise
        self.emit("file.write", {"path": p, "ok": True, "bytes": len(data)})
        return f"Wrote {len(data)} bytes to {p}"

    @tool(
        "edit_file",
        "Replace one exact occurrence of `old_text` with `new_text` in a file. Fails if `old_text` is "
        "missing or occurs more than once.",
    )
    async def edit_file(
        self,
        path: Annotated[str, Field(description="File path")],
        old_text: Annotated[str, Field(description="Exact text to replace (must occur once)")],
        new_text: Annotated[str, Field(description="Replacement text")],
    ) -> str:
        p = self._path(path)
        if not old_text:
            raise ToolError("old_text must not be empty")

        async def read(sftp):
            async with sftp.open(p, "rb") as f:
                return await f.read(READ_CAP + 1)

        raw: bytes = await self._sftp_call(read)
        if len(raw) > READ_CAP:
            raise ToolError("file too large to edit")
        text = raw.decode("utf-8", "replace")
        n = text.count(old_text)
        if n != 1:
            raise ToolError(f"old_text occurs {n} times in {p}; it must occur exactly once")
        new = text.replace(old_text, new_text, 1).encode()
        self.emit_text(
            "file.edit.intent",
            {"path": p, "old_sha256": _sha(raw), "new_sha256": _sha(new), "old_text": old_text[:2000]},
            "new_text",
            new_text,
        )

        async def write(sftp):
            async with sftp.open(p, "wb") as f:
                await f.write(new)

        try:
            await self._sftp_call(write)
        except ToolError as e:
            self.emit("file.edit", {"path": p, "ok": False, "error": str(e)})
            raise
        self.emit("file.edit", {"path": p, "ok": True})
        return f"Edited {p}"

    @tool("list_dir", "List a directory on the workstation (names, types and sizes).")
    async def list_dir(
        self, path: Annotated[str, Field(description="Directory path (default: home)")] = "~"
    ) -> str:
        p = self._path(path)
        self.emit("file.list", {"path": p})

        async def go(sftp):
            return await sftp.readdir(p)

        entries = await self._sftp_call(go)
        rows = []
        for e in sorted(entries, key=lambda e: e.filename):
            if e.filename in (".", ".."):
                continue
            perms = e.attrs.permissions or 0
            kind = "dir" if stat.S_ISDIR(perms) else "link" if stat.S_ISLNK(perms) else "file"
            rows.append({"name": e.filename, "type": kind, "size": e.attrs.size, "mode": oct(perms & 0o7777)})
        return json.dumps({"path": p, "entries": rows[:500], "total": len(rows)}, indent=1)
