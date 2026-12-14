"""Thin wrapper over the official (blocking) Kubernetes client.

Every call here blocks. The worker calls it from per-run threads, and runs heartbeats in a thread
of their own, so a slow API call can never stall a heartbeat (plan §4, implementation note).
"""

from __future__ import annotations

import io
import logging
import tarfile
import threading
import time
from collections.abc import Callable

from kubernetes import client, config, watch
from kubernetes.client.rest import ApiException
from kubernetes.stream import stream

log = logging.getLogger("caltrop.k8s")

FATAL_WAITING = {
    "ErrImagePull",
    "ImagePullBackOff",
    "CreateContainerConfigError",
    "InvalidImageName",
    "CreateContainerError",
    "RunContainerError",
}


class InfraError(Exception):
    """Infrastructure failure: retried with backoff, counted against the attempt cap."""


def load_config() -> None:
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()


class K8s:
    def __init__(self, namespace: str = "caltrop-sandbox"):
        load_config()
        self.ns = namespace
        self.core = client.CoreV1Api()
        self.batch = client.BatchV1Api()
        self.discovery = client.DiscoveryV1Api()

    # ------------------------------------------------------------------ secrets / ownership
    def create_secret(self, name: str, data: dict[str, str], labels: dict[str, str]) -> dict:
        body = client.V1Secret(
            metadata=client.V1ObjectMeta(name=name, namespace=self.ns, labels=labels),
            string_data=data,
            type="Opaque",
        )
        try:
            s = self.core.create_namespaced_secret(self.ns, body)
        except ApiException as e:
            raise InfraError(f"create secret {name}: {e.status} {e.reason}") from e
        return {
            "apiVersion": "v1",
            "kind": "Secret",
            "name": name,
            "uid": s.metadata.uid,
            "blockOwnerDeletion": False,
            "controller": False,
        }

    def delete_secret(self, name: str) -> None:
        try:
            self.core.delete_namespaced_secret(name, self.ns, propagation_policy="Background")
        except ApiException as e:
            if e.status != 404:
                log.warning("delete secret %s: %s", name, e.reason)

    def list_secrets(self, label_selector: str) -> list:
        return self.core.list_namespaced_secret(self.ns, label_selector=label_selector).items

    # ------------------------------------------------------------------ create
    def create(self, manifest: dict) -> None:
        kind = manifest["kind"]
        try:
            if kind == "Pod":
                self.core.create_namespaced_pod(self.ns, manifest)
            elif kind == "Job":
                self.batch.create_namespaced_job(self.ns, manifest)
            elif kind == "ConfigMap":
                self.core.create_namespaced_config_map(self.ns, manifest)
            else:
                raise ValueError(kind)
        except ApiException as e:
            raise InfraError(
                f"create {kind} {manifest['metadata']['name']}: {e.status} {e.reason} {e.body[:300] if e.body else ''}"
            ) from e

    # ------------------------------------------------------------------ waits
    def wait_pod_ready(self, name: str, timeout: float = 180) -> str:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                pod = self.core.read_namespaced_pod(name, self.ns)
            except ApiException as e:
                if e.status >= 500:
                    time.sleep(1)
                    continue
                raise InfraError(f"read pod {name}: {e.status}") from e
            st = pod.status
            if st.phase in ("Failed", "Succeeded"):
                raise InfraError(f"pod {name} ended early: {st.phase} {st.reason or ''}")
            for cs in (st.container_statuses or []) + (st.init_container_statuses or []):
                w = cs.state.waiting if cs.state else None
                if w and w.reason in FATAL_WAITING:
                    raise InfraError(f"pod {name} container {cs.name}: {w.reason} {w.message or ''}")
                term = cs.state.terminated if cs.state else None
                if term and term.exit_code not in (0, None) and cs.name != "proxy":
                    raise InfraError(f"pod {name} container {cs.name} exited {term.exit_code}")
            ready = any(c.type == "Ready" and c.status == "True" for c in (st.conditions or []))
            if ready and st.pod_ip:
                return st.pod_ip
            time.sleep(0.5)
        raise InfraError(f"pod {name} not ready after {timeout}s")

    def wait_pod_done(self, name: str, timeout: float) -> str:
        deadline = time.time() + timeout
        while time.time() < deadline:
            pod = self.core.read_namespaced_pod(name, self.ns)
            if pod.status.phase in ("Succeeded", "Failed"):
                return pod.status.phase
            for cs in pod.status.container_statuses or []:
                w = cs.state.waiting if cs.state else None
                if w and w.reason in FATAL_WAITING:
                    raise InfraError(f"pod {name}: {w.reason}")
            time.sleep(0.5)
        return "Timeout"

    def wait_job(self, name: str, timeout: float) -> str:
        """Complete | Failed | DeadlineExceeded | Timeout"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                job = self.batch.read_namespaced_job(name, self.ns)
            except ApiException as e:
                if e.status >= 500:
                    time.sleep(1)
                    continue
                raise InfraError(f"read job {name}: {e.status}") from e
            for c in job.status.conditions or []:
                if c.status != "True":
                    continue
                if c.type == "Complete":
                    return "Complete"
                if c.type == "Failed":
                    return "DeadlineExceeded" if c.reason == "DeadlineExceeded" else "Failed"
            pods = self.job_pods(name)
            for p in pods:
                for cs in p.status.container_statuses or []:
                    w = cs.state.waiting if cs.state else None
                    if w and w.reason in FATAL_WAITING:
                        raise InfraError(f"job {name} pod: {w.reason}")
            time.sleep(1)
        return "Timeout"

    def job_pods(self, job_name: str) -> list:
        return self.core.list_namespaced_pod(self.ns, label_selector=f"job-name={job_name}").items

    # ------------------------------------------------------------------ logs
    def read_logs(self, pod: str, container: str) -> list[str]:
        try:
            text = self.core.read_namespaced_pod_log(
                pod, self.ns, container=container, _preload_content=False
            ).data
        except ApiException as e:
            raise InfraError(f"logs {pod}/{container}: {e.status}") from e
        return text.decode("utf-8", errors="replace").splitlines()

    def follow_logs(
        self, pod: str, container: str, on_line: Callable[[str], None], stop: threading.Event
    ) -> threading.Thread:
        """Stream a container's stdout live (so lines survive pod deletion and log rotation)."""

        def run():
            backoff = 0.5
            while not stop.is_set():
                try:
                    w = watch.Watch()
                    for line in w.stream(
                        self.core.read_namespaced_pod_log,
                        name=pod,
                        namespace=self.ns,
                        container=container,
                        follow=True,
                        _request_timeout=600,
                    ):
                        on_line(line)
                        if stop.is_set():
                            w.stop()
                            break
                    return
                except Exception as e:  # container not started yet, transient API errors
                    log.debug("follow %s/%s: %s", pod, container, e)
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 5)

        t = threading.Thread(target=run, name=f"logs-{pod}-{container}", daemon=True)
        t.start()
        return t

    # ------------------------------------------------------------------ exec
    def exec(
        self, pod: str, container: str, argv: list[str], timeout: float = 60, stdin: bytes | None = None
    ) -> tuple[bytes, bytes, int]:
        # stream() swaps the API client's request method while it runs, which breaks any other
        # thread using the same client ("Handshake status 200 OK"). Give each exec its own client.
        api_client = client.ApiClient()
        try:
            ws = stream(
                client.CoreV1Api(api_client).connect_get_namespaced_pod_exec,
                pod,
                self.ns,
                container=container,
                command=argv,
                stderr=True,
                stdin=stdin is not None,
                stdout=True,
                tty=False,
                _preload_content=False,
                binary=True,
            )
        except ApiException as e:
            api_client.close()
            raise InfraError(f"exec {pod}/{container}: {e.status}") from e
        out, err = io.BytesIO(), io.BytesIO()
        if stdin is not None:
            ws.write_stdin(stdin)
        deadline = time.time() + timeout
        while ws.is_open() and time.time() < deadline:
            ws.update(timeout=1)
            if ws.peek_stdout():
                out.write(ws.read_stdout())
            if ws.peek_stderr():
                err.write(ws.read_stderr())
        ws.close()
        api_client.close()
        rc = ws.returncode if ws.returncode is not None else -1
        return out.getvalue(), err.getvalue(), rc

    def exec_tar(self, pod: str, container: str, argv: list[str], timeout: float = 60) -> dict[str, bytes]:
        """Run a tar command (writing to stdout) and extract it safely in memory."""
        data, err, rc = self.exec(pod, container, argv, timeout)
        if rc not in (0, 1) and not data:
            raise InfraError(f"tar failed rc={rc}: {err[:200]!r}")
        files: dict[str, bytes] = {}
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
            for m in tf.getmembers():
                m = tarfile.data_filter(m, "/nonexistent")  # rejects links, absolute paths, devices
                if m.isfile():
                    f = tf.extractfile(m)
                    if f is not None:
                        files[m.name] = f.read()
        return files

    # ------------------------------------------------------------------ service discovery
    def service_ip(self, name: str, namespace: str) -> str:
        return self.core.read_namespaced_service(name, namespace).spec.cluster_ip

    def endpoint_ip(self, service: str, namespace: str) -> str | None:
        slices = self.discovery.list_namespaced_endpoint_slice(
            namespace, label_selector=f"kubernetes.io/service-name={service}"
        )
        for s in slices.items:
            for ep in s.endpoints or []:
                if ep.conditions and ep.conditions.ready and ep.addresses:
                    return ep.addresses[0]
        return None
