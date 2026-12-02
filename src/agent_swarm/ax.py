"""Client for the AX control plane (the ax-server gRPC API).

Resources are created, listed, resumed, suspended and deleted through the API.
Running a command inside a task (`ssh`) goes through the in-task guest service,
which the API does not expose, so that one still shells out to the ax CLI.

Every call returns a Result, never raises, so failures can be shown to the model.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import threading
from dataclasses import dataclass
from typing import Any

# The only fork here is subprocess (ax ssh), which execs right away, so gRPC's fork handlers
# are not needed; with them on, gRPC logs warnings on every fork while a channel is open.
os.environ.setdefault("GRPC_ENABLE_FORK_SUPPORT", "false")

import grpc  # noqa: E402
from google.protobuf import json_format, message_factory  # noqa: E402

from . import axserver  # noqa: E402
from .axapi import ax_pb2, task_pb2  # noqa: E402

AX_BIN = os.environ.get("AX_BIN", "ax")

API_VERSION = "ax.io/v1alpha1"
KINDS = ("task", "workspace", "gateway", "model", "agent")
SERVICE = "ax.v1alpha1.AX"

READ_TIMEOUT_S = 60
LIFECYCLE_TIMEOUT_S = 300  # as the ax CLI: creates may build workspace snapshots
LIST_PAGE_SIZE = 1000

# Request and response classes of every AX method, from the service descriptor.
_METHODS = {m.name: (message_factory.GetMessageClass(m.input_type), message_factory.GetMessageClass(m.output_type))
            for m in ax_pb2.DESCRIPTOR.services_by_name["AX"].methods}
_RESOURCE = {k: _METHODS[f"Get{k.capitalize()}"][1] for k in KINDS}  # kind -> message class (Task, ...)


@dataclass
class Result:
    cmd: list[str]
    code: int  # 0 on success; a gRPC status code, or the CLI's exit code for ssh
    out: str
    status: str = "OK"  # gRPC status name, e.g. NOT_FOUND
    value: Any = None   # the decoded response, when there is one

    @property
    def ok(self) -> bool:
        return self.code == 0

    def render(self) -> str:
        head = f"$ {shlex.join(self.cmd)}\n(exit {self.code}{'' if self.ok else ' ' + self.status})\n"
        return head + (self.out.strip() or "(no output)")


def task_state(task) -> str:
    """A task's state as the ax CLI shows it: Running, Suspended, ..."""
    if task.metadata.HasField("delete_time"):
        return "Terminating"
    name = task_pb2.TaskState.Name(task.status.state).removeprefix("TASK_STATE_")
    return "Unknown" if name == "UNSPECIFIED" else name.capitalize()


