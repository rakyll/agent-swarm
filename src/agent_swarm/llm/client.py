"""Function-calling chat over a fallback chain of Gemini and Claude models.

Uses only the standard library so the orchestrator runs anywhere python3 does.
"""

from __future__ import annotations

import os
import time

from .anthropic import Anthropic, is_claude
from .base import LLMError, Reply, Retryable, post_json
from .gemini import Gemini

# The cheapest Claude model first, then Gemini: gemini-4-hydrogen (as in ~/ax/hack/tour.sh)
# and the latest Flash and Pro. Models without an API key are skipped, so this works with
# either key. Override with SWARM_MODELS=a,b,c or --models.
DEFAULT_MODELS = ["claude-haiku-4-5-20251001", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-pro-latest"]

COOLDOWN_S = 300  # how long to skip a model after it exhausts its retries


class LLM:
    """Function-calling chat over a fallback chain of Gemini and Claude models.

    History is kept in Gemini's contents/parts format; Claude requests and replies
    are translated to and from the Anthropic Messages API, so one chain can mix both.
    """

    def __init__(self, models: list[str], timeout: float = 240, attempts_per_model: int = 2,
                 thinking_level: str = "low"):
        self.models = models or DEFAULT_MODELS
        self.timeout = timeout
        self.attempts = attempts_per_model
        self.thinking_level = thinking_level
        post = lambda url, body, headers: self._post(url, body, headers)  # late-bound: tests patch _post
        self.gemini = Gemini(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"), post,
                             thinking_level)
        self.anthropic = Anthropic(os.environ.get("ANTHROPIC_API_KEY"), post, thinking_level, self.models)
        if not any(self._provider(m).key for m in self.models):
            raise LLMError("no API key for any model: set GEMINI_API_KEY (gemini-*) or ANTHROPIC_API_KEY (claude-*)")
        self._cooldown: dict[str, float] = {}  # model -> time it may be tried again

    def _provider(self, model: str) -> Gemini | Anthropic:
        return self.anthropic if is_claude(model) else self.gemini

    def _post(self, url: str, body: dict, headers: dict) -> dict:
        return post_json(url, body, headers, self.timeout)

    def generate(self, system: str, contents: list[dict], tools: list[dict] | None = None,
                 tool_mode: str = "AUTO", on_retry=lambda model, error, action: None,
                 on_model=lambda model: None) -> Reply:
        """on_model(model) fires before each attempt; on_retry(model, error, action) after each failure."""
        errors = []
        now = time.time()
        # Skip models without a key, and those in cooldown unless every model is cooling down.
        usable = [m for m in self.models if self._provider(m).key]
        models = [m for m in usable if self._cooldown.get(m, 0) <= now] or usable
        for i, model in enumerate(models):
            nxt = models[i + 1] if i + 1 < len(models) else None
            for attempt in range(self.attempts):
                on_model(model)
                try:
                    reply = self._provider(model).call(model, system, contents, tools, tool_mode)
                    self._cooldown.pop(model, None)
                    return reply
                except Retryable as e:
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
