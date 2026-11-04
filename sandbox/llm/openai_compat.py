"""Structured calls to non-Claude models through OpenAI-compatible chat-completions APIs.

Gemini, Mistral, Groq, OpenRouter and Ollama all accept the same request shape at
`<base_url>/chat/completions`. `OpenAICompatibleCaller` has exactly the interface of
`ClaudeCaller` (ask / usage / reset / disabled / issues), so agents work with either.

API keys come only from environment variables. They are never cached, logged or written
into results: error messages are built without request details and scrubbed of the key.
Replies are cached by a hash of the request (provider, model, prompt, schema), so
free-tier runs are also free to repeat.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable

import requests

from .cache import ResponseCache
from .caller import EFFORTS, OFFLINE_MISS

# Worth retrying a moment later. Every other 4xx will repeat on every call.
TRANSIENT_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}
RETRY_AFTER_CAP = 60.0  # longer waits mean a quota is used up for the day: stop instead
MAX_FAILED_DECISIONS = 3  # consecutive failed calls before giving up for the run
# Rate-limit bodies that mean a quota is exhausted (vs a brief burst limit).
_QUOTA = re.compile(r"exceeded your current quota|RESOURCE_EXHAUSTED|quota exceeded|daily limit", re.IGNORECASE)
_FENCED = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    key_env: str | None  # environment variable holding the API key; None = no key (local)
    default_model: str | None  # None = the user must choose one
    # Map our effort levels to the provider's `reasoning_effort`, sent only for models
    # whose id starts with `effort_models` ("" = every model). None = not supported.
    efforts: dict[str, str] | None = None
    effort_models: str = ""
    max_tokens: int | None = None  # cap on max_tokens (e.g. free tiers that count it against a rate limit)
    timeout: float = 120.0
    extra_body: dict | None = None
    note: str = ""


_LOW_MED_HIGH = {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high"}

PROVIDERS: dict[str, Provider] = {
    "gemini": Provider(
        "gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY", "gemini-3.8-flash",
        efforts=_LOW_MED_HIGH,
        timeout=600.0,  # measured: free-tier replies to a ~3k-token prompt take 2-4 minutes
        note="free tier on Flash models; limits shown in Google AI Studio; replies can take minutes",
    ),
    "mistral": Provider(
        "mistral", "https://api.mistral.ai/v1", "MISTRAL_API_KEY", "mistral-medium-latest",
        note="free Experiment tier; check model names in the Mistral console",
    ),
    "groq": Provider(
        "groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "openai/gpt-oss-120b",
        efforts=_LOW_MED_HIGH, effort_models="openai/gpt-oss",
        # The free tier counts requested max tokens against ~8k tokens/minute, so keep
        # prompt (~3k) + max_tokens under it.
        max_tokens=4500,
        note="free tier ~8k tokens/min and ~200k/day: fine for weekly allocators, tight for daily agents",
    ),
    "openrouter": Provider(
        "openrouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", None,
        # Only route to upstreams that honour response_format, or replies come back free-form.
        extra_body={"provider": {"require_parameters": True}},
        note="pick a model that supports structured outputs, e.g. one ending in :free",
    ),
    "ollama": Provider(
        "ollama", "http://localhost:11434/v1", None, "gpt-oss:20b",
        efforts=_LOW_MED_HIGH, effort_models="gpt-oss", timeout=900.0,
        note="runs locally; install Ollama and `ollama pull gpt-oss:20b` first",
    ),
}


def supports_effort(provider: str, model: str) -> bool:
    """Whether `--llm-effort` changes anything for this provider and model."""
    if provider == "anthropic":
        return True
    spec = PROVIDERS[provider]
    return spec.efforts is not None and model.startswith(spec.effort_models)


class ProviderError(RuntimeError):
    """An API error. `status_code` is set for HTTP errors. The message never contains the key."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class OpenAICompatibleCaller:
    """Asks an OpenAI-compatible chat API for a JSON reply matching a schema; same interface as ClaudeCaller.

    `json_mode` "schema" sends the schema as a strict `json_schema` response format (preferred);
    "object" asks only for a JSON object and puts the schema in the system prompt, for models
    that don't support schemas.

    Errors: 429/5xx and connection failures are retried up to `max_retries` times, honouring a
    short Retry-After; a Retry-After over a minute means a quota is used up, which (like any
    other 4xx, a missing or malformed key, or `MAX_FAILED_DECISIONS` failed calls in a row)
    sets `disabled` and raises. Read timeouts are not retried, since the work may already
    have been done (and billed).
    """

    def __init__(
        self,
        *,
        provider: str,
        model: str | None,
        effort: str,
        max_tokens: int,
        cache_dir: str | os.PathLike | None,
        base_url: str | None = None,
        json_mode: str = "schema",
        max_retries: int = 2,
        timeout: float | None = None,
        session: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if provider not in PROVIDERS:
            raise ValueError(f"unknown provider {provider!r}; valid: {', '.join(PROVIDERS)}")
        if effort not in EFFORTS:
            raise ValueError(f"unknown effort {effort!r}")
        if json_mode not in ("schema", "object"):
            raise ValueError("json_mode must be 'schema' or 'object'")
        self.spec = PROVIDERS[provider]
        self.provider = provider
        self.model = model or self.spec.default_model
        if not self.model:
            raise ValueError(f"provider {provider!r} needs an explicit model (--llm-model)")
        self.effort = effort
        self.max_tokens = min(max_tokens, self.spec.max_tokens) if self.spec.max_tokens else max_tokens
        self.base_url = (base_url or self.spec.base_url).rstrip("/")
        self.json_mode = json_mode
        self.max_retries = max_retries
        self.timeout = timeout if timeout is not None else self.spec.timeout
        self.cache = ResponseCache(cache_dir)
        self._session = session
        self._sleep = sleep
        self._key: str | None = None
        self.offline = False  # see ClaudeCaller.offline
        self.reset()

    def reset(self) -> None:
        self.api_calls = 0
        self.cache_hits = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.served_by: Counter[str] = Counter()
        self.issues: list[str] = []
        self.disabled: str | None = None
        self._failed_in_a_row = 0

    def request(self, system: str, prompt: str, schema: dict) -> dict:
        """The request body sent to the API. Hashed with the provider and URL for the cache."""
        if self.json_mode == "object":
            system = (f"{system}\n\nReply with only a JSON object that matches this JSON schema:\n"
                      f"{json.dumps(schema, separators=(',', ':'))}")
            response_format: dict = {"type": "json_object"}
        else:
            response_format = {"type": "json_schema",
                               "json_schema": {"name": "decision", "strict": True, "schema": schema}}
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "response_format": response_format,
            "max_tokens": self.max_tokens,
        }
        if supports_effort(self.provider, self.model):
            body["reasoning_effort"] = self.spec.efforts[self.effort]
        if self.spec.extra_body:
            body.update(self.spec.extra_body)
        return body

    def _cache_key(self, body: dict) -> str:
        return self.cache.key({"provider": self.provider, "base_url": self.base_url, "body": body})

    def cached(self, system: str, prompt: str, schema: dict) -> dict | None:
        """The saved record for this exact request, or None. Counts nothing and calls nothing."""
        return self.cache.get(self._cache_key(self.request(system, prompt, schema)))

    def ask(self, system: str, prompt: str, schema: dict) -> dict | None:
        """Return {"stop_reason", "text", "model", "source"} or None when there is no usable reply."""
        body = self.request(system, prompt, schema)
        key = self._cache_key(body)
        record = self.cache.get(key)
        if record is not None:
            self.cache_hits += 1
            return self._usable(record, "cache")
        if self.offline:  # replaying a past decision that has no saved reply: hold, as it did live
            self.issues.append(OFFLINE_MISS)
            return None

        headers = {"Content-Type": "application/json", **self._auth_header()}
        try:
            data = self._post(body, headers)
        except ProviderError:
            self._failed_in_a_row += 1
            if self._failed_in_a_row >= MAX_FAILED_DECISIONS and not self.disabled:
                self.disabled = f"{self.provider}: {MAX_FAILED_DECISIONS} failed calls in a row; stopping for this run"
            raise
        self._failed_in_a_row = 0

        record = self._record(data)
        self.served_by[record["model"]] += 1
        if record["stop_reason"] in ("end_turn", "refusal", "max_tokens"):
            try:
                self.cache.put(key, record)
            except OSError as e:
                self.issues.append(f"could not write reply to cache: {e}")
        return self._usable(record, "api")

    def usage(self) -> dict:
        """Calls and tokens since the last reset. Cost is not tracked for these providers (None)."""
        return {
            "provider": self.provider,  # Claude's usage has no provider key (it is "anthropic")
            "api_calls": self.api_calls,
            "cache_hits": self.cache_hits,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "est_cost_usd": 0.0 if self.provider == "ollama" else None,
            "served_by": dict(self.served_by),
        }

    # --- internals ----------------------------------------------------------

    def _auth_header(self) -> dict:
        if self.spec.key_env is None:
            return {}
        key = (os.environ.get(self.spec.key_env) or "").strip()
        if not key:
            self.disabled = f"no API key for {self.provider}: set {self.spec.key_env}"
            raise ProviderError(f"{self.disabled} (keys are read from the environment only).")
        if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in key):
            self.disabled = f"the {self.spec.key_env} value contains spaces or control characters; re-copy the key"
            raise ProviderError(self.disabled)
        self._key = key
        return {"Authorization": f"Bearer {key}"}

    def _post(self, body: dict, headers: dict) -> dict:
        if self._session is None:
            self._session = requests.Session()
        url = f"{self.base_url}/chat/completions"
        for attempt in range(self.max_retries + 1):
            try:
                response = self._session.post(url, json=body, headers=headers, timeout=self.timeout)
            except requests.ConnectionError:
                if attempt < self.max_retries:
                    self._sleep(min(RETRY_AFTER_CAP, 2.0 * 2 ** attempt))
                    continue
                self.api_calls += 1
                raise ProviderError(f"{self.provider}: could not connect to {self.base_url}") from None
            except requests.Timeout:
                self.api_calls += 1
                raise ProviderError(f"{self.provider}: no reply within {self.timeout:g}s") from None
            except (requests.RequestException, ValueError) as e:  # e.g. an invalid header; never echo it
                self.disabled = f"{self.provider}: request could not be sent ({type(e).__name__})"
                raise ProviderError(self.disabled) from None
            status = response.status_code
            if status == 200:
                self.api_calls += 1
                try:
                    return response.json()
                except ValueError:
                    raise ProviderError(f"{self.provider} returned a reply that is not JSON") from None
            detail = " ".join(self._scrub((response.text or "")[:300]).split())  # one line
            wait = _retry_after(response, attempt)
            if status in TRANSIENT_STATUS and wait is None:  # Retry-After over the cap: quota used up
                self.api_calls += 1
                self.disabled = (f"{self.provider} rate limit asks to wait more than {RETRY_AFTER_CAP:g}s "
                                 f"(quota likely used up for now): {detail}")
                raise ProviderError(self.disabled, status)
            if status == 429 and _QUOTA.search(detail):  # e.g. Gemini's daily free quota: retrying won't help
                self.api_calls += 1
                self.disabled = (f"{self.provider} quota used up (free tiers usually reset daily; re-run later "
                                 f"to continue from the cache): {detail}")
                raise ProviderError(self.disabled, status)
            if status in TRANSIENT_STATUS and attempt < self.max_retries:
                self._sleep(wait)
                continue
            self.api_calls += 1
            message = f"{self.provider} API error {status}: {detail}"
            if status not in TRANSIENT_STATUS:  # any other 4xx/5xx will repeat on every call
                self.disabled = message + _hint(status)
            raise ProviderError(message, status)
        raise AssertionError("unreachable")

    def _record(self, data: Any) -> dict:
        """Turn a chat-completions body into a cache record, or raise ProviderError if malformed."""
        try:
            choice = data["choices"][0]
            message = choice["message"]
            if not isinstance(message, dict):
                raise TypeError
            usage = data.get("usage") or {}
            self.input_tokens += _int(usage.get("prompt_tokens"))
            self.output_tokens += _int(usage.get("completion_tokens"))
            text = message.get("content") or ""
            if not isinstance(text, str):
                raise TypeError
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ProviderError(f"{self.provider} returned an unexpected reply shape") from None
        stop = _stop_reason(choice.get("finish_reason"), message)
        if stop == "end_turn" and not text.strip():
            stop = "empty"  # e.g. a reasoning model that spent its budget thinking; never cached
        model = data.get("model")
        return {"stop_reason": stop, "text": text, "model": model if isinstance(model, str) and model else self.model}

    def _usable(self, record: dict, source: str) -> dict | None:
        stop = record.get("stop_reason")
        if stop != "end_turn":
            self.issues.append(f"no decision: stop_reason={stop}; holding")
            return None
        return {**record, "text": strip_fences(record["text"]), "source": source}

    def _scrub(self, text: str) -> str:
        return text.replace(self._key, "[key]") if self._key else text


