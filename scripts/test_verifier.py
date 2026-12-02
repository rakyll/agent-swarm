"""Offline checks for the goal verifier and the finish gate (no network, no cluster).

    PYTHONPATH=src python3 scripts/test_verifier.py
"""

import os
import tempfile

os.environ["SWARM_SESSIONS_DIR"] = tempfile.mkdtemp()

from agent_swarm import verifier  # noqa: E402
from agent_swarm.llm import LLMError, Reply  # noqa: E402
from agent_swarm.orchestrator import Orchestrator  # noqa: E402
from agent_swarm.session import Config, Session  # noqa: E402
from agent_swarm.tools import Finish  # noqa: E402
from agent_swarm.ui import Renderer, Spinner  # noqa: E402


class FakeLLM:
    """Replies with queued verdicts (dicts become report_verdict calls; strings become text)."""

    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def generate(self, system, contents, tools=None, on_model=lambda m: None, **kw):
        self.prompts.append(contents[0]["parts"][0]["text"])
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        parts = [{"text": r}] if isinstance(r, str) else [{"functionCall": {"name": "report_verdict", "args": r}}]
        return Reply(model="fake-model", content={"role": "model", "parts": parts})


PASS = {"verdict": "pass", "reason": "All three libraries compared with evidence.", "gaps": []}
FAIL = {"verdict": "fail", "reason": "No recommendation is backed by a task.", "gaps": ["argparse was never evaluated"]}

s = Session.create("Compare click, typer and argparse and recommend one", Config(max_rejections=2))
s.state.delegated = {"sw-click": {"goal": "Evaluate click", "status": "done:0"},
                     "sw-typer": {"goal": "Evaluate typer", "status": "done:1", "output": "crashed"}}
(s.root / "outputs" / "tasks").mkdir(parents=True)
(s.root / "outputs" / "tasks" / "sw-click.md").write_text("click: mature, decorator API.")

# Evidence: saved answers, falling back to the in-memory output.
ev = verifier.evidence(s)
assert "click: mature" in ev and "crashed" in ev and "status: done:1" in ev, ev

# Verdict parsing: tool call, JSON in text, garbage, and an unavailable model.
assert verifier.verify(FakeLLM(PASS), s, "success", "report").passed
v = verifier.verify(FakeLLM('Here: {"verdict": "fail", "reason": "r", "gaps": ["g"]}'), s, "success", "report")
assert (v.verdict, v.gaps) == ("fail", ["g"]), v
assert verifier.verify(FakeLLM("looks fine to me"), s, "success", "report").verdict == "error"
assert verifier.verify(FakeLLM(LLMError("down")), s, "success", "report").verdict == "error"


def orchestrator(llm):
    o = Orchestrator.__new__(Orchestrator)  # skip API keys and ax
    o.s, o.ui = s, Renderer(verbose=1)
    o.spin, o.verifier = Spinner(o.ui), llm
    return o


# Rejected twice, then the session may finish, downgraded from success to partial.
o = orchestrator(FakeLLM(FAIL, FAIL, FAIL))
f = Finish("success", "typer wins")
msg = o._verify(f)
assert msg and "argparse was never evaluated" in msg and "1/2" in msg, msg
assert o._verify(f) and s.state.rejections == 2
assert o._verify(f) is None and f.status == "partial", f.status
o._finish(f)
summary = (s.root / "summary.md").read_text()
assert "partial" in summary and "## Verifier: fail" in summary and "argparse" in summary, summary

# Pass finishes straight away; failed reports skip the verifier; --no-verify skips it entirely.
s.state.rejections = 0
assert orchestrator(FakeLLM(PASS))._verify(Finish("success", "x")) is None
assert orchestrator(FakeLLM())._verify(Finish("failed", "x")) is None
s.state.config.verify = False
assert orchestrator(FakeLLM())._verify(Finish("success", "x")) is None

# The new config and state fields round-trip through session.json.
assert Session.load(s.state.id).state.config.max_rejections == 2

print("ok")
