# agent-swarm

A job orchestrator for [AX](../ax). Give it a goal. It splits the goal into units of work and
runs each one in its own AX Task. Then it collects the answers, follows up on gaps, and writes a
report.

```
goal ─► orchestrator ─delegate─► Task (agent or command) ─► answer ─┐
            ▲                                                       │
            └───────────── wait: collect and judge ◄────────────────┘
            │ finish
            ▼
        summary.md
```

The orchestrator only creates, resumes and suspends tasks. Anything to investigate becomes
another task. Along the way it writes **skills**, short playbooks for the rest of the session.

## Quick start

You need `python3` 3.12 or later with `grpcio` and `protobuf`, the `ax` CLI, and a Gemini API key.
swarm talks to the AX control plane (ax-server) over its gRPC API. It finds the server the way
the `ax` CLI does: `$AX_SERVER`, else the CLI's tunnel for the current kube context.

```bash
export GEMINI_API_KEY=...
export ANTHROPIC_API_KEY=...   # optional: Claude Haiku as a fallback for the orchestrator

# One time: the key that agents in tasks use, injected by a Gateway outside the sandbox.
kubectl -n ax-system create secret generic swarm-gemini --from-literal=api-key="$GEMINI_API_KEY"
kubectl -n ax-system label secret swarm-gemini ax.io/credential=true

./swarm new "Compare click, typer and argparse for a new internal CLI and recommend one"
```

The cluster must also let atespace `default` read credentials from `ax-system`. See "Injecting
credentials" in `~/ax/docs/manifests.md`.

## Commands

```bash
./swarm new "<goal>" [flags]        # start a session (goal text, or @goal.md)
./swarm status [<id>]               # list sessions, or show one
./swarm log <id> [-f]               # replay or follow a session
./swarm send <id> "<message>"       # steer it or answer its question, then resume
./swarm run <id> [--more N]         # resume, optionally with N more turns
./swarm promote-skill <id> <name>   # share a session skill with future sessions
./swarm cleanup <id>                # delete the AX resources a paused/stopped session still owns
```

Common flags for `new`:

| Flag | Default | |
|---|---|---|
| `--models` | `gemini-4-hydrogen`, then Haiku 4.5, Gemini Flash and Pro | orchestrator model fallback chain |
| `--thinking` | `low` | orchestrator thinking per turn (`low`, `medium`, `high`); low is fastest |
| `--max-turns` | 60 | orchestrator turn budget |
| `--max-live-tasks` | 10 | concurrent task cap |
| `--agent-image` | `python:3.12-slim` | image for agent tasks (digest-pinned) |
| `--credential-uri` | `ate-secret://k8s.io/default/ax-system/swarm-gemini/api-key` | Gemini key for agents |
| `--agent-gateway` | session creates one | use an existing Gateway instead |
| `--non-interactive` | off | pause on questions instead of prompting |

Use `-v` for full output or `-q` for decisions only. Run `./swarm new -h` for every flag.

## How it works

- **Orchestrator:** each turn, a model gets the goal, the task table, its notes and the skills,
  and replies with tool calls. Its tools are `delegate`, `create_workspace`, `resume_task`,
  `suspend_task`, `wait`, `task_results`, `update_notes`, `create_skill`, `read_skill`,
  `ask_user` and `finish`.
- **Tasks:** each task runs on `python:3.12-slim` with 250m CPU and 256Mi. The orchestrator
  asks for more when a task needs it.
  - If the image has an `ax-launcher`, that runs. Otherwise a built-in stdlib agent runs
    (`task_agent.py`, on Gemini).
  - With `command=…`, the task runs a shell command instead of an agent.
  - When a task finishes, its answer is saved to `outputs/tasks/<task>.md` and the task is
    suspended.
- **Scheduling:** the harness schedules tasks, not the model.
  - `delegate` queues a task. It starts when there is a free slot under `--max-live-tasks`
    and the cluster has room. If the cluster is full (`ResourceExhausted`), the task stays
    queued and the start is retried with backoff (15s up to 2m). When a task finishes or is
    suspended, queued tasks are retried right away. None of this costs a model turn.
  - `delegate(..., after=[...])` makes a task wait for other tasks. It is created once they
    all succeed, with their answers appended to its brief. If one of them fails, it is skipped.
    This way a whole pipeline can be planned in one turn.
  - `suspend_task` on a task that hasn't started cancels it, and skips the tasks waiting on it.
  - Tasks delegated in one turn start together when the turn's calls are done. Starts,
    result checks and suspends run in parallel. `wait` polls every 2s, backing off to 10s, and
    returns as soon as anything changes.
- **Credentials:** tasks never see the Gemini key. A per-session Gateway adds it to requests to
  the Gemini API, and allows GitHub and PyPI.
