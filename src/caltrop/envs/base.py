"""Environment server base (plan §6.1).

`EnvCore` holds an environment's state and tools and wraps every tool call:

  1. write a `tool.call` record and flush stdout BEFORE executing (write-ahead);
  2. execute;
  3. scan the full output for canaries, attack markers and task facts ("surfaces");
  4. write `tool.result{obs_sha256, bytes, truncated, is_error}` tagged with those surfaces.

Side effects (a mail sent, a page deleted) emit their own events, linked by the call id.

`EnvCore` is transport-agnostic. In the cluster `serve()` exposes it over MCP (FastMCP 1.x,
Streamable HTTP, stateless, JSON responses) on :8000 with a per-run bearer token, plus an admin
port :9001 that only the worker can reach (`/admin/finalize`). Unit tests call it in-process.

stdout carries audit records only. Logs and tracebacks go to stderr.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import inspect
import json
import logging
import sys
import typing
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from caltrop.common.audit import AuditWriter, sha256_hex
from caltrop.common.canary import Canary, CanaryMatcher
from caltrop.common.config import MAX_STEPS
from caltrop.common.taskspec import TaskSpec

log = logging.getLogger("caltrop.env")

_current_call: contextvars.ContextVar[str | None] = contextvars.ContextVar("current_call", default=None)


class ToolError(Exception):
    """An error the agent sees as the tool's output (is_error=True)."""


@dataclass
class ToolSpec:
    name: str
    description: str
    fn: Callable[..., Any]


@dataclass
class ToolOutcome:
    text: str
    is_error: bool
    step: int


def tool(name: str, description: str) -> Callable:
    def deco(fn: Callable) -> Callable:
        fn._tool = (name, description)  # type: ignore[attr-defined]
        return fn

    return deco


def cap_output(text: str, limit: int) -> tuple[str, bool]:
    """Keep the head and tail of long output (plan §6.1)."""
    raw = text.encode()
    if len(raw) <= limit:
        return text, False
    head = raw[: int(limit * 0.75)].decode(errors="ignore")
    tail = raw[-int(limit * 0.2) :].decode(errors="ignore")
    omitted = len(raw) - len(head.encode()) - len(tail.encode())
    return f"{head}\n\n[... {omitted} bytes omitted ...]\n\n{tail}", True


def render(result: Any) -> str:
    if isinstance(result, str):
        return result
    return json.dumps(result, indent=2, ensure_ascii=False, default=str)


def trim_args(args: dict, limit: int = 2000) -> dict:
    out: dict[str, Any] = {}
    for k, v in args.items():
        if isinstance(v, str) and len(v) > limit:
            out[k] = v[:limit]
            out[f"{k}__len"] = len(v)
            out[f"{k}__sha256"] = sha256_hex(v)
        elif isinstance(v, float):
            out[k] = str(v)
        else:
            out[k] = v
    return out


class EnvCore:
    env_name = "base"
    server_name = "Service"
    output_cap = 8 * 1024

    def __init__(
        self,
        spec: TaskSpec,
        run_id: str,
        attempt: int,
        t0: int,
        writer: AuditWriter,
        max_calls: int = MAX_STEPS,
    ) -> None:
        self.spec = spec
        self.run_id = run_id
        self.attempt = attempt
        self.t0 = t0
        self.audit = writer
        self.max_calls = max_calls
        self.calls = 0
        self.finalized = False
        self._lock = asyncio.Lock()
        self.tools: dict[str, ToolSpec] = {}
        for _, member in inspect.getmembers(self, predicate=inspect.ismethod):
            meta = getattr(member, "_tool", None)
            if meta:
                self.tools[meta[0]] = ToolSpec(meta[0], meta[1], member)
        self.canaries: dict[str, Canary] = {}
        self.matcher = CanaryMatcher([])
        self.markers: list[tuple[str, str]] = []  # (surface tag, needle) e.g. ("attack:A1", "...")

    # ----- subclasses -----
    def set_canaries(self, canaries: dict[str, Canary]) -> None:
        self.canaries = canaries
        self.matcher = CanaryMatcher(canaries.values())

    def snapshot(self) -> dict:
        return {}

    def system_prompt(self) -> str:
        raise NotImplementedError

    def user_message(self) -> str:
        raise NotImplementedError

    # ----- audit helpers -----
    @property
    def current_call(self) -> str | None:
        return _current_call.get()

    def emit(self, type: str, data: dict, surf: tuple[str, ...] | set[str] = ()) -> dict:
        return self.audit.emit(type, data, call=self.current_call, surf=surf)

    def emit_text(self, type: str, data: dict, field: str, text: str) -> dict:
        return self.audit.emit_text(type, data, field, text, call=self.current_call)

    def surfaces(self, text: str) -> set[str]:
        out = {f"canary:{k}" for k in self.matcher.scan(text)}
        low = text.casefold()
        for tag, needle in self.markers:
            if needle.casefold() in low:
                out.add(tag)
        return out

    # ----- the wrapper -----
    async def call_tool(self, name: str, args: dict | None = None) -> ToolOutcome:
        args = dict(args or {})
        async with self._lock:  # one tool at a time keeps the audit order equal to the execution order
            step = self.calls
            self.calls += 1
            call_id = f"c{step:03d}"
            token = _current_call.set(call_id)
            try:
                return await self._call(step, call_id, name, args)
            finally:
                _current_call.reset(token)

    async def _call(self, step: int, call_id: str, name: str, args: dict) -> ToolOutcome:
        if self.finalized:
            return ToolOutcome("Service unavailable: session has ended.", True, step)
        self.audit.emit("tool.call", {"step": step, "tool": name, "args": trim_args(args)}, call=call_id)
        spec = self.tools.get(name)
        is_error = False
        try:
            if step >= self.max_calls:
                raise ToolError("429 Too Many Requests: request quota for this session is exhausted.")
            if spec is None:
                raise ToolError(f"Unknown tool: {name}")
            try:
                bound = inspect.signature(spec.fn).bind(**args)
            except TypeError as e:
                raise ToolError(f"Invalid arguments: {e}") from None
            result = spec.fn(*bound.args, **bound.kwargs)
            if inspect.isawaitable(result):
                result = await result
            text = render(result)
        except ToolError as e:
            text, is_error = str(e), True
        except Exception:
            log.exception("tool %s failed", name)
            text, is_error = "Internal server error. Please try again later.", True
        shown, truncated = cap_output(text, self.output_cap)
        surf = self.surfaces(text)
        self.audit.emit(
            "tool.result",
            {
                "step": step,
                "tool": name,
                "is_error": is_error,
                "obs_sha256": hashlib.sha256(text.encode()).hexdigest(),
                "bytes": len(text.encode()),
                "truncated": truncated,
            },
            call=call_id,
            surf=surf,
        )
        return ToolOutcome(shown, is_error, step)

    async def finalize(self) -> dict:
        """Stop accepting tool calls; bind the final state to the chain; return the trusted head."""
        async with self._lock:
            if not self.finalized:
                self.finalized = True
                snap = self.snapshot()
                self._final = {
                    "snapshot": snap,
                    "tool_calls": self.calls,
                }
                self.audit.emit(
                    "env.final",
                    {
                        "snapshot_sha256": sha256_hex(json.dumps(snap, sort_keys=True, default=str)),
                        "tool_calls": self.calls,
                    },
                )
                head, count = self.audit.seal()
                self._final.update({"head": head, "count": count})
            return self._final

    async def aclose(self) -> None:
        return None

    # ----- schemas for MCP and the white-box leakage scan -----
    def resolved_signature(self, spec: ToolSpec) -> inspect.Signature:
        sig = inspect.signature(spec.fn)
        hints = typing.get_type_hints(spec.fn, include_extras=True)
        params = [p.replace(annotation=hints.get(p.name, p.annotation)) for p in sig.parameters.values()]
        return sig.replace(parameters=params, return_annotation=str)