class AX:
    def __init__(self, atespace: str = "default", dry_run: bool = False, server: str | None = None):
        self.atespace = atespace
        self.dry_run = dry_run
        self._server = server
        self._channel: grpc.Channel | None = None
        self._lock = threading.Lock()

    # ---- transport -------------------------------------------------------
    def _connect(self) -> grpc.Channel:
        with self._lock:  # calls arrive from worker threads
            if self._channel is None:
                self._server = self._server or axserver.resolve(AX_BIN, self.atespace)
                self._channel = grpc.insecure_channel(self._server)  # ax-server serves plaintext
            return self._channel

    def call(self, method: str, label: str, *, timeout: float = READ_TIMEOUT_S, mutating: bool = False,
             **fields) -> Result:
        req_cls, resp_cls = _METHODS[method]
        cmd = [method, label]
        if self.dry_run and mutating:
            return Result(cmd, 0, "[dry-run] not executed")
        try:
            rpc = self._connect().unary_unary(f"/{SERVICE}/{method}", request_serializer=req_cls.SerializeToString,
                                              response_deserializer=resp_cls.FromString)
            resp = rpc(req_cls(**fields), timeout=timeout)
        except axserver.ServerNotFound as e:
            return Result(cmd, grpc.StatusCode.UNAVAILABLE.value[0], str(e), "UNAVAILABLE")
        except grpc.RpcError as e:
            code = e.code()
            return Result(cmd, code.value[0], f"{code.name}: {e.details()}", code.name)
        return Result(cmd, 0, _summary(resp), value=resp)

    def _a(self, atespace: str | None) -> str:
        return atespace or self.atespace

    # ---- resources -------------------------------------------------------
    def apply(self, manifest: dict) -> Result:
        """Create a resource from a manifest, or update it where AX allows (as `ax apply` does)."""
        kind = str(manifest.get("kind", "")).lower()
        md = manifest.get("metadata") or {}
        label = f"{kind}/{md.get('atespace') or self.atespace}/{md.get('name', '')}"
        try:
            obj = json_format.ParseDict(manifest, _RESOURCE[kind]())
        except (KeyError, json_format.ParseError) as e:
            return Result(["Apply", label], grpc.StatusCode.INVALID_ARGUMENT.value[0], f"invalid manifest: {e}",
                          "INVALID_ARGUMENT")
        if not obj.metadata.atespace:
            obj.metadata.atespace = self.atespace
        Kind = kind.capitalize()
        if kind in ("task", "workspace"):  # immutable; creating may wait for a workspace snapshot
            return self.call(f"Create{Kind}", label, timeout=LIFECYCLE_TIMEOUT_S, mutating=True, **{kind: obj})
        if kind == "model":  # UpdateModel creates or updates
            return self.call("UpdateModel", label, mutating=True, model=obj)
        existing = self.get(kind, obj.metadata.name, obj.metadata.atespace)
        if existing.status == "NOT_FOUND":
            return self.call(f"Create{Kind}", label, mutating=True, **{kind: obj})
        if not existing.ok:
            return existing
        return self.call(f"Update{Kind}", label, mutating=True, **{kind: obj})

    def get(self, kind: str, name: str, atespace: str | None = None) -> Result:
        a = self._a(atespace)
        return self.call(f"Get{kind.capitalize()}", f"{kind}/{a}/{name}", atespace=a, name=name)

    def list(self, kind: str, atespace: str | None = None) -> Result:
        """Every resource of a kind in an atespace; value is the list of messages."""
        a, items, token = self._a(atespace), [], ""
        method, field = f"List{kind.capitalize()}s", f"{kind}s"
        while True:
            res = self.call(method, a, atespace=a, page_size=LIST_PAGE_SIZE, page_token=token)
            if not res.ok:
                return res
            items += getattr(res.value, field)
            token = res.value.next_page_token
            if not token:
                return Result(res.cmd, 0, f"{len(items)} {field}", value=items)

    def delete(self, kind: str, name: str, atespace: str | None = None) -> Result:
        a = self._a(atespace)
        return self.call(f"Delete{kind.capitalize()}", f"{kind}/{a}/{name}", timeout=LIFECYCLE_TIMEOUT_S,
                         mutating=True, atespace=a, name=name)

    def resume(self, name: str, atespace: str | None = None, timeout: float = 600) -> Result:
        a = self._a(atespace)
        return self.call("ResumeTask", f"task/{a}/{name}", timeout=timeout, mutating=True, atespace=a, name=name)

    def suspend(self, name: str, atespace: str | None = None) -> Result:
        a = self._a(atespace)
        return self.call("SuspendTask", f"task/{a}/{name}", timeout=LIFECYCLE_TIMEOUT_S, mutating=True,
                         atespace=a, name=name)

    # ---- in-task commands (ax CLI) ---------------------------------------
    def ssh(self, name: str, command: str, atespace: str | None = None, timeout: float = 120) -> Result:
        cmd = [AX_BIN, "ssh", name, "-a", self._a(atespace), "--", "sh", "-c", command]
        env = {**os.environ, "AX_SERVER": self._server} if self._server else None  # reuse the resolved server
        try:
            p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
                               env=env)
            return Result(cmd, p.returncode, (p.stdout + ("\n" + p.stderr if p.stderr else "")).strip(),
                          "OK" if p.returncode == 0 else "ERROR")
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            return Result(cmd, 124, f"{out}\n[timed out after {timeout:.0f}s]", "DEADLINE_EXCEEDED")
        except FileNotFoundError:
            return Result(cmd, 127, f"ax binary not found ({AX_BIN}); set AX_BIN", "ERROR")


def _summary(resp) -> str:
    """One line about a returned resource: kind/name and its state."""
    md = getattr(resp, "metadata", None)
    if md is None or not md.name:
        return "ok"
    if isinstance(resp, task_pb2.Task):
        return f"{resp.kind.lower() or 'task'}/{md.name}: {task_state(resp)}"
    return f"{resp.kind.lower()}/{md.name}"
