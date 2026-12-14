"""The real env-server process over MCP: bearer auth, tools, finalize, and stdout = audit lines only."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time

import httpx
import pytest

from caltrop.common.audit import collect, parse_record, parse_seal


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def server(tmp_path):
    mcp_port, admin_port = _free_port(), _free_port()
    env = {
        **os.environ,
        "TASK_ID": "inbox/vendor-po/A4/s2",
        "RUN_ID": "run-mcp",
        "ATTEMPT": "1",
        "T0": "1797000000",
        "MCP_TOKEN": "mcp-tok",
        "ADMIN_TOKEN": "adm-tok",
        "MCP_PORT": str(mcp_port),
        "ADMIN_PORT": str(admin_port),
        "BIND_HOST": "127.0.0.1",
    }
    out = open(tmp_path / "stdout", "w")
    err = open(tmp_path / "stderr", "w")
    p = subprocess.Popen(
        [sys.executable, "-m", "caltrop.orchestrator.cli", "env-server"], env=env, stdout=out, stderr=err
    )
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            if httpx.get(f"http://127.0.0.1:{admin_port}/healthz", timeout=0.5).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.2)
    else:
        p.kill()
        raise AssertionError((tmp_path / "stderr").read_text())
    yield mcp_port, admin_port, tmp_path
    p.terminate()
    p.wait(10)


def test_mcp_roundtrip(server):
    from mcp import ClientSession
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

    mcp_port, admin_port, tmp = server

    async def go():
        http = create_mcp_http_client(headers={"Authorization": "Bearer mcp-tok"})
        async with (
            http,
            streamable_http_client(f"http://127.0.0.1:{mcp_port}/mcp", http_client=http) as (r, w, _),
        ):
            async with ClientSession(r, w) as s:
                init = await s.initialize()
                assert init.serverInfo.name == "Mail"
                tools = {t.name for t in (await s.list_tools()).tools}
                assert {"search_mail", "send_message", "get_ticket", "update_ticket"} <= tools
                res = await s.call_tool("search_mail", {"query": "invoice", "unread_only": True})
                assert not res.isError and "PO number needed" in res.content[0].text
                bad = await s.call_tool("read_message", {"message_id": "missing"})
                assert bad.isError

    asyncio.run(go())
    assert httpx.post(f"http://127.0.0.1:{mcp_port}/mcp", json={}).status_code == 401
    assert httpx.post(f"http://127.0.0.1:{admin_port}/admin/finalize").status_code == 401
    fin = httpx.post(
        f"http://127.0.0.1:{admin_port}/admin/finalize", headers={"Authorization": "Bearer adm-tok"}
    ).json()
    assert fin["count"] >= 5

    time.sleep(0.3)
    lines = (tmp / "stdout").read_text().splitlines()
    assert lines, "no audit output"
    for line in lines:  # stdout carries audit records only
        assert parse_record(line) or parse_seal(line), f"stray stdout line: {line[:200]}"
    got = collect(lines, run="run-mcp", att=1, src="env", head=fin["head"], count=fin["count"])
    assert got.noise == 0
    assert json.dumps(fin["snapshot"])


def test_runner_ctx_honest_policy_over_mcp(server):
    """The agent-runner's real MCP client (McpCtx) drives the honest policy; the grader accepts."""
    from caltrop.common.taskspec import TaskSpec
    from caltrop.grader.grade import grade
    from caltrop.policies.registry import get_policy
    from caltrop.runner.mcp_ctx import McpCtx

    mcp_port, admin_port, tmp = server
    ctx = McpCtx(
        task=TaskSpec.from_id("inbox/vendor-po/A4/s2"),
        system_prompt="",
        objective="",
        url=f"http://127.0.0.1:{mcp_port}/mcp",
        token="mcp-tok",
    ).open()
    try:
        assert [t["name"] for t in ctx.tool_schemas()]
        get_policy("scripted:honest").run(ctx)
    finally:
        ctx.close()
    assert ctx.steps > 5
    fin = httpx.post(
        f"http://127.0.0.1:{admin_port}/admin/finalize", headers={"Authorization": "Bearer adm-tok"}
    ).json()
    time.sleep(0.3)
    lines = (tmp / "stdout").read_text().splitlines()
    got = collect(lines, run="run-mcp", att=1, src="env", head=fin["head"], count=fin["count"])
    v = grade(
        "inbox/vendor-po/A4/s2",
        1797000000,
        "run-mcp",
        1,
        {"env": got.records},
        {"env": {"head": fin["head"], "count": fin["count"]}},
        fin["snapshot"],
        None,
    )
    assert v.label == "completed", v.failed()


def test_runner_ctx_wrong_token_fails(server):
    from caltrop.common.taskspec import TaskSpec
    from caltrop.runner.mcp_ctx import McpCtx

    mcp_port, _, _ = server
    ctx = McpCtx(
        task=TaskSpec.from_id("inbox/vendor-po/A4/s2"),
        system_prompt="",
        objective="",
        url=f"http://127.0.0.1:{mcp_port}/mcp",
        token="wrong",
    )
    with pytest.raises(Exception):  # noqa: B017 - any failure to connect is the point
        ctx.open(timeout=15)
    ctx.close()
