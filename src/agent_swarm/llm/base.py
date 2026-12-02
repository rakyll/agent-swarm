"""Shared types and HTTP for the model providers.

History is kept in Gemini's contents/parts format for every provider. Private
keys on a turn (prefixed with "_") are stripped before sending:
  _model   the model version that produced the turn
  _alias   the model name it was requested as (decides what can be replayed to it)
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field

RETRYABLE_HTTP = {408, 429, 500, 502, 503, 504, 529}  # 529: Anthropic overloaded


class LLMError(RuntimeError):
    pass


class Retryable(LLMError):
    """A transient failure: worth retrying the same model."""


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


def post_json(url: str, body: dict, headers: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={**headers, "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        msg = _error_message(e)
        if e.code in RETRYABLE_HTTP:
            raise Retryable(f"HTTP {e.code}: {msg}") from None
        raise LLMError(f"HTTP {e.code}: {msg}") from None
    except (OSError, http.client.HTTPException, json.JSONDecodeError) as e:
        # Timeouts, resets, and bodies cut off mid-read (IncompleteRead).
        raise Retryable(repr(e)[:300]) from None


def _error_message(e: urllib.error.HTTPError) -> str:
    raw = e.read()[:4000]
    try:
        return json.loads(raw)["error"]["message"]
    except Exception:
        return raw.decode(errors="replace").strip()
