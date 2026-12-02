"""The orchestration loop: Gemini decides, tools act, the session records.

Everything observable is emitted as a session event; ui.Renderer draws them.
"""

from __future__ import annotations

import json
import time
import traceback
from dataclasses import asdict

from .ax import AX
from .llm import DEFAULT_MODELS, LLM, LLMError
from .prompts import COMPACT_INSTRUCTION, build_system_prompt
from .session import Session
from .tools import DECLARATIONS, Finish, Pause, Toolbox
from .ui import Renderer, Spinner
from .verifier import verify

COMPACT_CHARS = 500_000   # ~125k tokens of history before we summarize
MAX_NUDGES = 3
# Tools that draw their own progress (or prompt), so no generic spinner.
NO_SPINNER = {"wait", "ask_user", "update_notes", "create_skill", "finish", "read_skill"}


class Orchestrator:
    def __init__(self, session: Session, renderer: Renderer | None = None):
        self.s = session
        self.ui = renderer or Renderer()
        self.spin = Spinner(self.ui)
        if self.ui.render not in session.listeners:
            session.listeners.append(self.ui.render)
        cfg = session.state.config
        self.llm = LLM(cfg.models or DEFAULT_MODELS, thinking_level=cfg.thinking)
        self.verifier = LLM(cfg.verifier_models, thinking_level=cfg.thinking) if cfg.verifier_models else self.llm
        self.tools = Toolbox(session, AX(cfg.atespace, cfg.dry_run), spinner=self.spin if self.spin.enabled else None)

    def run(self, extra_turns: int | None = None) -> str:
        st = self.s.state
        if extra_turns:
            st.config.max_turns = st.turns + extra_turns
        if st.status in ("finished", "failed"):
            self.ui.write(f"session already {st.status}; use `swarm send {st.id} \"...\"` to give it new instructions")
            return st.status
        st.status = "active"
        st.pending_question = None
        self.s.save()
        started, hint = time.time(), None
        self.s.event("run_started", session=st.id, max_turns=st.config.max_turns, dir=str(self.s.root))

        history = self.s.load_history()
        if not history:
            history.append(_user(f"Goal:\n{st.goal}\n\nWrite a short plan and delegate the first tasks now."))
        nudges = 0
        try:
            while st.turns < st.config.max_turns:
                history = self._maybe_compact(history)
                reply, secs = self._think(history, st.turns + 1)
                st.turns += 1
                history.append(reply.content)
                self.s.event("model", model=reply.model, secs=secs, thoughts=reply.thoughts,
                             text=reply.text, calls=reply.calls, usage=reply.usage)

                if not reply.calls:
                    nudges += 1
                    if nudges > MAX_NUDGES:
                        raise Pause(reply.text or "The orchestrator stopped without calling a tool.")
                    history.append(_user("No tool was called. Continue using tools, ask_user if blocked, "
                                         "or call finish if the goal is complete."))
                    self._checkpoint(history)
                    continue
                nudges = 0

                responses, stop = [], None
                self.tools.deferred = True  # delegate calls only create; start them together below
                try:
                    for call in reply.calls:
                        result, stop = self._run_tool(call, stop)
                        resp = {"name": call["name"], "response": result}
                        if call.get("id"):
                            resp["id"] = call["id"]
                        responses.append({"functionResponse": resp})
                finally:
                    self._end_turn()
                history.append({"role": "user", "parts": responses})
                self._checkpoint(history)

                if isinstance(stop, Finish):
                    self._finish(stop)
                    break
                if isinstance(stop, Pause):
                    raise stop
            else:
                st.status = "stopped"
                hint = f"turn budget exhausted; continue with: swarm run {st.id} --more 20"
        except Pause as p:
            st.status = "waiting_for_user"
            st.pending_question = p.question
            hint = f"answer with: swarm send {st.id} \"<answer>\""
        except KeyboardInterrupt:
            st.status = "stopped"
            hint = f"interrupted; resume with: swarm run {st.id}"
        except LLMError as e:
            st.status = "stopped"
            self.s.event("llm_error", error=str(e))
            hint = f"all models failed; resume later with: swarm run {st.id}"
        except Exception as e:
            st.status = "stopped"
            self.s.event("error", error=f"{type(e).__name__}: {e}", traceback=traceback.format_exc())
            hint = f"crashed (traceback in events.jsonl); resume with: swarm run {st.id}"
        finally:
            self._checkpoint(history)
            self.s.event("run_ended", session=st.id, status=st.status, turns=st.turns, max_turns=st.config.max_turns,
                         elapsed=round(time.time() - started, 1), tokens_in=self.ui.tokens_in,
                         tokens_out=self.ui.tokens_out, hint=hint,
                         live=[f"{r['kind']}/{r['name']}" for r in st.resources])
        return st.status

    def _think(self, history, turn):
        system = build_system_prompt(self.s, self.tools.skills)
        t0 = time.time()
        with self.spin(f"turn {turn}: thinking") as sp:
            reply = self.llm.generate(
                system, history, DECLARATIONS,
                on_model=lambda m: sp.update(f"turn {turn}: {m} thinking"),
                on_retry=lambda m, err, action: self.s.event("llm_retry", model=m, error=err, action=action))
        return reply, round(time.time() - t0, 1)

    def _run_tool(self, call, stop):
        name, args = call["name"], call.get("args", {}) or {}
        self.s.event("tool_start", name=name, args=args)
        t0 = time.time()
        try:
            if name in NO_SPINNER:
                result = self.tools.call(name, args)
            else:
                with self.spin(f"{name} {args.get('name') or args.get('task') or args.get('kind') or ''}".strip()):
                    result = self.tools.call(name, args)
        except (Finish, Pause) as e:
            rejection = self._verify(e) if isinstance(e, Finish) else None
            if rejection:
                result = {"output": rejection}
            else:
                stop = stop or e
                result = {"output": "acknowledged"}
        self.s.event("tool", name=name, args=args, result=result, secs=round(time.time() - t0, 1))
        return result, stop

    def _end_turn(self):
        d = self.s.state.delegated
        n = sum(1 for r in d.values() if r["status"] == "queued" and not r.get("next_try"))
        if not n:
            return self.tools.end_turn()  # may still release tasks whose inputs are done
        with self.spin(f"starting {n} task{'s' if n > 1 else ''}"):
            self.tools.end_turn()

    def _verify(self, f: Finish) -> str | None:
        """Check a success/partial report against the evidence. Returns a rejection to send back, or
        None to let the session finish (on a pass, on verifier errors, or once rejections run out)."""
        cfg, st = self.s.state.config, self.s.state
        if not cfg.verify or f.status == "failed":
            return None
        with self.spin("verifying the goal") as sp:
            v = verify(self.verifier, self.s, f.status, f.summary,
                       on_model=lambda m: sp.update(f"verifying the goal: {m}"))
        st.verdict = asdict(v)
        final = v.verdict != "fail" or st.rejections >= cfg.max_rejections
        self.s.event("verify", **asdict(v), status=f.status, rejections=st.rejections,
                     max_rejections=cfg.max_rejections, final=final)
        if final:
            if v.verdict == "fail" and f.status == "success":
                f.status = "partial"  # out of rejections: never record an unverified success
            self.s.save()
            return None
        st.rejections += 1
        self.s.save()
        gaps = "\n".join(f"- {g}" for g in v.gaps) or "- (none listed)"
        return (f"Not finished: the goal verifier rejected this report ({st.rejections}/{cfg.max_rejections}).\n"
                f"Reason: {v.reason}\nGaps:\n{gaps}\n"
                "Close the gaps (delegate follow-ups that produce the missing evidence), then call finish "
                "again. If they cannot be closed, call finish with status partial or failed and list them.")

    def send(self, message: str):
        history = self.s.load_history()
        if history and history[-1].get("role") == "user":
            history[-1]["parts"].append({"text": f"User message: {message}"})
        else:
            history.append(_user(f"User message: {message}"))
        if self.s.state.status in ("finished", "failed"):
            self.s.state.status = "active"
            self.s.state.rejections = 0  # new instructions: a fresh verification budget
        self.s.event("user_message", text=message)
        self._checkpoint(history)

    def _finish(self, f: Finish):
        st = self.s.state
        st.status = "finished" if f.status in ("success", "partial") else "failed"
        st.result = f.status
        v = st.verdict if st.config.verify and f.status != "failed" else None
        check = ""
        if v:
            gaps = "".join(f"\n- {g}" for g in v["gaps"])
            check = f"\n\n## Verifier: {v['verdict']} ({v['model'] or 'no model'})\n\n{v['reason']}{gaps}\n"
        (self.s.root / "summary.md").write_text(f"# {st.id}: {f.status}\n\n{f.summary}\n{check}")
        self.s.event("finish", status=f.status, summary=f.summary, verdict=v)
        self.s.save()

    def _checkpoint(self, history):
        self.s.save_history(history)
        self.s.save()

    def _maybe_compact(self, history: list[dict]) -> list[dict]:
        if len(json.dumps(history)) < COMPACT_CHARS:
            return history
        n = len(list(self.s.root.glob("history.*.json"))) + 1
        (self.s.root / f"history.{n}.json").write_text(json.dumps(history))
        probe = [dict(c) for c in history]
        if probe[-1].get("role") == "user":
            probe[-1] = {**probe[-1], "parts": probe[-1]["parts"] + [{"text": COMPACT_INSTRUCTION}]}
        else:
            probe.append(_user(COMPACT_INSTRUCTION))
        system = build_system_prompt(self.s, self.tools.skills)
        with self.spin("compacting history"):
            reply = self.llm.generate(system, probe, DECLARATIONS, tool_mode="NONE")
        self.s.event("compacted", archive=f"history.{n}.json", summary=reply.text)
        return [_user(f"Goal:\n{self.s.state.goal}\n\nProgress so far (history was compacted):\n"
                      f"{reply.text}\n\nContinue from here.")]


def _user(text: str) -> dict:
    return {"role": "user", "parts": [{"text": text}]}
