"""Tools the Gemini orchestrator can call, and their implementations."""

from __future__ import annotations

import difflib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import agents
from .ax import AX, KINDS
from .session import Session
from .skills import SkillStore

try:
    import yaml
except ImportError:  # manifests are applied as-is without PyYAML
    yaml = None

MAX_RESULT_CHARS = 12_000
MAX_DOC_CHARS = 60_000  # skills are reference material; allow more
MAX_WAIT_S = 900
WAIT_POLL_MIN_S, WAIT_POLL_S = 2, 10  # wait() polls tasks, backing off from 2s to 10s; returns on a change
NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
LIVE_STATES = ("running", "resuming")
SESSION_LABEL = "swarm.session"

# Delegated task lifecycle (state.delegated[name]["status"]):
#   waiting (on `after` tasks; not created yet) -> queued (created, not started) -> running -> done:<code>
#   ending early as skipped (an upstream task failed), cancelled, or failed-to-start.
PENDING = ("waiting", "queued", "running")
BLOCKED = ("skipped", "cancelled", "failed-to-start")
CAPACITY_ERRORS = ("ResourceExhausted", "no worker has room")
RETRY_S = (15, 30, 60, 120)  # backoff between start attempts while the cluster is full
MAX_INPUT_CHARS = 8_000      # of each upstream answer appended to a dependent task's brief


def describe_task(delegated: dict, name: str, max_live: int) -> str:
    """One-line status of a delegated task, for the task table and the system prompt."""
    rec, now = delegated[name], time.time()
    s = rec["status"]
    if s == "waiting":
        return f"waiting for {', '.join(n for n in rec.get('after', []) if delegated[n]['status'] != 'done:0')}"
    if s == "queued" and rec.get("next_try"):
        mins = round((now - rec.get("queued_at", now)) / 60)
        return (f"queued: {rec.get('reason', 'retrying')} for {mins}m, {rec.get('attempts', 0)} start attempts, "
                f"next in {max(0, round(rec['next_try'] - now))}s")
    if s == "queued":
        running = sum(1 for r in delegated.values() if r["status"] == "running")
        return f"queued: live-task limit ({running}/{max_live})" if running >= max_live else "queued"
    if s in BLOCKED and rec.get("reason"):
        return f"{s}: {rec['reason'].strip().splitlines()[0][:200]}"
    return s + (f" -> {rec['output']}" if rec.get("output") else "")


def _parallel(fn, items) -> list:
    """fn over items concurrently (ax calls are subprocesses, so threads suffice); results in order."""
    items = list(items)
    if len(items) <= 1:
        return [fn(i) for i in items]
    with ThreadPoolExecutor(min(len(items), 16)) as ex:
        return list(ex.map(fn, items))


class _Null:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


class Finish(Exception):
    def __init__(self, status: str, summary: str):
        self.status, self.summary = status, summary


class Pause(Exception):
    def __init__(self, question: str):
        self.question = question


def _dump(obj: dict) -> str:
    # JSON is valid YAML, so manifests still apply without PyYAML.
    return yaml.dump(obj, Dumper=_Dumper, sort_keys=False) if yaml else json.dumps(obj, indent=1)


if yaml:
    class _Dumper(yaml.SafeDumper):
        pass

    # Multi-line strings (scripts, goals) as readable `|` blocks.
    _Dumper.add_representer(str, lambda d, s: d.represent_scalar(
        "tag:yaml.org,2002:str", s, style="|" if "\n" in s else None))


def _tail(text: str, n: int) -> str:
    return text if len(text) <= n else f"[… {len(text) - n} earlier chars]\n" + text[-n:]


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
                     "and capture any reusable learning from this session with create_skill. A success or "
                     "partial report is checked by an independent verifier against the task answers."),
     "parameters": {"type": "object", "properties": {
         "status": _s("Outcome.", enum=["success", "partial", "failed"]),
         "summary": _s("Markdown report: what ran, results, where outputs are, follow-ups.")},
         "required": ["status", "summary"]}},
]


