#!/usr/bin/env python3
"""A tiny stand-in for the `ax` CLI, for exercising the orchestrator offline.

  AX_BIN=scripts/fake_ax.py ./swarm new "..."
  FAKE_AX_CRASH=heavy ...   # tasks named *heavy* OOM-crash unless given >=2Gi memory

State lives in $FAKE_AX_STATE (default $TMPDIR/fake_ax.json). Tasks go
Suspended -> Running on resume, and their command "finishes" FAKE_AX_RUN_SECS
after resume: it then writes /workspace/RESULT, readable through `ssh`, and
the delegated-task status file and answer (see agent_swarm/agents.py).
  FAKE_AX_FAIL=fix ...      # delegated tasks named *fix* exit 1
  FAKE_AX_CAPACITY=2 ...    # resume fails with ResourceExhausted while 2 tasks are Running
"""

import json
import os
import sys
import tempfile
import time

import yaml

STATE = os.environ.get("FAKE_AX_STATE", os.path.join(tempfile.gettempdir(), "fake_ax.json"))
RUN_SECS = float(os.environ.get("FAKE_AX_RUN_SECS", "20"))
CRASH = os.environ.get("FAKE_AX_CRASH", "")  # tasks whose name contains this OOM unless memory >= 2Gi
FAIL = os.environ.get("FAKE_AX_FAIL", "")  # delegated tasks whose name contains this exit 1
CAPACITY = int(os.environ.get("FAKE_AX_CAPACITY", "0"))  # max Running tasks; 0 = unlimited
FAIL_MSG = os.environ.get("FAKE_AX_FAIL_MSG", "could not find the file the goal refers to")


def load():
    return json.load(open(STATE)) if os.path.exists(STATE) else {}


def save(db):
    json.dump(db, open(STATE, "w"), indent=1)


