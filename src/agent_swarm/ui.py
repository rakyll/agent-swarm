"""Console rendering of session events, live or replayed from events.jsonl.

Everything the orchestrator does is recorded as an event (see Session.event);
the same Renderer draws them live during `swarm run` and when following a
session with `swarm log -f`, so both views always agree.
"""

from __future__ import annotations

import itertools
import json
import os
import shutil
import sys
import textwrap
import threading
import time


def _color_enabled(stream) -> bool:
    return stream.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"


class Style:
    def __init__(self, enabled: bool):
        self.on = enabled

    def _c(self, code, s):
        return f"\033[{code}m{s}\033[0m" if self.on else s

    def dim(self, s): return self._c("2", s)
    def bold(self, s): return self._c("1", s)
    def red(self, s): return self._c("31", s)
    def green(self, s): return self._c("32", s)
    def yellow(self, s): return self._c("33", s)
    def blue(self, s): return self._c("34", s)
    def magenta(self, s): return self._c("35", s)
    def cyan(self, s): return self._c("36", s)
    def italic(self, s): return self._c("3", s)


STATE_COLORS = {"running": "green", "resuming": "cyan", "suspended": "yellow", "suspending": "yellow",
                "crashed": "red", "deleting": "magenta", "gone": "magenta"}


class Renderer:
    def __init__(self, verbose: int = 1, stream=None):
        """verbose: 0 = quiet (decisions only), 1 = default, 2 = full tool output and thoughts."""
        self.out = stream or sys.stdout
        self.v = verbose
        self.st = Style(_color_enabled(self.out))
        self.width = min(shutil.get_terminal_size((100, 20)).columns, 120)
        self.lock = threading.Lock()
        self.tokens_in = self.tokens_out = 0

    # ---- primitives ------------------------------------------------------
    def write(self, s: str = ""):
        with self.lock:
            print(s, file=self.out, flush=True)

    def block(self, text: str, prefix: str, style=None, max_lines: int | None = None):
        lines = []
        for raw in text.rstrip().splitlines() or [""]:
            lines += textwrap.wrap(raw, self.width - len(prefix), replace_whitespace=False,
                                   drop_whitespace=False) or [""]
        if max_lines and len(lines) > max_lines:
            lines = lines[:max_lines] + [f"… ({len(lines) - max_lines} more lines)"]
        for l in lines:
            self.write(prefix + (style(l) if style else l))

    def rule(self, label: str):
        fill = max(4, self.width - len(label) - 4)
        self.write(self.st.dim("── ") + label + " " + self.st.dim("─" * fill))

    def state(self, s: str) -> str:
        key = s.lower().removeprefix("task_state_")
        color = STATE_COLORS.get(key)
        return getattr(self.st, color)(s) if color else s

    # ---- events ----------------------------------------------------------
    def render(self, e: dict):
        fn = getattr(self, f"on_{e.get('kind')}", None)
        if fn:
            fn(e)

    def on_session_created(self, e):
        c = e.get("config", {})
        self.write(self.st.bold("● new session"))
        self.block(e["goal"].strip(), "  goal   ", max_lines=6)
        self.write(f"  models {', '.join(c.get('models', []))}")
        self.write(f"  limits {c.get('max_turns')} turns, {c.get('max_live_tasks')} live tasks, atespace "
                   f"{c.get('atespace')}{self.st.yellow('  [dry-run]') if c.get('dry_run') else ''}")

    def on_run_started(self, e):
        self.write(self.st.dim(f"\n▶ running {e['session']} from turn {e['turn'] + 1} (budget {e['max_turns']})"
                               f" · data in {e['dir']}"))

    def on_model(self, e):
        u = e.get("usage") or {}
        tin, tout = u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0)
        self.tokens_in += tin
        self.tokens_out += tout
        self.write()
        self.rule(f"{self.st.bold(f'turn {e['turn']}')} {self.st.dim('·')} {self.st.cyan(e['model'])} "
                  f"{self.st.dim(f'· {e['secs']}s · {_k(tin)} in / {_k(tout)} out')}")
        if e.get("thoughts") and self.v >= 2:
            self.block(e["thoughts"], self.st.dim("  │ "), self.st.italic)
        elif e.get("thoughts") and self.v == 1:
            self.block(_headlines(e["thoughts"]), self.st.dim("  │ "), self.st.italic, max_lines=4)
        if e.get("text"):
            self.block(e["text"], "  ", self.st.bold)
        if not e.get("calls") and not e.get("text"):
            self.write(self.st.yellow("  (no tool call)"))

    def on_tool_start(self, e):
        self.write(f"  {self.st.blue('→')} {self.st.bold(e['name'])}{self.st.dim('(' + _args(e['name'], e['args']) + ')')}")

    def on_tool(self, e):
        name, res, secs = e["name"], e["result"], e.get("secs")
        t = self.st.dim(f" {secs}s") if secs is not None and secs >= 1 else ""
        if "error" in res:
            self.block(res["error"], f"    {self.st.red('✗')} ", self.st.red, max_lines=None if self.v >= 2 else 6)
            return
        out = res.get("output", "")
        if name in ("update_notes", "create_skill", "finish", "ask_user", "read_skill", "read_ax_doc"):
            if name in ("read_ax_doc", "read_skill"):
                self.write(f"    {self.st.green('✓')}{t} {self.st.dim(f'{len(out):,} chars')}")
            return  # rendered by their own events
        ok, body = _split_ax(out)
        mark = self.st.green("✓") if ok else self.st.red("✗")
        if self.v == 0:
            self.write(f"    {mark}{t}")
            return
        lines = body.strip().splitlines()
        if not lines:
            self.write(f"    {mark}{t} {self.st.dim('(no output)')}")
            return
        limit = None if self.v >= 2 else (3 if ok else 10)
        self.write(f"    {mark}{t} {lines[0]}")
        if len(lines) > 1:
            self.block("\n".join(lines[1:]), "      ", self.st.dim if ok else None, max_lines=limit)

    def on_apply(self, e):
        for r in e.get("resources", []):
            verb = self.st.green("applied") if e.get("ok") else self.st.red("rejected")
            self.write(f"    {verb} {r['kind']} {self.st.bold(r['name'])}")
        self.write(self.st.dim(f"    manifest: {e['manifest']}"))

    def on_task_state(self, e):
        arrow = f"{self.state(e['old'])} → {self.state(e['new'])}" if e.get("old") else self.state(e["new"])
        self.write(f"    {self.st.magenta('◆')} task {self.st.bold(e['task'])}: {arrow}")

    def on_notes(self, e):
        if self.v == 0:
            return
        diff = e.get("diff") or []
        if not e.get("first") and diff:
            self.write(self.st.dim("    plan updated:"))
            for l in diff[:20 if self.v < 2 else None]:
                self.write("      " + (self.st.green(l) if l.startswith("+") else self.st.red(l)))
            if len(diff) > 20 and self.v < 2:
                self.write(self.st.dim(f"      … {len(diff) - 20} more changes"))
        else:
            self.write(self.st.dim("    plan:"))
            self.block(e.get("content", ""), "      ", self.st.dim, max_lines=25 if self.v < 2 else None)

    def on_delegated(self, e):
        via = f" in {e['workspace']}" if e.get("workspace") else ""
        after = self.st.dim(f" after {', '.join(e['after'])}") if e.get("after") else ""
        what = f"command: {e['command']}" if e.get("command") else e["goal"]
        self.write(f"    {self.st.cyan('⇢ delegated')} {self.st.bold(e['task'])}{via}{after}")
        self.block(what, "      ", self.st.dim, max_lines=None if self.v >= 2 else 3)

    def on_task_started(self, e):
        waited = f" after {_dur(e['queued_s'])} queued" if e.get("queued_s", 0) >= 5 else ""
        self.write(f"    {self.st.green('▶ started')} {self.st.bold(e['task'])}{self.st.dim(waited)}")

    def on_queued(self, e):
        self.write(self.st.yellow(f"    ⏸ queued {e['task']}: {e['reason']}") +
                   self.st.dim(f" (retrying, first in {e['retry_s']}s)"))

    def on_released(self, e):
        self.write(f"    {self.st.cyan('⇢ released')} {self.st.bold(e['task'])}"
                   f"{self.st.dim(' with answers from ' + ', '.join(e['after']))}")

    def on_skipped(self, e):
        self.write(self.st.yellow(f"    ↷ skipped {e['task']}: {e['reason']}"))

    def on_cancelled(self, e):
        self.write(self.st.dim(f"    ✕ cancelled {e['task']}"))

    def on_start_failed(self, e):
        self.write(f"    {self.st.red('✗ failed to start')} {self.st.bold(e['task'])}")
        self.block(e["error"], "      ", self.st.red, max_lines=None if self.v >= 2 else 4)

    def on_task_done(self, e):
        ok = e["status"] == "done:0"
        mark = self.st.green("✔ done") if ok else self.st.red(f"✘ {e['status']}")
        self.write(f"    {mark} {self.st.bold(e['task'])} {self.st.dim(f'· {e['chars']:,} chars → {e['output']}')}")
        if self.v >= 1:
            try:
                text = open(e["output"]).read().strip()
            except OSError:
                text = ""
            if text:
                self.block(text, "      ", None if self.v >= 2 else self.st.dim, max_lines=None if self.v >= 2 else 6)

    def on_error(self, e):
        self.block(e["error"], "  ✗ ", self.st.red)
        if self.v >= 2:
            self.block(e.get("traceback", ""), "    ", self.st.dim)

    def on_skill_created(self, e):
        self.write(f"    {self.st.magenta('✦ skill')} {self.st.bold(e['name'])}: {e.get('description', '')}")
        self.write(self.st.dim(f"      {e['path']}"))

    def on_llm_retry(self, e):
        self.write(self.st.yellow(f"  ⚠ {e['model']}: {e['error'][:110]}") +
                   self.st.dim(f" ({e['action']})"))

    def on_ask_user(self, e):
        self.write(f"\n  {self.st.yellow('?')} {self.st.bold(e['question'])}")

    def on_user_message(self, e):
        self.write(f"\n  {self.st.cyan('you')}: {e['text']}")

    def on_user_answer(self, e):
        self.write(f"  {self.st.cyan('you')}: {e['answer']}")

    def on_compacted(self, e):
        self.write(self.st.yellow(f"  ⟲ history compacted (archived to {e['archive']})"))

    def on_llm_error(self, e):
        self.block(e["error"], "  ", self.st.red)

    def on_verify(self, e):
        model = self.st.dim(f" · {e['model']}") if e.get("model") else ""
        if e["verdict"] == "pass":
            self.write(f"    {self.st.green('✔ verified')}{model} {e['reason']}")
            return
        if e["verdict"] == "error":
            self.write(self.st.yellow(f"    ⚠ not verified: {e['reason'][:200]}") + self.st.dim(" (finishing anyway)"))
            return
        n = f"{e['rejections'] + 1}/{e['max_rejections']}"
        what = "finishing as partial" if e["final"] and e["status"] == "success" else \
               "finishing anyway" if e["final"] else f"rejected {n}, back to work"
        self.write(f"    {self.st.red('✗ verifier')}{model} {self.st.dim(f'({what})')} {e['reason']}")
        for g in e.get("gaps", [])[: None if self.v >= 2 else 6]:
            self.block(g, f"      {self.st.red('·')} ", None, max_lines=None if self.v >= 2 else 3)

    def on_finish(self, e):
        ok = e["status"] == "success"
        self.write()
        self.rule(self.st.bold(self.st.green("finished: success") if ok else self.st.yellow(f"finished: {e['status']}")))
        self.block(e["summary"], "  ")

    def on_run_ended(self, e):
        status = e["status"]
        color = {"finished": self.st.green, "waiting_for_user": self.st.yellow}.get(status, self.st.red)
        self.write()
        self.write(f"{color('■')} {self.st.bold(status)} · turns {e['turns']}/{e['max_turns']} · "
                   f"{_dur(e['elapsed'])} · {_k(e.get('tokens_in', 0))} in / {_k(e.get('tokens_out', 0))} out")
        if e.get("live"):
            self.write(f"  still owned: {', '.join(e['live'])}" + self.st.dim(f"   (swarm cleanup {e['session']})"))
        if e.get("hint"):
            self.write(self.st.dim(f"  {e['hint']}"))


