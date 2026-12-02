"""This session's view of AX: naming, ownership guards, applying manifests, and task states."""

from __future__ import annotations

import itertools
import re

from . import agents, manifests
from .ax import AX, Result, task_state
from .session import Session
from .util import parallel

LIVE_STATES = ("running", "resuming")
CLEANUP_ORDER = ("task", "agent", "workspace", "gateway", "model")  # dependents before what they use


class Resources:
    def __init__(self, session: Session, ax: AX):
        self.s = session
        self.ax = ax
        self._last_states: dict[tuple[str, str], str] = {}

    @property
    def cfg(self):
        return self.s.state.config

    # ---- naming ----------------------------------------------------------
    def named(self, name: str) -> str:
        """A valid resource name carrying the session prefix."""
        name = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
        p = self.s.name_prefix
        return (name if name.startswith(p + "-") else f"{p}-{name}")[:63].rstrip("-")

    def resolve(self, kind: str, name: str, atespace: str | None = None, known=()) -> str:
        """Accept a name with or without the session prefix: whichever is known or owned, else as given."""
        a = atespace or self.cfg.atespace
        for n in (name, self.named(name)):
            if n in known or self.s.owns(kind, n, a):
                return n
        return name

    def guard(self, kind: str, name: str, atespace: str | None = None) -> str:
        """Refuse to mutate what this session did not create (unless allowed). Returns the atespace."""
        a = atespace or self.cfg.atespace
        if not self.cfg.allow_foreign and not self.s.owns(kind, name, a):
            raise PermissionError(f"{kind} {a}/{name} was not created by this session; refusing to mutate it")
        return a

    # ---- apply -----------------------------------------------------------
    def apply(self, manifest: dict, purpose: str):
        """Validate, record (manifests/) and apply a manifest; the session owns what it creates. -> (path, Result)."""
        ref = manifests.prepare(manifest, atespace=self.cfg.atespace, session_id=self.s.state.id,
                                debug_tasks=self.cfg.debug_tasks)
        path = self.s.save_manifest(purpose, manifests.dump(manifest))
        res = self.ax.apply(manifest)
        if res.ok:
            self.s.own(**ref)
        self.s.event("apply", manifest=str(path), ok=res.ok, resources=[ref])
        if res.ok and ref["kind"] == "task":
            self.task_states()
        return path, res

    def profile(self, image: str | None, cpu: str | None, memory: str | None) -> dict:
        return agents.profile(image or self.cfg.agent_image or agents.DEFAULT_AGENT_IMAGE,
                              cpu or agents.DEFAULT_AGENT_CPU, memory or agents.DEFAULT_AGENT_MEMORY)

    def agent_gateway(self) -> str:
        """The Gateway agent tasks bind: the configured one, or the session's own (created once)."""
        if configured := self.cfg.agent_gateway or agents.DEFAULT_GATEWAY:
            return configured
        name = f"{self.s.name_prefix}-agents-gw"
        if not self.s.owns("gateway", name, self.cfg.atespace):
            m = agents.gateway_manifest(name, self.cfg.atespace,
                                        self.cfg.credential_uri or agents.DEFAULT_CREDENTIAL_URI, agents.DEFAULT_EGRESS)
            _, res = self.apply(m, "agent gateway")
            if not res.ok:
                raise RuntimeError("could not create the agent Gateway:\n" + res.render())
        return name

    # ---- task states -----------------------------------------------------
    def task_states(self) -> dict[tuple[str, str], str]:
        """(atespace, name) -> state (Running, Suspended, ...), for tasks this session owns. Emits task_state
        on changes."""
        states = {}
        for a in sorted({r["atespace"] for r in self.s.owned("task")}):
            states.update(self._list_states(a, self.ax.list("task", a)))
        self._record_transitions(states)
        return states

    def _list_states(self, atespace: str, res: Result) -> dict[tuple[str, str], str]:
        if not res.ok:
            return {}
        return {(atespace, t.metadata.name): task_state(t) for t in res.value
                if self.s.owns("task", t.metadata.name, atespace)}

    def _record_transitions(self, states: dict[tuple[str, str], str]):
        """Emit a task_state event for every owned task whose state changed since we last looked."""
        owned = {(r["atespace"], r["name"]) for r in self.s.owned("task")}
        for k in owned | set(self._last_states):
            new = states.get(k, "gone" if k in self._last_states else None)
            old = self._last_states.get(k)
            if new and new != old:
                self.s.event("task_state", task=k[1], atespace=k[0], old=old, new=new)
        self._last_states = dict(states)

    def at_capacity(self, atespace: str, name: str) -> str | None:
        """An error if starting this task would exceed the live-task limit, else None."""
        live = [k for k, v in self.task_states().items() if v.lower() in LIVE_STATES]
        if (atespace, name) not in live and len(live) >= self.cfg.max_live_tasks:
            return (f"live-task limit reached ({len(live)}/{self.cfg.max_live_tasks}): "
                    f"{', '.join(n for _, n in live)}. Wait for tasks to finish (finished "
                    f"ones are suspended for you), or suspend_task some.")
        return None

    # ---- cleanup ---------------------------------------------------------
    def owned_in_cleanup_order(self) -> list[dict]:
        return sorted(self.s.state.resources, key=_cleanup_rank)

    def cleanup(self) -> list[tuple[dict, Result]]:
        """Delete every resource this session owns, dependents before what they use (tasks, then
        workspaces, then gateways), in parallel within a kind. A resource that is already gone counts
        as deleted. Returns (resource, result) pairs and emits a cleanup event."""
        done: list[tuple[dict, Result]] = []
        for _, group in itertools.groupby(self.owned_in_cleanup_order(), key=_cleanup_rank):
            group = list(group)
            results = parallel(lambda r: self.ax.delete(r["kind"], r["name"], r["atespace"]), group)
            for r, res in zip(group, results):
                if _gone(res):
                    self.s.disown(r["kind"], r["name"], r["atespace"])
                done.append((r, res))
        self._last_states = {}
        self.s.event("cleanup", deleted=[_label(r) for r, res in done if _gone(res)],
                     failed=[{"resource": _label(r), "error": res.out} for r, res in done if not _gone(res)],
                     remaining=list(self.s.state.resources))
        return done


def _gone(res: Result) -> bool:
    return res.ok or res.status == "NOT_FOUND"


def _label(r: dict) -> str:
    return f"{r['kind']}/{r['name']}"


def _cleanup_rank(r: dict) -> int:
    return CLEANUP_ORDER.index(r["kind"]) if r["kind"] in CLEANUP_ORDER else len(CLEANUP_ORDER)
