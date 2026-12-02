"""Function declarations for the orchestrator's tools: the contract the model sees.

Implementations are in tools.Toolbox (method t_<name> per declaration).
"""

MAX_WAIT_S = 900


def _s(desc, **kw):
    return {"type": "string", "description": desc, **kw}


def _i(desc):
    return {"type": "integer", "description": desc}


DECLARATIONS = [
    {"name": "delegate",
     "description": ("Hand a unit of work to an agent running in its own AX Task. This is how work gets done: the "
                     "agent (with a shell and the workspace) reads `goal`, works on it autonomously, and writes a "
                     "final answer. Write the goal as a complete, self-contained brief: context, exact deliverable, "
                     "and what the final answer must contain. Scheduling is automatic: the task starts as soon as "
                     "a slot and cluster capacity are free (queued until then, retried for you), so never create "
                     "a replacement for a queued task. With `after`, the task waits for those tasks, starts once "
                     "they all succeed, and gets their answers appended to its brief (it is skipped if one "
                     "fails). Plan a whole pipeline in one turn: several delegate calls, chained with `after`. "
                     "Collect results with wait / task_results."),
     "parameters": {"type": "object", "properties": {
         "name": _s("Short task name, e.g. 'survey-auth'; the session prefix is added if missing."),
         "goal": _s("The brief for the agent."),
         "after": {"type": "array", "items": {"type": "string"},
                   "description": "Optional: names of earlier delegated tasks whose answers this one needs."},
         "workspace": _s("Optional Workspace (from create_workspace) to start from: its repo/files are under "
                         "/workspace and the task starts from its warm snapshot."),
         "command": _s("Optional: run this shell command instead of an agent (e.g. a test suite or script); "
                       "its stdout/stderr become the output."),
         "image": _s("Optional image, pinned by @sha256 digest; default: the session's agent image (python:3.12-slim)."),
         "cpu": _s("CPU limit; default 250m. Raise for builds/tests, e.g. '1'."),
         "memory": _s("Memory limit; default 256Mi. Raise for heavy work, e.g. '2Gi'."),
         "config_json": _s("Optional JSON object passed to the agent as $AX_CONFIG_FILE.")},
         "required": ["name", "goal"]}},
    {"name": "task_results",
     "description": ("Check delegated tasks: whether each is still running or done (exit code), and the tail of its "
                     "answer. Finished tasks are suspended to free their slot, and their full answer is saved in "
                     "the session. Defaults to every delegated task that is not yet collected."),
     "parameters": {"type": "object", "properties": {
         "names": {"type": "array", "items": {"type": "string"}, "description": "Task names (optional)."},
         "tail_chars": _i("How much of each answer to return (default 4000).")}}},
    {"name": "create_workspace",
     "description": ("Prepare a Workspace that delegated tasks can start from: clones repos, writes files and runs "
                     "setup commands once, then snapshots it. Use it when several tasks need the same repo or "
                     "tooling. Immutable: to change it, create one with a new name."),
     "parameters": {"type": "object", "properties": {
         "name": _s("Workspace name; the session prefix is added if missing."),
         "git_repos": {"type": "array", "items": {"type": "string"}, "description": "HTTPS repo URLs to clone (depth 1)."},
         "setup_commands": {"type": "array", "items": {"type": "string"}, "description": "Shell commands, run in order."},
         "files": {"type": "array", "description": "Files to write, relative to the workspace.",
                   "items": {"type": "object", "properties": {"path": _s("Path."), "content": _s("Content.")},
                             "required": ["path", "content"]}},
         "image": _s("Optional image (digest-pinned); default: the session's agent image."),
         "cpu": _s("Optional CPU limit."), "memory": _s("Optional memory limit.")},
         "required": ["name"]}},
    {"name": "resume_task",
     "description": ("Resume a task you suspended, or retry a queued task's start right away. Queued tasks start "
                     "by themselves; you rarely need this."),
     "parameters": {"type": "object", "properties": {"name": _s("Task name.")}, "required": ["name"]}},
    {"name": "suspend_task",
     "description": ("Pause a running task (checkpointed; resume_task continues it), or cancel a queued or waiting "
                     "task you no longer need (tasks waiting on it are skipped)."),
     "parameters": {"type": "object", "properties": {"name": _s("Task name.")}, "required": ["name"]}},
    {"name": "wait",
     "description": (f"Sleep until a delegated task finishes (returns early with its answer), one is skipped or "
                     f"fails to start, or the time is up (max {MAX_WAIT_S}s). Queued and waiting tasks are "
                     f"started meanwhile. The way to collect results."),
     "parameters": {"type": "object", "properties": {"seconds": _i("Seconds to wait."), "reason": _s("What you are waiting for.")},
                    "required": ["seconds", "reason"]}},
    {"name": "update_notes",
     "description": ("Replace your scratchpad (plan, task table, decisions, open questions). It is shown to you every "
                     "turn and survives history compaction, so keep it current and concise."),
     "parameters": {"type": "object", "properties": {"content": _s("Full new markdown content.")}, "required": ["content"]}},
    {"name": "create_skill",
     "description": ("Save a reusable skill (playbook) for this session: e.g. a manifest template that worked, a "
                     "diagnosis procedure for a failure you hit, a fan-out recipe, verification checklist. Create one "
                     "when you learn something you would otherwise re-derive. Overwrites a skill with the same name."),
     "parameters": {"type": "object", "properties": {
         "name": _s("kebab-case name."), "description": _s("One line: when to use it."),
         "content": _s("Markdown body: steps, templates, pitfalls.")}, "required": ["name", "description", "content"]}},
    {"name": "read_skill", "description": "Load a skill's full body by name.",
     "parameters": {"type": "object", "properties": {"name": _s("Skill name.")}, "required": ["name"]}},
    {"name": "ask_user", "description": "Ask the human a question when blocked on a decision or missing information (e.g. image digest, secret name).",
     "parameters": {"type": "object", "properties": {"question": _s("The question.")}, "required": ["question"]}},
    {"name": "finish",
     "description": ("End the session with a final report. Before calling it: suspend tasks that are still running, "
                     "and capture any reusable learning from this session with create_skill."),
     "parameters": {"type": "object", "properties": {
         "status": _s("Outcome.", enum=["success", "partial", "failed"]),
         "summary": _s("Markdown report: what ran, results, where outputs are, follow-ups.")},
         "required": ["status", "summary"]}},
]
