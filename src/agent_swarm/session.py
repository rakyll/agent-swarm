"""Per-session state on disk under ./sessions/<session-id>/.

Layout:
  session.json    config, status, owned AX resources, counters
  goal.md         the original goal
  history.json    Gemini conversation (resumable)
  events.jsonl    append-only log of every turn, tool call and result
  notes.md        the orchestrator's durable scratchpad (survives compaction)
  manifests/      every manifest applied, numbered
  outputs/        full tool outputs that were truncated in the conversation, and
                  outputs/tasks/<task>.md: the answer of each delegated agent task
  skills/<name>/SKILL.md   skills generated during this session
  summary.md      final report written by finish()
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

SESSIONS_ROOT = Path(os.environ.get("SWARM_SESSIONS_DIR", "sessions"))


def new_session_id(goal: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", goal.lower()).strip("-")[:24].strip("-") or "session"
    return f"{time.strftime('%Y%m%d')}-{slug}-{secrets.token_hex(2)}"


@dataclass
class Config:
    atespace: str = "default"
    models: list[str] = field(default_factory=list)
    thinking: str = "low"        # orchestrator thinking level: low (fastest), medium or high
    max_turns: int = 60
    max_live_tasks: int = 10
    dry_run: bool = False
    debug_tasks: bool = True     # inject spec.debug: true so the orchestrator can `ax ssh`
    allow_foreign: bool = False  # allow mutating AX resources this session did not create
    interactive: bool = True     # ask_user prompts on the TTY instead of pausing
    # Agent tasks (delegate tool); empty means the defaults in agents.py.
    agent_image: str = ""
    agent_gateway: str = ""      # existing Gateway to bind; empty: the session creates one
    credential_uri: str = ""     # Gemini key for the session's Gateway


@dataclass
class State:
    id: str
    goal: str
    created: float
    status: str = "active"  # active | waiting_for_user | finished | failed | stopped
    turns: int = 0
    resources: list[dict] = field(default_factory=list)  # {kind, name, atespace}
    pending_question: str | None = None
    result: str | None = None
    config: Config = field(default_factory=Config)
    # Delegated agent tasks: name -> {atespace, goal, status: running|done:<code>, output}
    delegated: dict = field(default_factory=dict)


def _known(cls, d: dict) -> dict:
    """Drop keys a dataclass no longer has, so sessions saved by older versions still load."""
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in d.items() if k in names}


class Session:
    def __init__(self, root: Path, state: State):
        self.root = root
        self.state = state
        self.listeners: list = []  # called with every event record (live rendering)

    # ---- lifecycle -------------------------------------------------------
    @classmethod
    def create(cls, goal: str, config: Config, session_id: str | None = None, listeners=()) -> "Session":
        sid = session_id or new_session_id(goal)
        root = SESSIONS_ROOT / sid
        if root.exists():
            raise FileExistsError(f"session {sid} already exists")
        for d in ("manifests", "outputs", "skills"):
            (root / d).mkdir(parents=True, exist_ok=True)
        (root / "goal.md").write_text(goal.strip() + "\n")
        (root / "notes.md").write_text("")
        s = cls(root, State(id=sid, goal=goal, created=time.time(), config=config))
        s.listeners.extend(listeners)
        s.save()
        s.event("session_created", goal=goal, config=asdict(config))
        return s

    @classmethod
    def load(cls, sid: str) -> "Session":
        root = SESSIONS_ROOT / sid
        raw = json.loads((root / "session.json").read_text())
        raw["config"] = Config(**_known(Config, raw.get("config", {})))
        return cls(root, State(**_known(State, raw)))

    @staticmethod
    def list_ids() -> list[str]:
        if not SESSIONS_ROOT.exists():
            return []
        return sorted(p.name for p in SESSIONS_ROOT.iterdir() if (p / "session.json").exists())

    def save(self):
        _atomic_write(self.root / "session.json", json.dumps(asdict(self.state), indent=2))

    @property
    def name_prefix(self) -> str:
        """Short, stable, RFC 1123-safe prefix for AX resource names."""
        h = hashlib.sha1(self.state.id.encode()).hexdigest()[:4]
        return f"sw{h}"

    # ---- conversation ----------------------------------------------------
    def load_history(self) -> list[dict]:
        p = self.root / "history.json"
        return json.loads(p.read_text()) if p.exists() else []

    def save_history(self, history: list[dict]):
        _atomic_write(self.root / "history.json", json.dumps(history))

    # ---- logs ------------------------------------------------------------
    def event(self, kind: str, **data):
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "turn": self.state.turns, "kind": kind, **data}
        with open(self.root / "events.jsonl", "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        for fn in self.listeners:
            fn(rec)

    def next_index(self, sub: str) -> int:
        nums = [int(m.group()) for p in (self.root / sub).iterdir() if (m := re.match(r"\d+", p.name))]
        return max(nums, default=0) + 1

    def save_output(self, label: str, text: str) -> Path:
        p = self.root / "outputs" / f"{self.next_index('outputs'):04d}-{_slug(label)}.txt"
        p.write_text(text)
        return p

    def save_manifest(self, label: str, text: str) -> Path:
        p = self.root / "manifests" / f"{self.next_index('manifests'):03d}-{_slug(label)}.yaml"
        p.write_text(text)
        return p

    def save_task_output(self, task: str, text: str) -> Path:
        """The final answer of a delegated task: outputs/tasks/<task>.md."""
        p = self.root / "outputs" / "tasks" / f"{task}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    # ---- notes -----------------------------------------------------------
    @property
    def notes(self) -> str:
        return (self.root / "notes.md").read_text()

    def set_notes(self, text: str):
        (self.root / "notes.md").write_text(text.rstrip() + "\n")

    # ---- resource ownership ---------------------------------------------
    def own(self, kind: str, name: str, atespace: str):
        rec = _ref(kind, name, atespace)
        if rec not in self.state.resources:
            self.state.resources.append(rec)
            self.save()

    def disown(self, kind: str, name: str, atespace: str):
        rec = _ref(kind, name, atespace)
        if rec in self.state.resources:
            self.state.resources.remove(rec)
            self.save()

    def owns(self, kind: str, name: str, atespace: str) -> bool:
        return _ref(kind, name, atespace) in self.state.resources

    def owned(self, kind: str) -> list[dict]:
        return [r for r in self.state.resources if r["kind"] == kind.lower()]


def _ref(kind: str, name: str, atespace: str) -> dict:
    return {"kind": kind.lower(), "name": name, "atespace": atespace}


def _slug(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-")[:40] or "x"


def _atomic_write(path: Path, text: str):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)