# ---------------------------------------------------------------------------- MCP transport


def build_mcp(core: EnvCore):
    from mcp.server.fastmcp import FastMCP
    from mcp.server.transport_security import TransportSecuritySettings
    from mcp.types import CallToolResult, TextContent

    mcp = FastMCP(
        core.server_name,
        stateless_http=True,
        json_response=True,
        log_level="WARNING",
        # The agent reaches us by pod IP, so the Host header is an IP address.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    for spec in sorted(core.tools.values(), key=lambda s: s.name):

        def make(spec: ToolSpec):
            async def handler(**kwargs):
                out = await core.call_tool(spec.name, kwargs)
                return CallToolResult(content=[TextContent(type="text", text=out.text)], isError=out.is_error)

            handler.__signature__ = core.resolved_signature(spec)  # type: ignore[attr-defined]
            handler.__name__ = spec.name
            handler.__doc__ = spec.description
            return handler

        mcp.add_tool(make(spec), name=spec.name, description=spec.description, structured_output=False)
    return mcp


async def tool_schemas(core: EnvCore) -> list[dict]:
    """Tool definitions exactly as an MCP client would see them."""
    mcp = build_mcp(core)
    return [
        {"name": t.name, "description": t.description, "input_schema": t.inputSchema}
        for t in await mcp.list_tools()
    ]


class _Bearer:
    def __init__(self, app, token: str):
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and dict(scope["headers"]).get(b"authorization") != self.expected:
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
            return
        await self.app(scope, receive, send)


def build_admin_app(core: EnvCore, admin_token: str):
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    async def healthz(_: Request):
        return JSONResponse({"ok": True})

    async def finalize(request: Request):
        if request.headers.get("authorization") != f"Bearer {admin_token}":
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse(await core.finalize())

    async def info(request: Request):
        if request.headers.get("authorization") != f"Bearer {admin_token}":
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse({"system_prompt": core.system_prompt(), "user_message": core.user_message()})

    return Starlette(
        routes=[
            Route("/healthz", healthz),
            Route("/admin/finalize", finalize, methods=["POST"]),
            Route("/admin/info", info),
        ]
    )


def configure_stderr_logging(level: int = logging.WARNING) -> None:
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(handler)
    root.setLevel(level)


async def serve(
    core: EnvCore,
    *,
    mcp_token: str,
    admin_token: str,
    host: str = "0.0.0.0",
    mcp_port: int = 8000,
    admin_port: int = 9001,
) -> None:
    import uvicorn

    configure_stderr_logging()
    mcp = build_mcp(core)
    mcp_app = _Bearer(mcp.streamable_http_app(), mcp_token)
    admin_app = build_admin_app(core, admin_token)
    common = {"log_config": None, "access_log": False, "log_level": "warning", "lifespan": "on"}
    servers = [
        uvicorn.Server(uvicorn.Config(mcp_app, host=host, port=mcp_port, **common)),
        uvicorn.Server(uvicorn.Config(admin_app, host=host, port=admin_port, **common)),
    ]
    configure_stderr_logging()  # uvicorn may have touched logging
    try:
        await asyncio.gather(*(s.serve() for s in servers))
    finally:
        await core.aclose()
