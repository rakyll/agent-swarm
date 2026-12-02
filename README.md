# agent-swarm

A job orchestrator for [AX](../ax). You give it a goal. Gemini splits the goal into units of work
and hands each unit to an agent running in its own AX Task. It then collects the answers,
delegates follow-ups for anything wrong or missing, and writes a combined report.

The orchestrator only manages tasks: it creates, resumes and suspends them. It doesn't inspect
or debug anything itself. Anything that needs investigating becomes another task. Along the way
it writes **skills**: short playbooks that guide the rest of the session and can be promoted to
help future sessions.

```
goal ──► orchestrator (Gemini) ──delegate──► Task: agent ──► answer ─┐
              ▲          │       ──delegate──► Task: agent ──► answer ─┤
              │          └───────delegate──► Task: command ─► output ─┤
              └──────────────── wait: collect results, judge ◄────────┘
                                         │
                                         ▼
                              summary.md, outputs/tasks/*.md
```

## Quick start

Requirements:
- `python3` 3.10 or later; no packages needed. PyYAML is used when available.
- The `ax` CLI, configured for your cluster.
- A Gemini API key. Agents in tasks always use Gemini; the orchestrator can use Claude
  instead (see [Models](#models)).

```bash
export GEMINI_API_KEY=...
export ANTHROPIC_API_KEY=...   # optional: the orchestrator then uses Claude Haiku by default

# One time: the key that agents inside tasks use. The session's Gateway injects it
# outside the sandbox, so it never enters a task.
kubectl -n ax-system create secret generic swarm-gemini --from-literal=api-key="$GEMINI_API_KEY"
kubectl -n ax-system label secret swarm-gemini ax.io/credential=true

./swarm new "Compare click, typer and argparse for a new internal CLI and recommend one"
```

The cluster must also let atespace `default` use credentials from the `ax-system` namespace. See
"Injecting credentials" in `~/ax/docs/manifests.md`.

There's nothing to install: `./swarm` runs `python3 -m agent_swarm` from `src/`. You can also run
`pip install -e .` to get a `swarm` command.

## What a run looks like

```
── turn 1 · gemini-3.8-flash · 38.2s · 3.1k in / 1.2k out ─────────────────────
  │ Planning the CLI framework comparison
  → update_notes()
  → delegate(name="eval-click")
    ⇢ delegated sw2fab-eval-click
  → delegate(name="eval-typer")
  → delegate(name="eval-argparse")
  → wait(seconds=600, reason="parallel evaluations")
    ✔ done sw2fab-eval-click · 3,412 chars → sessions/<id>/outputs/tasks/sw2fab-eval-click.md
    ✘ done:1 sw2fab-eval-typer · …
── turn 2 · …
── finished: partial ─────────────────────────────────────────────────────────
■ finished · turns 4/60 · 4m03s · 20.3k in / 6.5k out
```

Use `-v` for full thoughts and tool output, or `-q` for decisions only. You can watch a session
from another terminal with `./swarm log <id> -f`.

## Commands

```bash
./swarm new "<goal>" [flags]        # start a session (goal text, or @goal.md)
./swarm status                      # list sessions
./swarm status <id>                 # one session: state, delegated tasks, resources, summary
./swarm log <id> [-f] [-n N]        # replay or follow the session, same view as a live run
./swarm send <id> "<message>"       # steer it or answer its question, then resume
./swarm run <id> [--more N]         # resume, optionally granting N more turns
./swarm skills <id>                 # list the skills the session can see
./swarm promote-skill <id> <name>   # share a session skill with all future sessions
./swarm cleanup <id> [-y]           # delete every AX resource the session created
```

Flags for `new`:

| Flag | Default | |
|---|---|---|
| `-a, --atespace` | `default` | AX atespace |
| `--models` | see [Models](#models) | fallback chain, comma-separated |
| `--max-turns` | 60 | orchestrator turn budget |
| `--max-live-tasks` | 10 | cap on concurrently running tasks |
| `--agent-image` | `python:3.12-slim` | digest-pinned image for agent tasks |
| `--agent-gateway` | (session creates one) | existing Gateway for agent tasks |
| `--credential-uri` | `ate-secret://k8s.io/default/ax-system/swarm-gemini/api-key` | Gemini key for the session's Gateway |
| `--non-interactive` | off | pause on questions instead of prompting |
| `--dry-run` | off | don't execute mutating `ax` commands |
| `--no-debug-tasks` | off | don't set `spec.debug: true`; results then can't be read back |
| `--allow-foreign` | off | allow resuming or suspending tasks other sessions created |
| `--id` | generated | session id |
| `--no-run` | off | create the session without running it |

## How it works

### The orchestrator

Each turn, Gemini receives a system prompt that is rebuilt from scratch. It contains:
- the goal,
- the session's tasks and their status,
- its notes (plan and task table),
- the skills catalog.

Gemini answers with function calls. The orchestrator's tools are:

| Tool | Does |
|---|---|
| `delegate` | create a Task for a unit of work and start it |
| `create_workspace` | prepare a shared checkout or setup once for several tasks |
| `resume_task` / `suspend_task` | start a task that hit the live-task limit, resume one, or pause one |
| `wait` | sleep until a task finishes (returns early with its answer) |
| `task_results` | check delegated tasks on demand |
| `update_notes` | rewrite its scratchpad |
| `create_skill` / `read_skill` | write or load a playbook |
| `ask_user` | ask you something (a secret name, a repo URL, a decision) |
| `finish` | end with a report |

The prompt tells the orchestrator to:
- delegate on its first turn and fan out independent work in parallel;
- write every goal as a self-contained brief;
- judge each answer and delegate a follow-up when an answer falls short;
- stop retrying a unit that fails twice the same way, and report it as a gap.

### Tasks

`delegate` follows the pattern in `~/ax/hack/hero-demo`:

- **Image:** the smallest that works: `python:3.12-slim` (digest-pinned), with 250m CPU and
  256Mi. The orchestrator raises `cpu`/`memory` per task for heavy work or after an OOM.
- **Agent:** if the image has a launcher (`/usr/local/bin/ax-launcher` or `ax-harness`), it
  runs. Otherwise the task runs the built-in agent, `src/agent_swarm/task_agent.py`, shipped in
  the `SWARM_AGENT_PY` env var and started with `python3 -c`. It is stdlib-only, has `shell`,
  `read_file`, `write_file` and `finish` tools, and uses `gemini-4-hydrogen` →
  `gemini-3.8-flash` → `gemini-3.5-flash`. Task `config_json` may set `models` and `max_steps`
  (default 40). For a full agent, use `--agent-image` with the Antigravity starter image
  (`ghcr.io/agentexecutor/agy-cli@sha256:0d459fee…`) and give tasks about 2 CPU and 4Gi.
- An agent has a shell, a `/workspace`, and network access to GitHub, PyPI and the Gemini API.
- **Command mode:** with `command=…`, the task runs that shell command instead of an agent, for
  example a test suite. Its output becomes the answer.
- **Completion:** AX doesn't report when a command finishes, so the task's command is wrapped:
  - The wrapper writes the exit status to `$AX_WORKSPACE/.ax/swarm-exit-code`.
  - The agent writes its answer to `$AX_OUTPUT_FILE`.
  - `wait` reads both files over `ax ssh`. This is why tasks get `spec.debug: true`.
- **After a task finishes:**
  - its answer is saved to `outputs/tasks/<task>.md`;
  - the task is suspended to free its slot.
- **Gateway:** created once per session, named `<prefix>-agents-gw`.
  - It allows GitHub and PyPI.
  - On requests to `generativelanguage.googleapis.com`, it replaces the `x-goog-api-key` header
    with the secret named by `--credential-uri`.
  - Tasks carry only `GEMINI_API_KEY=placeholder`.
- **Workspaces:** made by `create_workspace` (repos, files, setup commands), and snapshotted
  once. A task bound to a workspace inherits its profile and starts warm.
- **Names:** resources are prefixed with a short session hash (`sw2fab-…`), labeled
  `swarm.session=<id>`, and every Task's `spec.sessionId` is the session id.

### Models

The orchestrator calls Gemini's REST API (function calling, thinking level `high`) or, for
`claude-*` models, Anthropic's Messages API (tool use, adaptive thinking, or a fixed thinking
budget on models without adaptive thinking).

- **Default fallback chain:** `claude-haiku-4-5-20251001` (the cheapest Claude model) →
  `gemini-4-hydrogen` → `gemini-3.8-flash` → `gemini-pro-latest`.
- **Keys:** models whose key isn't set are skipped. With only `GEMINI_API_KEY`, the chain starts
  at `gemini-4-hydrogen`; with only `ANTHROPIC_API_KEY`, it is Haiku alone (agents in tasks
  still use Gemini through the Gateway).
- **Other Claude models:** e.g. `--models claude-opus-5-5,gemini-4-hydrogen` for harder goals.
- **Retries:** errors such as 429, 5xx, timeouts and truncated responses are retried with
  backoff. If they keep failing, the next model is tried.
- **Cooldown:** a model that keeps failing is skipped for 5 minutes.
- **Switching models mid-conversation:** history is stored in Gemini's format. Thoughts and
  signatures are replayed only to the model that produced them, and tool calls get ids or the
  signature bypass as needed, so Gemini and Claude can take turns in one session.

Override the chain with `--models` or `SWARM_MODELS`.

### Skills

The system prompt lists every skill the session can see. Session skills live in
`sessions/<id>/skills/`, and shared skills in `./skills/`; a session skill overrides a shared one
with the same name.

The orchestrator writes a skill when it learns something reusable, such as:
- how to split a kind of goal into tasks,
- a brief that got good results,
- a failure and how to avoid it.

Before finishing, it is prompted once to reflect and capture skills. To share a good skill with
all future sessions, run `swarm promote-skill`.

## Session data: `./sessions/<session-id>/`

| Path | Contents |
|---|---|
| `session.json` | config, status, turn count, delegated tasks, owned AX resources |
| `goal.md` | the goal |
| `notes.md` | the orchestrator's plan and task table; kept when history is compacted |
| `history.json` | the Gemini conversation; sessions resume from it. `history.N.json` files are archives from before compaction |
| `events.jsonl` | every turn, tool call, result and task state change; `swarm log` renders it |
| `manifests/` | every manifest applied, numbered, exactly as submitted |
| `outputs/tasks/<task>.md` | each delegated task's answer |
| `outputs/` | full tool outputs that were too long for the conversation |
| `skills/<name>/SKILL.md` | skills written in this session |
| `summary.md` | the final report |

Sessions can be resumed: `swarm run` and `swarm send` continue from `history.json`. When history
grows large, it is summarized; the notes survive this.

## Guardrails

- **Ownership:** the orchestrator can only resume or suspend tasks its own session created.
- **No deletion:** it never deletes anything. Run `swarm cleanup <id>` when you're done.
- **Validation before `ax apply`:** names must be RFC 1123 labels, and images must be pinned by
  digest.
- **Limits:**
  - `--max-live-tasks` caps how many tasks run at once.
  - `--max-turns` caps the orchestrator's turns. Raise it with `swarm run <id> --more N`.
- **Questions:** `ask_user` prompts in the terminal. With `--non-interactive`, the session
  pauses as `waiting_for_user` until you answer with `swarm send`.

## Environment

| Variable | Default |
|---|---|
| `GEMINI_API_KEY` | required for `gemini-*` models (or `GOOGLE_API_KEY`) |
| `ANTHROPIC_API_KEY` | required for `claude-*` models |
| `AX_BIN` | `ax` |
| `SWARM_MODELS` | `claude-haiku-4-5-20251001,gemini-4-hydrogen,gemini-3.8-flash,gemini-pro-latest` |
| `SWARM_SESSIONS_DIR` | `./sessions` |
| `SWARM_SKILLS_DIR` | `./skills` |
| `SWARM_AGENT_IMAGE` | `python:3.12-slim` (digest-pinned) |
| `SWARM_AGENT_CPU`, `SWARM_AGENT_MEMORY` | `250m`, `256Mi` |
| `SWARM_AGENT_GATEWAY` | empty: each session creates its own |
| `SWARM_GEMINI_CREDENTIAL_URI` | `ate-secret://k8s.io/default/ax-system/swarm-gemini/api-key` |
| `SWARM_AGENT_EGRESS` | `github.com,*.github.com,*.githubusercontent.com,pypi.org,files.pythonhosted.org` |
| `GEMINI_BASE_URL` | `https://generativelanguage.googleapis.com` |
| `ANTHROPIC_BASE_URL` | `https://api.anthropic.com` |
| `NO_COLOR` | set it to disable colors |

## Testing without a cluster

`scripts/fake_ax.py` stands in for the `ax` CLI, keeping its state in a JSON file:

```bash
AX_BIN=$PWD/scripts/fake_ax.py FAKE_AX_RUN_SECS=20 FAKE_AX_FAIL=typer \
  ./swarm new --non-interactive "Compare click, typer and argparse ..."
```

| Variable | Effect |
|---|---|
| `FAKE_AX_STATE` | state file (default `$TMPDIR/fake_ax.json`) |
| `FAKE_AX_RUN_SECS` | seconds after a task starts until it finishes with a canned answer |
| `FAKE_AX_FAIL` | delegated tasks whose name contains this exit 1 |
| `FAKE_AX_CRASH` | tasks whose name contains this crash with an out-of-memory error unless they have at least 2Gi |

Offline checks for the Gemini/Claude history translation:

```bash
PYTHONPATH=src python3 scripts/test_llm.py
```

## Code

| File | |
|---|---|
| `src/agent_swarm/orchestrator.py` | the main loop: think, call tools, checkpoint, compact |
| `src/agent_swarm/tools.py` | tool declarations and implementations |
| `src/agent_swarm/agents.py` | Task, Workspace and Gateway recipes for agent tasks |
| `src/agent_swarm/prompts.py` | system prompt |
| `src/agent_swarm/llm.py` | Gemini and Claude REST client with fallback and retries |
| `src/agent_swarm/task_agent.py` | built-in stdlib agent that runs inside tasks |
| `src/agent_swarm/ax.py` | `ax` CLI wrapper |
| `src/agent_swarm/session.py` | session state on disk |
| `src/agent_swarm/skills.py` | skill store |
| `src/agent_swarm/ui.py` | console rendering and spinner |
| `src/agent_swarm/cli.py` | `swarm` commands |
| `scripts/fake_ax.py` | offline `ax` stand-in |
| `scripts/test_llm.py` | offline model-translation checks |

## Limitations

- **Debug must stay on:** results are read over `ax ssh`, so tasks need `spec.debug: true`.
  Don't use `--no-debug-tasks` with agent tasks.
- **Unverified against a real cluster:** it was tested with the fake `ax` only. The built-in
  agent was run locally against Gemini, but not yet inside a real task.
- **Unverified models:** the Haiku and `gemini-4-hydrogen` defaults and the Claude path haven't
  been called live from this repo yet. If hydrogen isn't available to your key, the chain falls back.
- **Key errors:** if the Gemini secret is missing or not granted, agents fail with auth errors
  (401/403). The orchestrator reports the failure; fix the secret and delegate again.
