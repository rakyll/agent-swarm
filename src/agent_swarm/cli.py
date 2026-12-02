"""swarm: a Gemini-driven job orchestrator on top of AX."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

from .ax import AX
from .llm import DEFAULT_MODELS
from .orchestrator import Orchestrator
from .session import Config, Session
from .skills import SkillStore, promote
from .tools import describe_task
from .ui import Renderer


def main(argv: list[str] | None = None):
    p = argparse.ArgumentParser(prog="swarm", description=__doc__)
    p.add_argument("-v", "--verbose", action="store_true", help="full tool output and thoughts")
    p.add_argument("-q", "--quiet", action="store_true", help="decisions only: no thoughts, plans or tool output")
    sub = p.add_subparsers(dest="cmd", required=True)

    n = sub.add_parser("new", help="start a new session for a goal")
    n.add_argument("goal", help="goal text, or @path/to/goal.md")
    n.add_argument("--id", help="session id (default: generated)")
    n.add_argument("-a", "--atespace", default="default")
    n.add_argument("--models", help=f"comma-separated fallback chain (default: {','.join(DEFAULT_MODELS)})")
    n.add_argument("--verifier-models", help="fallback chain for the goal verifier (default: same as --models); "
                   "a different provider gives a more independent check")
    n.add_argument("--no-verify", action="store_true", help="finish without checking the report against task answers")
    n.add_argument("--thinking", choices=["low", "medium", "high"], default="low",
                   help="how much the orchestrator thinks per turn; low is fastest")
    n.add_argument("--max-turns", type=int, default=60)
    n.add_argument("--max-live-tasks", type=int, default=10)
    n.add_argument("--dry-run", action="store_true", help="do not execute mutating ax commands")
    n.add_argument("--no-debug-tasks", action="store_true", help="do not inject spec.debug: true into Tasks")
    n.add_argument("--allow-foreign", action="store_true", help="allow mutating resources other sessions created")
    n.add_argument("--non-interactive", action="store_true", help="pause instead of prompting on ask_user")
    n.add_argument("--no-run", action="store_true", help="create the session without running it")
    n.add_argument("--agent-image", default="", help="digest-pinned image for delegated agent tasks "
                   "(default: $SWARM_AGENT_IMAGE or python:3.12-slim with the built-in agent)")
    n.add_argument("--agent-gateway", default="", help="existing Gateway for agent tasks (default: the session "
                   "creates one that injects the Gemini key)")
    n.add_argument("--credential-uri", default="", help="Gemini key for the session's Gateway, "
                   "ate-secret://k8s.io/default/<namespace>/<secret>/<key> (default: $SWARM_GEMINI_CREDENTIAL_URI)")

    r = sub.add_parser("run", help="run or resume a session")
    r.add_argument("id")
    r.add_argument("--more", type=int, help="grant N more turns beyond what has been used")

    s = sub.add_parser("send", help="send a message / answer to a session, then resume it")
    s.add_argument("id")
    s.add_argument("message")
    s.add_argument("--no-run", action="store_true")
    s.add_argument("--more", type=int)

    st = sub.add_parser("status", help="list sessions, or show one")
    st.add_argument("id", nargs="?")

    lg = sub.add_parser("log", help="replay a session's events (same view as a live run)")
    lg.add_argument("id")
    lg.add_argument("-n", type=int, help="only the last N events")
    lg.add_argument("-f", "--follow", action="store_true", help="keep following new events (watch a running session)")
    lg.add_argument("--raw", action="store_true", help="print raw JSON events")

    sk = sub.add_parser("skills", help="list skills visible to a session")
    sk.add_argument("id")

    ps = sub.add_parser("promote-skill", help="copy a session skill into ./skills for all future sessions")
    ps.add_argument("id")
    ps.add_argument("name")

    c = sub.add_parser("cleanup", help="delete every AX resource the session created")
    c.add_argument("id")
    c.add_argument("-y", "--yes", action="store_true")

    a = p.parse_args(argv)
    a.ui = Renderer(verbose=2 if a.verbose else 0 if a.quiet else 1)
    return globals()[f"cmd_{a.cmd.replace('-', '_')}"](a)


def cmd_new(a):
    goal = a.goal
    if goal.startswith("@"):
        goal = open(goal[1:]).read()
    models = _split(a.models or os.environ.get("SWARM_MODELS", ""))
    cfg = Config(atespace=a.atespace, models=models or DEFAULT_MODELS, thinking=a.thinking, max_turns=a.max_turns,
                 max_live_tasks=a.max_live_tasks, dry_run=a.dry_run, debug_tasks=not a.no_debug_tasks,
                 allow_foreign=a.allow_foreign, interactive=not a.non_interactive,
                 agent_image=a.agent_image, agent_gateway=a.agent_gateway, credential_uri=a.credential_uri,
                 verify=not a.no_verify, verifier_models=_split(a.verifier_models or os.environ.get("SWARM_VERIFIER_MODELS", "")))
    s = Session.create(goal, cfg, a.id, listeners=[a.ui.render])
    a.ui.write(a.ui.st.dim(f"  id     {s.state.id}"))
    if not a.no_run:
        Orchestrator(s, a.ui).run()


def _split(csv: str) -> list[str]:
    return [m.strip() for m in csv.split(",") if m.strip()]


def cmd_run(a):
    Orchestrator(Session.load(a.id), a.ui).run(extra_turns=a.more)


def cmd_send(a):
    s = Session.load(a.id)
    o = Orchestrator(s, a.ui)
    o.send(a.message)
    if not a.no_run:
        o.run(extra_turns=a.more)


def cmd_status(a):
    if not a.id:
        for sid in Session.list_ids():
            st = Session.load(sid).state
            print(f"{sid:48} {st.status:17} turns={st.turns:<4} resources={len(st.resources)}")
        return
    s = Session.load(a.id)
    st = s.state
    print(f"id:        {st.id}\nstatus:    {st.status}{' (' + st.result + ')' if st.result else ''}\n"
          f"turns:     {st.turns}/{st.config.max_turns}\nmodels:    {', '.join(st.config.models)}\n"
          f"atespace:  {st.config.atespace}{'  [dry-run]' if st.config.dry_run else ''}\ngoal:      {st.goal.strip()[:200]}")
    if st.pending_question:
        print(f"question:  {st.pending_question}")
    if st.delegated:
        print("delegated:")
        for n in st.delegated:
            print(f"  {n:28} {describe_task(st.delegated, n, st.config.max_live_tasks)}")
    print("resources:")
    for r in st.resources:
        print(f"  {r['kind']:10} {r['atespace']}/{r['name']}")
    print("skills:\n  " + SkillStore(s.root).catalog().replace("\n", "\n  "))
    if (s.root / "summary.md").exists():
        print("\n" + (s.root / "summary.md").read_text())


def cmd_log(a):
    s = Session.load(a.id)
    path = s.root / "events.jsonl"

    def show(line):
        if a.raw:
            print(line, flush=True)
        else:
            a.ui.render(json.loads(line))

    with open(path) as f:
        lines = f.read().splitlines()
        for line in lines[-a.n:] if a.n else lines:
            show(line)
        if not a.follow:
            return
        a.ui.write(a.ui.st.dim(f"  … following {path} (Ctrl-C to stop)"))
        buf = ""
        try:
            while True:
                chunk = f.readline()
                if not chunk:
                    time.sleep(0.5)
                    continue
                buf += chunk
                if buf.endswith("\n"):
                    show(buf.rstrip("\n"))
                    buf = ""
        except KeyboardInterrupt:
            pass


def cmd_skills(a):
    for sk in SkillStore(Session.load(a.id).root).all():
        print(f"{sk.name} [{sk.scope}] {sk.path}\n  {sk.description}")


def cmd_promote_skill(a):
    print(f"promoted to {promote(Session.load(a.id).root, a.name)}")


def cmd_cleanup(a):
    s = Session.load(a.id)
    order = ["task", "agent", "workspace", "gateway", "model"]
    res = sorted(s.state.resources, key=lambda r: order.index(r["kind"]) if r["kind"] in order else 99)
    if not res:
        print("nothing to clean up")
        return
    for r in res:
        print(f"  {r['kind']} {r['atespace']}/{r['name']}")
    if not a.yes and input("delete these? [y/N] ").strip().lower() != "y":
        return
    ax = AX(s.state.config.atespace, s.state.config.dry_run)
    for r in res:
        out = ax.delete(r["kind"], r["name"], r["atespace"])
        print(out.render())
        if out.ok or "not found" in out.out.lower():
            s.disown(r["kind"], r["name"], r["atespace"])
    s.event("cleanup", remaining=s.state.resources)


if __name__ == "__main__":
    sys.exit(main())
