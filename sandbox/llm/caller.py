"""One structured (JSON-schema) Claude call at a time, with a reply cache and usage accounting."""
from __future__ import annotations

import os
from collections import Counter
from typing import Any

from .cache import ResponseCache

DEFAULT_MODEL = "claude-opus-5-5"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# USD per million (input, output) tokens, for the spend estimate only.
PRICES_PER_MTOK = {
    "claude-fable-5-1": (10.0, 50.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
# Errors that will repeat on every call (bad request, auth, permission, unknown model).
PERSISTENT_STATUS = {400, 401, 403, 404}
OFFLINE_MISS = "replay: no cached reply for this past decision; holding (as live)"


class ClaudeCaller:
    """Asks Claude for a JSON reply matching a schema, caching every reply by a hash of the exact request.

    Errors that would repeat on every call set `disabled` and raise; callers should stop asking once it
    is set. Counters and `issues` cover the run since the last `reset()`. Tests inject a fake client
    with `client=` or by replacing `_get_client`. With `offline` set (live sessions replaying past bars),
    a cache miss sends nothing and returns None: no API call, no failure, never `disabled`.
    """

    def __init__(
        self,
        *,
        model: str,
        effort: str,
        max_tokens: int,
        use_fallbacks: bool,
        cache_dir: str | os.PathLike | None,
        client: Any = None,
    ):
        if effort not in EFFORTS:
            raise ValueError(f"unknown effort {effort!r}")
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.use_fallbacks = use_fallbacks
        self.cache = ResponseCache(cache_dir)
        self._client = client
        self.offline = False
        self.reset()

    def reset(self) -> None:
        """Clear counters, issues and `disabled`, e.g. at the start of a run."""
        self.api_calls = 0
        self.cache_hits = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.served_by: Counter[str] = Counter()
        self.issues: list[str] = []
        self.disabled: str | None = None

    def request(self, system: str, prompt: str, schema: dict) -> dict:
        """The exact request sent to the API (and hashed for the cache)."""
        request = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": {"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
        }
        if self.use_fallbacks:
            request["betas"] = [FALLBACK_BETA]
            request["fallbacks"] = "default"
        return request

    def cached(self, system: str, prompt: str, schema: dict) -> dict | None:
        """The saved record for this exact request, or None. Counts nothing and calls nothing."""
        return self.cache.get(self.cache.key(self.request(system, prompt, schema)))

    def ask(self, system: str, prompt: str, schema: dict) -> dict | None:
        """Return {"stop_reason", "text", "model", "source"} or None when there is no usable reply.

        `source` is "cache" or "api". API and setup errors are raised; see the class docstring.
        """
        request = self.request(system, prompt, schema)
        key = self.cache.key(request)
        record = self.cache.get(key)
        if record is not None:
            self.cache_hits += 1
            return self._usable(record, "cache")
        if self.offline:  # replaying a past decision that has no saved reply: hold, as it did live
            self.issues.append(OFFLINE_MISS)
            return None

        client = self._get_client()
        try:
            response = client.beta.messages.create(**request)
        except TypeError as e:  # raised before sending, e.g. no credentials; will not fix itself
            self.disabled = f"Claude client setup error: {e}"
            raise RuntimeError(f"{self.disabled} Set ANTHROPIC_API_KEY (or run `ant auth login`).") from e
        except Exception as e:
            self.api_calls += 1
            if getattr(e, "status_code", None) in PERSISTENT_STATUS:
                self.disabled = f"Claude API error {e.status_code}: {e}"
            raise
        self.api_calls += 1

        usage = getattr(response, "usage", None)
        self.input_tokens += getattr(usage, "input_tokens", 0) or 0
        self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        record = {
            "stop_reason": response.stop_reason,
            "text": next((b.text for b in response.content if b.type == "text"), ""),
            "model": getattr(response, "model", None),
        }
        self.served_by[record["model"] or "unknown"] += 1
        if record["stop_reason"] in ("end_turn", "refusal", "max_tokens"):
            try:
                self.cache.put(key, record)
            except OSError as e:  # keep the paid reply for this run even if it can't be saved
                self.issues.append(f"could not write reply to cache: {e}")
        return self._usable(record, "api")

    def usage(self) -> dict:
        """Calls, tokens and estimated cost since the last reset (cached replies are free)."""
        prices = PRICES_PER_MTOK.get(self.model)
        cost = None
        if prices:
            cost = round(self.input_tokens / 1e6 * prices[0] + self.output_tokens / 1e6 * prices[1], 4)
        return {
            "api_calls": self.api_calls,
            "cache_hits": self.cache_hits,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "est_cost_usd": cost,
            "served_by": dict(self.served_by),
        }

    def _usable(self, record: dict, source: str) -> dict | None:
        stop = record.get("stop_reason")
        if stop != "end_turn":
            self.issues.append(f"no decision: stop_reason={stop}; holding")
            return None
        return {**record, "source": source}

    def _get_client(self):
        """The Anthropic client, created on first use."""
        if self._client is None:
            try:
                import anthropic
            except ImportError as e:
                self.disabled = "the anthropic package is not installed"
                raise RuntimeError(f'{self.disabled}. Run: pip install -e ".[llm]"') from e
            try:
                self._client = anthropic.Anthropic()
            except Exception as e:
                self.disabled = f"could not create Claude client: {e}"
                raise RuntimeError(
                    f"{self.disabled}. Set ANTHROPIC_API_KEY (or run `ant auth login`)."
                ) from e
        return self._client
