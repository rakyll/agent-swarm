"""The lifecycle of delegated tasks: dependencies, admission, starts, collection.

Task lifecycle (state.delegated[name]["status"]):
  waiting (on `after` tasks; not created yet) -> queued (created, not started) -> running -> done:<code>
  ending early as skipped (an upstream task failed), cancelled, suspended or failed-to-start.

Admission is the harness's job, not the model's: queued tasks start while there are free slots
under the live-task limit and the cluster has room, retrying with backoff when it is full.
"""

from __future__ import annotations

import time
from pathlib import Path

from . import agents
from .resources import Resources
from .session import Session
from .util import parallel, tail

PENDING = ("waiting", "queued", "running")
BLOCKED = ("skipped", "cancelled", "failed-to-start")
CAPACITY_ERRORS = ("RESOURCE_EXHAUSTED", "ResourceExhausted", "no worker has room")
RETRY_S = (15, 30, 60, 120)  # backoff between start attempts while the cluster is full
MAX_INPUT_CHARS = 8_000      # of each upstream answer appended to a dependent task's brief
START_TIMEOUT_S = 600
MAX_RESUME_TIMEOUT_S = 1800
COLLECT_TAIL_CHARS = 200_000


class TaskError(Exception):
    """A request the model can fix (bad name, dependency, state); reported to it verbatim."""


def describe_task(delegated: dict, name: str, max_live: int) -> str:
    """One-line status of a delegated task, for the task table and the system prompt."""
    rec, now = delegated[name], time.time()
    s = rec["status"]
    if s == "waiting":
        return f"waiting for {', '.join(n for n in rec.get('after', []) if not _succeeded(delegated[n]))}"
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


def _succeeded(rec: dict) -> bool:
    return rec["status"] == "done:0"


def _failed(rec: dict) -> bool:
    s = rec["status"]
    return s in BLOCKED + ("suspended",) or (s.startswith("done:") and s != "done:0")


