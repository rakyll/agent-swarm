"""Gemini generateContent API."""

from __future__ import annotations

import os

from .base import Reply, Retryable

BASE_URL = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com")

# Gemini 3 validates thought signatures on function-call parts. When a turn is
# replayed to a different model than the one that produced it, the original
# signature is meaningless, so we substitute the documented bypass value.
SKIP_SIGNATURE = "skip_thought_signature_validator"


class Gemini:
    def __init__(self, key: str | None, post, thinking_level: str):
        self.key = key
        self._post = post
        self.thinking_level = thinking_level

    def call(self, model: str, system: str, contents: list[dict], tools: list[dict] | None,
             tool_mode: str = "AUTO") -> Reply:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [for_model(c, model) for c in contents],
            "generationConfig": {"thinkingConfig": {"thinkingLevel": self.thinking_level, "includeThoughts": True}},
        }
        if tools:
            body["tools"] = [{"functionDeclarations": tools}]
            body["toolConfig"] = {"functionCallingConfig": {"mode": tool_mode}}
        data = self._post(f"{BASE_URL}/v1beta/models/{model}:generateContent", body, {"x-goog-api-key": self.key})
        return _parse(data, model)


def _parse(data: dict, model: str) -> Reply:
    cands = data.get("candidates") or []
    if not cands or "content" not in cands[0]:
        reason = (cands[0].get("finishReason") if cands else None) or data.get("promptFeedback")
        raise Retryable(f"empty response ({reason})")
    content = cands[0]["content"]
    content.setdefault("role", "model")
    content.setdefault("parts", [])
    content["_model"] = data.get("modelVersion") or model
    content["_alias"] = model
    return Reply(model=content["_model"], content=content, usage=data.get("usageMetadata", {}))


def for_model(content: dict, model: str) -> dict:
    """Strip private keys and fix up thought signatures for cross-model replay."""
    out = {k: v for k, v in content.items() if not k.startswith("_")}
    if content.get("role") == "model" and content.get("_alias") == model:
        # Thought summaries are for humans; only parts carrying a signature need replaying.
        parts = [p for p in out.get("parts", []) if not p.get("thought") or p.get("thoughtSignature")]
        out["parts"] = parts or [{"text": ""}]
    elif content.get("role") == "model" and content.get("_alias") is not None:
        parts = []
        for p in out.get("parts", []):
            if p.get("thought"):
                continue
            p = dict(p)
            if "functionCall" in p:
                p["thoughtSignature"] = SKIP_SIGNATURE
            else:
                p.pop("thoughtSignature", None)
            parts.append(p)
        out["parts"] = parts or [{"text": ""}]
    return out
