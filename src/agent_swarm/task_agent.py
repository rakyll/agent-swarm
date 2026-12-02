"""A minimal Gemini agent that runs inside an AX Task, for images without an agent.

Self-contained and stdlib-only: the delegate tool ships this file's source in the
task's SWARM_AGENT_PY env var and runs it with `python3 -c`, so any image with
python3 (e.g. python:3.12-slim) can host an agent. Follows the launcher contract:
reads $AX_GOAL_FILE and $AX_CONFIG_FILE, works in $AX_WORKSPACE, writes the final
answer to $AX_OUTPUT_FILE. The API key comes from the task's Gateway, which
replaces the x-goog-api-key header outside the sandbox.

Config ($AX_CONFIG_FILE, optional): {"models": [...], "max_steps": 40}
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

MODELS = ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash"]
SKIP_SIGNATURE = "skip_thought_signature_validator"
WS = os.environ.get("AX_WORKSPACE", "/workspace")
OUT = os.environ.get("AX_OUTPUT_FILE", os.path.join(WS, ".ax", "output"))
MAX_TOOL_OUTPUT = 20000

SYSTEM = """You are an autonomous agent in a Linux sandbox. Complete the task you are given using
the tools: run shell commands, read and write files. Your working directory is {ws}. There is no
human to ask; make reasonable assumptions and state them. Python 3 is available; install what you
need with pip (network access is limited to package indexes, GitHub and the Gemini API). Memory
is small: avoid heavy installs unless the task needs them. When done, call finish with your
complete final answer: it is the only thing that is read, so include all results, not a pointer
to files."""

TOOLS = [
    {"name": "shell", "description": "Run a shell command (sh -c) in the working directory; returns exit code and output.",
     "parameters": {"type": "object", "properties": {
         "command": {"type": "string"}, "timeout_s": {"type": "integer", "description": "Default 300."}},
         "required": ["command"]}},
    {"name": "read_file", "description": "Read a text file.",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "write_file", "description": "Write a text file (creates parent directories).",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                    "required": ["path", "content"]}},
    {"name": "finish", "description": "End with your complete final answer (markdown).",
     "parameters": {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}},
]


def log(*a):
    print("[agent]", *a, file=sys.stderr, flush=True)


def clip(s):
    return s if len(s) <= MAX_TOOL_OUTPUT else s[:MAX_TOOL_OUTPUT // 2] + "\n…[clipped]…\n" + s[-MAX_TOOL_OUTPUT // 2:]


def run_tool(name, args):
    if name == "shell":
        try:
            p = subprocess.run(["sh", "-c", args["command"]], cwd=WS, capture_output=True, text=True,
                               timeout=int(args.get("timeout_s") or 300))
            return {"exit_code": p.returncode, "output": clip(p.stdout + p.stderr)}
        except subprocess.TimeoutExpired:
            return {"error": "timed out"}
    if name == "read_file":
        with open(os.path.join(WS, args["path"])) as f:
            return {"content": clip(f.read())}
    if name == "write_file":
        path = os.path.join(WS, args["path"])
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write(args["content"])
        return {"ok": True}
    return {"error": f"unknown tool {name}"}


def generate(models, contents, thinking="low"):
    key = os.environ.get("GEMINI_API_KEY", "placeholder")
    last = None
    for model in models:
        for attempt in range(3):
            body = {"systemInstruction": {"parts": [{"text": SYSTEM.format(ws=WS)}]},
                    "contents": [for_model(c, model) for c in contents],
                    "tools": [{"functionDeclarations": TOOLS}],
                    "generationConfig": {"thinkingConfig": {"thinkingLevel": thinking}}}
            req = urllib.request.Request(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                data=json.dumps(body).encode(), headers={"x-goog-api-key": key, "content-type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    data = json.load(r)
                content = data["candidates"][0]["content"]
                content.setdefault("parts", [])
                content["_model"] = model
                return content
            except urllib.error.HTTPError as e:
                last = f"{model}: HTTP {e.code} {e.read()[:300]!r}"
                if e.code not in (408, 429, 500, 502, 503, 504):
                    break
            except Exception as e:  # timeouts, truncated bodies, empty candidates
                last = f"{model}: {e!r}"
            log(f"retry: {last}")
            time.sleep(5 * 2 ** attempt)
    raise RuntimeError(f"all models failed; last error: {last}")


def for_model(c, model):
    """Replaying another model's turn: drop thoughts and use the signature bypass."""
    out = {k: v for k, v in c.items() if not k.startswith("_")}
    if c.get("_model") not in (None, model):
        parts = []
        for p in out["parts"]:
            if p.get("thought"):
                continue
            p = {k: v for k, v in p.items() if k != "thoughtSignature"}
            if "functionCall" in p:
                p["thoughtSignature"] = SKIP_SIGNATURE
            parts.append(p)
        out["parts"] = parts or [{"text": ""}]
    return out


def main():
    goal = open(os.environ["AX_GOAL_FILE"]).read() if os.environ.get("AX_GOAL_FILE") else os.environ.get("AX_GOAL", "")
    cfg = {}
    if os.environ.get("AX_CONFIG_FILE") and os.path.exists(os.environ["AX_CONFIG_FILE"]):
        cfg = json.load(open(os.environ["AX_CONFIG_FILE"])) or {}
    models = cfg.get("models") or MODELS
    os.makedirs(WS, exist_ok=True)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    contents = [{"role": "user", "parts": [{"text": goal}]}]
    for step in range(int(cfg.get("max_steps", 40))):
        content = generate(models, contents, cfg.get("thinking", "low"))
        contents.append(content)
        calls = [p["functionCall"] for p in content["parts"] if "functionCall" in p]
        if not calls:
            text = "".join(p.get("text", "") for p in content["parts"] if not p.get("thought")).strip()
            contents.append({"role": "user", "parts": [{"text": "Continue with tools, or call finish."}]})
            log(f"step {step}: no tool call: {text[:200]}")
            continue
        responses = []
        for call in calls:
            name, args = call["name"], call.get("args") or {}
            if name == "finish":
                open(OUT, "w").write(args.get("answer", ""))
                log("finished")
                return 0
            log(f"step {step}: {name} {json.dumps(args)[:200]}")
            try:
                result = run_tool(name, args)
            except Exception as e:
                result = {"error": repr(e)}
            resp = {"name": name, "response": result}
            if call.get("id"):
                resp["id"] = call["id"]
            responses.append({"functionResponse": resp})
        contents.append({"role": "user", "parts": responses})
    open(OUT, "w").write("Agent stopped: step limit reached without a final answer.")
    return 2


if __name__ == "__main__":
    sys.exit(main())
