"""Shared LLM plumbing: cached structured calls (Claude or OpenAI-compatible), usage and reply parsing."""
from .cache import ResponseCache
from .caller import DEFAULT_MODEL, EFFORTS, FALLBACK_BETA, PERSISTENT_STATUS, PRICES_PER_MTOK, ClaudeCaller
from .openai_compat import (
    PROVIDERS, OpenAICompatibleCaller, Provider, ProviderError, make_caller, parse_fallbacks, strip_fences,
    supports_effort,
)
from .fallback import FallbackCaller
from .parsing import parse_allocations

__all__ = [
    "DEFAULT_MODEL", "EFFORTS", "FALLBACK_BETA", "PERSISTENT_STATUS", "PRICES_PER_MTOK",
    "ClaudeCaller", "OpenAICompatibleCaller", "PROVIDERS", "Provider", "ProviderError", "ResponseCache",
    "FallbackCaller", "make_caller", "parse_fallbacks", "strip_fences", "supports_effort",
    "parse_allocations",
]
