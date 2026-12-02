"""Recipes for running work as agent Tasks on AX.

Follows the pattern in ~/ax/hack/hero-demo: a Gateway that injects the Gemini
API key outside the sandbox, and a command wrapper that records the exit status,
because AX leaves command completion on the data plane. The agent's answer is
in $AX_OUTPUT_FILE.

The agent is the image's launcher when it has one (agent images such as
agy-cli), else task_agent.py, shipped in an env var and run with python3. That
lets the default be the smallest image and sandbox that can host an agent.
"""

from __future__ import annotations

import os
from pathlib import Path

# python:3.12-slim, as pinned by ~/ax/hack/hero-demo/task-custom.yaml: the smallest
# digest-pinned image in ~/ax that runs task_agent.py. For the Antigravity agent use
# ghcr.io/agentexecutor/agy-cli@sha256:0d459fee234a47ab9cc56996b65711097e4ac1b18641ec252fdd960aacb74ef6
# with more resources (the hero demo gives it 2 CPU / 4Gi).
DEFAULT_AGENT_IMAGE = os.environ.get(
    "SWARM_AGENT_IMAGE",
    "python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b",
)
# Small by default (AX's own default is 1 CPU / 512Mi); delegate can ask for more per task.
DEFAULT_AGENT_CPU = os.environ.get("SWARM_AGENT_CPU", "250m")
DEFAULT_AGENT_MEMORY = os.environ.get("SWARM_AGENT_MEMORY", "256Mi")
TASK_AGENT_SOURCE = (Path(__file__).with_name("task_agent.py")).read_text()
# Existing Gateway for agent tasks; empty: each session creates <prefix>-agents-gw.
DEFAULT_GATEWAY = os.environ.get("SWARM_AGENT_GATEWAY", "")
# Secret holding the Gemini key (see README). Format:
# ate-secret://k8s.io/default/<namespace>/<secret>/<key>
DEFAULT_CREDENTIAL_URI = os.environ.get(
    "SWARM_GEMINI_CREDENTIAL_URI", "ate-secret://k8s.io/default/ax-system/swarm-gemini/api-key")
# Hosts agents (and workspace setup) may reach besides the Gemini API.
DEFAULT_EGRESS = [h for h in os.environ.get(
    "SWARM_AGENT_EGRESS", "github.com,*.github.com,*.githubusercontent.com,pypi.org,files.pythonhosted.org"
).split(",") if h]

GEMINI_HOST = "generativelanguage.googleapis.com"
EXIT_FILE = ".ax/swarm-exit-code"
OUTPUT_FILE = ".ax/output"

# Runs the image's launcher (what ax-runner does for a task with a goal and no
# commands), or a custom command, once; records how it ended so a restarted
# command does not redo the work.
_WRAPPER = """\
ws="${AX_WORKSPACE:-/workspace}"
status_file="$ws/%(exit)s"
mkdir -p "$ws/.ax"
[ -f "$status_file" ] && exit "$(cat "$status_file")"
%(run)s
status=$?
echo "$status" > "$status_file.tmp"
mv "$status_file.tmp" "$status_file"
exit "$status"
"""
_LAUNCHER = """\
launcher=/usr/local/bin/ax-launcher
[ -x "$launcher" ] || launcher=/usr/local/bin/ax-harness
if [ -x "$launcher" ]; then "$launcher"; else python3 -c "$SWARM_AGENT_PY"; fi"""

# Prints "STATUS <exit code|RUNNING>" then the tail of the agent's output.
COLLECT_CMD = (
    'ws="${AX_WORKSPACE:-/workspace}"; '
    f'if [ -f "$ws/{EXIT_FILE}" ]; then echo "STATUS $(cat "$ws/{EXIT_FILE}")"; else echo "STATUS RUNNING"; fi; '
    f'echo "---"; tail -c %(tail)d "$ws/{OUTPUT_FILE}" 2>/dev/null || true'
)


def wrapper(command: str | None) -> list[str]:
    run = _LAUNCHER if not command else f'( {command} ) > "${{AX_OUTPUT_FILE:-$ws/{OUTPUT_FILE}}}" 2>&1'
    return ["sh", "-c", _WRAPPER % {"exit": EXIT_FILE, "run": run}]


def profile(image: str, cpu: str, memory: str) -> dict:
    return {"image": image, "resources": {"limits": {"cpu": str(cpu), "memory": str(memory)}}}


def gateway_manifest(name: str, atespace: str, credential_uri: str, egress: list[str]) -> dict:
    rules = [{"https": {"hostnames": [GEMINI_HOST], "effects": {"replaceHeaders": [
        {"header": "x-goog-api-key", "credentialUri": credential_uri}]}}}]
    if egress:
        rules.append({"https": {"hostnames": egress}})
    return {"apiVersion": "ax.io/v1alpha1", "kind": "Gateway",
            "metadata": {"name": name, "atespace": atespace}, "spec": {"egress": rules}}


def workspace_manifest(name: str, atespace: str, prof: dict, gateway: str | None,
                       git: list | None, files: list | None, commands: list | None) -> dict:
    setup = {}
    if git:
        setup["git"] = git
    if files:
        setup["files"] = files
    if commands:
        setup["commands"] = commands
    if setup and gateway:
        setup["gateway"] = {"name": gateway}
    spec = {"profile": prof}
    if setup:
        spec["setup"] = setup
    return {"apiVersion": "ax.io/v1alpha1", "kind": "Workspace",
            "metadata": {"name": name, "atespace": atespace}, "spec": spec}


def task_manifest(name: str, atespace: str, goal: str, *, prof: dict | None, workspace: str | None,
                  gateway: str | None, command: str | None, config: dict | None) -> dict:
    spec: dict = {}
    if prof:
        spec["profile"] = prof
    if workspace:
        spec["workspace"] = {"name": workspace}
    env = []
    if gateway:
        spec["gateway"] = {"name": gateway}
        env.append({"name": "GEMINI_API_KEY", "value": "placeholder"})  # replaced by the Gateway
    if not command:
        env.append({"name": "SWARM_AGENT_PY", "value": TASK_AGENT_SOURCE})  # used if the image has no launcher
    if env:
        spec["env"] = env
    spec["goal"] = {"text": goal}
    if config:
        spec["config"] = config
    spec["commands"] = wrapper(command)
    return {"apiVersion": "ax.io/v1alpha1", "kind": "Task",
            "metadata": {"name": name, "atespace": atespace}, "spec": spec}


def parse_collect(out: str) -> tuple[str, str]:
    """-> (status, output): status is 'running', 'done:<code>' or 'unknown'."""
    head, _, body = out.partition("\n---")
    status = "unknown"
    for line in head.splitlines():
        if line.startswith("STATUS "):
            v = line.split(" ", 1)[1].strip()
            status = "running" if v == "RUNNING" else f"done:{v}"
    return status, body.lstrip("\n")