def make_caller(provider: str, *, model: str | None, effort: str, max_tokens: int, use_fallbacks: bool,
                cache_dir, client: Any = None, **openai_kwargs):
    """A ClaudeCaller for provider "anthropic", otherwise an OpenAICompatibleCaller.

    `fallback_providers` is a list of (provider, model or None) tried in order when the first provider
    fails or runs out of quota (see FallbackCaller). They share the effort, token limit, cache
    and JSON mode; `base_url` applies to the first provider only. `client` (tests) is passed to
    every provider of the same kind as the first.
    """
    fallbacks = parse_fallbacks(openai_kwargs.pop("fallback_providers", None))
    primary = _single_caller(provider, model=model, effort=effort, max_tokens=max_tokens,
                             use_fallbacks=use_fallbacks, cache_dir=cache_dir, client=client, **openai_kwargs)
    if not fallbacks:
        return primary
    from .fallback import FallbackCaller

    json_mode = openai_kwargs.get("json_mode", "schema")
    chain = [primary]
    for fb_provider, fb_model in fallbacks:
        same_kind = (fb_provider == "anthropic") == (provider == "anthropic")
        extra = {} if fb_provider == "anthropic" else {"json_mode": json_mode}
        chain.append(_single_caller(fb_provider, model=fb_model, effort=effort, max_tokens=max_tokens,
                                    use_fallbacks=use_fallbacks, cache_dir=cache_dir,
                                    client=client if same_kind else None, **extra))
    return FallbackCaller(chain)