class Scheduler:
    def __init__(self, session: Session, resources: Resources):
        self.s = session
        self.res = resources
        self._freed = 0  # workers freed since the last start round (see _room_freed)

    @property
    def delegated(self) -> dict:
        return self.s.state.delegated

    @property
    def max_live(self) -> int:
        return self.s.state.config.max_live_tasks

    # ---- queries ---------------------------------------------------------
    def resolve(self, name: str, atespace: str | None = None) -> str:
        return self.res.resolve("task", name, atespace, known=self.delegated)

    def describe(self, name: str) -> str:
        return describe_task(self.delegated, name, self.max_live)

    def table(self) -> str:
        return "\n".join(f"- {n}: {self.describe(n)}" for n in self.delegated) or "(none)"

    def running(self) -> list[str]:
        return [n for n, v in self.delegated.items() if v["status"] == "running"]

    def has_pending(self) -> bool:
        return any(r["status"] in PENDING for r in self.delegated.values())

    # ---- delegation ------------------------------------------------------
    def add(self, name: str, goal: str, after=None, **spec) -> list[str]:
        """Record a delegated task, and create it unless it waits on others. Returns its dependencies.

        spec: workspace, command, image, cpu, memory, config (see _create).
        """
        d = self.delegated
        if name in d:
            raise TaskError(f"task {name} already exists ({d[name]['status']}); tasks are immutable, use a new name")
        deps = []
        for dep in after or []:
            n = self.resolve(dep)
            if n not in d:
                raise TaskError(f"after: {dep!r} is not a delegated task; delegate it first")
            deps.append(n)
        d[name] = {"atespace": self.s.state.config.atespace, "goal": goal,
                   "status": "waiting" if deps else "queued", "output": None,
                   "after": deps, "created": time.time(), "attempts": 0, "spec": spec}
        if not deps and (err := self._create(name)):
            del d[name]
            raise TaskError(err)
        self.s.save()
        self.s.event("delegated", task=name, goal=goal, workspace=spec.get("workspace"),
                     command=spec.get("command"), after=deps)
        return deps

    def _create(self, name: str) -> str | None:
        """Apply a delegated task's manifest (it starts Suspended). Returns an error, or None."""
        rec = self.delegated[name]
        sp = rec.get("spec") or {}
        ws, image, cpu, memory = sp.get("workspace"), sp.get("image"), sp.get("cpu"), sp.get("memory")
        # Bound to a Workspace without overrides, the task inherits its profile and starts warm.
        prof = None if ws and not (image or cpu or memory) else self.res.profile(image, cpu, memory)
        goal = rec["goal"] + self._inputs(rec.get("after") or [])
        m = agents.task_manifest(name, rec["atespace"], goal, prof=prof, workspace=ws,
                                 gateway=self.res.agent_gateway(), command=sp.get("command"),
                                 config=sp.get("config"))
        path, res = self.res.apply(m, f"task {name}")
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
            p = self.delegated[n].get("output")
            text = Path(p).read_text().strip() if p and Path(p).exists() else ""
            if len(text) > MAX_INPUT_CHARS:
                text = text[:MAX_INPUT_CHARS] + f"\n…[{len(text) - MAX_INPUT_CHARS} more chars clipped]"
            parts.append(f"### {n}\n{text or '(empty answer)'}")
        return "\n\n".join(parts)

    # ---- scheduling ------------------------------------------------------
    def pump(self) -> list[str]:
        """Advance the schedule: release waiting tasks whose inputs are done, start queued ones while
        slots and cluster capacity allow. Returns notes on tasks that ended without running."""
        notes: list[str] = []
        touched = self._release_waiting(notes)
        touched = self._start_ready(notes) or touched
        if touched:
            self.s.save()
            if self.s.owned("task"):
                self.res.task_states()  # surface the transitions
        return notes

    def _release_waiting(self, notes: list[str]) -> bool:
        """Create waiting tasks whose inputs all succeeded; skip those with a failed input."""
        d, touched, changed = self.delegated, False, True
        while changed:  # releases and skips cascade along chains
            changed = False
            for name, rec in d.items():
                if rec["status"] != "waiting":
                    continue
                deps = rec.get("after") or []
                if bad := [n for n in deps if _failed(d[n])]:
                    rec["status"], rec["reason"] = "skipped", f"upstream {', '.join(bad)} did not succeed"
                    self.s.event("skipped", task=name, reason=rec["reason"])
                elif all(_succeeded(d[n]) for n in deps):
                    if err := self._create(name):
                        rec["status"], rec["reason"] = "failed-to-start", err
                        self.s.event("start_failed", task=name, error=err)
                    else:
                        rec["status"] = "queued"
                        self.s.event("released", task=name, after=deps)
                else:
                    continue
                if rec["status"] in BLOCKED:
                    notes.append(f"## {name}: {self.describe(name)}")
                changed = touched = True
        return touched

    def _start_ready(self, notes: list[str]) -> bool:
        """Resume queued tasks in parallel, oldest first, up to the free slots: those due (never tried,
        or past their cluster-full backoff), plus one backing-off task per worker freed since the last
        round that the due ones did not take."""
        d, now = self.delegated, time.time()
        queued = [n for n, r in d.items() if r["status"] == "queued"]
        due = {n for n in queued if d[n].get("next_try", 0) <= now}
        early = set([n for n in queued if n not in due][:max(0, self._freed - len(due))])
        self._freed = 0
        free = max(0, self.max_live - len(self.running()))
        ready = [n for n in queued if n in due or n in early][:free]
        results = parallel(lambda n: self.res.ax.resume(n, d[n]["atespace"], timeout=START_TIMEOUT_S), ready)
        for name, res in zip(ready, results):
            rec = d[name]
            rec["attempts"] = rec.get("attempts", 0) + 1
            if res.ok:
                started = time.time()
                self._mark_running(name, queued_s=round(started - rec.get("queued_at", started)))
            elif any(m in res.out for m in CAPACITY_ERRORS):
                delay = RETRY_S[min(rec["attempts"], len(RETRY_S)) - 1]
                rec["next_try"], rec["reason"] = time.time() + delay, "cluster full"
                if rec["attempts"] == 1:
                    self.s.event("queued", task=name, reason="cluster full", retry_s=delay)
            else:
                rec["status"], rec["reason"] = "failed-to-start", tail(res.render(), 1500)
                self.s.event("start_failed", task=name, error=rec["reason"])
                notes.append(f"## {name}: failed to start\n{rec['reason']}")
        return bool(ready)

    def _mark_running(self, name: str, **event):
        rec = self.delegated[name]
        rec["status"], rec["started"] = "running", time.time()
        rec.pop("next_try", None)
        rec.pop("reason", None)
        self.s.save()
        self.s.event("task_started", task=name, attempts=rec.get("attempts", 0), **event)

    # ---- collection ------------------------------------------------------
    def collect(self, names: list[str], tail_chars: int) -> list[str]:
        """Check delegated tasks in parallel; record, save and free the finished ones. Returns report blocks."""
        d = self.delegated
        check = [n for n in names if n in d and not (d[n]["status"].startswith("done") and d[n].get("output"))]
        fetched = dict(zip(check, parallel(
            lambda n: self.res.ax.ssh(n, agents.COLLECT_CMD % {"tail": COLLECT_TAIL_CHARS}, d[n]["atespace"],
                                      timeout=60), check)))
        reports, finished, states = [], [], None
        for name in names:
            rec = d.get(name)
            if rec is None:
                reports.append(f"## {name}\nnot a delegated task of this session")
                continue
            if name not in fetched:
                reports.append(f"## {name}: {rec['status']}\n{tail(Path(rec['output']).read_text(), tail_chars)}")
                continue
            res = fetched[name]
            status, output = agents.parse_collect(res.out) if res.ok else ("unknown", "")
            if status == "unknown":
                states = states if states is not None else self.res.task_states()
                state = states.get((rec["atespace"], name), "gone")
                reports.append(f"## {name}: could not read status (task state: {state})\n{tail(res.out, 1500)}")
                continue
            if status == "running":
                reports.append(f"## {name}: running")
                continue
            p = self.s.save_task_output(name, output)
            rec["status"], rec["output"] = status, str(p)
            self.s.event("task_done", task=name, status=status, output=str(p), chars=len(output))
            finished.append(name)
            reports.append(f"## {name}: {status} (task suspended; full answer in {p})\n"
                           f"{tail(output, tail_chars) or '(no output)'}")
        if finished:
            self.s.save()
            parallel(lambda n: self.res.ax.suspend(n, d[n]["atespace"]), finished)  # free the slots
            self._room_freed(len(finished))
            self.res.task_states()
        return reports

    def _room_freed(self, n: int = 1):
        """n workers freed up: the next start round admits up to n cluster-full tasks without waiting
        out their backoff, oldest first (tasks that are due anyway take those slots first)."""
        self._freed += n

    # ---- manual control --------------------------------------------------
    def resume(self, name: str, atespace: str | None = None, timeout_s: int = START_TIMEOUT_S) -> str:
        """Resume a suspended task, or retry a queued task's start now."""
        name = self.resolve(name, atespace)
        rec = self.delegated.get(name)
        if rec and rec["status"] == "waiting":
            raise TaskError(f"task {name} is {self.describe(name)}; it starts by itself once they succeed")
        if rec and rec["status"] == "queued":
            rec.pop("next_try", None)  # retry the start now
            self.pump()
            return f"task {name}: {self.describe(name)}"
        a = self.res.guard("task", name, atespace)
        if err := self.res.at_capacity(a, name):
            raise TaskError(err)
        res = self.res.ax.resume(name, a, timeout=min(int(timeout_s), MAX_RESUME_TIMEOUT_S))
        self.res.task_states()  # surface the transition
        if res.ok and rec and rec["status"] in ("created", "suspended", "failed-to-start"):
            self._mark_running(name)
        return res.render()

    def suspend(self, name: str, atespace: str | None = None) -> str:
        """Suspend a running task, or cancel one that has not started (skipping its dependents)."""
        name = self.resolve(name, atespace)
        rec = self.delegated.get(name)
        if rec and rec["status"] in ("waiting", "queued"):
            rec["status"], rec["reason"] = "cancelled", "cancelled before it started"
            rec.pop("next_try", None)
            self.s.save()
            self.s.event("cancelled", task=name)
            skipped = self.pump()  # tasks waiting on it are skipped
            return f"task {name} cancelled (it had not started)" + "".join(f"\n{s}" for s in skipped)
        res = self.res.ax.suspend(name, self.res.guard("task", name, atespace))
        if res.ok and rec and rec["status"] == "running":
            rec["status"] = "suspended"
            self._room_freed()
            self.s.save()
        self.res.task_states()
        notes = self.pump()  # a slot may have freed up; tasks waiting on it are skipped
        return res.render() + "".join(f"\n{s}" for s in notes)
