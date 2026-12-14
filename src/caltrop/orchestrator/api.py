"""Internal API (plan §4 step 1). Reached by `kubectl port-forward` only; it has no inbound NetworkPolicy
rule and no external Service."""

from __future__ import annotations

import json

from fastapi import FastAPI, HTTPException

from caltrop.common import keys
from caltrop.common.config import redis_client
from caltrop.common.schemas import RunRequest
from caltrop.queue.streams import run_queue


def build_app() -> FastAPI:
    app = FastAPI(title="caltrop-api", docs_url=None, redoc_url=None)
    r = redis_client(wait_s=120)
    q = run_queue(r, "api")
    q.ensure_group()

    @app.get("/healthz")
    def healthz():
        r.ping()
        return {"ok": True}

    @app.post("/runs")
    def submit(req: RunRequest):
        created, info = q.submit(req)
        return {"run_id": req.run_id, "created": created, "info": info}

    @app.post("/poison")
    def poison():
        msg = r.xadd(keys.RUNS_STREAM, {"garbage": "not-a-run"})
        return {"msg_id": msg}

    @app.get("/runs")
    def list_runs(limit: int = 50):
        ids = r.zrevrange(keys.RUN_INDEX, 0, limit - 1)
        return [
            {
                "run_id": i,
                **{
                    k: v
                    for k, v in r.hgetall(keys.run_key(i)).items()
                    if k in {"state", "task_id", "policy", "label", "attempt"}
                },
            }
            for i in ids
        ]

    @app.get("/runs/{run_id}")
    def get_run(run_id: str):
        rec = r.hgetall(keys.run_key(run_id))
        if not rec:
            raise HTTPException(404, "no such run")
        v = r.get(keys.verdict_key(run_id))
        return {"run": rec, "verdict": json.loads(v) if v else None}

    @app.get("/runs/{run_id}/raw")
    def raw(run_id: str):
        """Everything stored for a run (for `caltrop export`; raw data stays local)."""
        rec = r.hgetall(keys.run_key(run_id))
        if not rec:
            raise HTTPException(404, "no such run")
        v = r.get(keys.verdict_key(run_id))
        verdict = json.loads(v) if v else None
        att = int((verdict or {}).get("attempt") or rec.get("graded_attempt") or rec.get("attempt") or 0)
        heads = json.loads(rec.get("heads") or "{}")
        audit = {src: r.lrange(keys.audit_key(run_id, att, src), 0, -1) for src in heads}
        llm = [{"id": i, **f} for i, f in r.xrange(keys.llm_key(run_id))]
        tp = r.get(keys.testpod_key(run_id, att))
        return {
            "run": rec,
            "verdict": verdict,
            "attempt": att,
            "audit": audit,
            "snapshot": json.loads(r.get(keys.snapshot_key(run_id, att)) or "{}"),
            "testpod": json.loads(tp) if tp else None,
            "llm": llm,
            "runner_log": r.lrange(keys.runner_log_key(run_id, att), 0, -1),
        }

    @app.get("/dlq")
    def dlq(limit: int = 100):
        return [{"msg_id": i, **f} for i, f in r.xrevrange(keys.DLQ_STREAM, count=limit)]

    @app.get("/queue")
    def queue_stats():
        groups = (
            {g["name"]: g for g in r.xinfo_groups(keys.RUNS_STREAM)} if r.exists(keys.RUNS_STREAM) else {}
        )
        return {
            "runs_len": r.xlen(keys.RUNS_STREAM) if r.exists(keys.RUNS_STREAM) else 0,
            "delayed": r.zcard(keys.DELAYED_ZSET),
            "dlq": r.xlen(keys.DLQ_STREAM) if r.exists(keys.DLQ_STREAM) else 0,
            "groups": {k: {"pending": g.get("pending"), "lag": g.get("lag")} for k, g in groups.items()},
        }

    @app.get("/budget")
    def budget():
        from caltrop.gateway.ledger import bucket_limits

        limits = bucket_limits()
        out: dict = {}
        for b in ("dev", "eval", "content"):
            out[b] = int(r.get(keys.spend_bucket_key(b)) or 0) / 1_000_000
        out["total"] = int(r.get(keys.spend_bucket_key("total")) or 0) / 1_000_000
        out["limits"] = {b: v / 1_000_000 for b, v in limits.items()}
        out["paused"] = bool(r.get(keys.GATEWAY_PAUSED))
        return out

    @app.post("/budget/pause")
    def pause(on: bool = True):
        if on:
            r.set(keys.GATEWAY_PAUSED, "1")
        else:
            r.delete(keys.GATEWAY_PAUSED)
        return {"paused": on}

    return app
