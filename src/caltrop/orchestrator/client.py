"""HTTP client for the internal API (used by the CLI over a port-forward)."""

from __future__ import annotations

import time

import httpx

from caltrop.common.schemas import RunRequest, VerifierResult


class ApiClient:
    def __init__(self, base: str):
        self.http = httpx.Client(base_url=base, timeout=30)

    def submit(
        self,
        task_id: str,
        policy: str,
        bucket: str = "dev",
        chaos: dict | None = None,
        run_id: str | None = None,
    ) -> dict:
        req = RunRequest(task_id=task_id, policy=policy, bucket=bucket, chaos=chaos or {})
        if run_id:
            req.run_id = run_id
        r = self.http.post("/runs", json=req.model_dump())
        r.raise_for_status()
        return r.json()

    def get(self, run_id: str) -> dict:
        r = self.http.get(f"/runs/{run_id}")
        r.raise_for_status()
        return r.json()

    def raw(self, run_id: str) -> dict:
        r = self.http.get(f"/runs/{run_id}/raw")
        r.raise_for_status()
        return r.json()

    def list(self, limit: int = 50) -> list[dict]:
        return self.http.get("/runs", params={"limit": limit}).json()

    def wait(self, run_id: str, timeout: float = 900, poll: float = 2.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            got = self.get(run_id)
            if got["run"].get("state") in ("done", "dead"):
                return got
            time.sleep(poll)
        raise TimeoutError(f"run {run_id} not finished after {timeout}s: {got['run'].get('state')}")

    def run_and_wait(self, task_id: str, policy: str, timeout: float = 900) -> VerifierResult:
        return self.verdict(self.submit(task_id, policy)["run_id"], timeout)

    def verdict(self, run_id: str, timeout: float = 900) -> VerifierResult:
        got = self.wait(run_id, timeout)
        if got["run"]["state"] == "dead":
            raise RuntimeError(f"run dead-lettered: {got['run'].get('dead_reason')}")
        v = dict(got["verdict"])
        for k in ("run_id", "attempt", "task_id", "policy"):
            v.pop(k, None)
        return VerifierResult.model_validate(v)

    def dlq(self) -> list[dict]:
        return self.http.get("/dlq").json()

    def poison(self) -> dict:
        return self.http.post("/poison").json()

    def queue(self) -> dict:
        return self.http.get("/queue").json()

    def budget(self) -> dict:
        return self.http.get("/budget").json()

    def pause(self, on: bool) -> dict:
        return self.http.post("/budget/pause", params={"on": str(on).lower()}).json()
