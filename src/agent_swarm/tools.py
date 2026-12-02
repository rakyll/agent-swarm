"""Implementations of the orchestrator's tools (declared in tool_specs).

Toolbox maps each tool call to a t_<name> method. The work is done by Resources
(this session's AX resources) and Scheduler (the delegated task lifecycle); the
methods here validate arguments, shape results for the model, and record events.
"""

from __future__ import annotations

import contextlib
import difflib
import json
import sys
import time

from . import agents
from .ax import AX
from .resources import Resources
from .scheduler import Scheduler, TaskError
from .session import Session
from .skills import SkillStore
from .tool_specs import DECLARATIONS, MAX_WAIT_S

__all__ = ["DECLARATIONS", "Finish", "Pause", "Toolbox"]

MAX_RESULT_CHARS = 12_000
MAX_DOC_CHARS = 60_000  # skills are reference material; allow more
WAIT_POLL_MIN_S, WAIT_POLL_S = 2, 10  # wait() polls tasks, backing off from 2s to 10s; returns on a change


class Finish(Exception):
    """Raised by the finish tool to end the session."""

    def __init__(self, status: str, summary: str):
        self.status, self.summary = status, summary


class Pause(Exception):
    """Raised when the session must wait for the user."""

    def __init__(self, question: str):
        self.question = question


class Toolbox:
    def __init__(self, session: Session, ax: AX, spinner=None):
        self.s = session
        self.res = Resources(session, ax)
        self.tasks = Scheduler(session, self.res)
        self.skills = SkillStore(session.root)
        self.spinner = spinner  # ui.Spinner, or None when not on a TTY
        self._reflected = False
        # While a turn's tool calls run, delegate only creates tasks; the orchestrator then calls
        # end_turn() to start them all at once. Notes from that go out with the next wait/task_results.
        self.deferred = False
        self._notes: list[str] = []

    @property
    def cfg(self):
        return self.s.state.config

    # ---- dispatch --------------------------------------------------------
    def call(self, name: str, args: dict) -> dict:
        fn = getattr(self, f"t_{name}", None)
        if fn is None:
            return {"error": f"unknown tool {name}"}
        try:
            out = fn(**args)
        except (Finish, Pause):
            raise
        except TaskError as e:
            return {"error": str(e)}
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

    def end_turn(self):
        """Start what this turn delegated, in one parallel batch."""
        self.deferred = False
        self._notes += self.tasks.pump()

    def _take_notes(self) -> list[str]:
        notes, self._notes = self._notes, []
        return notes

    def _with_table(self, text: str) -> str:
        return f"{text}\n\nAll tasks:\n{self.tasks.table()}"

    # ---- tasks -----------------------------------------------------------
    def t_create_workspace(self, name, git_repos=None, setup_commands=None, files=None, image=None, cpu=None,
                           memory=None):
        name = self.res.named(name)
        m = agents.workspace_manifest(
            name, self.cfg.atespace, self.res.profile(image, cpu, memory),
            self.res.agent_gateway() if (git_repos or setup_commands) else None,
            [{"repo": r, "depth": 1} for r in git_repos or []], files, setup_commands)
        _, res = self.res.apply(m, f"workspace {name}")
        return f"workspace {name}: {'created' if res.ok else 'FAILED'}\n" + res.render()

    def t_delegate(self, name, goal, after=None, workspace=None, command=None, image=None, cpu=None, memory=None,
                   config_json=None):
        name = self.res.named(name)
        if workspace:
            workspace = self.res.resolve("workspace", workspace)
        config = json.loads(config_json) if config_json else None
        deps = self.tasks.add(name, goal, after, workspace=workspace, command=command, image=image, cpu=cpu,
                              memory=memory, config=config)
        if self.deferred:
            state = "waiting for " + ", ".join(deps) if deps else "queued; it starts as soon as this turn's calls are done"
        else:
            self.tasks.pump()
            state = self.tasks.describe(name)
        return f"task {name}: {state}. Collect it with wait / task_results."

    def t_task_results(self, names=None, tail_chars=4000):
        d = self.tasks.delegated
        names = [self.tasks.resolve(n) for n in names] if names else self.tasks.running()
        pending = [n for n in names if d.get(n, {}).get("status") in ("waiting", "queued")]
        reports = self._take_notes() + self.tasks.collect([n for n in names if n not in pending], int(tail_chars))
        reports += [f"## {n}: {self.tasks.describe(n)}" for n in pending]
        reports += self.tasks.pump()
        return self._with_table("\n\n".join(reports) if reports else "no delegated task is running.")

    def t_resume_task(self, name, atespace=None, timeout_s=600):
        return self.tasks.resume(name, atespace, timeout_s)

    def t_suspend_task(self, name, atespace=None):
        return self.tasks.suspend(name, atespace)

    def t_wait(self, seconds, reason):
        seconds = max(1, min(int(seconds), MAX_WAIT_S))
        events = self._take_notes() + self.tasks.pump()
        if not events and not self.tasks.has_pending():
            return self._with_table("nothing to wait for: no delegated task is running, queued or waiting.")
        start = time.time()
        spin = self.spinner(f"waiting: {reason}", total=seconds) if self.spinner else contextlib.nullcontext()
        poll = min(WAIT_POLL_MIN_S, WAIT_POLL_S)
        with spin:
            while not events and (left := seconds - (time.time() - start)) > 0:
                time.sleep(min(poll, left))
                poll = min(poll * 1.5, WAIT_POLL_S)
                # Delegated agents finish while their task stays Running, so look at their status files.
                events = [r for r in self.tasks.collect(self.tasks.running(), 2000) if not r.endswith(": running")]
                events += self.tasks.pump()  # start what the finished tasks unblocked or freed room for
        waited = round(time.time() - start)
        out = self._with_table(f"waited {waited}s" + (" (returned early)" if events else "") + ".")
        return out + "\n\n" + "\n\n".join(events) if events else out

    # ---- notes and skills ------------------------------------------------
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

    # ---- control ---------------------------------------------------------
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
