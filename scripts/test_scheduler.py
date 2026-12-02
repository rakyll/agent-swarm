"""Offline checks for the admission queue and `after` dependencies, against a fake ax-server.

    PYTHONPATH=src python3 scripts/test_scheduler.py
"""

import os
import tempfile
from pathlib import Path

tmp = tempfile.mkdtemp()
os.environ.update(AX_BIN=str(Path(__file__).with_name("fake_ax.py")), FAKE_AX_STATE=f"{tmp}/ax.json",
                  FAKE_AX_RUN_SECS="0", FAKE_AX_CAPACITY="1", FAKE_AX_FAIL="bad", SWARM_SESSIONS_DIR=f"{tmp}/sessions")

import fake_ax_server  # noqa: E402

server, port = fake_ax_server.serve()

from agent_swarm import tools  # noqa: E402
from agent_swarm.scheduler import PENDING, describe_task  # noqa: E402
from agent_swarm.ax import AX  # noqa: E402
from agent_swarm.session import Config, Session  # noqa: E402

tools.WAIT_POLL_S = 0.2
s = Session.create("test the scheduler", Config())
tb = tools.Toolbox(s, AX("default", server=f"127.0.0.1:{port}"))
d, n = s.state.delegated, tb.res.named
kinds = lambda: [e["kind"] for e in map(__import__("json").loads, (s.root / "events.jsonl").read_text().splitlines())]

# Bad input is rejected without creating anything.
assert "error" in tb.call("delegate", {"name": "x", "goal": "goal", "after": ["nope"]}), d
assert not d

# The cluster has room for one task: a starts, c queues behind it, b waits for a.
print(tb.t_delegate("a", "produce the list"))
print(tb.t_delegate("b", "use the list", after=["a"]))
print(tb.t_delegate("c", "independent work"))
assert "error" in tb.call("delegate", {"name": "a", "goal": "again"})
assert [d[n(x)]["status"] for x in "abc"] == ["running", "waiting", "queued"], d
assert "cluster full" in describe_task(d, n("c"), 10)
assert f"waiting for {n('a')}" == describe_task(d, n("b"), 10)
assert "error" in tb.call("resume_task", {"name": "b"})
assert "queued" in kinds()

# Collecting a frees the slot and releases b with a's answer in its brief. c stays queued:
# b is ahead of it in the queue and there is room for one.
out = tb.t_task_results()
print(out)
assert d[n("a")]["status"] == "done:0", d
assert [d[n(x)]["status"] for x in "bc"] == ["running", "queued"], d
brief = Path(d[n("b")]["manifest"]).read_text()
assert "Inputs from earlier tasks" in brief and n("a") in brief and "item A" in brief, brief
assert "released" in kinds()

# resume_task on a queued task retries now; still no room while b runs, then it starts.
tb.t_resume_task("c")
assert d[n("c")]["status"] == "queued" and d[n("c")]["attempts"] == 2, d[n("c")]
assert d[n("c")]["next_try"] > __import__("time").time() + 20, d[n("c")]  # backing off (30s)

# Collecting b frees the slot: c's backoff is dropped and it starts right away.
tb.t_task_results([n("b")])
assert d[n("c")]["status"] == "running", d[n("c")]

# Unlimited capacity from here. A failed input skips the whole chain behind it.
os.environ["FAKE_AX_CAPACITY"] = "0"
tb.t_delegate("bad", "this fails")
tb.t_delegate("d", "needs bad", after=["bad"])
tb.t_delegate("e", "needs d", after=["d"])
out = tb.t_wait(30, "chain")
print(out)
assert "returned early" in out, out
assert d[n("bad")]["status"] == "done:1", d[n("bad")]
assert [d[n(x)]["status"] for x in "de"] == ["skipped", "skipped"], d
assert describe_task(d, n("e"), 10) == f"skipped: upstream {n('d')} did not succeed"

# Cancelling a waiting task skips its dependents and leaves its input running.
tb.t_delegate("f", "long job")
tb.t_delegate("g", "after f", after=["f"])
tb.t_delegate("h", "after g", after=["g"])
print(tb.t_suspend_task("g"))
assert [d[n(x)]["status"] for x in "fgh"] == ["running", "cancelled", "skipped"], d

# Within a turn, delegate only creates; end_turn starts the batch together (and releases dependents).
tb.deferred = True
for x in ("p1", "p2", "p3"):
    assert "starts as soon as this turn's calls are done" in tb.t_delegate(x, "parallel piece")
assert [d[n(x)]["status"] for x in ("p1", "p2", "p3")] == ["queued"] * 3, d
tb.end_turn()
assert [d[n(x)]["status"] for x in ("p1", "p2", "p3")] == ["running"] * 3, d
assert not tb.deferred

# Wait collects everything still running, then there is nothing left to wait for.
while any(r["status"] in PENDING for r in d.values()):
    tb.t_wait(30, "drain")
assert "nothing to wait for" in tb.t_wait(30, "idle")
print("\n" + tb.tasks.table())
print("ok")
