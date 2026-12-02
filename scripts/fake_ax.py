#!/usr/bin/env python3
"""A tiny stand-in for the `ax` CLI's `ssh`, for exercising the orchestrator offline.

The control plane itself is faked by fake_ax_server.py; both share the state in
$FAKE_AX_STATE (default $TMPDIR/fake_ax.json). A task's command "finishes"
FAKE_AX_RUN_SECS after it is resumed: `ssh` then reports the delegated-task
status file and answer (see agent_swarm/agents.py).
  FAKE_AX_FAIL=fix ...      # delegated tasks named *fix* exit 1
"""

import json
import os
import sys
import tempfile
import time

STATE = os.environ.get("FAKE_AX_STATE", os.path.join(tempfile.gettempdir(), "fake_ax.json"))
FAIL_MSG = os.environ.get("FAKE_AX_FAIL_MSG", "could not find the file the goal refers to")


def env(name: str, default: str = "") -> str:
    """Read settings at call time, so tests can change them mid-run."""
    return os.environ.get(name, default)


def load() -> dict:
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(db: dict):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(db, f, indent=1)
    os.replace(tmp, STATE)  # readers (ssh) never see a partial file


def key(kind: str, atespace: str, name: str) -> str:
    return f"{kind}/{atespace}/{name}"


def ssh(atespace: str, name: str, cmd: str) -> int:
    v = load().get(key("task", atespace, name))
    if not v or v["state"] != "RUNNING":
        print(f"Error: task {name} is not running", file=sys.stderr)
        return 1
    done = time.time() - v.get("resumed", 0) > float(env("FAKE_AX_RUN_SECS", "20"))
    goal = (v["obj"].get("spec", {}).get("goal") or {}).get("text", "")
    fail = env("FAKE_AX_FAIL")
    if "swarm-exit-code" in cmd:  # agents.COLLECT_CMD: status file + $AX_OUTPUT_FILE
        if not done:
            print("STATUS RUNNING\n---")
        elif fail and fail in name:
            print(f"STATUS 1\n---\nagent error: {FAIL_MSG}")
        else:
            print(f"STATUS 0\n---\n# Report from {name}\n\nWorked on: {goal[:300]}\n\n"
                  f"(simulated by fake_ax) Done. Findings: item A, item B, item C.")
        return 0
    print(f"[fake sandbox {name}] ran: {cmd}\n" + ("agent exited 0" if done else "agent still running..."))
    return 0


def main(argv: list[str]) -> int:
    atespace, args, i = "default", [], 0
    while i < len(argv):
        if argv[i] == "--":
            args += argv[i:]
            break
        if argv[i] in ("-a", "--atespace"):
            atespace = argv[i + 1]
            i += 2
            continue
        args.append(argv[i])
        i += 1
    if args[:1] == ["ssh"] and len(args) >= 2:
        return ssh(atespace, args[1], " ".join(args[3:]))
    if args[:2] == ["get", "tasks"]:
        return 0  # what agent_swarm.axserver runs to get a tunnel started
    print(f"fake ax: unsupported: {' '.join(argv)} (the control plane is scripts/fake_ax_server.py)",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