class Spinner:
    """A one-line live status on stderr while something slow happens (TTY only)."""

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, renderer: Renderer):
        self.r = renderer
        self.enabled = sys.stderr.isatty()
        self._label = ""
        self._stop = threading.Event()
        self._t = None
        self._start = 0.0
        self._total = None

    def __call__(self, label: str, total: float | None = None):
        self._label, self._total = label, total
        return self

    def update(self, label: str):
        self._label = label

    def __enter__(self):
        self._start = time.time()
        if self.enabled:
            self._stop.clear()
            self._t = threading.Thread(target=self._spin, daemon=True)
            self._t.start()
        return self

    def __exit__(self, *exc):
        if self._t:
            self._stop.set()
            self._t.join()
            self._t = None
            sys.stderr.write("\r\033[K")
            sys.stderr.flush()

    def _spin(self):
        for f in itertools.cycle(self.FRAMES):
            if self._stop.wait(0.1):
                return
            el = time.time() - self._start
            prog = f"{el:.0f}s" + (f"/{self._total:.0f}s" if self._total else "")
            line = f"  {f} {self._label} {prog}"
            with self.r.lock:
                sys.stderr.write("\r\033[K" + self.r.st.dim(line[: self.r.width]))
                sys.stderr.flush()


def _k(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def _dur(s: float) -> str:
    s = int(s)
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def _split_ax(out: str) -> tuple[bool, str]:
    """Strip the '$ cmd / (exit N)' header from rendered ax results."""
    lines = out.splitlines()
    if len(lines) >= 2 and lines[0].startswith("$ ") and lines[1].startswith("(exit "):
        return lines[1] == "(exit 0)", "\n".join(lines[2:])
    if out.startswith("saved to "):
        rest = out.split("\n", 1)[1] if "\n" in out else ""
        return _split_ax(rest)
    return True, out


def _headlines(thoughts: str) -> str:
    """Gemini thought summaries are '**Heading**' + paragraph blocks; by default show just the headings."""
    heads = [l.strip().strip("*").strip() for l in thoughts.splitlines()
             if l.strip().startswith("**") and l.strip().endswith("**") and len(l.strip()) > 4]
    if heads:
        return "\n".join(heads)
    first = thoughts.strip().split("\n", 1)[0]
    return first if len(first) <= 160 else first[:157] + "..."


def _args(name: str, args: dict) -> str:
    if name == "ax_apply":
        return f"purpose={json.dumps(args.get('purpose', ''))}"
    if name == "delegate":
        return ", ".join(f"{k}={json.dumps(v)}" for k, v in args.items() if k not in ("goal", "config_json"))
    if name in ("update_notes", "create_skill", "finish"):
        keep = {k: v for k, v in args.items() if k not in ("content", "summary")}
        return ", ".join(f"{k}={json.dumps(v)}" for k, v in keep.items())
    s = ", ".join(f"{k}={json.dumps(v)}" for k, v in args.items())
    return s if len(s) <= 140 else s[:137] + "..."
