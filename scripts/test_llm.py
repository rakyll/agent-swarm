"""Offline checks for the Gemini <-> Claude history translation (no network).

    PYTHONPATH=src python3 scripts/test_llm.py
"""

import os

from agent_swarm import llm
from agent_swarm.llm import anthropic, gemini
from agent_swarm.tool_specs import DECLARATIONS

os.environ.setdefault("ANTHROPIC_API_KEY", "test")

history = [
    {"role": "user", "parts": [{"text": "Goal: x"}]},
    {"role": "model", "_alias": "gemini-4-hydrogen", "parts": [
        {"text": "plan", "thought": True}, {"text": "Plan."},
        {"functionCall": {"name": "delegate", "args": {"name": "a"}}},
        {"functionCall": {"name": "delegate", "args": {"name": "b"}}}]},
    {"role": "user", "parts": [
        {"functionResponse": {"name": "delegate", "response": {"ok": 1}}},
        {"functionResponse": {"name": "delegate", "response": {"ok": 2}}}]},
]

# Gemini turn -> Claude: thoughts dropped, positional ids paired in order.
msgs = anthropic.to_messages(history, "claude-opus-5-5")
assert [m["role"] for m in msgs] == ["user", "assistant", "user"], msgs
uses = [b for b in msgs[1]["content"] if b["type"] == "tool_use"]
results = msgs[2]["content"]
assert [b["type"] for b in msgs[1]["content"]] == ["text", "tool_use", "tool_use"], msgs[1]
assert [u["id"] for u in uses] == [r["tool_use_id"] for r in results], (uses, results)

sent = {}


def fake_post(self, url, body, headers):
    sent.clear()
    sent.update(body)
    return {"model": "claude-opus-5-5", "stop_reason": "tool_use",
            "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 3},
            "content": [{"type": "thinking", "thinking": "hmm", "signature": "SIG"},
                        {"type": "tool_use", "id": "toolu_1", "name": "wait", "input": {"seconds": 5}}]}


llm.LLM._post = fake_post
client = llm.LLM(["claude-opus-5-5"])

# Last assistant turn came from Gemini with tool calls and no thinking: thinking must be off.
reply = client.generate("sys", history, DECLARATIONS)
assert "thinking" not in sent, sent.get("thinking")
assert len(sent["tools"]) == len(DECLARATIONS) and sent["tools"][-1].get("cache_control")
assert reply.calls == [{"id": "toolu_1", "name": "wait", "args": {"seconds": 5}}], reply.calls
assert reply.thoughts == "hmm" and reply.usage == {"promptTokenCount": 13, "candidatesTokenCount": 5}

# Claude's own turn is replayed with its signed thinking, so thinking can be on.
history += [reply.content, {"role": "user", "parts": [
    {"functionResponse": {"id": "toolu_1", "name": "wait", "response": {}}}]}]
client.generate("sys", history, DECLARATIONS)
assert sent["thinking"] == {"type": "adaptive"}, sent.get("thinking")
assert sent["messages"][-2]["content"][0] == {"type": "thinking", "thinking": "hmm", "signature": "SIG"}
assert sent["messages"][-1]["content"][0]["tool_use_id"] == "toolu_1"

# Claude turn -> Gemini: thinking dropped, signature bypass on the call.
g = gemini.for_model(reply.content, "gemini-4-hydrogen")
assert g["parts"] == [{"functionCall": {"id": "toolu_1", "name": "wait", "args": {"seconds": 5}},
                       "thoughtSignature": gemini.SKIP_SIGNATURE}], g

# A model with no key is skipped.
os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("GOOGLE_API_KEY", None)
mixed = llm.LLM(["gemini-4-hydrogen", "claude-opus-5-5"])
seen = []
mixed.generate("sys", history, DECLARATIONS, on_model=seen.append)
assert seen == ["claude-opus-5-5"], seen

# A model that rejects adaptive thinking falls back to a fixed budget, once.
posts = []


def no_adaptive_post(self, url, body, headers):
    posts.append(dict(body["thinking"]))
    if body["thinking"]["type"] == "adaptive":
        raise llm.LLMError("HTTP 400: adaptive thinking is not supported on this model")
    return fake_post(self, url, body, headers)


llm.LLM._post = no_adaptive_post
old = llm.LLM(["claude-old-1"])
old.generate("sys", history[:1], DECLARATIONS)
old.generate("sys", history[:1], DECLARATIONS)
assert [p["type"] for p in posts] == ["adaptive", "enabled", "enabled"], posts

# Haiku 4.5 is known not to have it: straight to the (low by default) fixed budget.
posts.clear()
llm.LLM(["claude-haiku-4-5-20251001"]).generate("sys", history[:1], DECLARATIONS)
assert posts == [{"type": "enabled", "budget_tokens": 1024}], posts
assert llm.DEFAULT_MODELS[0] == "claude-haiku-4-5-20251001"

print("ok")
