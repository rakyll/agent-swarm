#!/usr/bin/env python3
"""A fake ax-server: the AX control plane gRPC API, in memory, for offline runs.

    python3 scripts/fake_ax_server.py [port]   # prints AX_SERVER=127.0.0.1:<port>
    AX_SERVER=127.0.0.1:<port> AX_BIN=$PWD/scripts/fake_ax.py ./swarm new "..."

State is shared with scripts/fake_ax.py (which fakes `ax ssh`) through $FAKE_AX_STATE.
Tasks are created Suspended and go Running on resume.
  FAKE_AX_CAPACITY=2   # resume fails with ResourceExhausted while 2 tasks are Running (0 = unlimited)
  FAKE_AX_CRASH=heavy  # tasks named *heavy* OOM-crash on resume unless given >=2Gi memory
"""

import os
import sys
import threading
import time
from concurrent import futures
from pathlib import Path

os.environ.setdefault("GRPC_ENABLE_FORK_SUPPORT", "false")  # see agent_swarm/ax.py

import grpc  # noqa: E402
from google.protobuf import json_format  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import fake_ax  # noqa: E402
from agent_swarm.ax import _METHODS, SERVICE  # noqa: E402
from agent_swarm.axapi import task_pb2  # noqa: E402

_lock = threading.Lock()
STATES = {"RUNNING": task_pb2.TASK_STATE_RUNNING, "SUSPENDED": task_pb2.TASK_STATE_SUSPENDED,
          "CRASHED": task_pb2.TASK_STATE_CRASHED}


class Abort(Exception):
    def __init__(self, code: grpc.StatusCode, msg: str):
        self.code, self.msg = code, msg


def _dict(msg) -> dict:
    return json_format.MessageToDict(msg)  # camelCase, as manifests


def _resource(kind: str, rec: dict):
    cls = _METHODS[f"Get{kind.capitalize()}"][1]
    obj = json_format.ParseDict(rec["obj"], cls(), ignore_unknown_fields=True)
    if kind == "task":
        obj.status.state = STATES.get(rec["state"], task_pb2.TASK_STATE_UNSPECIFIED)
    return obj


def _get(db, kind, atespace, name) -> dict:
    rec = db.get(fake_ax.key(kind, atespace, name))
    if rec is None:
        raise Abort(grpc.StatusCode.NOT_FOUND, f"{kind} {atespace}/{name} not found")
    return rec


def create(db, kind, req):
    obj = getattr(req, kind)
    md = obj.metadata
    k = fake_ax.key(kind, md.atespace, md.name)
    if kind == "task":
        if obj.spec.workspace.name and fake_ax.key("workspace", md.atespace, obj.spec.workspace.name) not in db:
            raise Abort(grpc.StatusCode.FAILED_PRECONDITION, f"task {md.name}: workspace not found")
        if not (obj.spec.HasField("profile") or obj.spec.workspace.name):
            raise Abort(grpc.StatusCode.INVALID_ARGUMENT, f"task {md.name}: spec.profile is required")
    if k in db and kind != "workspace":
        raise Abort(grpc.StatusCode.ALREADY_EXISTS, f"{kind} {md.name} already exists")
    db[k] = {"obj": _dict(obj), "state": "SUSPENDED" if kind == "task" else "Ready", "created": time.time()}
    return _resource(kind, db[k])


def update(db, kind, req):
    obj = getattr(req, kind)
    k = fake_ax.key(kind, obj.metadata.atespace, obj.metadata.name)
    db[k] = {**db.get(k, {"state": "Ready", "created": time.time()}), "obj": _dict(obj)}
    return _resource(kind, db[k])


def resume(db, req):
    v = _get(db, "task", req.atespace, req.name)
    spec = v["obj"].get("spec", {})
    profile = spec.get("profile")
    if profile is None and (spec.get("workspace") or {}).get("name"):  # warm path inherits the Workspace's
        ws = db.get(fake_ax.key("workspace", req.atespace, spec["workspace"]["name"]), {})
        profile = ws.get("obj", {}).get("spec", {}).get("profile")
    mem = ((profile or {}).get("resources") or {}).get("limits", {}).get("memory", "512Mi")
    crash = fake_ax.env("FAKE_AX_CRASH")
    if crash and crash in req.name and mem in ("512Mi", "1Gi"):
        v["state"] = "CRASHED"
        raise Abort(grpc.StatusCode.INTERNAL, f"task {req.name} crashed while resuming: OOMKilled: agent exceeded "
                                              f"memory limit {mem} (peak ~1.6Gi)")
    capacity = int(fake_ax.env("FAKE_AX_CAPACITY", "0"))
    running = sum(1 for o in db.values() if o["state"] == "RUNNING")
    if capacity and v["state"] != "RUNNING" and running >= capacity:
        raise Abort(grpc.StatusCode.INTERNAL, "resuming task on substrate: resuming actor: rpc error: "
                                              "code = ResourceExhausted desc = no worker has room for the actor")
    v["state"], v["resumed"] = "RUNNING", time.time()
    return _resource("task", v)


def handle(method: str, req):
    """Run one AX method against the shared state."""
    verb, kind = next((v, method[len(v):].lower()) for v in ("Create", "Update", "Get", "List", "Delete",
                                                                "Suspend", "Resume") if method.startswith(v))
    kind = kind.removesuffix("s") if verb == "List" else kind
    with _lock:
        db = fake_ax.load()
        if verb == "Get":
            return _resource(kind, _get(db, kind, req.atespace, req.name))
        if verb == "List":
            prefix = f"{kind}/{req.atespace}/"
            items = [_resource(kind, v) for k, v in db.items() if k.startswith(prefix)]
            return _METHODS[method][1](**{f"{kind}s": items})
        if verb == "Create":
            out = create(db, kind, req)
        elif verb == "Update":
            out = update(db, kind, req)
        elif verb == "Delete":
            _get(db, kind, req.atespace, req.name)
            del db[fake_ax.key(kind, req.atespace, req.name)]
            out = _METHODS[method][1]()
        elif verb == "Resume":
            try:
                out = resume(db, req)
            finally:
                fake_ax.save(db)  # keep a crash
        else:  # Suspend
            v = _get(db, "task", req.atespace, req.name)
            v["state"] = "SUSPENDED"
            out = _resource("task", v)
        fake_ax.save(db)
        return out


def _handler(method: str):
    req_cls, resp_cls = _METHODS[method]

    def call(req, ctx):
        try:
            return handle(method, req)
        except Abort as e:
            ctx.abort(e.code, e.msg)

    return grpc.unary_unary_rpc_method_handler(call, request_deserializer=req_cls.FromString,
                                               response_serializer=resp_cls.SerializeToString)


def serve(port: int = 0) -> tuple[grpc.Server, int]:
    """Start the fake server on 127.0.0.1 (port 0: any free port). -> (server, port)."""
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=16))
    server.add_generic_rpc_handlers([grpc.method_handlers_generic_handler(
        SERVICE, {m: _handler(m) for m in _METHODS})])
    port = server.add_insecure_port(f"127.0.0.1:{port}")
    server.start()
    return server, port


if __name__ == "__main__":
    srv, p = serve(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
    print(f"AX_SERVER=127.0.0.1:{p}  (state: {fake_ax.STATE})", flush=True)
    srv.wait_for_termination()
