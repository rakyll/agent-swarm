"""Goal verifier: an independent check of the final report before a session may finish.

The verifier gets a fresh context: the goal, the orchestrator's claimed status and report,
and the evidence on disk (each delegated task's saved answer). It never sees the
orchestrator's reasoning, so it judges the result, not the story about it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .llm import LLM, LLMError
from .session import Session

MAX_TASK_CHARS = 8_000
MAX_EVIDENCE_CHARS = 80_000

SYSTEM = """You are a strict, independent verifier. An orchestrator split a goal into tasks that
ran in sandboxes, and now claims the goal is done. Decide whether the evidence supports the claim.

Rules:
- Judge only from the evidence below: the task answers. A claim in the report that no task
  answer supports is unverified.
- For status "success": every explicit requirement of the goal must be met and supported.
- For status "partial": the results it claims must be supported, and the gaps it lists must be
  honest (no unmet requirement presented as done).
- Do not fail for style, length or minor wording. Fail for missing deliverables, unsupported
  or contradicted claims, failed tasks reported as successes, or requirements nobody addressed.
- Each gap must be concrete and actionable: what is missing and what would show it is done.

Call report_verdict exactly once."""

TOOL = {
    "name": "report_verdict",
    "description": "Report whether the evidence supports the claimed outcome.",
    "parameters": {"type": "object", "properties": {
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
        "reason": {"type": "string", "description": "One or two sentences."},
        "gaps": {"type": "array", "items": {"type": "string"},
                 "description": "Concrete missing or unsupported items; empty on pass."}},
        "required": ["verdict", "reason", "gaps"]},
}


@dataclass
class Verdict:
    verdict: str  # pass | fail | error
    reason: str
    gaps: list[str] = field(default_factory=list)
    model: str = ""

    @property
    def passed(self) -> bool:
        return self.verdict == "pass"


def evidence(session: Session) -> str:
    """The delegated tasks and their saved answers, clipped to fit."""
    out, total = [], 0
    tasks_dir = session.root / "outputs" / "tasks"
    for name, t in session.state.delegated.items():
        p = tasks_dir / f"{name}.md"
        answer = p.read_text() if p.exists() else (t.get("output") or "(no answer collected)")
        if len(answer) > MAX_TASK_CHARS:
            answer = answer[:MAX_TASK_CHARS // 2] + "\n…[clipped]…\n" + answer[-MAX_TASK_CHARS // 2:]
        block = f"### Task {name} (status: {t.get('status', '?')})\nBrief:\n{t.get('goal', '')[:1500]}\n\nAnswer:\n{answer}\n"
        if total + len(block) > MAX_EVIDENCE_CHARS:
            out.append(f"…[{len(session.state.delegated) - len(out)} more tasks omitted for length]")
            break
        out.append(block)
        total += len(block)
    return "\n".join(out) or "(no tasks were delegated)"


def verify(llm: LLM, session: Session, status: str, summary: str, on_model=lambda m: None) -> Verdict:
    prompt = (f"## Goal\n{session.state.goal}\n\n## Claimed status\n{status}\n\n"
              f"## Report\n{summary}\n\n## Evidence: delegated tasks\n{evidence(session)}")
    try:
        reply = llm.generate(SYSTEM, [{"role": "user", "parts": [{"text": prompt}]}], [TOOL], on_model=on_model)
    except LLMError as e:
        return Verdict("error", f"verifier unavailable: {e}")
    args = next((c.get("args") or {} for c in reply.calls if c["name"] == "report_verdict"), None)
    if args is None:  # some models answer in text; accept a JSON object there
        m = re.search(r"\{.*\}", reply.text, re.S)
        try:
            args = json.loads(m.group()) if m else None
        except json.JSONDecodeError:
            args = None
    if not args or args.get("verdict") not in ("pass", "fail"):
        return Verdict("error", "verifier gave no verdict", model=reply.model)
    gaps = [str(g) for g in args.get("gaps") or [] if str(g).strip()]
    return Verdict(args["verdict"], str(args.get("reason", "")), gaps, reply.model)