- **Models:** `claude-*` models use the Anthropic API and everything else uses Gemini. Models
  without an API key are skipped. Failing models are retried, then the next model is tried, and
  the two providers can alternate within one session.
- **Guardrails:**
  - A session only touches resources it created.
  - When a session finishes, the tasks, workspaces and gateways it created are deleted (answers
    are already saved under `outputs/tasks/`). Paused or stopped sessions keep theirs so they can
    resume; `swarm cleanup` deletes them. Nothing else is ever deleted.
  - Images must be pinned by digest.
  - Turns and live tasks are capped.

## Session data

Everything for a session is in `./sessions/<id>/`:

| Path | Contents |
|---|---|
| `session.json` | config, status, delegated tasks, owned resources |
| `history.json` | the conversation; sessions resume from it |
| `events.jsonl` | every turn and tool call (`swarm log` renders it) |
| `notes.md` | the orchestrator's plan and task table |
| `manifests/` | every manifest applied |
| `outputs/tasks/<task>.md` | each task's answer |
| `skills/` | skills written in this session |
| `summary.md` | the final report |

## Environment

| Variable | Default |
|---|---|
| `GEMINI_API_KEY` | needed for Gemini models (or `GOOGLE_API_KEY`) |
| `ANTHROPIC_API_KEY` | needed for Claude models |
| `SWARM_MODELS` | same as `--models` |
| `SWARM_AGENT_IMAGE`, `SWARM_AGENT_CPU`, `SWARM_AGENT_MEMORY` | `python:3.12-slim`, `250m`, `256Mi` |
| `SWARM_GEMINI_CREDENTIAL_URI`, `SWARM_AGENT_GATEWAY` | same as the flags |
| `AX_SERVER` | ax-server address (`host:port`); default: the `ax` tunnel for the current kube context |
| `AX_BIN` | `ax`, used for `ax ssh` and to start a tunnel |

## Code layout

`src/agent_swarm/`:

| Module | Role |
| --- | --- |
| `cli.py` | `swarm` subcommands |
| `orchestrator.py` | the turn loop: think, run tools, checkpoint, compact |
| `prompts.py` | system prompt, rebuilt every turn |
| `tool_specs.py` | tool declarations the model sees |
| `tools.py` | tool handlers (`Toolbox.t_<name>`) |
| `scheduler.py` | delegated task lifecycle: dependencies, admission, collection |
| `resources.py` | the session's AX resources: naming, ownership, apply, task states |
| `manifests.py` | manifest validation and serialization |
| `agents.py` | manifest recipes for agent Tasks, Workspaces and Gateways |
| `ax.py`, `axserver.py` | AX control plane gRPC client, and finding ax-server |
| `axapi/` | generated from the AX protos by `scripts/gen_axapi.sh`; do not edit |
| `llm/` | model fallback chain (`client.py`) over `gemini.py` and `anthropic.py` |
| `session.py`, `skills.py` | on-disk session state and skills |
| `ui.py` | rendering of session events |
| `task_agent.py` | the built-in agent that runs inside Tasks |

## Visualizing swarms

Open `viz/swarms.html` in a browser (it has no dependencies). It shows the shapes the
orchestrator can build on AX: fan-out, pipeline, map-reduce, DAG, shared workspace, failure
cascade, follow-up, and capacity-bound. Each one is simulated with the scheduler's rules. You can
change the cluster room and live-task limit, scrub the timeline, and click a task to see its
history. You can also drop a `sessions/<id>/session.json` onto the page to draw a real session's
task graph.

## Testing

```bash
PYTHONPATH=src python3 scripts/test_llm.py        # Gemini/Claude translation
PYTHONPATH=src python3 scripts/test_scheduler.py  # queue, capacity retries, dependencies
node viz/check_sim.js                             # the visualizer's scheduler simulation

# A full run against a fake ax-server (FAKE_AX_CAPACITY=N simulates a cluster with room for N tasks):
FAKE_AX_CAPACITY=2 python3 scripts/fake_ax_server.py 50051 &
AX_SERVER=127.0.0.1:50051 AX_BIN=$PWD/scripts/fake_ax.py FAKE_AX_RUN_SECS=20 ./swarm new --non-interactive "..."
```

## Limitations

- Results are read over `ax ssh` (the in-task guest service, which the control plane API does
  not expose), so tasks need `spec.debug: true`. This is the default.
- After AX API changes, regenerate the stubs with `scripts/gen_axapi.sh`.
- The built-in agent hasn't completed a task on a real cluster yet. The one live run couldn't
  schedule tasks because the cluster had no capacity.
- The Haiku and `gemini-4-hydrogen` defaults haven't been called live yet.
