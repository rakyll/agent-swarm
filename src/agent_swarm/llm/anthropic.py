"""Anthropic Messages API, translated to and from Gemini-format history."""

from __future__ import annotations

import json
import os

from .base import LLMError, Reply, Retryable

BASE_URL = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
VERSION = "2023-06-01"
MAX_TOKENS = 16000
# Thinking budget for Claude models without adaptive thinking, per thinking level.
THINKING_BUDGET = {"low": 1024, "medium": 4000, "high": 8000}
NO_ADAPTIVE = ("claude-haiku-4-5",)  # known to reject adaptive thinking: skip the failing first call


def is_claude(model: str) -> bool:
    return model.startswith("claude")


class Anthropic:
    def __init__(self, key: str | None, post, thinking_level: str, models: list[str] = ()):
        self.key = key
        self._post = post
        self._fixed_thinking: set[str] = {m for m in models if m.startswith(NO_ADAPTIVE)}
        self.fixed_thinking = {"type": "enabled", "budget_tokens": THINKING_BUDGET.get(thinking_level, 1024)}

    def call(self, model: str, system: str, contents: list[dict], tools: list[dict] | None,
             tool_mode: str = "AUTO") -> Reply:
        messages = to_messages(contents, model)
        body = {"model": model, "max_tokens": MAX_TOKENS, "system": system, "messages": messages}
        if tools:
            body["tools"] = [{"name": t["name"], "description": t.get("description", ""),
                              "input_schema": t.get("parameters") or {"type": "object", "properties": {}}}
                             for t in tools]
            body["tools"][-1]["cache_control"] = {"type": "ephemeral"}  # tools never change: cache them
            body["tool_choice"] = {"type": "none" if tool_mode == "NONE" else "auto"}
        if _can_think(messages):
            body["thinking"] = self.fixed_thinking if model in self._fixed_thinking else {"type": "adaptive"}
        headers = {"x-api-key": self.key, "anthropic-version": VERSION}
        url = f"{BASE_URL}/v1/messages"
        try:
            data = self._post(url, body, headers)
        except Retryable:
            raise
        except LLMError as e:
            if body.get("thinking", {}).get("type") != "adaptive" or "thinking" not in str(e):
                raise
            # Older models (e.g. Haiku 4.5) lack adaptive thinking: use a fixed budget from now on.
            self._fixed_thinking.add(model)
            body["thinking"] = self.fixed_thinking
            data = self._post(url, body, headers)
        return _parse(data, model)


def _can_think(messages: list[dict]) -> bool:
    """With thinking on, an assistant turn that made tool calls must be replayed with its
    thinking blocks; a turn from another model has none, so think only when that holds."""
    last = next((m for m in reversed(messages) if m["role"] == "assistant"), None)
    return (not last or last["content"][0]["type"] in ("thinking", "redacted_thinking")
            or not any(b["type"] == "tool_use" for b in last["content"]))


def _parse(data: dict, model: str) -> Reply:
    if data.get("stop_reason") == "refusal":
        raise LLMError("model refused")
    parts = []
    for b in data.get("content", []):
        if b["type"] == "thinking":
            parts.append({"text": b.get("thinking", ""), "thought": True, "_signature": b.get("signature", "")})
        elif b["type"] == "redacted_thinking":
            parts.append({"thought": True, "_redacted": b["data"]})
        elif b["type"] == "text":
            parts.append({"text": b["text"]})
        elif b["type"] == "tool_use":
            parts.append({"functionCall": {"id": b["id"], "name": b["name"], "args": b.get("input") or {}}})
    if not any("functionCall" in p or ("text" in p and not p.get("thought")) for p in parts):
        raise Retryable(f"empty response (stop_reason {data.get('stop_reason')})")
    u = data.get("usage", {})
    usage = {"promptTokenCount": u.get("input_tokens", 0) + (u.get("cache_read_input_tokens") or 0)
             + (u.get("cache_creation_input_tokens") or 0),
             "candidatesTokenCount": u.get("output_tokens", 0)}
    content = {"role": "model", "parts": parts, "_model": data.get("model", model), "_alias": model}
    return Reply(model=content["_model"], content=content, usage=usage)


def to_messages(contents: list[dict], model: str) -> list[dict]:
    """Gemini-format history -> Anthropic messages.

    Calls from Gemini carry no ids, so they get positional ones that the following
    id-less function responses consume in order. Thinking blocks are kept only for
    turns this same model produced. Consecutive same-role turns are merged.
    """
    msgs, pending, n = [], [], 0
    for c in contents:
        role = "assistant" if c.get("role") == "model" else "user"
        same = c.get("_alias") == model
        if role == "assistant":
            pending = []
        blocks = []
        for p in c.get("parts", []):
            if p.get("thought"):
                if role == "assistant" and same and p.get("_signature"):
                    blocks.append({"type": "thinking", "thinking": p.get("text", ""), "signature": p["_signature"]})
                elif role == "assistant" and same and p.get("_redacted"):
                    blocks.append({"type": "redacted_thinking", "data": p["_redacted"]})
            elif "functionCall" in p:
                fc = p["functionCall"]
                n += 1
                tid = fc.get("id") or f"toolu_swarm_{n}"
                pending.append(tid)
                blocks.append({"type": "tool_use", "id": tid, "name": fc["name"], "input": fc.get("args") or {}})
            elif "functionResponse" in p:
                fr = p["functionResponse"]
                tid = fr.get("id")
                if tid in pending:
                    pending.remove(tid)
                elif not tid:
                    tid = pending.pop(0) if pending else f"toolu_swarm_{n}"
                blocks.append({"type": "tool_result", "tool_use_id": tid,
                               "content": json.dumps(fr.get("response", {}))})
            elif p.get("text"):
                blocks.append({"type": "text", "text": p["text"]})
        if not blocks:
            continue
        if msgs and msgs[-1]["role"] == role:
            msgs[-1]["content"] += blocks
        else:
            msgs.append({"role": role, "content": blocks})
    for m in msgs:  # tool results must lead their user message
        if m["role"] == "user":
            m["content"].sort(key=lambda b: b["type"] != "tool_result")
    return msgs
