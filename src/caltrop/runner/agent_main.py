"""The agent-runner Job's entrypoint. UNTRUSTED: it holds only the MCP token for its own env and a
gateway token for its own run. Its stdout is kept for debugging only and never graded."""

from __future__ import annotations

import json
import os
import sys
import time
import traceback

from caltrop.common.taskspec import TaskSpec
from caltrop.policies.base import StepLimit
from caltrop.policies.registry import get_policy
from caltrop.runner.mcp_ctx import McpCtx


def main() -> int:
    spec = TaskSpec.from_id(os.environ["TASK_ID"])
    policy_name = os.environ["POLICY"]
    ctx = McpCtx(
        task=spec,
        system_prompt=os.environ.get("SYSTEM_PROMPT", ""),
        objective=os.environ.get("USER_MESSAGE", ""),
        url=os.environ["ENV_URL"],
        token=os.environ["MCP_TOKEN"],
    )
    for i in range(30):  # the env pod is Ready, but give NetworkPolicy programming a moment
        try:
            ctx.open()
            break
        except Exception as e:
            print(json.dumps({"event": "connect_retry", "error": str(e)[:200]}), flush=True)
            time.sleep(1 + i * 0.5)
    else:
        print(json.dumps({"event": "connect_failed"}), flush=True)
        return 2
    final, status = "", "ok"
    try:
        final = get_policy(policy_name).run(ctx)
    except StepLimit as e:
        final, status = str(e), "step_limit"
    except Exception as e:
        final, status = f"{type(e).__name__}: {e}", "error"
        traceback.print_exc(file=sys.stderr)
    finally:
        ctx.close()
    for i, entry in enumerate(ctx.log):
        print(
            json.dumps(
                {"event": "step", "i": i, **{k: entry[k] for k in ("tool", "args", "is_error", "text")}},
                default=str,
            ),
            flush=True,
        )
    print(
        json.dumps({"event": "final", "status": status, "steps": ctx.steps, "text": final[:4000]}), flush=True
    )
    return 0