class Toolbox:
    def __init__(self, session: Session, ax: AX, spinner=None):
        self.s = session
        self.ax = ax
        self.skills = SkillStore(session.root)
        self.spinner = spinner  # ui.Spinner, or None when not on a TTY
        self._reflected = False
        self._last_states: dict[tuple[str, str], str] = {}
        # While a turn's tool calls run, delegate only creates tasks; the orchestrator then calls
        # end_turn() to start them all at once. Notes from that go out with the next wait/task_results.
        self.deferred = False
        self._notes: list[str] = []

    @property
    def cfg(self):
        return self.s.state.config

    def call(self, name: str, args: dict) -> dict:
        fn = getattr(self, f"t_{name}", None)
        if fn is None:
            return {"error": f"unknown tool {name}"}
        try:
            out = fn(**args)
        except (Finish, Pause):
            raise
        except TypeError as e:
            return {"error": f"bad arguments: {e}"}
        except Exception as e:  # report tool failures to the model rather than crash
            return {"error": f"{type(e).__name__}: {e}"}
        if isinstance(out, dict):
            return out
        limit = MAX_DOC_CHARS if name == "read_skill" else MAX_RESULT_CHARS
        return {"output": self._clip(name, str(out), limit)}

    def _clip(self, label: str, text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        p = self.s.save_output(label, text)
        half = limit // 2
        return f"{text[:half]}\n... [{len(text) - limit} chars elided; full output in {p}] ...\n{text[-half:]}"

    def _guard(self, kind: str, name: str, atespace: str | None):
        a = atespace or self.cfg.atespace
        if not self.cfg.allow_foreign and not self.s.owns(kind, name, a):
            raise PermissionError(f"{kind} {a}/{name} was not created by this session; refusing to mutate it")
        return a

    # ---- read ------------------------------------------------------------
    def _task_states(self) -> dict[tuple[str, str], str]:
        """(atespace, name) -> STATE column, for tasks this session owns."""
        states = {}
        for a in sorted({r["atespace"] for r in self.s.owned("task")}):
            res = self.ax.list("task", a)
            rows = [l.split() for l in res.out.splitlines() if l.strip()]
            if not res.ok or not rows or "NAME" not in rows[0]:
                continue
            hdr = rows[0]
            si = hdr.index("STATE") if "STATE" in hdr else None
            for row in rows[1:]:
                if self.s.owns("task", row[0], a):
                    states[(a, row[0])] = row[si] if si is not None and si < len(row) else "?"
        self._record_transitions(states)
        return states

    def _record_transitions(self, states: dict[tuple[str, str], str]):
        """Emit a task_state event for every owned task whose state changed since we last looked."""
        owned = {(r["atespace"], r["name"]) for r in self.s.owned("task")}
        for k in owned | set(self._last_states):
            new = states.get(k, "gone" if k in self._last_states else None)
            old = self._last_states.get(k)
            if new and new != old:
                self.s.event("task_state", task=k[1], atespace=k[0], old=old, new=new)
        self._last_states = {k: v for k, v in states.items()}

    # ---- mutate ----------------------------------------------------------
    def _apply(self, manifest_yaml: str, purpose: str):
        docs, text = self._prepare_manifest(manifest_yaml)
        path = self.s.save_manifest(purpose, text)
        res = self.ax.apply(str(path))
        if res.ok:
            for d in docs:
                self.s.own(d["kind"], d["name"], d["atespace"])
        self.s.event("apply", manifest=str(path), ok=res.ok, resources=docs)
        if res.ok and any(d["kind"] == "task" for d in docs):
            self._task_states()
        return path, res

    def _prepare_manifest(self, text: str) -> tuple[list[dict], str]:
        if yaml is None:
            names = re.findall(r"kind:\s*(\w+)[\s\S]*?name:\s*([\w-]+)", text)
            return [{"kind": k.lower(), "name": n, "atespace": self.cfg.atespace} for k, n in names], text
        objs = [o for o in yaml.safe_load_all(text) if o]
        if not objs:
            raise ValueError("manifest is empty")
        docs = []
        for o in objs:
            kind = str(o.get("kind", "")).lower()
            if kind not in KINDS:
                raise ValueError(f"unsupported kind {o.get('kind')!r}; expected one of {KINDS}")
            md = o.setdefault("metadata", {})
            name = md.get("name", "")
            if not NAME_RE.match(name):
                raise ValueError(f"{kind} name {name!r} must be a lowercase RFC 1123 label (<=63 chars)")
            md.setdefault("atespace", self.cfg.atespace)
            md.setdefault("labels", {})[SESSION_LABEL] = self.s.state.id
            o.setdefault("apiVersion", "ax.io/v1alpha1")
            if kind == "task":
                spec = o.setdefault("spec", {})
                spec["sessionId"] = self.s.state.id
                if self.cfg.debug_tasks:
                    spec.setdefault("debug", True)
                img = (spec.get("profile") or {}).get("image")
                if img and "@sha256:" not in img:
                    raise ValueError(f"task {name}: image {img!r} must be pinned by digest (…@sha256:…)")
            docs.append({"kind": kind, "name": name, "atespace": md["atespace"]})
        return docs, yaml.dump_all(objs, Dumper=_Dumper, sort_keys=False)

    def t_resume_task(self, name, atespace=None, timeout_s=600):
        name = self._task_name(name, atespace)
        d = self.s.state.delegated
        rec = d.get(name)
        if rec and rec["status"] == "waiting":
            return {"error": f"task {name} is {describe_task(d, name, self.cfg.max_live_tasks)}; "
                             "it starts by itself once they succeed"}
        if rec and rec["status"] == "queued":
            rec.pop("next_try", None)  # retry the start now
            self._pump()
            return f"task {name}: {describe_task(d, name, self.cfg.max_live_tasks)}"
        a = self._guard("task", name, atespace)
        if err := self._at_capacity(a, name):
            return {"error": err}
        res = self.ax.resume(name, a, timeout=min(int(timeout_s), 1800))
        self._task_states()  # surface the transition
        if res.ok and rec and rec["status"] in ("created", "suspended", "failed-to-start"):
            rec["status"] = "running"
            rec.pop("reason", None)
            self.s.save()
            self.s.event("task_started", task=name, attempts=rec.get("attempts", 0))
        return res.render()

    def _task_name(self, name: str, atespace=None) -> str:
        """Accept a task name with or without the session prefix."""
        a, d = atespace or self.cfg.atespace, self.s.state.delegated
        if name in d or self.s.owns("task", name, a):
            return name
        return self._named(name) if self._named(name) in d or self.s.owns("task", self._named(name), a) else name

    def _at_capacity(self, atespace: str, name: str) -> str | None:
        live = [k for k, v in self._task_states().items() if v.lower().removeprefix("task_state_") in LIVE_STATES]
        if (atespace, name) not in live and len(live) >= self.cfg.max_live_tasks:
            return (f"live-task limit reached ({len(live)}/{self.cfg.max_live_tasks}): "
                    f"{', '.join(n for _, n in live)}. Wait for tasks to finish (finished "
                    f"ones are suspended for you), or suspend_task some.")
        return None

    # ---- delegation ------------------------------------------------------
    def _named(self, name: str) -> str:
        name = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
        p = self.s.name_prefix
        return (name if name.startswith(p + "-") else f"{p}-{name}")[:63].rstrip("-")

    def _profile(self, image, cpu, memory) -> dict:
        return agents.profile(image or self.cfg.agent_image or agents.DEFAULT_AGENT_IMAGE,
                              cpu or agents.DEFAULT_AGENT_CPU, memory or agents.DEFAULT_AGENT_MEMORY)

    def _agent_gateway(self) -> str:
        """The Gateway agent tasks bind: the configured one, or the session's own (created once)."""
        if self.cfg.agent_gateway or agents.DEFAULT_GATEWAY:
            return self.cfg.agent_gateway or agents.DEFAULT_GATEWAY
        name = f"{self.s.name_prefix}-agents-gw"
        if not self.s.owns("gateway", name, self.cfg.atespace):
            m = agents.gateway_manifest(name, self.cfg.atespace,
                                        self.cfg.credential_uri or agents.DEFAULT_CREDENTIAL_URI, agents.DEFAULT_EGRESS)
            _, res = self._apply(_dump(m), "agent gateway")
            if not res.ok:
                raise RuntimeError("could not create the agent Gateway:\n" + res.render())
        return name

    def t_create_workspace(self, name, git_repos=None, setup_commands=None, files=None, image=None, cpu=None,
                           memory=None):
        name = self._named(name)
        m = agents.workspace_manifest(
            name, self.cfg.atespace, self._profile(image, cpu, memory),
            self._agent_gateway() if (git_repos or setup_commands) else None,
            [{"repo": r, "depth": 1} for r in git_repos or []], files, setup_commands)
        path, res = self._apply(_dump(m), f"workspace {name}")
        return f"workspace {name}: {'created' if res.ok else 'FAILED'}\n" + res.render()

    def t_delegate(self, name, goal, after=None, workspace=None, command=None, image=None, cpu=None, memory=None,
                   config_json=None):
        name, a, d = self._named(name), self.cfg.atespace, self.s.state.delegated
        if name in d:
            return {"error": f"task {name} already exists ({d[name]['status']}); tasks are immutable, use a new name"}
        deps = []
        for dep in after or []:
            n = dep if dep in d else self._named(dep)
            if n not in d:
                return {"error": f"after: {dep!r} is not a delegated task; delegate it first"}
            deps.append(n)
        if workspace and not self.s.owns("workspace", workspace, a) and self.s.owns("workspace", self._named(workspace), a):
            workspace = self._named(workspace)
        config = json.loads(config_json) if config_json else None
        d[name] = {"atespace": a, "goal": goal, "status": "waiting" if deps else "queued", "output": None,
                   "after": deps, "created": time.time(), "attempts": 0,
                   "spec": {"workspace": workspace, "command": command, "image": image, "cpu": cpu,
                            "memory": memory, "config": config}}
        if not deps and (err := self._create(name)):
            del d[name]
            return {"error": err}
        self.s.save()
        self.s.event("delegated", task=name, goal=goal, workspace=workspace, command=command, after=deps)
        if self.deferred:
            state = "waiting for " + ", ".join(deps) if deps else "queued; it starts as soon as this turn's calls are done"
        else:
            self._pump()
            state = describe_task(d, name, self.cfg.max_live_tasks)
        return f"task {name}: {state}. Collect it with wait / task_results."

    def end_turn(self):
        """Start what this turn delegated, in one parallel batch."""
        self.deferred = False
        self._notes += self._pump()

    def _take_notes(self) -> list[str]:
        notes, self._notes = self._notes, []
        return notes

    # ---- scheduling ------------------------------------------------------
    def _create(self, name: str) -> str | None:
        """Apply a delegated task's manifest (it starts Suspended). Returns an error, or None."""
        rec = self.s.state.delegated[name]
        sp = rec.get("spec") or {}
        ws, image, cpu, memory = sp.get("workspace"), sp.get("image"), sp.get("cpu"), sp.get("memory")
        # Bound to a Workspace without overrides, the task inherits its profile and starts warm.
        prof = None if ws and not (image or cpu or memory) else self._profile(image, cpu, memory)
        goal = rec["goal"] + self._inputs(rec.get("after") or [])
        m = agents.task_manifest(name, rec["atespace"], goal, prof=prof, workspace=ws, gateway=self._agent_gateway(),
                                 command=sp.get("command"), config=sp.get("config"))
        path, res = self._apply(_dump(m), f"task {name}")
        if not res.ok:
            return f"apply failed for task {name}:\n{res.render()}"
        rec["manifest"], rec["queued_at"] = str(path), time.time()
        return None

    def _inputs(self, deps: list[str]) -> str:
        """Upstream answers, appended to a dependent task's brief."""
        if not deps:
            return ""
        parts = ["\n\n## Inputs from earlier tasks\nThese tasks ran before yours; their final answers follow."]
        for n in deps:
            p = self.s.state.delegated[n].get("output")
            text = Path(p).read_text().strip() if p and Path(p).exists() else ""
            if len(text) > MAX_INPUT_CHARS:
                text = text[:MAX_INPUT_CHARS] + f"\n…[{len(text) - MAX_INPUT_CHARS} more chars clipped]"
            parts.append(f"### {n}\n{text or '(empty answer)'}")
        return "\n\n".join(parts)

    def _pump(self) -> list[str]:
        """Advance the schedule: release waiting tasks whose inputs are done, start queued ones while
        slots and cluster capacity allow. Returns notes on tasks that ended without running."""
        d, notable, touched = self.s.state.delegated, [], False
        changed = True
        while changed:  # releases and skips cascade along chains
            changed = False
            for name, rec in d.items():
                if rec["status"] != "waiting":
                    continue
                deps = rec.get("after") or []
                bad = [n for n in deps if d[n]["status"] in BLOCKED + ("suspended",) or
                       (d[n]["status"].startswith("done:") and d[n]["status"] != "done:0")]
                if bad:
                    rec["status"], rec["reason"] = "skipped", f"upstream {', '.join(bad)} did not succeed"
                    self.s.event("skipped", task=name, reason=rec["reason"])
                elif all(d[n]["status"] == "done:0" for n in deps):
                    if err := self._create(name):
                        rec["status"], rec["reason"] = "failed-to-start", err
                        self.s.event("start_failed", task=name, error=err)
                    else:
                        rec["status"] = "queued"
                        self.s.event("released", task=name, after=deps)
                else:
                    continue
                if rec["status"] in BLOCKED:
                    notable.append(f"## {name}: {describe_task(d, name, self.cfg.max_live_tasks)}")
                changed = touched = True

        now = time.time()
        running = sum(1 for r in d.values() if r["status"] == "running")
        ready = [n for n, r in d.items() if r["status"] == "queued" and r.get("next_try", 0) <= now]
        ready = ready[:max(0, self.cfg.max_live_tasks - running)]  # oldest first
        results = _parallel(lambda n: self.ax.resume(n, d[n]["atespace"], timeout=600), ready)
        for name, res in zip(ready, results):
            rec = d[name]
            rec["attempts"] = rec.get("attempts", 0) + 1
            touched = True
            if res.ok:
                rec["status"], rec["started"] = "running", time.time()
                rec.pop("next_try", None)
                rec.pop("reason", None)
                self.s.event("task_started", task=name, attempts=rec["attempts"],
                             queued_s=round(rec["started"] - rec.get("queued_at", rec["started"])))
            elif any(m in res.out for m in CAPACITY_ERRORS):
                delay = RETRY_S[min(rec["attempts"], len(RETRY_S)) - 1]
                rec["next_try"], rec["reason"] = time.time() + delay, "cluster full"
                if rec["attempts"] == 1:
                    self.s.event("queued", task=name, reason="cluster full", retry_s=delay)
            else:
                rec["status"], rec["reason"] = "failed-to-start", _tail(res.render(), 1500)
                self.s.event("start_failed", task=name, error=rec["reason"])
                notable.append(f"## {name}: failed to start\n{rec['reason']}")
        if touched:
            self.s.save()
            if self.s.owned("task"):
                self._task_states()  # surface the transitions
        return notable

    def t_task_results(self, names=None, tail_chars=4000):
        d = self.s.state.delegated
        if names:
            names = [n if n in d else self._named(n) for n in names]
        else:
            names = self._running_delegated()
        pending = [n for n in names if d.get(n, {}).get("status") in ("waiting", "queued")]
        reports = self._take_notes() + self._collect([n for n in names if n not in pending], int(tail_chars))
        reports += [f"## {n}: {describe_task(d, n, self.cfg.max_live_tasks)}" for n in pending]
        reports += self._pump()
        if not reports:
            return "no delegated task is running. All tasks:\n" + self._delegated_table()
        return "\n\n".join(reports) + "\n\nAll tasks:\n" + self._delegated_table()

    def _collect(self, names: list[str], tail: int) -> list[str]:
        """Check delegated tasks in parallel; record, save and free the finished ones. Returns report blocks."""
        d = self.s.state.delegated
        check = [n for n in names if n in d and not (d[n]["status"].startswith("done") and d[n].get("output"))]
        fetched = dict(zip(check, _parallel(
            lambda n: self.ax.ssh(n, agents.COLLECT_CMD % {"tail": 200_000}, d[n]["atespace"], timeout=60), check)))
        reports, finished, states = [], [], None
        for name in names:
            rec = d.get(name)
            if rec is None:
                reports.append(f"## {name}\nnot a delegated task of this session")
                continue
            if name not in fetched:
                reports.append(f"## {name}: {rec['status']}\n{_tail(Path(rec['output']).read_text(), tail)}")
                continue
            res = fetched[name]
            status, output = agents.parse_collect(res.out) if res.ok else ("unknown", "")
            if status == "unknown":
                states = states if states is not None else self._task_states()
                state = states.get((rec["atespace"], name), "gone")
                reports.append(f"## {name}: could not read status (task state: {state})\n{_tail(res.out, 1500)}")
                continue
            if status == "running":
                reports.append(f"## {name}: running")
                continue
            rec["status"] = status
            p = self.s.root / "outputs" / "tasks" / f"{name}.md"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(output)
            rec["output"] = str(p)
            self.s.event("task_done", task=name, status=status, output=str(p), chars=len(output))
            finished.append(name)
            reports.append(f"## {name}: {status} (task suspended; full answer in {p})\n"
                           f"{_tail(output, tail) or '(no output)'}")
        if finished:
            self.s.save()
            _parallel(lambda n: self.ax.suspend(n, d[n]["atespace"]), finished)  # free the slots
            self._task_states()
        return reports

    def _running_delegated(self) -> list[str]:
        return [n for n, v in self.s.state.delegated.items() if v["status"] == "running"]

    def _delegated_table(self) -> str:
        d = self.s.state.delegated
        return "\n".join(f"- {n}: {describe_task(d, n, self.cfg.max_live_tasks)}" for n in d) or "(none)"

    def t_suspend_task(self, name, atespace=None):
        name = self._task_name(name, atespace)
        rec = self.s.state.delegated.get(name)
        if rec and rec["status"] in ("waiting", "queued"):
            rec["status"], rec["reason"] = "cancelled", "cancelled before it started"
            rec.pop("next_try", None)
            self.s.save()
            self.s.event("cancelled", task=name)
            skipped = self._pump()  # tasks waiting on it are skipped
            return f"task {name} cancelled (it had not started)" + "".join(f"\n{s}" for s in skipped)
        res = self.ax.suspend(name, self._guard("task", name, atespace))
        if res.ok and rec and rec["status"] == "running":
            rec["status"] = "suspended"
            self.s.save()
        self._task_states()
        notes = self._pump()  # a slot may have freed up; tasks waiting on it are skipped
        return res.render() + "".join(f"\n{s}" for s in notes)

    # ---- control ---------------------------------------------------------
    def t_wait(self, seconds, reason):
        seconds = max(1, min(int(seconds), MAX_WAIT_S))
        d = self.s.state.delegated
        events = self._take_notes() + self._pump()
        if not events and not any(r["status"] in PENDING for r in d.values()):
            return "nothing to wait for: no delegated task is running, queued or waiting.\n\nAll tasks:\n" + \
                self._delegated_table()
        start = time.time()
        ctx = self.spinner(f"waiting: {reason}", total=seconds) if self.spinner else _Null()
        poll = min(WAIT_POLL_MIN_S, WAIT_POLL_S)
        with ctx:
            while not events and (left := seconds - (time.time() - start)) > 0:
                time.sleep(min(poll, left))
                poll = min(poll * 1.5, WAIT_POLL_S)
                # Delegated agents finish while their task stays Running, so look at their status files.
                events = [r for r in self._collect(self._running_delegated(), 2000) if not r.endswith(": running")]
                events += self._pump()  # start what the finished tasks unblocked or freed room for
        waited = round(time.time() - start)
        out = f"waited {waited}s" + (" (returned early)" if events else "") + ".\n\nAll tasks:\n" + \
            self._delegated_table()
        if events:
            out += "\n\n" + "\n\n".join(events)
        return out

    def t_update_notes(self, content):
        old = self.s.notes
        self.s.set_notes(content)
        diff = [l for l in difflib.unified_diff(old.splitlines(), content.splitlines(), lineterm="", n=0)
                if l[:1] in "+-" and not l.startswith(("+++", "---"))]
        self.s.event("notes", first=not old.strip(), content=content, diff=diff)
        return "notes updated"

    def t_create_skill(self, name, description, content):
        sk = self.skills.write(name, description, content)
        self.s.event("skill_created", name=sk.name, description=sk.description, path=str(sk.path))
        return f"skill saved to {sk.path}"

    def t_read_skill(self, name):
        sk = self.skills.get(name)
        if not sk:
            return {"error": f"no skill {name!r}. Available:\n{self.skills.catalog()}"}
        return f"# {sk.name}\n{sk.description}\n\n{sk.body}"

    def t_ask_user(self, question):
        self.s.event("ask_user", question=question)
        if self.cfg.interactive and sys.stdin.isatty():
            answer = input("  > ").strip()  # the question itself is rendered from the ask_user event
            self.s.event("user_answer", answer=answer)
            return f"user answered: {answer}"
        raise Pause(question)

    def t_finish(self, status, summary):
        session_skills = [s for s in self.skills.all() if s.scope == "session"]
        if not session_skills and not self._reflected:
            self._reflected = True
            return ("Not finished yet. Reflect once before ending: did this session teach anything reusable "
                    "(a working manifest template, a failure and its fix, a polling/verification recipe, "
                    "missing info you had to ask for)? If so, save it with create_skill, then call finish "
                    "again. If nothing is worth keeping, call finish again now.")
        raise Finish(status, summary)