def _single_caller(provider: str, *, model, effort, max_tokens, use_fallbacks, cache_dir, client, **openai_kwargs):
    if provider == "anthropic":
        from .caller import DEFAULT_MODEL, ClaudeCaller

        return ClaudeCaller(model=model or DEFAULT_MODEL, effort=effort, max_tokens=max_tokens,
                            use_fallbacks=use_fallbacks, cache_dir=cache_dir, client=client)
    return OpenAICompatibleCaller(provider=provider, model=model, effort=effort, max_tokens=max_tokens,
                                  cache_dir=cache_dir, session=client, **openai_kwargs)


def parse_fallbacks(entries: Any) -> list[tuple[str, str | None]]:
    """Validate fallback entries: "groq", "groq=openai/gpt-oss-120b", ["groq", None] or (provider, model).

    Returns (provider, model) pairs with the model resolved to the provider's default, so a saved
    live session never changes model. Raises ValueError for unknown providers, a provider without
    a default model and no model given, or a provider listed twice.
    """
    from .caller import DEFAULT_MODEL

    out: list[tuple[str, str | None]] = []
    for entry in entries or ():
        if isinstance(entry, str):
            name, _, model = (x.strip() for x in entry.partition("="))
            model = model or None
        elif isinstance(entry, (list, tuple)) and len(entry) == 2:
            name, model = entry
        else:
            raise ValueError(f"bad fallback {entry!r}: use PROVIDER or PROVIDER=MODEL")
        if name != "anthropic" and name not in PROVIDERS:
            raise ValueError(f"unknown fallback provider {name!r}; valid: anthropic, {', '.join(PROVIDERS)}")
        if model is not None and (not isinstance(model, str) or not model):
            raise ValueError(f"bad model for fallback {name!r}")
        model = model or (DEFAULT_MODEL if name == "anthropic" else PROVIDERS[name].default_model)
        if not model:
            raise ValueError(f"fallback provider {name!r} needs a model: use {name}=MODEL")
        if any(name == p for p, _ in out):
            raise ValueError(f"fallback provider {name!r} listed twice")
        out.append((name, model))
    return out


