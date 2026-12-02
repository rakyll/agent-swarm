"""Minimal Gemini and Claude REST client with a model fallback chain.

Uses only the standard library so the orchestrator runs anywhere python3 does.
"""

from __future__ import annotations

import http.client
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

BASE_URL = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com")
ANTHROPIC_BASE_URL = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
ANTHROPIC_VERSION = "2023-06-01"
ANTHROPIC_MAX_TOKENS = 16000
# Thinking budget for Claude models without adaptive thinking, per thinking level.
THINKING_BUDGET = {"low": 1024, "medium": 4000, "high": 8000}
NO_ADAPTIVE = ("claude-haiku-4-5",)  # known to reject adaptive thinking: skip the failing first call

# The cheapest Claude model first, then Gemini: gemini-4-hydrogen (as in ~/ax/hack/tour.sh)
# and the latest Flash and Pro. Models without an API key are skipped, so this works with
# either key. Override with SWARM_MODELS=a,b,c or --models.
DEFAULT_MODELS = ["claude-haiku-4-5-20251001", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-pro-latest"]

# Gemini 3 validates thought signatures on function-call parts. When a turn is
# replayed to a different model than the one that produced it, the original
# signature is meaningless, so we substitute the documented bypass value.
SKIP_SIGNATURE = "skip_thought_signature_validator"

RETRYABLE = {408, 429, 500, 502, 503, 504, 529}  # 529: Anthropic overloaded
COOLDOWN_S = 300  # how long to skip a model after it exhausts its retries


class LLMError(RuntimeError):
    pass


@dataclass
class Reply:
    model: str
    content: dict  # {"role": "model", "parts": [...]}
    usage: dict = field(default_factory=dict)

    @property
    def calls(self) -> list[dict]:
        return [p["functionCall"] for p in self.content.get("parts", []) if "functionCall" in p]

    @property
    def text(self) -> str:
        return "".join(
            p.get("text", "") for p in self.content.get("parts", []) if not p.get("thought")
        ).strip()

    @property
    def thoughts(self) -> str:
        """Thought summaries (requested with includeThoughts)."""
        return "\n".join(
            p.get("text", "").strip() for p in self.content.get("parts", []) if p.get("thought") and p.get("text")
        ).strip()


class LLM:
    """Function-calling chat over a fallback chain of Gemini and Claude models.

    History is kept in Gemini's contents/parts format; Claude requests and replies
    are translated to and from the Anthropic Messages API, so one chain can mix both.
    """

    def __init__(self, models: list[str], timeout: float = 240, attempts_per_model: int = 2,
                 thinking_level: str = "low"):
        self.models = models or DEFAULT_MODELS
        self.gemini_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        self.anthropic_key = os.environ.get("ANTHROPIC_API_KEY")
        if not any(self._key(m) for m in self.models):
            raise LLMError("no API key for any model: set GEMINI_API_KEY (gemini-*) or ANTHROPIC_API_KEY (claude-*)")
        self.timeout = timeout
        self.attempts = attempts_per_model
        self.thinking_level = thinking_level
        self._cooldown: dict[str, float] = {}  # model -> time it may be tried again
        self._fixed_thinking: set[str] = {m for m in self.models if m.startswith(NO_ADAPTIVE)}
        self.fixed_thinking = {"type": "enabled", "budget_tokens": THINKING_BUDGET.get(thinking_level, 1024)}

    def _key(self, model: str) -> str | None:
        return self.anthropic_key if _is_claude(model) else self.gemini_key

    def generate(self, system: str, contents: list[dict], tools: list[dict] | None = None,
                 tool_mode: str = "AUTO", on_retry=lambda model, error, action: None,
                 on_model=lambda model: None) -> Reply:
        """on_model(model) fires before each attempt; on_retry(model, error, action) after each failure."""
        errors = []
        now = time.time()
        # Skip models without a key, and those in cooldown unless every model is cooling down.
        usable = [m for m in self.models if self._key(m)]
        models = [m for m in usable if self._cooldown.get(m, 0) <= now] or usable
        for i, model in enumerate(models):
            nxt = models[i + 1] if i + 1 < len(models) else None
            for attempt in range(self.attempts):
                on_model(model)
                try:
                    call = self._call_anthropic if _is_claude(model) else self._call
                    reply = call(model, system, contents, tools, tool_mode)
                    self._cooldown.pop(model, None)
                    return reply
                except _Retryable as e:
                    errors.append(f"{model}: {e}")
                    if attempt + 1 < self.attempts:
                        delay = min(30, 4 * 2 ** attempt)
                        on_retry(model, str(e), f"retrying in {delay}s")
                        time.sleep(delay)
                    else:
                        self._cooldown[model] = time.time() + COOLDOWN_S
                        on_retry(model, str(e), f"skipping for {COOLDOWN_S // 60}m"
                                 + (f", falling back to {nxt}" if nxt else ""))
                except LLMError as e:
                    errors.append(f"{model}: {e}")
                    on_retry(model, str(e), f"falling back to {nxt}" if nxt else "no more models")
                    break
        raise LLMError("all models failed:\n  " + "\n  ".join(errors))

    def _post(self, url: str, body: dict, headers: dict) -> dict:
        req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={**headers, "content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            msg = _error_message(e)
            if e.code in RETRYABLE:
                raise _Retryable(f"HTTP {e.code}: {msg}") from None
            raise LLMError(f"HTTP {e.code}: {msg}") from None
        except (OSError, http.client.HTTPException, json.JSONDecodeError) as e:
            # Timeouts, resets, and bodies cut off mid-read (IncompleteRead).
            raise _Retryable(repr(e)[:300]) from None

    # ---- Gemini ----------------------------------------------------------
    def _call(self, model: str, system: str, contents: list[dict], tools: list[dict] | None,
              tool_mode: str = "AUTO") -> Reply:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [_for_model(c, model) for c in contents],
            "generationConfig": {"thinkingConfig": {"thinkingLevel": self.thinking_level, "includeThoughts": True}},
        }
        if tools:
            body["tools"] = [{"functionDeclarations": tools}]
            body["toolConfig"] = {"functionCallingConfig": {"mode": tool_mode}}
        data = self._post(f"{BASE_URL}/v1beta/models/{model}:generateContent", body,
                          {"x-goog-api-key": self.gemini_key})
        cands = data.get("candidates") or []
        if not cands or "content" not in cands[0]:
            reason = (cands[0].get("finishReason") if cands else None) or data.get("promptFeedback")
            raise _Retryable(f"empty response ({reason})")
        content = cands[0]["content"]
        content.setdefault("role", "model")
        content.setdefault("parts", [])
        content["_model"] = data.get("modelVersion") or model
        content["_alias"] = model
        return Reply(model=content["_model"], content=content, usage=data.get("usageMetadata", {}))

    # ---- Claude ----------------------------------------------------------
    def _call_anthropic(self, model: str, system: str, contents: list[dict], tools: list[dict] | None,
                        tool_mode: str = "AUTO") -> Reply:
        messages = _to_anthropic(contents, model)
        body = {"model": model, "max_tokens": ANTHROPIC_MAX_TOKENS, "system": system, "messages": messages}
        if tools:
            body["tools"] = [{"name": t["name"], "description": t.get("description", ""),
                              "input_schema": t.get("parameters") or {"type": "object", "properties": {}}}
                             for t in tools]
            body["tools"][-1]["cache_control"] = {"type": "ephemeral"}  # tools never change: cache them
            body["tool_choice"] = {"type": "none" if tool_mode == "NONE" else "auto"}
        # With thinking on, an assistant turn that made tool calls must be replayed with its
        # thinking blocks; a turn from another model has none, so think only when that holds.
        last = next((m for m in reversed(messages) if m["role"] == "assistant"), None)
        if not last or last["content"][0]["type"] in ("thinking", "redacted_thinking") or \
                not any(b["type"] == "tool_use" for b in last["content"]):
            body["thinking"] = self.fixed_thinking if model in self._fixed_thinking else {"type": "adaptive"}
        headers = {"x-api-key": self.anthropic_key, "anthropic-version": ANTHROPIC_VERSION}
        url = f"{ANTHROPIC_BASE_URL}/v1/messages"
        try:
            data = self._post(url, body, headers)
        except _Retryable:
            raise
        except LLMError as e:
            if body.get("thinking", {}).get("type") != "adaptive" or "thinking" not in str(e):
                raise
            # Older models (e.g. Haiku 4.5) lack adaptive thinking: use a fixed budget from now on.
            self._fixed_thinking.add(model)
            body["thinking"] = self.fixed_thinking
            data = self._post(url, body, headers)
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
            raise _Retryable(f"empty response (stop_reason {data.get('stop_reason')})")
        u = data.get("usage", {})
        usage = {"promptTokenCount": u.get("input_tokens", 0) + (u.get("cache_read_input_tokens") or 0)
                 + (u.get("cache_creation_input_tokens") or 0),
                 "candidatesTokenCount": u.get("output_tokens", 0)}
        content = {"role": "model", "parts": parts, "_model": data.get("model", model), "_alias": model}
        return Reply(model=content["_model"], content=content, usage=usage)


Gemini = LLM  # earlier name


class _Retryable(LLMError):
    pass


def _for_model(content: dict, model: str) -> dict:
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


def _is_claude(model: str) -> bool:
    return model.startswith("claude")


def _to_anthropic(contents: list[dict], model: str) -> list[dict]:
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


def _error_message(e: urllib.error.HTTPError) -> str:
    raw = e.read()[:4000]
    try:
        return json.loads(raw)["error"]["message"]
    except Exception:
        return raw.decode(errors="replace").strip()
