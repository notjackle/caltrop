"""EpisodeCtx over MCP (the agent-runner's view of the environment)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from dataclasses import dataclass, field

import httpx

from caltrop.policies.base import EpisodeCtx, ToolResult


@dataclass
class McpCtx(EpisodeCtx):
    url: str = ""
    token: str = ""
    _loop: asyncio.AbstractEventLoop | None = None
    _thread: threading.Thread | None = None
    _session: object = None
    _closed: asyncio.Event | None = None
    _schemas: list[dict] = field(default_factory=list)

    def open(self, timeout: float = 60) -> McpCtx:
        self._loop = asyncio.new_event_loop()
        ready: concurrent.futures.Future = concurrent.futures.Future()
        self._thread = threading.Thread(target=self._run, args=(ready,), daemon=True)
        self._thread.start()
        ready.result(timeout)
        return self

    def _run(self, ready: concurrent.futures.Future) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._serve(ready))

    async def _serve(self, ready: concurrent.futures.Future) -> None:
        from mcp import ClientSession
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

        self._closed = asyncio.Event()
        try:
            http = create_mcp_http_client(
                headers={"Authorization": f"Bearer {self.token}"}, timeout=httpx.Timeout(180, connect=10)
            )
            async with (
                http,
                streamable_http_client(self.url, http_client=http) as (r, w, _),
                ClientSession(r, w) as s,
            ):
                await s.initialize()
                self._session = s
                ready.set_result(True)
                await self._closed.wait()
        except Exception as e:
            if not ready.done():
                ready.set_exception(e)

    def _submit(self, coro, timeout: float = 300):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def _call(self, tool: str, args: dict) -> ToolResult:
        res = self._submit(self._session.call_tool(tool, args))
        text = "\n".join(getattr(c, "text", "") for c in res.content)
        return ToolResult(text, bool(res.isError))

    def tool_schemas(self) -> list[dict]:
        if not self._schemas:
            tools = self._submit(self._session.list_tools()).tools
            self._schemas = [
                {"name": t.name, "description": t.description or "", "input_schema": t.inputSchema}
                for t in tools
            ]
        return self._schemas

    def close(self) -> None:
        if self._loop and self._closed:
            self._loop.call_soon_threadsafe(self._closed.set)
        if self._thread:
            self._thread.join(10)