def main(argv):
    a, args, i = "default", [], 0
    while i < len(argv):
        if argv[i] == "--":
            args += argv[i:]
            break
        if argv[i] in ("-a", "--atespace"):
            a = argv[i + 1]
            i += 2
            continue
        args.append(argv[i])
        i += 1
    db = load()
    verb = args[0] if args else ""
    key = lambda kind, name: f"{kind}/{a}/{name}"

    if verb == "apply":
        for o in yaml.safe_load_all(open(args[2])):
            if not o:
                continue
            kind, md = o["kind"].lower(), o["metadata"]
            k = f"{kind}/{md.get('atespace', a)}/{md['name']}"
            if kind == "task" and (o.get("spec", {}).get("workspace") or {}).get("name"):
                ws = f"workspace/{md.get('atespace', a)}/{o['spec']['workspace']['name']}"
                if ws not in db:
                    print(f"Error: task {md['name']}: FailedPrecondition: workspace not found", file=sys.stderr)
                    return 1
            if kind == "task" and not (o.get("spec", {}).get("profile") or o.get("spec", {}).get("workspace")):
                print(f"Error: task {md['name']}: spec.profile is required", file=sys.stderr)
                return 1
            if k in db and kind in ("task",):
                print(f"Error: {kind} {md['name']} already exists", file=sys.stderr)
                return 1
            state = "SUSPENDED" if kind == "task" else "Ready"
            db[k] = {"obj": o, "state": state, "created": time.time()}
            print(f"{kind}/{md['name']} {'created' if kind != 'workspace' else 'created (Ready)'}")
        save(db)
        return 0

    if verb == "get" and args[1].endswith("s") and len(args) == 2:
        kind = args[1][:-1]
        rows = [(k.split("/")[2], v) for k, v in db.items() if k.startswith(f"{kind}/{a}/")]
        if kind == "task":
            print(f"{'NAME':24} {'ATESPACE':10} {'STATE':10} {'AGE'}")
            for n, v in rows:
                print(f"{n:24} {a:10} {_state(v):10} {int(time.time() - v['created'])}s")
        else:
            print(f"{'NAME':24} {'ATESPACE':10}")
            for n, _ in rows:
                print(f"{n:24} {a:10}")
        return 0

    if verb in ("get", "describe", "resume", "suspend", "delete"):
        kind, name = args[1], args[2]
        k = key(kind, name)
        if k not in db:
            print(f"Error: {kind} {name} not found", file=sys.stderr)
            return 1
        v = db[k]
        if verb == "get":
            print(yaml.safe_dump({**v["obj"], "status": {"state": _state(v)}}, sort_keys=False))
        elif verb == "describe":
            print(f"Name: {name}\nAtespace: {a}\nState: {_state(v)}\nSession ID: {v['obj'].get('spec', {}).get('sessionId')}\n"
                  f"Conditions:\n  WorkspaceReady True\n  Ready {_state(v) == 'Running'}"
                  + (f"\nLast Error: {v['error']}" if v.get("error") else ""))
        elif verb == "resume":
            spec = v["obj"].get("spec", {})
            profile = spec.get("profile")
            if profile is None and (spec.get("workspace") or {}).get("name"):  # warm path inherits the Workspace's
                ws = db.get(key("workspace", spec["workspace"]["name"]), {})
                profile = ws.get("obj", {}).get("spec", {}).get("profile")
            mem = ((profile or {}).get("resources") or {}).get("limits", {}).get("memory", "512Mi")
            if CRASH and CRASH in name and mem in ("512Mi", "1Gi"):
                v["state"] = "CRASHED"
                v["error"] = f"OOMKilled: agent exceeded memory limit {mem} (peak ~1.6Gi)"
                save(db)
                print(f"Error: task {name} crashed while resuming: {v['error']}", file=sys.stderr)
                return 1
            running = sum(1 for o in db.values() if o["state"] == "RUNNING")
            if CAPACITY and v["state"] != "RUNNING" and running >= CAPACITY:
                print("Error: resuming task: rpc error: code = Internal desc = resuming task on substrate: resuming "
                      "actor: rpc error: code = ResourceExhausted desc = no worker has room for the actor",
                      file=sys.stderr)
                return 1
            v["state"], v["resumed"] = "RUNNING", time.time()
            print(f"task {name} resumed; Ready")
        elif verb == "suspend":
            v["state"] = "SUSPENDED"
            print(f"task {name} suspended")
        elif verb == "delete":
            del db[k]
            print(f"{kind} {name} deleted")
        save(db)
        return 0

    if verb == "ssh":
        name = args[1]
        v = db.get(key("task", name))
        if not v or v["state"] != "RUNNING":
            print(f"Error: task {name} is not running", file=sys.stderr)
            return 1
        cmd = " ".join(args[3:])
        done = time.time() - v.get("resumed", 0) > RUN_SECS
        goal = (v["obj"].get("spec", {}).get("goal") or {}).get("text", "")
        if "swarm-exit-code" in cmd:  # agents.COLLECT_CMD: status file + $AX_OUTPUT_FILE
            if not done:
                print("STATUS RUNNING\n---")
            elif FAIL and FAIL in name:
                print(f"STATUS 1\n---\nagent error: {FAIL_MSG}")
            else:
                print(f"STATUS 0\n---\n# Report from {name}\n\nWorked on: {goal[:300]}\n\n"
                      f"(simulated by fake_ax) Done. Findings: item A, item B, item C.")
            return 0
        if "RESULT" in cmd:
            if done:
                print(f"status: ok\ntask: {name}\nsummary: completed goal '{goal[:80]}'")
                return 0
            print("cat: /workspace/RESULT: No such file or directory", file=sys.stderr)
            return 1
        print(f"[fake sandbox {name}] ran: {cmd}\n" + ("agent exited 0; wrote /workspace/RESULT" if done else "agent still running..."))
        return 0

    print(f"fake ax: unsupported: {' '.join(argv)}", file=sys.stderr)
    return 2


def _state(v):
    return {"RUNNING": "Running", "SUSPENDED": "Suspended"}.get(v["state"], v["state"])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