def strip_fences(text: str) -> str:
    """Remove a ```json ... ``` wrapper some models add around JSON (multi- or single-line)."""
    t = text.strip()
    match = _FENCED.match(t)
    return match.group(1).strip() if match else t


def _stop_reason(finish_reason: Any, message: dict) -> str:
    """Map OpenAI-style finish reasons onto the Claude stop reasons the agents understand."""
    if message.get("refusal"):
        return "refusal"
    reason = finish_reason if isinstance(finish_reason, str) else ""
    return {"stop": "end_turn", "length": "max_tokens", "content_filter": "refusal"}.get(reason, reason or "unknown")


def _retry_after(response: Any, attempt: int) -> float | None:
    """Seconds to wait before retrying, or None when the server asks for longer than the cap."""
    try:
        value = float(response.headers.get("Retry-After", ""))
    except (TypeError, ValueError, AttributeError):
        return min(RETRY_AFTER_CAP, 2.0 * 2 ** attempt)
    if value < 0:
        return min(RETRY_AFTER_CAP, 2.0 * 2 ** attempt)
    return value if value <= RETRY_AFTER_CAP else None


def _hint(status: int) -> str:
    return {
        401: " (check the API key)",
        402: " (out of credits on this account)",
        404: " (check --llm-model and --llm-base-url)",
        413: " (request too large for this tier: try a smaller max_tokens or another provider)",
        422: " (the provider rejected the request; try --llm-json object)",
        400: " (if it mentions the schema or response_format, try --llm-json object)",
    }.get(status, "")


def _int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0
